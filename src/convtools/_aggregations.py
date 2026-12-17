"""Define aggregations with various reduce functions."""

import ast
from collections import defaultdict
from contextlib import contextmanager
from itertools import chain
from typing import Any, Dict, FrozenSet, Iterator, List, Optional, Tuple, Union

from ._base import (
    BaseConversion,
    ConversionException,
    This,
)
from ._reducers import (
    WelfordAccumulator,
    WelfordCovarianceAccumulator,
)
from ._utils import Code, ast_unparse

_STRING_TEMPLATES = tuple(
    getattr(ast, name)
    for name in ("JoinedStr", "TemplateStr")
    if hasattr(ast, name)
)
_INTERPOLATIONS = tuple(
    getattr(ast, name)
    for name in ("FormattedValue", "Interpolation")
    if hasattr(ast, name)
)
_NAMED_EXPR = getattr(ast, "NamedExpr", None)
_DEFERRED_OR_SCOPED_NODES = tuple(
    getattr(ast, name)
    for name in ("Lambda", "GeneratorExp", "NamedExpr", "Yield", "YieldFrom")
    if hasattr(ast, name)
)


def _ast_equal(left: Any, right: Any) -> bool:
    """Iterative structural equality matching ``ast.dump`` (strict scalar types)."""
    stack: List[Tuple[Any, Any]] = [(left, right)]
    while stack:
        a, b = stack.pop()
        if type(a) is not type(b):
            return False
        if isinstance(a, ast.AST):
            for (_, val_a), (_, val_b) in zip(
                ast.iter_fields(a), ast.iter_fields(b)
            ):
                stack.append((val_a, val_b))
        elif isinstance(a, list):
            if len(a) != len(b):
                return False
            stack.extend(zip(a, b))
        elif a != b:
            return False
    return True


def _lambda_walrus_names(body: ast.AST) -> FrozenSet[str]:
    """Collect ``NamedExpr`` target names bound in a lambda's scope."""
    if _NAMED_EXPR is None:
        return frozenset()
    names: set = set()
    stack: List[ast.AST] = [body]
    while stack:
        node = stack.pop()
        if isinstance(node, ast.Lambda):
            for default in node.args.defaults:
                stack.append(default)
            for kw_default in node.args.kw_defaults:
                if kw_default is not None:
                    stack.append(kw_default)
            continue
        if isinstance(node, _NAMED_EXPR) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
        stack.extend(ast.iter_child_nodes(node))
    return frozenset(names)


def _lambda_bound_names(node: ast.Lambda) -> FrozenSet[str]:
    args = node.args
    param_names = {
        arg.arg
        for arg in chain(
            getattr(args, "posonlyargs", ()),
            args.args,
            args.kwonlyargs,
            (args.vararg, args.kwarg),
        )
        if arg
    }
    return frozenset(param_names) | _lambda_walrus_names(node.body)


def _comp_bound_names(generators) -> FrozenSet[str]:
    return frozenset(
        name.id
        for gen in generators
        for name in ast.walk(gen.target)
        if isinstance(name, ast.Name) and isinstance(name.ctx, ast.Store)
    )


def _make_key_node(
    var_signature: str, index: int, single_key: bool
) -> Tuple[ast.expr, str]:
    if single_key:
        return ast.Name(id=var_signature, ctx=ast.Load()), var_signature
    code = f"{var_signature}[{index}]"
    return ast.parse(code, mode="eval").body, code


