"""Define aggregations with various reduce functions."""

import ast
from collections import defaultdict
from contextlib import contextmanager
from itertools import chain
from typing import Any, Dict, FrozenSet, List, Optional, Tuple, Union

from ._base import (
    BaseConversion,
    ConversionException,
    ConverterOptionsCtx,
    GeneratorItem,
    LazyEscapedString,
    ListComp,
    Namespace,
    NamespaceCtx,
    This,
    _conversion_uses_input,
    _None,
    _none,
)
from ._heuristics import Weights
from ._reducers import (
    BaseReducer,
    ListSortedOnceWrapper,
    ReducerRecord,
    WelfordAccumulator,
    WelfordCovarianceAccumulator,
)
from ._utils import PY_VERSION, Code, ast_unparse


def _structural_keys(root, intern):
    """Map id(node) -> key for every node under root.

    ``key`` is a small int interned via ``intern`` so that two subtrees get
    the same key if their ``ast.dump`` would be equal.
    """
    keys = {}

    def visit(node):
        parts = []
        for field, value in ast.iter_fields(node):
            if isinstance(value, ast.AST):
                parts.append((field, visit(value)))
            elif isinstance(value, list):
                sub_keys = []
                for elem in value:
                    if isinstance(elem, ast.AST):
                        sub_keys.append(visit(elem))
                    else:
                        sub_keys.append(repr(elem))
                parts.append((field, tuple(sub_keys)))
            else:
                parts.append((field, repr(value)))
        raw: Any = (type(node), tuple(parts))
        key = intern.get(raw)
        if key is None:
            key = len(intern)
            intern[raw] = key
        keys[id(node)] = key
        return key

    visit(root)
    return keys


def _fmt_expr(node):
    code = ast_unparse(node).strip()
    if isinstance(node, (ast.Name, ast.Attribute, ast.Subscript, ast.Call)):
        return code
    return "({})".format(code)


