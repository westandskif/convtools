"""Define aggregations with various reduce functions."""

import ast
import io
import re
import tokenize
from collections import defaultdict
from contextlib import contextmanager
from itertools import chain
from typing import (
    Any,
    Dict,
    FrozenSet,
    List,
    Optional,
    Sequence,
    Set,
    Tuple,
    Union,
)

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


def _replace_identifiers(
    code: str,
    replacements: Dict[str, str],
    hint_prefix: Optional[str] = None,
) -> str:
    """Replace exact identifier tokens without touching strings/attrs/kwargs."""
    if not replacements:
        return code
    if hint_prefix is not None:
        if hint_prefix not in code:
            return code
    elif not any(name in code for name in replacements):
        return code
    starts = []
    offset = 0
    for line in iter(io.StringIO(code).readline, ""):
        starts.append(offset)
        offset += len(line)

    def _abs_pos(pos):
        row, col = pos
        return starts[row - 1] + col

    tokens = [
        tok
        for tok in tokenize.generate_tokens(io.StringIO(code).readline)
        if tok.start[0] <= len(starts)
    ]
    skip_types = (tokenize.NL, tokenize.COMMENT)
    parts = []
    cursor = 0
    fstr_pattern: Optional[Any] = None
    n_tokens = len(tokens)
    for idx, tok in enumerate(tokens):
        if tok.type == tokenize.NAME and tok.string in replacements:
            prev_i = idx - 1
            while prev_i >= 0 and tokens[prev_i].type in skip_types:
                prev_i -= 1
            prev_tok = tokens[prev_i] if prev_i >= 0 else None
            if (
                prev_tok is not None
                and prev_tok.type == tokenize.OP
                and prev_tok.string == "."
            ):
                continue
            next_i = idx + 1
            while next_i < n_tokens and tokens[next_i].type in skip_types:
                next_i += 1
            if (
                next_i < n_tokens
                and tokens[next_i].type == tokenize.OP
                and tokens[next_i].string == "="
                and prev_tok is not None
                and prev_tok.type == tokenize.OP
                and prev_tok.string in ("(", ",")
            ):
                continue
            start = _abs_pos(tok.start)
            parts.append(code[cursor:start])
            parts.append(replacements[tok.string])
            cursor = _abs_pos(tok.end)
            continue
        if (
            tok.type == tokenize.STRING
            and "f" in tok.string.lstrip("rRbBuU")[:1].lower()
            and (
                (hint_prefix in tok.string)
                if hint_prefix is not None
                else any(name in tok.string for name in replacements)
            )
        ):
            if fstr_pattern is None:
                keys_alt = "|".join(re.escape(k) for k in replacements)
                fstr_pattern = re.compile(
                    r"'(?:\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\""
                    r"|[,(]\s*\b(?:" + keys_alt + r")\b\s*=(?!=)"
                    r"|(?<!\.)\b(?P<id>" + keys_alt + r")\b"
                )
            start = _abs_pos(tok.start)
            end = _abs_pos(tok.end)
            q_idx = 0
            while tok.string[q_idx] not in ("'", '"'):
                q_idx += 1
            q_end = q_idx + 3
            quote = (
                tok.string[q_idx:q_end]
                if tok.string[q_idx:q_end] in ("'''", '"""')
                else tok.string[q_idx]
            )
            open_end = start + q_idx + len(quote)
            close_start = end - len(quote)
            parts.append(code[cursor:open_end])
            parts.append(
                fstr_pattern.sub(
                    lambda m: (
                        replacements[m.group("id")]
                        if m.group("id") is not None
                        else m.group(0)
                    ),
                    code[open_end:close_start],
                )
            )
            cursor = close_start
    parts.append(code[cursor:])
    return "".join(parts)


_PipeStats = Dict[str, Tuple[int, int, bool]]


def _merge_pipe_stats(
    dicts: Sequence[_PipeStats], force_unsafe: bool = False
) -> _PipeStats:
    out: _PipeStats = {}
    for d in dicts:
        for var, (tot, dyn, uns) in d.items():
            prev = out.get(var)
            if prev is None:
                out[var] = (tot, dyn, True if force_unsafe else uns)
            else:
                out[var] = (
                    prev[0] + tot,
                    prev[1] + dyn,
                    True if force_unsafe else (prev[2] or uns),
                )
    return out