def _scoped_children(
    node: ast.AST, shadowed: FrozenSet[str]
) -> Iterator[Tuple[Any, Union[str, int], ast.AST, FrozenSet[str]]]:
    """Yield ``(parent, field_or_index, child, child_shadowed)`` in lexical scope."""
    if isinstance(node, ast.Lambda):
        yield (node, "args", node.args, shadowed)
        yield (node, "body", node.body, shadowed | _lambda_bound_names(node))
        return
    if isinstance(
        node, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)
    ):
        generators = node.generators
        inner = shadowed | _comp_bound_names(generators)
        # only the first iter is evaluated in the enclosing scope
        yield (generators[0], "iter", generators[0].iter, shadowed)
        for i, gen in enumerate(generators):
            yield (gen, "target", gen.target, inner)
            if i:
                yield (gen, "iter", gen.iter, inner)
            for j, if_ in enumerate(gen.ifs):
                yield (gen.ifs, j, if_, inner)
        if isinstance(node, ast.DictComp):
            yield (node, "key", node.key, inner)
            yield (node, "value", node.value, inner)
        else:
            yield (node, "elt", node.elt, inner)
        return
    if isinstance(node, _STRING_TEMPLATES):
        # literal segments are not expressions; only interpolated values are
        for part in node.values:
            if isinstance(part, _INTERPOLATIONS):
                yield (part, "value", part.value, shadowed)
                if part.format_spec is not None:
                    yield (part, "format_spec", part.format_spec, shadowed)
        return
    for field, value in ast.iter_fields(node):
        if isinstance(value, ast.AST):
            yield (node, field, value, shadowed)
        elif isinstance(value, list):
            for i, child in enumerate(value):
                if isinstance(child, ast.AST):
                    yield (value, i, child, shadowed)


def _replace_keys(
    tree: ast.expr,
    key_trees: List[ast.expr],
    var_signature: str,
    single_key: bool,
) -> Tuple[ast.expr, bool, List[Tuple[ast.expr, str]]]:
    """Iteratively replace subtrees equal to a group_by key with signature ref.

    Scope-aware: inside a lambda / comprehension, a key whose free names the
    binder rebinds is not that key. Returns ``(new_tree, changed, spans)``.
    """
    by_type: Dict[type, List[Tuple[int, ast.expr, FrozenSet[str]]]] = {}
    for i, key_tree in enumerate(key_trees):
        bucket = by_type.setdefault(type(key_tree), [])
        if not any(
            _ast_equal(existing, key_tree) for _, existing, _ in bucket
        ):
            bucket.append((i, key_tree, _free_names(key_tree)))

    root = ast.Expression(body=tree)
    replaced: List[Tuple[ast.expr, str]] = []
    inserted_ids: set = set()
    tstring_interps: List[Any] = []
    stack: List[Tuple[Any, Union[str, int], ast.AST, FrozenSet[str]]] = [
        (root, "body", tree, _lambda_walrus_names(tree))
    ]

    while stack:
        parent, field, node, shadowed = stack.pop()
        if (
            field == "value"
            and isinstance(parent, _INTERPOLATIONS)
            and hasattr(parent, "str")
        ):
            tstring_interps.append(parent)  # pragma: no cover

        if field != "format_spec":
            candidates = by_type.get(type(node))
            if candidates:
                matched_index: Optional[int] = None
                for idx, key_tree, key_names in candidates:
                    if not (key_names & shadowed) and _ast_equal(
                        node, key_tree
                    ):
                        matched_index = idx
                        break
                if matched_index is not None:
                    new_node, rep_code = _make_key_node(
                        var_signature, matched_index, single_key
                    )
                    if isinstance(field, int):
                        parent[field] = new_node
                    else:
                        setattr(parent, field, new_node)
                    inserted_ids.add(id(new_node))
                    assert isinstance(node, ast.expr)
                    replaced.append((node, rep_code))
                    continue

        stack.extend(_scoped_children(node, shadowed))

    if inserted_ids and tstring_interps:  # pragma: no cover
        # 3.14 unparses an Interpolation from part.str when non-None;
        # clearing it makes ast.unparse render part.value directly.
        for part in tstring_interps:
            if any(id(n) in inserted_ids for n in ast.walk(part.value)):
                part.str = None

    return root.body, bool(replaced), replaced


def _splice_replaced_spans(
    code: str, replaced: List[Tuple[ast.expr, str]]
) -> str:
    """Fallback when ``ast_unparse`` hits ``RecursionError`` on deep trees."""
    code_bytes = code.encode("utf-8")
    line_offsets = [0]
    for line in code_bytes.splitlines(keepends=True):
        line_offsets.append(line_offsets[-1] + len(line))

    spans: List[Tuple[int, int, bytes]] = []
    for node, rep_code in replaced:
        end_lineno = getattr(node, "end_lineno", None)
        end_col_offset = getattr(node, "end_col_offset", None)
        if end_lineno is None or end_col_offset is None:
            raise RecursionError("cannot splice spans without end offsets")
        start = line_offsets[node.lineno - 1] + node.col_offset
        end = line_offsets[end_lineno - 1] + end_col_offset
        # Parenthesize to preserve token boundaries (e.g. `not'a'` -> `not(sig)`)
        # and call parens (e.g. `sum(x for x in y)` -> `sum(sig)`).
        spans.append((start, end, f"({rep_code})".encode("utf-8")))

    spans.sort(key=lambda item: item[0], reverse=True)
    result = bytearray(code_bytes)
    for start, end, rep_bytes in spans:
        result[start:end] = rep_bytes
    return result.decode("utf-8")