_DISPLAY_ATOMS = (
    ast.Dict,
    ast.List,
    ast.Set,
    ast.DictComp,
    ast.ListComp,
    ast.SetComp,
)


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
    the binder rebinds is not that key. ``free_names`` collects names read
    outside any binder that rebinds them; with no keys given, the visitor
    only collects them.
    """

    def __init__(
        self, keys=None, key_to_index=None, key_names=(), var_signature=None
    ):
        self.keys = keys
        self.key_to_index = key_to_index
        self.key_names = key_names
        self.var_signature = var_signature
        self.shadowed: FrozenSet[str] = frozenset()
        self.free_names = set()
        self.changed = False
        self.has_deferred_expression = False
        self._iife_lambda: Optional[ast.Lambda] = None

    def visit(self, node):
        if isinstance(node, ast.expr):
            index = (
                self.key_to_index.get(self.keys[id(node)])
                if self.key_to_index
                else None
            )
            if index is not None and not (
                self.key_names[index] & self.shadowed
            ):
                self.changed = True
                signature = ast.Name(id=self.var_signature, ctx=ast.Load())
                if len(self.key_names) == 1:
                    return signature
                slice_: ast.expr = ast.Constant(value=index, kind=None)
                if PY_VERSION < (3, 9):
                    slice_ = ast.Index(value=slice_)  # type: ignore[assignment] # pragma: no cover
                return ast.Subscript(
                    value=signature, slice=slice_, ctx=ast.Load()
                )
            if isinstance(node, _STRING_TEMPLATES):
                return self._visit_string_template(node)
            if isinstance(node, ast.Call) and isinstance(
                node.func, ast.Lambda
            ):
                prev_iife = self._iife_lambda
                self._iife_lambda = node.func
                node.func = self.visit(node.func)
                self._iife_lambda = prev_iife
                node.args = [self.visit(arg) for arg in node.args]
                node.keywords = [self.visit(kw) for kw in node.keywords]
                return node
            if (
                isinstance(
                    node,
                    (ast.Lambda, ast.GeneratorExp, ast.Yield, ast.YieldFrom),
                )
                and node is not self._iife_lambda
            ):
                self.has_deferred_expression = True
            if isinstance(node, ast.Lambda):
                return self._visit_lambda(node)
            if isinstance(
                node,
                (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp),
            ):
                return self._visit_comprehension(node)
            if isinstance(node, ast.Name) and node.id not in self.shadowed:
                self.free_names.add(node.id)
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


def _free_names(tree):
    collector = _ReplaceKeys()
    collector.visit(tree)
    return frozenset(collector.free_names)


_is_ascii: Any
if hasattr(str, "isascii"):
    _is_ascii = str.isascii
else:  # pragma: no cover

    def _is_ascii(s: str) -> bool:
        try:
            s.encode("ascii")
            return True
        except UnicodeEncodeError:
            return False


def _pick_free_prefix(base: str, strings) -> str:
    prefix = base
    suffix_num = 0
    while any(prefix in s for s in strings):
        prefix = f"{base}{suffix_num}_"
        suffix_num += 1
    return prefix


class ReduceManager:
    """Build group by / aggregate code."""

    __slots__ = [
        "var_row",
        "var_agg_data",
        "aggregate_mode",
        "records",
        "reducer_slots",
        "pipe_inputs",
        "label_writes",
        "label_external_reads",
        "scope_label_writes",
        "scope_label_reads",
        "accepts_reducers",
        "input_remap_binding",
    ]

    def __init__(self, var_row, var_agg_data, aggregate_mode):
        self.var_row = var_row
        self.var_agg_data = var_agg_data
        self.aggregate_mode = aggregate_mode
        self.records: List[ReducerRecord] = []
        self.reducer_slots: Dict[Tuple[Any, ...], str] = {}
        self.pipe_inputs: Dict[Tuple[Any, ...], str] = {}
        self.label_writes = set()
        self.label_external_reads = set()
        self.scope_label_writes = None
        self.scope_label_reads = None
        self.accepts_reducers = False
        self.input_remap_binding: Optional[Tuple[str, str]] = None

    @contextmanager
    def input_remap(self, var_name: str, outer_code: str):
        prev = self.input_remap_binding
        self.input_remap_binding = (var_name, outer_code)
        try:
            yield
        finally:
            self.input_remap_binding = prev

    @contextmanager
    def clear_input_remap(self):
        prev = self.input_remap_binding
        self.input_remap_binding = None
        try:
            yield
        finally:
            self.input_remap_binding = prev

    @staticmethod
    def reducer_ctx_key(ctx):
        col_scopes = tuple(
            (id(mapping), row_name)
            for mapping, row_name in ctx.get("__column_ref_scopes", ())
        )
        namespaces = ctx.get(BaseConversion.NAMESPACES)
        ns_items = (
            tuple(sorted(namespaces[-1].items()))
            if namespaces and namespaces[-1]
            else ()
        )
        return (col_scopes, ns_items)

    def compile_pipe_input(self, what, code_input: str, ctx) -> str:
        key = (id(what), code_input, self.reducer_ctx_key(ctx))
        cached = self.pipe_inputs.get(key)
        if cached is not None:
            return cached
        with self.label_scope():
            code = what.gen_code_and_update_ctx(code_input, ctx)
        self.pipe_inputs[key] = code
        return code

    def resolve_loop_input(self, code_input: str) -> str:
        if (
            self.input_remap_binding is not None
            and code_input == self.input_remap_binding[0]
        ):
            return self.input_remap_binding[1]
        return code_input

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

    def gen_agg_data_value(self):
        return self.fmt_agg_data_value(len(self.records))

    def add_reducer_code(self, record: ReducerRecord) -> str:
        slot = self.gen_agg_data_value()
        record.slot = slot
        self.records.append(record)
        return slot

    def fmt_agg_data_value(self, index):
        return (
            f"{self.var_agg_data}_v{index}"
            if self.aggregate_mode
            else f"{self.var_agg_data}.v{index}"
        )

    def _collect_all_code_strings(self, extra_code_strings=()) -> List[str]:
        code_strings = list(extra_code_strings)
        for record in self.records:
            if record.where_code is not None:
                code_strings.append(record.where_code)
            code_strings.extend(record.value_codes)
            code_strings.append(record.row_code)
            if record.initial_line is not None:
                code_strings.append(record.initial_line)
            code_strings.extend(record.prepare_first_lines)
            code_strings.extend(record.reduce_lines)
        return code_strings

    def _make_tmp_generator(self, extra_code_strings=()):
        tmp_prefix = _pick_free_prefix(
            "_tv", self._collect_all_code_strings(extra_code_strings)
        )
        tmp_counter = [0]

        def next_tmp() -> str:
            name = f"{tmp_prefix}{tmp_counter[0]}_"
            tmp_counter[0] += 1
            return name

        return next_tmp

    def _emit_branch(
        self,
        code,
        record: ReducerRecord,
        lines: Tuple[str, ...],
        bound: Dict[int, str],
        next_tmp,
        initial_line: Optional[str] = None,
    ) -> None:
        if initial_line is not None:
            code.add_line(
                initial_line % {"result": record.slot, "row": record.row_code},
                0,
            )
        branch_bound = dict(bound)
        if record.bind_repeated_values:
            top_level = set()
            to_bind = set()
            for idx, bindable in enumerate(record.value_bindable):
                if idx in branch_bound or not bindable:
                    continue
                placeholder = f"%(value{idx})s"
                total_count = 0
                has_top_level_use = False
                for line in lines:
                    line_count = line.count(placeholder)
                    if line_count:
                        total_count += line_count
                        if not line.startswith((" ", "\t", "elif ")):
                            has_top_level_use = True
                if has_top_level_use:
                    top_level.add(idx)
                if total_count >= 2 and has_top_level_use:
                    to_bind.add(idx)
            if to_bind:
                max_bind = max(to_bind)
                for idx in range(max_bind + 1):
                    if idx in to_bind or idx in top_level:
                        tmp = next_tmp()
                        code.add_line(
                            f"{tmp} = {record.value_codes[idx]}",
                            0,
                        )
                        branch_bound[idx] = tmp
        kwargs = {
            "result": record.slot,
            "row": record.row_code,
        }
        for idx, value_code in enumerate(record.value_codes):
            kwargs[f"value{idx}"] = branch_bound.get(idx, value_code)
        for line in lines:
            code.add_line(line % kwargs, 0)

    def _emit_record(
        self,
        code,
        record: ReducerRecord,
        with_init: bool,
        next_tmp,
    ) -> None:
        indents = 0
        bound: Dict[int, str] = {}
        init_only = with_init and not record.reduce_lines

        if init_only:
            code.add_line(f"if {record.slot} is _none:", 1)
            indents += 1

        if record.where_code is not None:
            code.add_line(f"if {record.where_code}:", 1)
            indents += 1

        active_lines: Optional[Tuple[str, ...]] = None
        for idx, flag in enumerate(record.not_none_flags):
            if not flag:
                continue
            expr_code = record.value_codes[idx]
            if record.value_bindable[idx]:
                if active_lines is None:
                    active_lines = (
                        record.prepare_first_lines + record.reduce_lines
                        if with_init
                        else record.reduce_lines
                    )
                placeholder = f"%(value{idx})s"
                if any(placeholder in line for line in active_lines):
                    tmp = next_tmp()
                    code.add_line(f"{tmp} = {expr_code}", 0)
                    bound[idx] = tmp
                    code.add_line(f"if {tmp} is not None:", 1)
                    indents += 1
                    continue
            guard_line = (
                f"if {expr_code} is not None:"
                if expr_code.isidentifier()
                else f"if ({expr_code}) is not None:"
            )
            code.add_line(guard_line, 1)
            indents += 1

        if init_only:
            self._emit_branch(
                code,
                record,
                record.prepare_first_lines,
                bound,
                next_tmp,
                initial_line=record.initial_line,
            )
            if self.aggregate_mode:
                code.add_line("checksum_ += 1", 0)
        elif with_init:
            code.add_line(f"if {record.slot} is _none:", 1)
            self._emit_branch(
                code,
                record,
                record.prepare_first_lines,
                bound,
                next_tmp,
                initial_line=record.initial_line,
            )
            if self.aggregate_mode:
                code.add_line("checksum_ += 1", 0)
            code.incr_indent_level(-1)
            code.add_line("else:", 1)
            self._emit_branch(
                code,
                record,
                record.reduce_lines,
                bound,
                next_tmp,
            )
            code.incr_indent_level(-1)
        else:
            self._emit_branch(
                code,
                record,
                record.reduce_lines,
                bound,
                next_tmp,
            )

        code.incr_indent_level(-indents)

    def gen_group_by_code(
        self,
        var_signature_to_agg_data,
        code_signatures,
        extra_code_strings=(),
    ):
        code_signature = (
            code_signatures[0]
            if len(code_signatures) == 1
            else "({})".format(", ".join(code_signatures))
        )
        next_tmp = self._make_tmp_generator(extra_code_strings)
        code = Code()
        code.add_line(f"for {self.var_row} in data_:", 1)
        code.add_line(
            f"{self.var_agg_data} = "
            f"{var_signature_to_agg_data}[{code_signature}]",
            0,
        )
        for record in self.records:
            self._emit_record(code, record, True, next_tmp)
        return code

    def gen_aggregate_code(self, extra_code_strings=()):
        code = Code()
        if not self.records:
            return code
        next_tmp = self._make_tmp_generator(extra_code_strings)
        reduce_records = [r for r in self.records if r.reduce_lines]

        code.add_line("checksum_ = 0", 0)
        if reduce_records:
            code.add_line("it_ = iter(data_)", 0)
            code.add_line(f"for {self.var_row} in it_:", 1)
        else:
            code.add_line(f"for {self.var_row} in data_:", 1)
        for record in self.records:
            self._emit_record(code, record, True, next_tmp)
        code.add_line(f"if checksum_ == {len(self.records)}:", 1)
        if ConverterOptionsCtx.get_option_value("debug"):
            code.add_line(
                "globals()['__BROKEN_EARLY__'] = True  # DEBUG ONLY",
                0,
            )
        code.add_line("break", -2)

        if reduce_records:
            code.add_line(f"for {self.var_row} in it_:", 1)
            for record in reduce_records:
                self._emit_record(code, record, False, next_tmp)
        return code

    def gen_group_by_data_container(self, grouper, container_name, ctx):
        attrs = ["v{}".format(index) for index, _ in enumerate(self.records)]
        code = Code()
        code.add_line("class {}:".format(container_name), 1)
        joined = ",".join("'{}'".format(attr) for attr in attrs)
        code.add_line("__slots__ = [{}]".format(joined), 0)
        code.add_line("def __init__(self, _none=__none__):", 1)
        if attrs:
            for attr in attrs:
                code.add_line("self.{} = _none".format(attr), 0)
        else:
            code.add_line("pass", 0)
        return ctx[
            grouper.compile_converter(container_name, code.to_string(0), ctx)
        ]

    def gen_init_aggregate_vars(self):
        if not self.records:
            return ""
        vars_code = " = ".join(
            [
                self.fmt_agg_data_value(index)
                for index, _ in enumerate(self.records)
            ]
        )
        return "{} = _none".format(vars_code)


class GroupBy:
    """Generates the function which implements aggregation.

    Grouping is done by conversions passed to `__init__` method.
     - if there are any, the result is a list of reduced values.
     - if there is no keys to group by, the result is a single reduced value.

    Reduced value/values is/are defined by the parameter passed to
    ``aggregate`` method.

    Current optimizations:
     * piping like ``c.group_by(...).aggregate().pipe(...)`` won't run
       the aggregation twice
     * using the same reducer twice won't result in double calculation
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
        if (
            not self.by
            and isinstance(reducer, BaseReducer)
            and isinstance(reducer.initial, _None)
            and not (reducer.contents & BaseConversion.ContentTypes.NEW_LABEL)
        ):
            conv = reducer.get_single_agg_reduction()
            if conv is not None:
                return conv
        return Grouper(self.by, reducer)