def _merge_branch_pipe_stats(
    test_d: _PipeStats, body_d: _PipeStats, orelse_d: _PipeStats
) -> _PipeStats:
    out: _PipeStats = dict(test_d)
    for var in set(body_d) | set(orelse_d):
        b_tot, b_dyn, b_uns = body_d.get(var, (0, 0, False))
        o_tot, o_dyn, o_uns = orelse_d.get(var, (0, 0, False))
        t_tot, t_dyn, t_uns = out.get(var, (0, 0, False))
        out[var] = (
            t_tot + b_tot + o_tot,
            t_dyn + max(b_dyn, o_dyn),
            t_uns or b_uns or o_uns,
        )
    return out


def _collect_pipe_uses(node: ast.AST, target_vars: Set[str]) -> _PipeStats:
    """Iteratively collect ``var -> (total, max_dyn, unsafe)`` over ``node``."""
    if not target_vars:
        return {}
    stack: List[Tuple[ast.AST, int, Any]] = [(node, 0, None)]
    results: List[_PipeStats] = []
    while stack:
        cur, state, meta = stack.pop()
        if state == 0:
            if isinstance(cur, ast.Name):
                if cur.id in target_vars:
                    results.append({cur.id: (1, 1, False)})
                else:
                    results.append({})
                continue
            if isinstance(cur, (ast.If, ast.IfExp)):
                if isinstance(cur, ast.If):
                    body_nodes: Sequence[ast.AST] = cur.body
                    orelse_nodes: Sequence[ast.AST] = cur.orelse
                else:
                    body_nodes = (cur.body,)
                    orelse_nodes = (cur.orelse,)
                stack.append(
                    (cur, 1, ("branch", len(body_nodes), len(orelse_nodes)))
                )
                for child in reversed(orelse_nodes):
                    stack.append((child, 0, None))
                for child in reversed(body_nodes):
                    stack.append((child, 0, None))
                stack.append((cur.test, 0, None))
                continue
            if isinstance(
                cur,
                (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp),
            ):
                sub_nodes: List[ast.AST] = []
                if isinstance(cur, ast.DictComp):
                    sub_nodes.extend((cur.key, cur.value))
                else:
                    sub_nodes.append(cur.elt)
                for idx, gen in enumerate(cur.generators):
                    sub_nodes.append(gen.target)
                    if idx:
                        sub_nodes.append(gen.iter)
                    sub_nodes.extend(gen.ifs)
                stack.append((cur, 1, ("split_unsafe", 1, len(sub_nodes))))
                for child in reversed(sub_nodes):
                    stack.append((child, 0, None))
                stack.append((cur.generators[0].iter, 0, None))
                continue
            if isinstance(cur, (ast.For, ast.AsyncFor)):
                sub_nodes = [cur.target, *cur.body, *cur.orelse]
                stack.append((cur, 1, ("split_unsafe", 1, len(sub_nodes))))
                for child in reversed(sub_nodes):
                    stack.append((child, 0, None))
                stack.append((cur.iter, 0, None))
                continue
            children = list(ast.iter_child_nodes(cur))
            if not children:
                results.append({})
                continue
            is_unsafe_node = isinstance(
                cur,
                (
                    ast.While,
                    ast.Lambda,
                    ast.FunctionDef,
                    ast.AsyncFunctionDef,
                    *_STRING_TEMPLATES,
                ),
            )
            stack.append((cur, 1, ("seq", len(children), is_unsafe_node)))
            for child in reversed(children):
                stack.append((child, 0, None))
        else:
            kind = meta[0]
            if kind == "branch":
                _, n_body, n_orelse = meta
                orelse_start = len(results) - n_orelse
                orelse_dicts = results[orelse_start:] if n_orelse else []
                if n_orelse:
                    del results[orelse_start:]
                body_start = len(results) - n_body
                body_dicts = results[body_start:] if n_body else []
                if n_body:
                    del results[body_start:]
                test_d = results.pop()
                results.append(
                    _merge_branch_pipe_stats(
                        test_d,
                        _merge_pipe_stats(body_dicts),
                        _merge_pipe_stats(orelse_dicts),
                    )
                )
            elif kind == "split_unsafe":
                _, n_safe, n_uns = meta
                uns_start = len(results) - n_uns
                uns_dicts = results[uns_start:] if n_uns else []
                if n_uns:
                    del results[uns_start:]
                safe_start = len(results) - n_safe
                safe_dicts = results[safe_start:] if n_safe else []
                if n_safe:
                    del results[safe_start:]
                results.append(
                    _merge_pipe_stats(
                        [
                            _merge_pipe_stats(safe_dicts),
                            _merge_pipe_stats(uns_dicts, force_unsafe=True),
                        ]
                    )
                )
            else:
                _, n_children, force_unsafe = meta
                start = len(results) - n_children
                child_dicts = results[start:]
                del results[start:]
                results.append(
                    _merge_pipe_stats(child_dicts, force_unsafe=force_unsafe)
                )
    return results[0]