def _needs_group_scope(tree: ast.AST) -> bool:
    """Return True if ``tree`` has deferred or scope-binding expressions."""
    return any(
        isinstance(node, _DEFERRED_OR_SCOPED_NODES) for node in ast.walk(tree)
    )


def _free_names(tree: ast.AST) -> FrozenSet[str]:
    """Iterative scope-aware collection of free names read in ``tree``."""
    free: set = set()
    stack: List[Tuple[ast.AST, FrozenSet[str]]] = [(tree, frozenset())]
    while stack:
        node, shadowed = stack.pop()
        if isinstance(node, ast.Name):
            if node.id not in shadowed:
                free.add(node.id)
        else:
            for _, _, child, child_shadowed in _scoped_children(
                node, shadowed
            ):
                stack.append((child, child_shadowed))
    return frozenset(free)


def _code_reads_name(code: str, name: str, mode: str) -> bool:
    if name not in code:
        return False
    try:
        tree = ast.parse(code, mode=mode)
    except RecursionError:
        return True
    return name in _free_names(tree)


class _LoopPipeBinding:
    """Deferred loop-local binding for a reducer-feeding pipe."""

    __slots__ = ("var_name", "code", "parent", "emitted")

    def __init__(
        self,
        var_name: str,
        code: str,
        parent: Optional["_LoopPipeBinding"],
    ):
        self.var_name = var_name
        self.code = code
        self.parent = parent
        self.emitted = False


