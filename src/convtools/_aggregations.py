"""Define aggregations with various reduce functions."""

import ast
from collections import defaultdict
from contextlib import contextmanager
from itertools import chain
from operator import is_
from typing import FrozenSet, List, Optional, Tuple, Union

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


class _ReplaceKeys(ast.NodeTransformer):
    """Replace subtrees equal to a group_by key with the signature ref.

    Scope-aware: inside a lambda / comprehension, a key whose free names
    the binder rebinds is not that key.
    """

    def __init__(self, key_trees, var_signature):
        self.key_to_index: dict = {}
        for i, tree in enumerate(key_trees):
            self.key_to_index.setdefault(ast.dump(tree), i)
        self.key_names = [_free_names(tree) for tree in key_trees]
        self.var_signature = var_signature
        self.shadowed: FrozenSet[str] = frozenset()
        self.changed = False

    def visit(self, node):
        if isinstance(node, ast.expr):
            index = self.key_to_index.get(ast.dump(node))
            if index is not None and not (
                self.key_names[index] & self.shadowed
            ):
                self.changed = True
                return ast.parse(
                    f"{self.var_signature}[{index}]", mode="eval"
                ).body
            if isinstance(node, _STRING_TEMPLATES):
                return self._visit_string_template(node)
            if isinstance(node, ast.Lambda):
                return self._visit_lambda(node)
            if isinstance(
                node,
                (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp),
            ):
                return self._visit_comprehension(node)
        return self.generic_visit(node)

    def _visit_string_template(self, node):
        # literal segments are not expressions; only interpolated values are
        for part in node.values:
            if isinstance(part, _INTERPOLATIONS):
                changed, self.changed = self.changed, False
                part.value = self.visit(part.value)
                if self.changed and hasattr(part, "str"):
                    # 3.14 unparses an Interpolation from its source text
                    part.str = ast_unparse(part.value)  # pragma: no cover
                self.changed = self.changed or changed
                if part.format_spec is not None:
                    self._visit_string_template(part.format_spec)
        return node

    def _visit_lambda(self, node):
        args = node.args
        args.defaults = [self.visit(d) for d in args.defaults]
        args.kw_defaults = [
            d if d is None else self.visit(d) for d in args.kw_defaults
        ]
        outer = self.shadowed
        self.shadowed = outer.union(
            arg.arg
            for arg in chain(
                getattr(args, "posonlyargs", ()),
                args.args,
                args.kwonlyargs,
                (args.vararg, args.kwarg),
            )
            if arg
        )
        node.body = self.visit(node.body)
        self.shadowed = outer
        return node

    def _visit_comprehension(self, node):
        generators = node.generators
        # only the first iter is evaluated in the enclosing scope
        generators[0].iter = self.visit(generators[0].iter)
        outer = self.shadowed
        self.shadowed = outer.union(
            name.id
            for gen in generators
            for name in ast.walk(gen.target)
            if isinstance(name, ast.Name) and isinstance(name.ctx, ast.Store)
        )
        for i, gen in enumerate(generators):
            gen.target = self.visit(gen.target)
            if i:
                gen.iter = self.visit(gen.iter)
            gen.ifs = [self.visit(if_) for if_ in gen.ifs]
        if isinstance(node, ast.DictComp):
            node.key = self.visit(node.key)
            node.value = self.visit(node.value)
        else:
            node.elt = self.visit(node.elt)
        self.shadowed = outer
        return node


def _free_names(tree: ast.AST) -> FrozenSet[str]:
    """Iterative scope-aware collection of free names read in ``tree``."""
    free: set = set()
    stack: List[Tuple[ast.AST, FrozenSet[str]]] = [(tree, frozenset())]
    while stack:
        node, shadowed = stack.pop()
        if isinstance(node, ast.Name):
            if node.id not in shadowed:
                free.add(node.id)
            continue
        if isinstance(node, ast.Lambda):
            args = node.args
            for default in args.defaults:
                stack.append((default, shadowed))
            for kw_default in args.kw_defaults:
                if kw_default is not None:
                    stack.append((kw_default, shadowed))
            inner_shadowed = shadowed.union(
                arg.arg
                for arg in chain(
                    getattr(args, "posonlyargs", ()),
                    args.args,
                    args.kwonlyargs,
                    (args.vararg, args.kwarg),
                )
                if arg
            )
            stack.append((node.body, inner_shadowed))
            continue
        if isinstance(
            node,
            (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp),
        ):
            generators = node.generators
            stack.append((generators[0].iter, shadowed))
            inner_shadowed = shadowed.union(
                name.id
                for gen in generators
                for name in ast.walk(gen.target)
                if isinstance(name, ast.Name)
                and isinstance(name.ctx, ast.Store)
            )
            for i, gen in enumerate(generators):
                stack.append((gen.target, inner_shadowed))
                if i:
                    stack.append((gen.iter, inner_shadowed))
                for if_ in gen.ifs:
                    stack.append((if_, inner_shadowed))
            if isinstance(node, ast.DictComp):
                stack.append((node.key, inner_shadowed))
                stack.append((node.value, inner_shadowed))
            else:
                stack.append((node.elt, inner_shadowed))
            continue
        for child in ast.iter_child_nodes(node):
            stack.append((child, shadowed))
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

    def __init__(self, var_row, var_agg_data):
        self.var_row = var_row
        self.var_agg_data = var_agg_data
        self.n_reducers = 0
        self.reducer_code = Code()
        self.label_writes = set()
        self.label_external_reads = set()
        self.scope_label_writes = None
        self.scope_label_reads = None
        self.accepts_reducers = False
        self._pipe_binding: Optional[_LoopPipeBinding] = None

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
        slots = f"[_none] * {self.n_reducers}"
        if signatures:
            code.add_line(f"{groups} = defaultdict(lambda: {slots})", 0)
        else:
            code.add_line(f"{self.var_agg_data} = {slots}", 0)
        code.add_line(f"for {self.var_row} in data_:", 1)
        if signatures:
            key = ", ".join(signatures)
            code.add_line(f"{self.var_agg_data} = {groups}[{key},]", 0)
        elif not self.n_reducers:
            code.add_line("pass", 0)
        code.add_code(self.reducer_code)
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
        ctx["operator_is"] = is_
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
        reduce_manager = ReduceManager(var_row, var_agg_data)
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
                if self.by:
                    key_trees = [
                        ast.parse(code_by, mode="eval").body
                        for code_by in code_signatures
                    ]
                    result_tree = _ReplaceKeys(key_trees, var_signature).visit(
                        result_tree
                    )

                if var_row in _free_names(result_tree):
                    raise ConversionException(
                        "something other than group_by keys and reducers have been used",
                        code_agg_result,
                    )
                if self.by:
                    # Give closures their own bindings for this group's loop
                    # variables, even if consumed after the loop finishes.
                    group_args = f"{var_signature}, {var_agg_data}"
                    code_agg_result = (
                        f"[(lambda {group_args}: ({ast_unparse(result_tree).strip()}))"
                        f"({group_args}) for {group_args} in "
                        f"{var_signature_to_agg_data}.items()]"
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