def _is_pure_agg_slot(node: ast.AST, agg_var: str) -> bool:
    if isinstance(node, ast.Name):
        return (
            node.id == "_none"
            or node.id == agg_var
            or node.id.startswith(agg_var + "_v")
        )
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        return node.value.id == agg_var
    return False


_BUILTIN_ACCUMULATOR_MUTATORS = frozenset(
    {"append", "add", "update", "__setitem__"}
)


def _expr_evals_var_first(node: ast.AST, var_name: str, agg_var: str) -> str:
    """Return ``'YES'`` iff ``var_name`` evaluates before any user/failable op.

    Only pure slot reads (``agg_var``, ``agg_var.vK``, ``agg_var_vK``,
    ``_none``), literal constants, and ``is``/``is not`` identity checks may
    precede ``var_name``. Returns ``'NO'`` when the expression is pure and does
    not reference ``var_name``, and ``'STOP'`` on any operation that could
    consume an iterator, raise, or execute user code before ``var_name``.
    """
    if isinstance(node, ast.Name):
        if node.id == var_name:
            return "YES"
        return "NO" if _is_pure_agg_slot(node, agg_var) else "STOP"
    if isinstance(node, ast.Constant):
        return "NO"
    if _is_pure_agg_slot(node, agg_var):
        return "NO"
    if isinstance(node, ast.Attribute):
        return (
            "YES"
            if _expr_evals_var_first(node.value, var_name, agg_var) == "YES"
            else "STOP"
        )
    if isinstance(node, ast.Subscript):
        return (
            "YES"
            if _expr_evals_var_first(node.value, var_name, agg_var) == "YES"
            else "STOP"
        )
    if isinstance(node, ast.UnaryOp):
        return (
            "YES"
            if _expr_evals_var_first(node.operand, var_name, agg_var) == "YES"
            else "STOP"
        )
    if isinstance(node, ast.BinOp):
        res = _expr_evals_var_first(node.left, var_name, agg_var)
        if res == "YES":
            return "YES"
        if res == "NO":
            return (
                "YES"
                if _expr_evals_var_first(node.right, var_name, agg_var)
                == "YES"
                else "STOP"
            )
        return "STOP"
    if isinstance(node, ast.Compare):
        res = _expr_evals_var_first(node.left, var_name, agg_var)
        if res == "YES":
            return "YES"
        if (
            res == "NO"
            and len(node.ops) == 1
            and isinstance(node.ops[0], (ast.Is, ast.IsNot))
        ):
            return _expr_evals_var_first(
                node.comparators[0], var_name, agg_var
            )
        return "STOP"
    if isinstance(node, ast.BoolOp):
        return (
            "YES"
            if _expr_evals_var_first(node.values[0], var_name, agg_var)
            == "YES"
            else "STOP"
        )
    if isinstance(node, ast.IfExp):
        return (
            "YES"
            if _expr_evals_var_first(node.test, var_name, agg_var) == "YES"
            else "STOP"
        )
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        for elt in node.elts:
            res = _expr_evals_var_first(elt, var_name, agg_var)
            if res != "NO":
                return res
        return "NO"
    if isinstance(node, ast.Dict):
        for key, val in zip(node.keys, node.values):
            if key is not None:
                res = _expr_evals_var_first(key, var_name, agg_var)
                if res != "NO":
                    return res
            res = _expr_evals_var_first(val, var_name, agg_var)
            if res != "NO":
                return res
        return "NO"
    if isinstance(node, ast.Call):
        if isinstance(node.func, ast.Name):
            if node.func.id == var_name:
                return "YES"
            func_pure = True
        elif (
            isinstance(node.func, ast.Attribute)
            and _is_pure_agg_slot(node.func.value, agg_var)
            and node.func.attr in _BUILTIN_ACCUMULATOR_MUTATORS
        ):
            func_pure = True
        else:
            f_res = _expr_evals_var_first(node.func, var_name, agg_var)
            if f_res == "YES":
                return "YES"
            func_pure = f_res == "NO"
        if func_pure:
            for arg in node.args:
                arg_node = arg.value if isinstance(arg, ast.Starred) else arg
                res = _expr_evals_var_first(arg_node, var_name, agg_var)
                if res != "NO":
                    return res
            for kw in node.keywords:
                res = _expr_evals_var_first(kw.value, var_name, agg_var)
                if res != "NO":
                    return res
        return "STOP"
    return "STOP"