class ReduceManager:
    """Build group by / aggregate code.

    Tracks the per-row ``loop_input`` independently from post-loop
    ``code_input`` so post-loop constructs (group keys, ``sort(reverse=...)``,
    ``and_then``) never leak their local variables into the aggregation loop.
    Reducer-feeding pipes register deferred locals that materialize once at
    indent 0 on the first consuming reducer, preserving declaration order and
    skipping unconsumed pipes.
    """

    def __init__(self, var_row, var_agg_data, suffix, grouped):
        self.var_row = var_row
        self.var_agg_data = var_agg_data
        self.suffix = suffix
        self.grouped = grouped
        self.n_reducers = 0
        self.slots: List[str] = []
        self.reducer_code = Code()
        self.label_writes = set()
        self.label_external_reads = set()
        self.scope_label_writes = None
        self.scope_label_reads = None
        self.accepts_reducers = False
        self._pipe_binding: Optional[_LoopPipeBinding] = None

    def next_slot(self) -> str:
        idx = self.n_reducers
        self.n_reducers += 1
        slot = (
            f"{self.var_agg_data}[{idx}]"
            if self.grouped
            else f"agg_data_{idx}{self.suffix}"
        )
        self.slots.append(slot)
        return slot

    @property
    def loop_input(self) -> str:
        if self._pipe_binding is not None:
            return self._pipe_binding.var_name
        return self.var_row

    @contextmanager
    def pipe_loop_input(self, var_name: str, code: str):
        prev = self._pipe_binding
        parent = (
            prev
            if prev is not None
            and _code_reads_name(code, prev.var_name, "eval")
            else None
        )
        self._pipe_binding = _LoopPipeBinding(var_name, code, parent)
        try:
            yield
        finally:
            self._pipe_binding = prev

    @contextmanager
    def reset_loop_input(self):
        prev = self._pipe_binding
        self._pipe_binding = None
        try:
            yield
        finally:
            self._pipe_binding = prev

    def emit_reducer_code(self, reducer_code: Code):
        # Design decision: materialize a consumed reducer-feeding pipe eagerly
        # once per row at indent 0, before reducer guards (where=, None-check,
        # First's `is _none`). Rows skipped by where= or First still evaluate
        # the pipe (including side effects / iterator consumption). We accept
        # this over inlining inside guards for simple, predictable once-per-row
        # semantics across multi-use reducers (Max, Average, DictMax) and
        # multi-reducer pipes, matching c.iter(...).pipe(c.aggregate(...)).
        # Callers wanting guard-short-circuited evaluation pass the expression
        # unpiped (e.g. R.First(expr)).
        assert self.reducer_code.indent_level == 0
        binding = self._pipe_binding
        if (
            binding is not None
            and not binding.emitted
            and _code_reads_name(
                reducer_code.to_string(0), binding.var_name, "exec"
            )
        ):
            pending: List[_LoopPipeBinding] = []
            cur: Optional[_LoopPipeBinding] = binding
            while cur is not None and not cur.emitted:
                pending.append(cur)
                cur = cur.parent
            for item in reversed(pending):
                self.reducer_code.add_line(f"{item.var_name} = {item.code}", 0)
                item.emitted = True
        self.reducer_code.add_code(reducer_code)

    def note_label_read(self, name):
        if self.scope_label_reads is None:
            self.label_external_reads.add(name)
        else:
            self.scope_label_reads.add(name)

    def note_label_write(self, name):
        if self.scope_label_writes is not None:
            self.scope_label_writes.add(name)

    @contextmanager
    def label_scope(self):
        """Track labels of one reducer argument (where/value/initial/default).

        Labels written inside are visible only within this scope. Nestable so
        reducer-containing defaults enforce isolation in both directions.
        """
        prev_reads = self.scope_label_reads
        prev_writes = self.scope_label_writes
        reads = self.scope_label_reads = set()
        writes = self.scope_label_writes = set()
        try:
            yield
        finally:
            self.scope_label_reads = prev_reads
            self.scope_label_writes = prev_writes
        self.label_writes |= writes
        self.label_external_reads |= reads - writes

    def check_labels(self):
        conflict = self.label_external_reads & self.label_writes
        if conflict:
            raise ConversionException(
                "a label written inside a reducer argument can only be read "
                "within that same argument",
                sorted(conflict),
            )

    def gen_loop(self, code, groups, signatures):
        if signatures:
            # Design decision: single-key group_by stores keys directly
            # without a 1-tuple wrapper. Hashable-key equivalence, NaN, and
            # insertion order are identical; hash-table probing order for
            # stateful __eq__ is not part of Python's dict contract.
            key = (
                signatures[0]
                if len(signatures) == 1
                else ", ".join(signatures)
            )
            if self.n_reducers:
                code.add_line(
                    f"{groups} = defaultdict(([_none] * {self.n_reducers}).copy)",
                    0,
                )
                code.add_line(f"for {self.var_row} in data_:", 1)
                code.add_line(f"{self.var_agg_data} = {groups}[{key}]", 0)
                code.add_code(self.reducer_code)
            else:
                assert not self.reducer_code.lines_info
                code.add_line(f"{groups} = {{}}", 0)
                code.add_line(f"for {self.var_row} in data_:", 1)
                code.add_line(f"{groups}[{key}] = None", 0)
            code.incr_indent_level(-1)
        else:
            if self.slots:
                code.add_line(f"{' = '.join(self.slots)} = _none", 0)
            code.add_line(f"for {self.var_row} in data_:", 1)
            if self.n_reducers:
                code.add_code(self.reducer_code)
            else:
                code.add_line("pass", 0)
            code.incr_indent_level(-1)


class GroupBy:
    """Generates the function which implements aggregation.

    Grouping is done by conversions passed to `__init__` method.
     - if there are any, the result is a list of reduced values.
     - if there is no keys to group by, the result is a single reduced value.

    Reduced value/values is/are defined by the parameter passed to
    ``aggregate`` method.
    """

    def __init__(self, *by):
        """Accept keys of group by as conversions.

        Args:
          by (tuple): keys of group by as conversions. Each is to resolve to a
            hashable object. If nothing is passed, the result is a single
            object.
        """
        self.by = by

    def aggregate(
        self, reducer: Union[dict, list, set, tuple, BaseConversion]
    ) -> "Grouper":
        return Grouper(self.by, reducer)