def delegate_input_switching_method(name, force_iter_first=False):
    def method(self, *args, **kwargs):
        conversion = self.conversion
        if force_iter_first:
            conversion = conversion.to_iter()
        return Grouper(
            by=self.by,
            reducer=self.reducer,
            conversion=getattr(conversion, name)(*args, **kwargs),
        )

    return method


GROUPER_TEMPLATE = """
def {converter_name}({code_args}):
    {var_signature_to_agg_data} = defaultdict({var_agg_data_cls})

{code_group_by}

{code_result}
"""
AGGREGATE_TEMPLATE = """
def {converter_name}({code_args}):
    {code_init_agg_vars}

{code_aggregate}

{code_result}
"""


class Grouper(BaseConversion):
    """Fully initialized GroupBy conversion.

    Which delegates some of methods like iter to its internals.
    """

    self_content_type = (
        BaseConversion.self_content_type
        | BaseConversion.ContentTypes.AGGREGATION
        | BaseConversion.ContentTypes.NONE_USAGE
    )

    SIGNATURE_NAME = "signature"
    AGG_DATA_NAME = "agg_data"
    AGG_RESULT_ITEM_NAME = "agg_result_item"
    SIGNATURE = Namespace(
        LazyEscapedString(SIGNATURE_NAME), {SIGNATURE_NAME: None}
    )
    AGG_DATA = Namespace(
        LazyEscapedString(AGG_DATA_NAME), {AGG_DATA_NAME: None}
    )
    AGG_RESULT_ITEM = Namespace(
        LazyEscapedString(AGG_RESULT_ITEM_NAME), {AGG_RESULT_ITEM_NAME: None}
    )
    AGG_RESULT_ITEM.weight = Weights.UNPREDICTABLE

    def __init__(self, by, reducer, conversion=None):
        super().__init__()
        self.by = [self.ensure_conversion(by_) for by_ in by]
        self.reducer = self.ensure_conversion(reducer)
        self.contents = self.contents & ~self.ContentTypes.REDUCER
        self.number_of_input_uses = 1
        self.aggregate_mode = len(self.by) == 0

        if conversion:
            self.conversion = self.ensure_conversion(conversion)
        else:
            self.conversion = self.ensure_conversion(
                ListComp(
                    GeneratorItem(
                        self.AGG_RESULT_ITEM,
                        self.SIGNATURE,
                        self.AGG_DATA,
                    ),
                    _none,
                    _none,
                )
                if len(self.by)
                else self.AGG_RESULT_ITEM
            )

    to_iter = delegate_input_switching_method("to_iter")
    iter = delegate_input_switching_method("iter", True)
    iter_mut = delegate_input_switching_method("iter_mut", True)
    iter_windows = delegate_input_switching_method("iter_windows", True)
    filter = delegate_input_switching_method("filter")
    flatten = delegate_input_switching_method("flatten", True)
    take_while = delegate_input_switching_method("take_while", True)
    drop_while = delegate_input_switching_method("drop_while", True)
    as_type = delegate_input_switching_method("as_type", True)
    _delegate_sort = delegate_input_switching_method("sort", True)
    tap = delegate_input_switching_method("tap", True)

    def sort(self, key=None, reverse=False) -> "BaseConversion":
        if _conversion_uses_input(reverse) or (
            isinstance(reverse, BaseConversion)
            and reverse.contents & BaseConversion.ContentTypes.REDUCER
        ):
            return super().sort(key, reverse)
        return self._delegate_sort(key, reverse)

    def gen_code_and_update_ctx(self, code_input, ctx) -> str:
        ctx["defaultdict"] = defaultdict
        ctx["ListSortedOnceWrapper"] = ListSortedOnceWrapper
        ctx["WelfordAccumulator"] = WelfordAccumulator
        ctx["WelfordCovarianceAccumulator"] = WelfordCovarianceAccumulator

        if "grouper_function_by_id" not in ctx:
            ctx["grouper_function_by_id"] = {}
        cached = ctx["grouper_function_by_id"].get(id(self))
        if cached is not None:
            conversion = cached[1]
            function_ctx = self.as_function_ctx(ctx, optimize_naive=True)
            function_ctx.add_arg("data_", This())
            return function_ctx.call_with_all_args(
                conversion
            ).gen_code_and_update_ctx(code_input, ctx)

        suffix = self.gen_random_suffix(
            ctx, "aggregate", "group_by", "AggData"
        )
        var_row = f"row{suffix}"
        var_signature = f"signature{suffix}"
        var_signature_to_agg_data = f"signature_to_agg_data{suffix}"
        var_agg_data = f"agg_data{suffix}"
        var_agg_data_cls = f"AggData{suffix}"

        function_ctx = self.as_function_ctx(ctx, optimize_naive=True)
        function_ctx.add_arg("data_", This())

        reduce_manager = ReduceManager(
            var_row,
            var_agg_data,
            self.aggregate_mode,
        )
        with function_ctx:
            if "current_reduce_manager" not in ctx:
                ctx["current_reduce_manager"] = [reduce_manager]
            else:
                ctx["current_reduce_manager"].append(reduce_manager)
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

                if (
                    self.by
                    or var_row in code_agg_result
                    or not _is_ascii(code_agg_result)
                ):
                    key_trees = [
                        ast.parse(code_by, mode="eval").body
                        for code_by in code_signatures
                    ]
                    result_tree = ast.parse(code_agg_result, mode="eval").body
                    intern: dict = {}
                    key_to_index: dict = {}
                    for index, key_tree in enumerate(key_trees):
                        key_to_index.setdefault(
                            _structural_keys(key_tree, intern)[id(key_tree)],
                            index,
                        )
                    replacer = _ReplaceKeys(
                        (
                            _structural_keys(result_tree, intern)
                            if key_to_index
                            else None
                        ),
                        key_to_index,
                        [_free_names(key_tree) for key_tree in key_trees],
                        var_signature,
                    )
                    result_tree = replacer.visit(result_tree)

                    if var_row in replacer.free_names:
                        raise ConversionException(
                            "something other than group_by keys and reducers have been used",
                            _fmt_expr(result_tree),
                        )
                    if replacer.changed:
                        # display atoms splice safely without outer parentheses
                        code_agg_result = (
                            ast_unparse(result_tree)
                            if isinstance(result_tree, _DISPLAY_ATOMS)
                            else _fmt_expr(result_tree)
                        )
                    if self.by and replacer.has_deferred_expression:
                        # Give closures their own bindings for this group's loop
                        # variables, even if consumed after the loop finishes.
                        group_args = f"{var_signature}, {var_agg_data}"
                        code_agg_result = (
                            f"(lambda {group_args}: ({code_agg_result}))"
                            f"({group_args})"
                        )

                with NamespaceCtx(
                    {
                        self.SIGNATURE_NAME: var_signature,
                        self.AGG_DATA_NAME: var_agg_data,
                        self.AGG_RESULT_ITEM_NAME: code_agg_result,
                    },
                    ctx,
                ):
                    code_final_result = (
                        self.conversion.gen_code_and_update_ctx(None, ctx)
                        if self.aggregate_mode
                        else self.conversion.gen_code_and_update_ctx(
                            f"{var_signature_to_agg_data}.items()", ctx
                        )
                    )
                reduce_manager.check_labels()
                code_args = function_ctx.get_def_all_args_code()
                agg_template_kwargs = {
                    "code_args": code_args,
                    "code_result": f"    return {code_final_result}",
                }

                extra_code_strings = [
                    code_args,
                    code_final_result,
                    *code_signatures,
                    *ctx[BaseConversion.GENERATED_NAMES],
                    *ctx[BaseConversion.INPUT_ARG_RENAME_MAP],
                    *ctx[BaseConversion.SIGNATURE_PARAM_NAMES],
                    *BaseConversion.FIXED_CTX_NAMES,
                ]
                if self.aggregate_mode:
                    converter_name = f"aggregate{suffix}"
                    grouper_code = AGGREGATE_TEMPLATE.format(
                        converter_name=converter_name,
                        code_init_agg_vars=reduce_manager.gen_init_aggregate_vars(),
                        code_aggregate=reduce_manager.gen_aggregate_code(
                            extra_code_strings=extra_code_strings
                        ).to_string(
                            base_indent_level=1,
                        ),
                        **agg_template_kwargs,
                    )
                else:
                    converter_name = f"group_by{suffix}"
                    ctx[var_agg_data_cls] = (
                        reduce_manager.gen_group_by_data_container(
                            self, var_agg_data_cls, ctx
                        )
                    )
                    grouper_code = GROUPER_TEMPLATE.format(
                        converter_name=converter_name,
                        var_signature_to_agg_data=var_signature_to_agg_data,
                        var_agg_data_cls=var_agg_data_cls,
                        code_group_by=reduce_manager.gen_group_by_code(
                            var_signature_to_agg_data=var_signature_to_agg_data,
                            code_signatures=code_signatures,
                            extra_code_strings=extra_code_strings,
                        ).to_string(base_indent_level=1),
                        **agg_template_kwargs,
                    )

                conversion = function_ctx.gen_conversion(
                    converter_name, grouper_code
                )
            finally:
                ctx["current_reduce_manager"].pop()
                if not ctx["current_reduce_manager"]:
                    del ctx["current_reduce_manager"]

        ctx["grouper_function_by_id"][id(self)] = (self, conversion)
        return function_ctx.call_with_all_args(
            conversion
        ).gen_code_and_update_ctx(code_input, ctx)


def Aggregate(  # pylint:disable=invalid-name
    *args, **kwargs
) -> BaseConversion:
    """Shortcut for `GroupBy().aggregate(*args, **kwargs)`."""
    return GroupBy().aggregate(*args, **kwargs)