def _stmt_evals_var_first(stmt: ast.stmt, var_name: str, agg_var: str) -> bool:
    try:
        if isinstance(stmt, ast.Assign):
            return (
                _expr_evals_var_first(stmt.value, var_name, agg_var) == "YES"
            )
        if isinstance(stmt, ast.AugAssign):
            return (
                _is_pure_agg_slot(stmt.target, agg_var)
                and _expr_evals_var_first(stmt.value, var_name, agg_var)
                == "YES"
            )
        if isinstance(stmt, ast.Expr):
            return (
                _expr_evals_var_first(stmt.value, var_name, agg_var) == "YES"
            )
        if isinstance(stmt, ast.If):
            res = _expr_evals_var_first(stmt.test, var_name, agg_var)
            if res == "YES":
                return True
            if res == "NO" and stmt.body and stmt.orelse:
                return _stmt_evals_var_first(
                    stmt.body[0], var_name, agg_var
                ) and _stmt_evals_var_first(stmt.orelse[0], var_name, agg_var)
            return False
    except RecursionError:
        return False
    return False


def _pick_free_prefix(base: str, strings) -> str:
    prefix = base
    suffix_num = 0
    while any(prefix in s for s in strings):
        prefix = "{}{}_".format(base, suffix_num)
        suffix_num += 1
    return prefix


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
        "pipe_scopes",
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
        self.pipe_scopes: List[PipeScope] = []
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
        ctx,
    ) -> PipeScope:
        key = (owner_key, loop_input, self._pipe_scope_ctx_key(ctx))
        generated_names = ctx[BaseConversion.GENERATED_NAMES]
        reserved = ctx[BaseConversion.INPUT_ARG_RENAME_MAP]
        signature_names = ctx[BaseConversion.SIGNATURE_PARAM_NAMES]
        fixed_names = BaseConversion.FIXED_CTX_NAMES
        if self.pipe_prefix is None:
            if self.inline_strings is None:
                self.inline_strings = _collect_inline_strings(
                    self.inline_roots
                )
            all_strings = [
                *self.inline_strings,
                *generated_names,
                *reserved,
                *signature_names,
                *fixed_names,
            ]
            self.pipe_prefix = _pick_free_prefix("_pipe", all_strings)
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
        scope = PipeScope(pipe_var, expr_code)
        self.pipe_scopes.append(scope)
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
        for scope in self.pipe_scopes:
            code_strings.append(scope.var)
            code_strings.append(scope.expr_code)
        return code_strings

    def _make_tmp_generator(self, code_strings):
        tmp_prefix = _pick_free_prefix("_tv", code_strings)
        tmp_counter = [0]

        def next_tmp() -> str:
            name = "{}{}_".format(tmp_prefix, tmp_counter[0])
            tmp_counter[0] += 1
            return name

        return next_tmp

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
        next_tmp,
        already_in_where: bool,
        shared_where_var: Optional[str],
        prebound: Optional[Dict[int, str]] = None,
        skip_not_none: bool = False,
    ) -> int:
        indents = 0
        bound: Dict[int, str] = dict(prebound) if prebound else {}
        in_init_guard = False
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

        # Step 1: where guard
        if record.where_code is not None and not already_in_where:
            self._emit_where_guard(code, record, bound, with_init, next_tmp)
            indents += 1

        # Step 2: not_none guards (binds for all reducers including custom)
        if not skip_not_none:
            checked_not_none = set()
            for i, flag in enumerate(record.not_none_flags):
                if not flag:
                    continue
                c_idx = record.value_aliases[i]
                if c_idx in checked_not_none:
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

        # Step 3: init / reduce body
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

        # Step 4: close guards
        code.incr_indent_level(-indents)
        return init_blocks

    def _emit_coalesced_simple_run(
        self,
        code,
        run,
        with_init: bool,
        next_tmp,
        shared_where_var: Optional[str],
        prebound: Optional[Dict[int, str]] = None,
    ) -> int:
        def _record_bound(record):
            bound = dict(prebound) if prebound else {}
            if (
                shared_where_var is not None
                and record.where_shared_value_index is not None
            ):
                bound[
                    record.value_aliases[record.where_shared_value_index]
                ] = shared_where_var
            return bound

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
        return (already_in_where or record.where_code is None) and not any(
            record.not_none_flags
        )

    @staticmethod
    def _is_proj_shareable(record, already_in_where: bool) -> bool:
        return (
            (already_in_where or record.where_code is None)
            and record.initial_line is None
            and record.auto_bind_values
            and bool(record.reduce_lines)
            and record.value0_is_pure_proj
            and not any(record.not_none_flags[1:])
        )

    def _emit_proj_shared_run(
        self,
        code,
        run,
        with_init: bool,
        next_tmp,
        already_in_where: bool,
        shared_where_var: Optional[str],
    ) -> int:
        if (
            shared_where_var is not None
            and run[0].where_shared_value_index == 0
        ):
            proj_var = shared_where_var
        else:
            proj_var = next_tmp()
            code.add_line("{} = {}".format(proj_var, run[0].value_codes[0]), 0)
        prebound = {0: proj_var}
        init_blocks = 0
        k = 0
        m = len(run)
        while k < m:
            nn = run[k].not_none_flags[0]
            end = k + 1
            while end < m and run[end].not_none_flags[0] == nn:
                end += 1
            sub = run[k:end]
            if nn:
                code.add_line("if {} is not None:".format(proj_var), 1)
            if len(sub) >= 2:
                init_blocks += self._emit_coalesced_simple_run(
                    code,
                    sub,
                    with_init,
                    next_tmp,
                    shared_where_var,
                    prebound=prebound,
                )
            else:
                init_blocks += self._emit_single_record(
                    code,
                    sub[0],
                    with_init,
                    next_tmp,
                    already_in_where,
                    shared_where_var,
                    prebound=prebound,
                    skip_not_none=nn,
                )
            if nn:
                code.incr_indent_level(-1)
            k = end
        return init_blocks

    def _starts_proj_run(
        self, records, idx: int, already_in_where: bool
    ) -> bool:
        return (
            idx + 1 < len(records)
            and self._is_proj_shareable(records[idx], already_in_where)
            and self._is_proj_shareable(records[idx + 1], already_in_where)
            and records[idx].value_codes[0] == records[idx + 1].value_codes[0]
        )

    def _emit_block_records(
        self,
        code,
        records,
        with_init: bool,
        next_tmp,
        already_in_where: bool,
        shared_where_var: Optional[str],
    ) -> int:
        init_blocks = 0
        i = 0
        n = len(records)
        while i < n:
            record = records[i]
            if self._is_proj_shareable(record, already_in_where):
                proj_code = record.value_codes[0]
                j = i + 1
                while (
                    j < n
                    and self._is_proj_shareable(records[j], already_in_where)
                    and records[j].value_codes[0] == proj_code
                ):
                    j += 1
                if j - i >= 2:
                    init_blocks += self._emit_proj_shared_run(
                        code,
                        records[i:j],
                        with_init,
                        next_tmp,
                        already_in_where,
                        shared_where_var,
                    )
                    i = j
                    continue

            if self._is_simple_record(record, already_in_where):
                has_reduce = bool(record.reduce_lines)
                j = i + 1
                while (
                    j < n
                    and self._is_simple_record(records[j], already_in_where)
                    and bool(records[j].reduce_lines) == has_reduce
                    and not self._starts_proj_run(records, j, already_in_where)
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
                next_tmp,
                already_in_where,
                shared_where_var,
            )
            i += 1
        return init_blocks

    def _emit_loop_body(self, code, records, with_init: bool, next_tmp) -> int:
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
                        next_tmp,
                        already_in_where=True,
                        shared_where_var=shared_where_var,
                    )
                    code.incr_indent_level(-1)
                    i = j
                    continue

            # Collect maximal contiguous span without coalescable pure-where runs
            j = i + 1
            while j < n:
                rec = records[j]
                if (
                    rec.where_is_pure
                    and bool(rec.reduce_lines)
                    and j + 1 < n
                    and records[j + 1].where_is_pure
                    and bool(records[j + 1].reduce_lines)
                    and records[j + 1].where_code == rec.where_code
                ):
                    break
                j += 1
            init_blocks += self._emit_block_records(
                code,
                records[i:j],
                with_init,
                next_tmp,
                already_in_where=False,
                shared_where_var=None,
            )
            i = j
        return init_blocks

    def _resolve_loop_pipes(
        self,
        body_code: Code,
        shared_getters: List[Tuple[str, str, str]],
        getter_prefix: str,
        getter_counter: List[int],
    ) -> None:
        if not self.pipe_scopes or not body_code.lines_info:
            return

        lines_info = body_code.lines_info
        src = body_code.to_string(0)
        all_pipe_vars = {scope.var for scope in self.pipe_scopes}

        lineno_to_idx: Dict[int, int] = {}
        cur_lineno = 1
        for idx, (_, line) in enumerate(lines_info):
            lineno_to_idx[cur_lineno] = idx
            cur_lineno += 1 + line.count("\n")

        loop_stats: _PipeStats = {}
        # var -> (entry_idx, stmt_or_expr_ast_or_None)
        first_use: Dict[str, Tuple[int, Optional[ast.AST]]] = {}
        parse_failed = False
        try:
            tree = ast.parse(src, mode="exec")
            for stmt in tree.body:
                stmt_stats = _collect_pipe_uses(stmt, all_pipe_vars)
                if not stmt_stats:
                    continue
                entry_idx = lineno_to_idx.get(stmt.lineno, -1)
                for var, (tot, dyn, uns) in stmt_stats.items():
                    prev = loop_stats.get(var)
                    if prev is None:
                        loop_stats[var] = (tot, dyn, uns)
                        if entry_idx >= 0:
                            first_use[var] = (entry_idx, stmt)
                    else:
                        loop_stats[var] = (
                            prev[0] + tot,
                            prev[1] + dyn,
                            prev[2] or uns,
                        )
        except RecursionError:
            parse_failed = True

        repl_map: Dict[str, str] = {}
        inserts_before: Dict[int, List[str]] = {}
        loop_getters: List[List[str]] = []  # [getter_name, scope_var, expr]
        remaining_vars = set(all_pipe_vars)
        pipe_prefix = self.pipe_prefix
        referenced_parents: Set[str] = set()

        def _propagate_replacement(var_name: str, replacement: str) -> None:
            if var_name not in referenced_parents:
                return
            single_repl = {var_name: replacement}
            for k, v in list(repl_map.items()):
                if var_name in v:
                    repl_map[k] = _replace_identifiers(
                        v, single_repl, hint_prefix=var_name
                    )
            for ins_list in inserts_before.values():
                for i_idx, ins_line in enumerate(ins_list):
                    if var_name in ins_line:
                        ins_list[i_idx] = _replace_identifiers(
                            ins_line, single_repl, hint_prefix=var_name
                        )
            for g_entry in loop_getters:
                if var_name in g_entry[2]:
                    g_entry[2] = _replace_identifiers(
                        g_entry[2], single_repl, hint_prefix=var_name
                    )

        def _parse_expr_stats(
            expr_code: str, target: Set[str]
        ) -> Tuple[Optional[ast.AST], _PipeStats]:
            if not target or (
                pipe_prefix is not None and pipe_prefix not in expr_code
            ):
                return None, {}
            try:
                expr_node = ast.parse(expr_code, mode="eval").body
            except RecursionError:
                return None, {
                    v: (2, 2, True) for v in target if v in expr_code
                }
            return expr_node, _collect_pipe_uses(expr_node, target)

        for scope in reversed(self.pipe_scopes):
            remaining_vars.discard(scope.var)
            if parse_failed:
                loop_tot = 2 if scope.var in src else 0
                loop_dyn = loop_tot
                loop_uns = True
            else:
                loop_tot, loop_dyn, loop_uns = loop_stats.get(
                    scope.var, (0, 0, False)
                )

            getter_users: List[Tuple[int, int, int, bool]] = []
            if scope.var in referenced_parents:
                for g_idx, g_entry in enumerate(loop_getters):
                    g_expr = g_entry[2]
                    if scope.var in g_expr:
                        _, g_stats = _parse_expr_stats(g_expr, {scope.var})
                        if scope.var in g_stats:
                            g_tot, g_dyn, g_uns = g_stats[scope.var]
                            getter_users.append((g_idx, g_tot, g_dyn, g_uns))

            if loop_tot == 0 and not getter_users:
                continue

            if not getter_users and not loop_uns and loop_dyn == 1:
                inlined = "({})".format(scope.expr_code)
                _propagate_replacement(scope.var, inlined)
                repl_map[scope.var] = inlined
                if not parse_failed:
                    _, expr_stats = _parse_expr_stats(
                        scope.expr_code, remaining_vars
                    )
                    referenced_parents.update(expr_stats)
                    src_use = first_use.get(scope.var)
                    for pv, (e_tot, e_dyn, e_uns) in expr_stats.items():
                        prev = loop_stats.get(pv)
                        add_tot = loop_tot * e_tot
                        add_dyn = loop_dyn * e_dyn
                        add_uns = loop_uns or e_uns
                        if prev is None:
                            loop_stats[pv] = (add_tot, add_dyn, add_uns)
                        else:
                            loop_stats[pv] = (
                                prev[0] + add_tot,
                                prev[1] + add_dyn,
                                prev[2] or add_uns,
                            )
                        if src_use is not None:
                            pv_first = first_use.get(pv)
                            if pv_first is None or src_use[0] <= pv_first[0]:
                                first_use[pv] = (src_use[0], None)
                elif (
                    pipe_prefix is not None and pipe_prefix in scope.expr_code
                ):
                    for pv in remaining_vars:
                        if pv in scope.expr_code:
                            referenced_parents.add(pv)
                continue

            if (
                loop_tot == 0
                and len(getter_users) == 1
                and not getter_users[0][3]
                and getter_users[0][2] == 1
            ):
                g_idx = getter_users[0][0]
                inlined = "({})".format(scope.expr_code)
                loop_getters[g_idx][2] = _replace_identifiers(
                    loop_getters[g_idx][2],
                    {scope.var: inlined},
                    hint_prefix=scope.var,
                )
                _, expr_stats = _parse_expr_stats(
                    scope.expr_code, remaining_vars
                )
                referenced_parents.update(expr_stats)
                continue

            if not parse_failed and not getter_users:
                fu = first_use.get(scope.var)
                if fu is not None:
                    entry_idx, first_node = fu
                    is_uncond = False
                    if isinstance(first_node, ast.stmt):
                        is_uncond = _stmt_evals_var_first(
                            first_node, scope.var, self.var_agg_data
                        )
                    elif isinstance(first_node, ast.expr):
                        try:
                            is_uncond = (
                                _expr_evals_var_first(
                                    first_node, scope.var, self.var_agg_data
                                )
                                == "YES"
                            )
                        except RecursionError:
                            is_uncond = False
                    if is_uncond:
                        inserts_before.setdefault(entry_idx, []).insert(
                            0, "{} = {}".format(scope.var, scope.expr_code)
                        )
                        expr_node, expr_stats = _parse_expr_stats(
                            scope.expr_code, remaining_vars
                        )
                        referenced_parents.update(expr_stats)
                        for pv, (e_tot, e_dyn, e_uns) in expr_stats.items():
                            prev = loop_stats.get(pv)
                            if prev is None:
                                loop_stats[pv] = (e_tot, e_dyn, e_uns)
                            else:
                                loop_stats[pv] = (
                                    prev[0] + e_tot,
                                    prev[1] + e_dyn,
                                    prev[2] or e_uns,
                                )
                            pv_first = first_use.get(pv)
                            if pv_first is None or entry_idx <= pv_first[0]:
                                first_use[pv] = (entry_idx, expr_node)
                        continue

            getter_name = "{}{}_".format(getter_prefix, getter_counter[0])
            getter_counter[0] += 1
            call_str = "{}()".format(getter_name)
            _propagate_replacement(scope.var, call_str)
            repl_map[scope.var] = call_str
            loop_getters.append([getter_name, scope.var, scope.expr_code])
            if pipe_prefix is not None and pipe_prefix in scope.expr_code:
                _, expr_stats = _parse_expr_stats(
                    scope.expr_code, remaining_vars
                )
                referenced_parents.update(expr_stats)

        reset_line: Optional[str] = None
        if loop_getters:
            # Order outer-to-inner and reuse identical getters from earlier loops
            loop_getters.reverse()
            existing_by_key = {
                (g_var, g_expr): g_name
                for g_name, g_var, g_expr in shared_getters
            }
            rename_map: Dict[str, str] = {}
            reset_vars: List[str] = []
            for g_name, g_var, g_expr in loop_getters:
                if rename_map:
                    g_expr = _replace_identifiers(
                        g_expr, rename_map, hint_prefix=getter_prefix
                    )
                reset_vars.append(g_var)
                key = (g_var, g_expr)
                existing_name = existing_by_key.get(key)
                if existing_name is not None:
                    if existing_name != g_name:
                        rename_map[g_name] = existing_name
                else:
                    existing_by_key[key] = g_name
                    shared_getters.append((g_name, g_var, g_expr))
            if rename_map:
                for k, v in list(repl_map.items()):
                    repl_map[k] = _replace_identifiers(
                        v, rename_map, hint_prefix=getter_prefix
                    )
                for ins_list in inserts_before.values():
                    for i_idx, ins_line in enumerate(ins_list):
                        ins_list[i_idx] = _replace_identifiers(
                            ins_line, rename_map, hint_prefix=getter_prefix
                        )
            reset_line = "{} = _none".format(" = ".join(reset_vars))

        if reset_line is not None or inserts_before or repl_map:
            new_lines: List[Tuple[int, str]] = []
            if reset_line is not None:
                new_lines.append((0, reset_line))
            for idx, (indent, line) in enumerate(lines_info):
                pending_inserts = inserts_before.get(idx)
                if pending_inserts:
                    for ins_line in pending_inserts:
                        new_lines.append((0, ins_line))
                new_lines.append(
                    (
                        indent,
                        (
                            _replace_identifiers(
                                line, repl_map, hint_prefix=pipe_prefix
                            )
                            if repl_map
                            else line
                        ),
                    )
                )
            lines_info[:] = new_lines

    @staticmethod
    def _emit_shared_getters(code, shared_getters: List[Tuple[str, str, str]]):
        if not shared_getters:
            return
        seen_vars: Set[str] = set()
        unique_vars: List[str] = []
        for _, g_var, _ in shared_getters:
            if g_var not in seen_vars:
                seen_vars.add(g_var)
                unique_vars.append(g_var)
        code.add_line("{} = _none".format(" = ".join(unique_vars)), 0)
        for g_name, g_var, g_expr in shared_getters:
            code.add_line("def {}():".format(g_name), 1)
            code.add_line("nonlocal {}".format(g_var), 0)
            code.add_line("if {} is _none:".format(g_var), 1)
            code.add_line("{} = {}".format(g_var, g_expr), -1)
            code.add_line("return {}".format(g_var), -1)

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
        code_strings = self._collect_all_code_strings(extra_code_strings)
        next_tmp = self._make_tmp_generator(code_strings)
        shared_getters: List[Tuple[str, str, str]] = []
        getter_prefix = (
            _pick_free_prefix("_get_pipe", code_strings)
            if self.pipe_scopes
            else ""
        )
        getter_counter = [0]

        body_code = Code()
        self._emit_loop_body(body_code, self.records, True, next_tmp)
        self._resolve_loop_pipes(
            body_code,
            shared_getters,
            getter_prefix,
            getter_counter,
        )

        code = Code()
        self._emit_shared_getters(code, shared_getters)
        code.add_line("for {} in data_:".format(self.var_row), 1)
        code.add_line(
            "{} = {}[{}]".format(
                self.var_agg_data,
                var_signature_to_agg_data,
                code_signature,
            ),
            0,
        )
        code.add_code(body_code)
        return code

    def gen_aggregate_code(self, extra_code_strings=()):
        code = Code()
        if not self.records:
            return code
        code_strings = self._collect_all_code_strings(extra_code_strings)
        next_tmp = self._make_tmp_generator(code_strings)
        shared_getters: List[Tuple[str, str, str]] = []
        getter_prefix = (
            _pick_free_prefix("_get_pipe", code_strings)
            if self.pipe_scopes
            else ""
        )
        getter_counter = [0]

        reduce_records = [r for r in self.records if r.reduce_lines]

        loop1_code = Code()
        expected_checksum = self._emit_loop_body(
            loop1_code, self.records, True, next_tmp
        )
        self._resolve_loop_pipes(
            loop1_code,
            shared_getters,
            getter_prefix,
            getter_counter,
        )

        loop2_code: Optional[Code] = None
        if reduce_records:
            loop2_code = Code()
            self._emit_loop_body(loop2_code, reduce_records, False, next_tmp)
            self._resolve_loop_pipes(
                loop2_code,
                shared_getters,
                getter_prefix,
                getter_counter,
            )

        self._emit_shared_getters(code, shared_getters)
        code.add_line("checksum_ = 0", 0)
        if reduce_records:
            code.add_line("it_ = iter(data_)", 0)
            code.add_line("for {} in it_:".format(self.var_row), 1)
        else:
            code.add_line("for {} in data_:".format(self.var_row), 1)
        code.add_code(loop1_code)
        code.add_line("if checksum_ == {}:".format(expected_checksum), 1)
        if ConverterOptionsCtx.get_option_value("debug"):
            code.add_line(
                "globals()['__BROKEN_EARLY__'] = True  # DEBUG ONLY",
                0,
            )
        code.add_line("break", -2)

        if loop2_code is not None:
            code.add_line("for {} in it_:".format(self.var_row), 1)
            code.add_code(loop2_code)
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
