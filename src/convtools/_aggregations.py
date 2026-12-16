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
    EscapedString,
    GeneratorItem,
    InlineExpr,
    LazyEscapedString,
    ListComp,
    NaiveConversion,
    Namespace,
    NamespaceCtx,
    This,
    _conversion_uses_input,
    _None,
    _none,
)
from ._heuristics import Weights
from ._reducer_sharing import PipeScope, is_trivial_sharing_expr
from ._reducers import (
    BaseReducer,
    ListSortedOnceWrapper,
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


def _collect_inline_strings(roots) -> Tuple[str, ...]:
    """Collect raw code strings from InlineExpr/EscapedString nodes."""
    strings: List[str] = []
    seen = set()
    stack = list(roots)
    while stack:
        node = stack.pop()
        obj_id = id(node)
        if obj_id in seen:
            continue
        seen.add(obj_id)
        if isinstance(node, InlineExpr):
            strings.append(node.code_str)
        elif isinstance(node, EscapedString):
            strings.append(node.s)
        if isinstance(node, BaseConversion):
            if isinstance(node, (NaiveConversion, Grouper)):
                continue
            stack.extend(node.__dict__.values())
        elif isinstance(node, GeneratorItem):
            stack.append(node.item)
            stack.extend(node.custom_for_params)
        elif isinstance(node, (tuple, list, set)):
            stack.extend(node)
        elif isinstance(node, dict):
            stack.extend(node.keys())
            stack.extend(node.values())
    return tuple(strings)


class ReduceManager:
    """Build group by / aggregate code."""

    __slots__ = [
        "var_row",
        "var_agg_data",
        "aggregate_mode",
        "inline_roots",
        "records",
        "dedup",
        "reducer_slot_memo",
        "label_writes",
        "label_external_reads",
        "scope_label_writes",
        "scope_label_reads",
        "accepts_reducers",
        "input_remap_binding",
        "pipe_scope_by_var",
        "pipe_scope_memo",
        "pipe_var_counter",
        "pipe_prefix",
        "inline_strings",
    ]

    is_trivial_expr = staticmethod(is_trivial_sharing_expr)

    def __init__(self, var_row, var_agg_data, aggregate_mode, inline_roots=()):
        self.var_row = var_row
        self.var_agg_data = var_agg_data
        self.aggregate_mode = aggregate_mode
        self.inline_roots = inline_roots
        self.records: List[Any] = []
        self.dedup: Dict[Any, Any] = {}
        self.reducer_slot_memo: Dict[Tuple[Any, ...], Any] = {}
        self.label_writes = set()
        self.label_external_reads = set()
        self.scope_label_writes = None
        self.scope_label_reads = None
        self.accepts_reducers = False
        self.input_remap_binding: Optional[Tuple[str, str]] = None
        self.pipe_scope_by_var: Dict[str, PipeScope] = {}
        self.pipe_scope_memo: Dict[Tuple[Any, ...], PipeScope] = {}
        self.pipe_var_counter = 0
        self.pipe_prefix: Optional[str] = None
        self.inline_strings: Optional[Tuple[str, ...]] = None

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

    def get_pipe_chain(self, var_name: str) -> Tuple[PipeScope, ...]:
        scope = self.pipe_scope_by_var.get(var_name)
        return scope.chain if scope is not None else ()

    @staticmethod
    def _pipe_scope_ctx_key(ctx):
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

    def lookup_pipe_scope(
        self,
        owner_key,
        loop_input: str,
        ctx,
    ) -> Optional[PipeScope]:
        key = (owner_key, loop_input, self._pipe_scope_ctx_key(ctx))
        return self.pipe_scope_memo.get(key)

    def register_pipe_scope(
        self,
        owner_key,
        loop_input: str,
        expr_code: str,
        parent_chain: Tuple[PipeScope, ...],
        ctx,
    ) -> PipeScope:
        key = (owner_key, loop_input, self._pipe_scope_ctx_key(ctx))
        scope = self.pipe_scope_memo.get(key)
        if scope is not None:
            return scope
        generated_names = ctx[BaseConversion.GENERATED_NAMES]
        reserved = ctx[BaseConversion.INPUT_ARG_RENAME_MAP]
        signature_names = ctx[BaseConversion.SIGNATURE_PARAM_NAMES]
        fixed_names = BaseConversion.FIXED_CTX_NAMES
        if self.pipe_prefix is None:
            if self.inline_strings is None:
                self.inline_strings = _collect_inline_strings(
                    self.inline_roots
                )
            all_strings = list(self.inline_strings)
            all_strings.extend(generated_names)
            all_strings.extend(reserved)
            all_strings.extend(signature_names)
            all_strings.extend(fixed_names)
            prefix = "_pipe"
            suffix_num = 0
            while any(prefix in s for s in all_strings):
                prefix = "_pipe{}_".format(suffix_num)
                suffix_num += 1
            self.pipe_prefix = prefix
        while True:
            pipe_var = "{}{}_".format(self.pipe_prefix, self.pipe_var_counter)
            self.pipe_var_counter += 1
            if (
                pipe_var not in expr_code
                and pipe_var not in generated_names
                and pipe_var not in reserved
                and pipe_var not in signature_names
                and pipe_var not in fixed_names
            ):
                break
        generated_names.add(pipe_var)
        scope = PipeScope(pipe_var, expr_code, parent_chain)
        self.pipe_scope_by_var[pipe_var] = scope
        self.pipe_scope_memo[key] = scope
        return scope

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

    def add_reducer_code(self, record):
        dedup_key = (
            (
                None
                if record.structural_dedup_eligible
                else record.dedup_identity
            ),
            record.dedup_key(),
        )
        existing = self.dedup.get(dedup_key)
        if existing is not None:
            return existing.slot
        slot = self.gen_agg_data_value()
        record.slot = slot
        self.records.append(record)
        self.dedup[dedup_key] = record
        return slot

    def fmt_agg_data_value(self, index):
        return (
            "{}_v{}".format(self.var_agg_data, index)
            if self.aggregate_mode
            else "{}.v{}".format(self.var_agg_data, index)
        )

    def _choose_tmp_prefix(self, extra_code_strings=()) -> str:
        code_strings = list(extra_code_strings)
        seen_scopes = set()
        for record in self.records:
            if record.where_code is not None:
                code_strings.append(record.where_code)
            code_strings.extend(record.value_codes)
            code_strings.append(record.row_code)
            if record.initial_line is not None:
                code_strings.append(record.initial_line)
            code_strings.extend(record.prepare_first_lines)
            code_strings.extend(record.reduce_lines)
            for scope in record.pipe_scopes:
                if scope not in seen_scopes:
                    seen_scopes.add(scope)
                    code_strings.append(scope.var)
                    code_strings.append(scope.expr_code)
        prefix = "_tv"
        suffix_num = 0
        while any(prefix in s for s in code_strings):
            prefix = "_tv{}_".format(suffix_num)
            suffix_num += 1
        return prefix

    @staticmethod
    def _record_kwargs(record, bound):
        kwargs = {
            "result": record.slot,
            "row": record.row_code,
        }
        for i, alias in enumerate(record.value_aliases):
            kwargs["value{}".format(i)] = bound.get(
                alias, record.value_codes[alias]
            )
        return kwargs

    @staticmethod
    def _is_canonical_used(record, c_idx: int, with_init: bool) -> bool:
        placeholders = [
            "%(value{})s".format(k)
            for k, alias in enumerate(record.value_aliases)
            if alias == c_idx
        ]
        active_lines = (
            chain(record.prepare_first_lines, record.reduce_lines)
            if with_init
            else record.reduce_lines
        )
        return any(ph in line for line in active_lines for ph in placeholders)

    def _emit_branch(
        self,
        code,
        record,
        lines,
        bound,
        next_tmp,
        initial_line=None,
        eager_operands=(),
    ):
        if initial_line is not None:
            code.add_line(
                initial_line % {"result": record.slot, "row": record.row_code},
                0,
            )
        if not lines:
            return
        branch_bound = dict(bound)
        if record.auto_bind_values:
            n_values = len(record.value_codes)
            top_level_canonical = set()
            to_bind = set()
            for c_idx in range(n_values):
                if (
                    record.value_aliases[c_idx] != c_idx
                    or c_idx in branch_bound
                    or not record.value_bindable[c_idx]
                ):
                    continue
                placeholders = [
                    "%(value{})s".format(k)
                    for k in range(n_values)
                    if record.value_aliases[k] == c_idx
                ]
                total_count = 0
                has_top_level_use = False
                for line in lines:
                    line_count = sum(line.count(ph) for ph in placeholders)
                    if line_count:
                        total_count += line_count
                        if not line.startswith((" ", "\t", "elif ")):
                            has_top_level_use = True
                if has_top_level_use:
                    top_level_canonical.add(c_idx)
                if total_count >= 2 and (
                    has_top_level_use or c_idx in eager_operands
                ):
                    to_bind.add(c_idx)
            if to_bind:
                max_bind = max(to_bind)
                for c_idx in range(max_bind + 1):
                    if c_idx in to_bind or c_idx in top_level_canonical:
                        tmp = next_tmp()
                        code.add_line(
                            "{} = {}".format(tmp, record.value_codes[c_idx]),
                            0,
                        )
                        branch_bound[c_idx] = tmp
        kwargs = self._record_kwargs(record, branch_bound)
        for line in lines:
            code.add_line(line % kwargs, 0)

    def _emit_where_guard(self, code, record, bound, with_init, next_tmp):
        where_code = record.where_code
        if record.where_shared_value_index is not None:
            c_idx = record.value_aliases[record.where_shared_value_index]
            if self._is_canonical_used(record, c_idx, with_init):
                if where_code.isidentifier():
                    bound[c_idx] = where_code
                    code.add_line("if {}:".format(where_code), 1)
                else:
                    tmp = next_tmp()
                    code.add_line("{} = {}".format(tmp, where_code), 0)
                    bound[c_idx] = tmp
                    code.add_line("if {}:".format(tmp), 1)
                return
        code.add_line("if {}:".format(where_code), 1)

    def _emit_single_record(
        self,
        code,
        record,
        with_init: bool,
        pipe_counts,
        next_tmp,
        already_in_where: bool,
        shared_where_var: Optional[str],
    ) -> int:
        indents = 0
        bound: Dict[int, str] = {}
        in_init_guard = False
        where_done = already_in_where
        init_blocks = 0

        if (
            already_in_where
            and record.where_shared_value_index is not None
            and shared_where_var is not None
        ):
            bound[record.value_aliases[record.where_shared_value_index]] = (
                shared_where_var
            )

        # Step 0: init-only outer guard (always outermost for First)
        if with_init and not record.reduce_lines:
            code.add_line("if {} is _none:".format(record.slot), 1)
            indents += 1
            in_init_guard = True

        # Step 1: input-independent where
        if (
            record.where_code is not None
            and not where_done
            and not record.where_uses_input
        ):
            self._emit_where_guard(code, record, bound, with_init, next_tmp)
            indents += 1
            where_done = True

        # Step 2: lazy pipe bindings
        for scope in record.pipe_scopes:
            if pipe_counts[scope] > 1:
                code.add_line("if {} is _none:".format(scope.var), 1)
                code.add_line("{} = {}".format(scope.var, scope.expr_code), -1)
            else:
                code.add_line("{} = {}".format(scope.var, scope.expr_code), 0)

        # Step 3: input-dependent where
        if record.where_code is not None and not where_done:
            self._emit_where_guard(code, record, bound, with_init, next_tmp)
            indents += 1

        # Step 4: not_none guards (binds for all reducers including custom)
        checked_not_none = set()
        shared_where_canonical = (
            record.value_aliases[record.where_shared_value_index]
            if record.where_shared_value_index is not None
            else None
        )
        for i, flag in enumerate(record.not_none_flags):
            if not flag:
                continue
            c_idx = record.value_aliases[i]
            if c_idx in checked_not_none or c_idx == shared_where_canonical:
                continue
            checked_not_none.add(c_idx)
            if (
                c_idx not in bound
                and record.value_bindable[c_idx]
                and self._is_canonical_used(record, c_idx, with_init)
            ):
                tmp = next_tmp()
                code.add_line(
                    "{} = {}".format(tmp, record.value_codes[c_idx]), 0
                )
                bound[c_idx] = tmp
                code.add_line("if {} is not None:".format(tmp), 1)
            else:
                expr_code = bound.get(c_idx, record.value_codes[c_idx])
                guard_line = (
                    "if {} is not None:".format(expr_code)
                    if expr_code.isidentifier()
                    else "if ({}) is not None:".format(expr_code)
                )
                code.add_line(guard_line, 1)
            indents += 1

        # Step 5: init / reduce body
        init_eager = (
            record.eager_reduce_operands
            if record.initial_line is not None
            else ()
        )
        if in_init_guard:
            self._emit_branch(
                code,
                record,
                record.prepare_first_lines,
                bound,
                next_tmp,
                initial_line=record.initial_line,
                eager_operands=init_eager,
            )
            if self.aggregate_mode:
                code.add_line("checksum_ += 1", 0)
            init_blocks = 1
        elif with_init:
            code.add_line("if {} is _none:".format(record.slot), 1)
            self._emit_branch(
                code,
                record,
                record.prepare_first_lines,
                bound,
                next_tmp,
                initial_line=record.initial_line,
                eager_operands=init_eager,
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
                eager_operands=record.eager_reduce_operands,
            )
            code.incr_indent_level(-1)
            init_blocks = 1
        else:
            self._emit_branch(
                code,
                record,
                record.reduce_lines,
                bound,
                next_tmp,
                eager_operands=record.eager_reduce_operands,
            )

        # Step 6: close guards
        code.incr_indent_level(-indents)
        return init_blocks

    def _emit_coalesced_simple_run(
        self,
        code,
        run,
        with_init: bool,
        next_tmp,
        shared_where_var: Optional[str],
    ) -> int:
        def _record_bound(record):
            if (
                shared_where_var is not None
                and record.where_shared_value_index is not None
            ):
                return {
                    record.value_aliases[
                        record.where_shared_value_index
                    ]: shared_where_var
                }
            return {}

        if with_init:
            code.add_line("if {} is _none:".format(run[0].slot), 1)
            for record in run:
                self._emit_branch(
                    code,
                    record,
                    record.prepare_first_lines,
                    _record_bound(record),
                    next_tmp,
                    initial_line=record.initial_line,
                    eager_operands=(
                        record.eager_reduce_operands
                        if record.initial_line is not None
                        else ()
                    ),
                )
            if self.aggregate_mode:
                code.add_line("checksum_ += 1", 0)
            if any(record.reduce_lines for record in run):
                code.incr_indent_level(-1)
                code.add_line("else:", 1)
                for record in run:
                    self._emit_branch(
                        code,
                        record,
                        record.reduce_lines,
                        _record_bound(record),
                        next_tmp,
                        eager_operands=record.eager_reduce_operands,
                    )
            code.incr_indent_level(-1)
            return 1

        for record in run:
            self._emit_branch(
                code,
                record,
                record.reduce_lines,
                _record_bound(record),
                next_tmp,
                eager_operands=record.eager_reduce_operands,
            )
        return 0

    @staticmethod
    def _is_simple_record(record, already_in_where: bool) -> bool:
        return (
            (already_in_where or record.where_code is None)
            and not record.pipe_scopes
            and not any(record.not_none_flags)
        )

    def _emit_block_records(
        self,
        code,
        records,
        with_init: bool,
        pipe_counts,
        next_tmp,
        already_in_where: bool,
        shared_where_var: Optional[str],
    ) -> int:
        init_blocks = 0
        i = 0
        n = len(records)
        while i < n:
            record = records[i]
            if self._is_simple_record(record, already_in_where):
                has_reduce = bool(record.reduce_lines)
                j = i + 1
                while (
                    j < n
                    and self._is_simple_record(records[j], already_in_where)
                    and bool(records[j].reduce_lines) == has_reduce
                ):
                    j += 1
                if j - i >= 2:
                    init_blocks += self._emit_coalesced_simple_run(
                        code,
                        records[i:j],
                        with_init,
                        next_tmp,
                        shared_where_var,
                    )
                    i = j
                    continue
            init_blocks += self._emit_single_record(
                code,
                record,
                with_init,
                pipe_counts,
                next_tmp,
                already_in_where,
                shared_where_var,
            )
            i += 1
        return init_blocks

    def _emit_loop_body(self, code, records, with_init: bool, next_tmp) -> int:
        pipe_counts: Dict[PipeScope, int] = {}
        pipe_order: List[PipeScope] = []
        for record in records:
            for scope in record.pipe_scopes:
                if scope in pipe_counts:
                    pipe_counts[scope] += 1
                else:
                    pipe_counts[scope] = 1
                    pipe_order.append(scope)
        for scope in pipe_order:
            if pipe_counts[scope] > 1:
                code.add_line("{} = _none".format(scope.var), 0)

        init_blocks = 0
        i = 0
        n = len(records)
        while i < n:
            record = records[i]
            if record.where_is_pure and bool(record.reduce_lines):
                where_code = record.where_code
                j = i + 1
                while (
                    j < n
                    and records[j].where_is_pure
                    and bool(records[j].reduce_lines)
                    and records[j].where_code == where_code
                ):
                    j += 1
                if j - i >= 2:
                    run = records[i:j]
                    needs_where_var = any(
                        rec.where_shared_value_index is not None
                        and self._is_canonical_used(
                            rec,
                            rec.value_aliases[rec.where_shared_value_index],
                            with_init,
                        )
                        for rec in run
                    )
                    if needs_where_var and not where_code.isidentifier():
                        shared_where_var: Optional[str] = next_tmp()
                        code.add_line(
                            "{} = {}".format(shared_where_var, where_code), 0
                        )
                        code.add_line("if {}:".format(shared_where_var), 1)
                    else:
                        shared_where_var = (
                            where_code if where_code.isidentifier() else None
                        )
                        code.add_line("if {}:".format(where_code), 1)
                    init_blocks += self._emit_block_records(
                        code,
                        run,
                        with_init,
                        pipe_counts,
                        next_tmp,
                        already_in_where=True,
                        shared_where_var=shared_where_var,
                    )
                    code.incr_indent_level(-1)
                    i = j
                    continue
                init_blocks += self._emit_single_record(
                    code,
                    record,
                    with_init,
                    pipe_counts,
                    next_tmp,
                    already_in_where=False,
                    shared_where_var=None,
                )
                i += 1
                continue

            if self._is_simple_record(record, False):
                has_reduce = bool(record.reduce_lines)
                j = i + 1
                while (
                    j < n
                    and self._is_simple_record(records[j], False)
                    and bool(records[j].reduce_lines) == has_reduce
                ):
                    j += 1
                if j - i >= 2:
                    init_blocks += self._emit_coalesced_simple_run(
                        code, records[i:j], with_init, next_tmp, None
                    )
                    i = j
                    continue

            init_blocks += self._emit_single_record(
                code,
                record,
                with_init,
                pipe_counts,
                next_tmp,
                already_in_where=False,
                shared_where_var=None,
            )
            i += 1
        return init_blocks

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
        code = Code()
        code.add_line("for {} in data_:".format(self.var_row), 1)
        code.add_line(
            "{} = {}[{}]".format(
                self.var_agg_data,
                var_signature_to_agg_data,
                code_signature,
            ),
            0,
        )
        tmp_prefix = self._choose_tmp_prefix(extra_code_strings)
        tmp_counter = [0]

        def next_tmp() -> str:
            name = "{}{}_".format(tmp_prefix, tmp_counter[0])
            tmp_counter[0] += 1
            return name

        self._emit_loop_body(code, self.records, True, next_tmp)
        return code

    def gen_aggregate_code(self, extra_code_strings=()):
        code = Code()
        if not self.records:
            return code
        tmp_prefix = self._choose_tmp_prefix(extra_code_strings)
        tmp_counter = [0]

        def next_tmp() -> str:
            name = "{}{}_".format(tmp_prefix, tmp_counter[0])
            tmp_counter[0] += 1
            return name

        reduce_records = [r for r in self.records if r.reduce_lines]
        code.add_line("checksum_ = 0", 0)
        if reduce_records:
            code.add_line("it_ = iter(data_)", 0)
            code.add_line("for {} in it_:".format(self.var_row), 1)
        else:
            code.add_line("for {} in data_:".format(self.var_row), 1)
        expected_checksum = self._emit_loop_body(
            code, self.records, True, next_tmp
        )
        code.add_line("if checksum_ == {}:".format(expected_checksum), 1)
        if ConverterOptionsCtx.get_option_value("debug"):
            code.add_line(
                "globals()['__BROKEN_EARLY__'] = True  # DEBUG ONLY",
                0,
            )
        code.add_line("break", -2)

        if reduce_records:
            code.add_line("for {} in it_:".format(self.var_row), 1)
            self._emit_loop_body(code, reduce_records, False, next_tmp)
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
            inline_roots=(self.reducer, self.by, self.conversion),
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
