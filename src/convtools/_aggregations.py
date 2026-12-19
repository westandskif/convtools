"""Define aggregations with various reduce functions."""

import ast
from collections import defaultdict
from contextlib import contextmanager
from functools import wraps
from typing import Any, Dict, FrozenSet, List, Optional, Tuple, Union

from ._ast import DEFERRED_OR_SCOPED_NODES as _DEFERRED_OR_SCOPED_NODES
from ._ast import INTERPOLATIONS as _INTERPOLATIONS
from ._ast import code_reads_name as _code_reads_name
from ._ast import free_names as _free_names
from ._ast import lambda_walrus_names as _lambda_walrus_names
from ._ast import scoped_children as _scoped_children
from ._base import (
    BaseConversion,
    ConversionException,
    NaiveConversion,
    This,
)
from ._reducers import (
    WelfordAccumulator,
    WelfordCovarianceAccumulator,
)
from ._utils import PY_VERSION, Code, ast_unparse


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


def _make_key_node(
    var_signature: str, index: int, single_key: bool
) -> Tuple[ast.expr, str]:
    if single_key:
        return ast.Name(id=var_signature, ctx=ast.Load()), var_signature
    code = f"{var_signature}[{index}]"
    return ast.parse(code, mode="eval").body, code


def _replace_keys(
    tree: ast.expr,
    key_trees: List[ast.expr],
    var_signature: str,
    single_key: bool,
) -> Tuple[ast.expr, List[Tuple[ast.expr, str]], List[Any]]:
    """Iteratively replace subtrees equal to a group_by key with signature ref.

    Scope-aware: inside a lambda / comprehension, a key whose free names the
    binder rebinds is not that key. Returns ``(new_tree, spans,
    tstring_interps)`` where ``tstring_interps`` lists affected Python 3.14+
    ``Interpolation`` nodes innermost-first.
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

    affected_interps: List[Any] = []
    if inserted_ids and tstring_interps:  # pragma: no cover
        # Innermost-first so nested t-strings see rewritten inner part.str.
        for part in reversed(tstring_interps):
            if any(id(n) in inserted_ids for n in ast.walk(part.value)):
                affected_interps.append(part)

    return root.body, replaced, affected_interps


def _refresh_tstring_interps(
    affected_interps: List[Any],
) -> None:  # pragma: no cover
    """Update Python 3.14+ ``Interpolation.str`` from rewritten values.

    CPython 3.14.0 crashes on ``part.str = None`` inside ``ast.unparse``, so
    keep ``part.str`` populated innermost-first, parenthesizing ``Lambda`` and
    ``IfExp`` (matching CPython's ``_Precedence.TEST.next()`` interpolation
    precedence so embedded ``lambda``/``:`` cannot cause ``SyntaxError``). Any
    ``RecursionError`` propagates to the caller's span-splicing fallback.
    """
    for part in affected_interps:
        expr_str = ast_unparse(part.value).strip()
        if isinstance(part.value, (ast.Lambda, ast.IfExp)):
            expr_str = f"({expr_str})"
        part.str = expr_str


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
        if end_lineno is None or end_col_offset is None:  # pragma: no cover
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
        self.slots: List[Tuple[str, str]] = []
        self.reducer_code = Code()
        self.label_writes = set()
        self.label_external_reads = set()
        self.scope_label_writes = None
        self.scope_label_reads = None
        self.accepts_reducers = False
        self._pipe_binding: Optional[_LoopPipeBinding] = None

    def next_slot(self, init_code: str = "_none") -> str:
        if self.grouped and init_code not in ("_none", "0"):
            raise AssertionError(
                "grouped reducer slots only support immutable seeds",
                init_code,
            )
        idx = len(self.slots)
        slot = (
            f"{self.var_agg_data}[{idx}]"
            if self.grouped
            else f"agg_data_{idx}{self.suffix}"
        )
        self.slots.append((slot, init_code))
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
            if self.slots:
                if all(init_code == "_none" for _, init_code in self.slots):
                    init_expr = f"([_none] * {len(self.slots)})"
                else:
                    init_expr = (
                        f"[{', '.join(init for _, init in self.slots)}]"
                    )
                code.add_line(
                    f"{groups} = defaultdict({init_expr}.copy)",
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
                none_slots = []
                for slot, init_code in self.slots:
                    if init_code == "_none":
                        none_slots.append(slot)
                    else:
                        # Non-_none slots may be mutable (e.g. `[]`); emit
                        # separate statements so slots never alias.
                        code.add_line(f"{slot} = {init_code}", 0)
                if none_slots:
                    code.add_line(f"{' = '.join(none_slots)} = _none", 0)
            code.add_line(f"for {self.var_row} in data_:", 1)
            if self.slots:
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


def _delegate_lazy_iter_method(name: str):
    base_method = getattr(BaseConversion, name)

    @wraps(base_method)
    def method(self, *args, **kwargs):
        return base_method(
            self.to_iter() if self.by else self, *args, **kwargs
        )

    return method


class Grouper(BaseConversion):
    """Fully initialized GroupBy conversion."""

    self_content_type = (
        BaseConversion.self_content_type
        | BaseConversion.ContentTypes.NONE_USAGE
    )

    def __init__(self, by, reducer, *, as_iter: bool = False):
        super().__init__()
        self.by = [self.ensure_conversion(by_) for by_ in by]
        self.reducer = self.ensure_conversion(reducer)
        self.as_iter = as_iter
        self.contents = self.contents & ~self.ContentTypes.REDUCER
        if self.by and not self.as_iter:
            self.base_type_to_cast = list

    def to_iter(self):
        if self.by:
            return (
                self
                if self.as_iter
                else Grouper(self.by, self.reducer, as_iter=True)
            )
        return super().to_iter()

    def as_type(self, callable_):
        if self.by and not self.as_iter:
            if NaiveConversion.get_value(callable_) is list:
                return self
            return BaseConversion.as_type(self.to_iter(), callable_)
        return super().as_type(callable_)

    iter = _delegate_lazy_iter_method("iter")
    iter_unique = _delegate_lazy_iter_method("iter_unique")
    iter_mut = _delegate_lazy_iter_method("iter_mut")
    iter_windows = _delegate_lazy_iter_method("iter_windows")
    flatten = _delegate_lazy_iter_method("flatten")
    take_while = _delegate_lazy_iter_method("take_while")
    drop_while = _delegate_lazy_iter_method("drop_while")

    def gen_code_and_update_ctx(self, code_input, ctx) -> str:
        ctx["defaultdict"] = defaultdict
        ctx["WelfordAccumulator"] = WelfordAccumulator
        ctx["WelfordCovarianceAccumulator"] = WelfordCovarianceAccumulator

        # Design decision: warm naive values as local defaults on Python 3.7+
        # (Python 3.6 enforces a 255-argument syntax limit). Raw InlineExpr
        # debug f-strings inside Grouper therefore observe `__name` instead of
        # `__naive_values__["_name"]`, matching top-level and other helpers.
        function_ctx = self.as_function_ctx(
            ctx, optimize_naive=PY_VERSION >= (3, 7)
        )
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
                replaced: List[Tuple[ast.expr, str]] = []
                affected_interps: List[Any] = []
                if self.by:
                    key_trees = [
                        ast.parse(code_by, mode="eval").body
                        for code_by in code_signatures
                    ]
                    (
                        result_tree,
                        replaced,
                        affected_interps,
                    ) = _replace_keys(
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
                    if replaced:
                        try:
                            if affected_interps:  # pragma: no cover
                                _refresh_tstring_interps(affected_interps)
                            result_code = ast_unparse(result_tree).strip()
                        except RecursionError:
                            result_code = _splice_replaced_spans(
                                code_agg_result, replaced
                            )
                    else:
                        result_code = code_agg_result

                    has_reducers = bool(reduce_manager.slots)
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
                        group_expr = (
                            f"(lambda {group_args}: ({result_code}))"
                            f"({group_args})"
                        )
                    else:
                        group_expr = f"({result_code})"
                    # Design decision: as_iter=True still runs the grouping
                    # loop eagerly at call time, returning a generator
                    # expression so downstream iterator consumers stream
                    # per-group outputs and labels lazily without reviving
                    # GeneratorItem/Namespace fusion. sort/tap stay on list.
                    if self.as_iter:
                        code_agg_result = (
                            f"({group_expr} for {group_args} in {iter_src})"
                        )
                    else:
                        code_agg_result = (
                            f"[{group_expr} for {group_args} in {iter_src}]"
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