class Grouper(BaseConversion):
    """Fully initialized GroupBy conversion."""

    self_content_type = (
        BaseConversion.self_content_type
        | BaseConversion.ContentTypes.NONE_USAGE
    )

    def __init__(self, by, reducer):
        super().__init__()
        self.by = [self.ensure_conversion(by_) for by_ in by]
        self.reducer = self.ensure_conversion(reducer)
        self.contents = self.contents & ~self.ContentTypes.REDUCER
        if self.by:
            self.base_type_to_cast = list

    def gen_code_and_update_ctx(self, code_input, ctx) -> str:
        ctx["defaultdict"] = defaultdict
        ctx["WelfordAccumulator"] = WelfordAccumulator
        ctx["WelfordCovarianceAccumulator"] = WelfordCovarianceAccumulator

        function_ctx = self.as_function_ctx(ctx)
        function_ctx.add_arg("data_", This())

        prefix = "group_by" if self.by else "aggregate"
        suffix = self.gen_random_suffix(ctx, prefix)
        converter_name = f"{prefix}{suffix}"
        var_row = f"row{suffix}"
        var_signature = f"signature{suffix}"
        var_signature_to_agg_data = f"signature_to_agg_data{suffix}"
        var_agg_data = f"agg_data{suffix}"
        reduce_manager = ReduceManager(
            var_row, var_agg_data, suffix, grouped=bool(self.by)
        )
        with function_ctx:
            ctx.setdefault("current_reduce_manager", []).append(reduce_manager)
            try:
                reduce_manager.accepts_reducers = True
                try:
                    code_agg_result = self.reducer.gen_code_and_update_ctx(
                        var_row, ctx
                    )
                finally:
                    reduce_manager.accepts_reducers = False

                code_signatures = [
                    by_.gen_code_and_update_ctx(var_row, ctx)
                    for by_ in self.by
                ]

                result_tree = ast.parse(code_agg_result, mode="eval").body
                changed = False
                replaced: List[Tuple[ast.expr, str]] = []
                if self.by:
                    key_trees = [
                        ast.parse(code_by, mode="eval").body
                        for code_by in code_signatures
                    ]
                    result_tree, changed, replaced = _replace_keys(
                        result_tree,
                        key_trees,
                        var_signature,
                        single_key=len(self.by) == 1,
                    )

                if var_row in _free_names(result_tree):
                    raise ConversionException(
                        "something other than group_by keys and reducers have been used",
                        code_agg_result,
                    )
                if self.by:
                    if changed:
                        try:
                            result_code = ast_unparse(result_tree).strip()
                        except RecursionError:
                            result_code = _splice_replaced_spans(
                                code_agg_result, replaced
                            )
                    else:
                        result_code = code_agg_result

                    has_reducers = reduce_manager.n_reducers > 0
                    group_args = (
                        f"{var_signature}, {var_agg_data}"
                        if has_reducers
                        else var_signature
                    )
                    iter_src = (
                        f"{var_signature_to_agg_data}.items()"
                        if has_reducers
                        else var_signature_to_agg_data
                    )
                    if _needs_group_scope(result_tree):
                        # Give closures/walrus their own bindings for this
                        # group's loop variables, even if consumed after the
                        # loop finishes.
                        code_agg_result = (
                            f"[(lambda {group_args}: ({result_code}))"
                            f"({group_args}) for {group_args} in {iter_src}]"
                        )
                    else:
                        code_agg_result = (
                            f"[({result_code}) for {group_args} in {iter_src}]"
                        )

                reduce_manager.check_labels()
                code_args = function_ctx.get_def_all_args_code()
                code = Code()
                code.add_line(f"def {converter_name}({code_args}):", 1)
                reduce_manager.gen_loop(
                    code,
                    var_signature_to_agg_data,
                    code_signatures,
                )
                code.add_line(f"return {code_agg_result}", -1)
                conversion = function_ctx.gen_conversion(
                    converter_name, code.to_string(0)
                )
            finally:
                ctx["current_reduce_manager"].pop()
                if not ctx["current_reduce_manager"]:
                    del ctx["current_reduce_manager"]

        return function_ctx.call_with_all_args(
            conversion
        ).gen_code_and_update_ctx(code_input, ctx)


def Aggregate(  # pylint:disable=invalid-name
    *args, **kwargs
) -> BaseConversion:
    """Shortcut for `GroupBy().aggregate(*args, **kwargs)`."""
    return GroupBy().aggregate(*args, **kwargs)
