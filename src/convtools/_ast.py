"""Shared scope-aware AST utilities and pipe-inlining verification."""

import ast
import sys
from itertools import chain
from typing import (
    Any,
    Container,
    Dict,
    FrozenSet,
    Iterator,
    List,
    Optional,
    Tuple,
    Union,
)

_HAS_STR_ISASCII = sys.version_info >= (3, 7)

STRING_TEMPLATES = tuple(
    getattr(ast, name)
    for name in ("JoinedStr", "TemplateStr")
    if hasattr(ast, name)
)
INTERPOLATIONS = tuple(
    getattr(ast, name)
    for name in ("FormattedValue", "Interpolation")
    if hasattr(ast, name)
)
NAMED_EXPR = getattr(ast, "NamedExpr", None)
DEFERRED_OR_SCOPED_NODES = tuple(
    getattr(ast, name)
    for name in ("Lambda", "GeneratorExp", "NamedExpr", "Yield", "YieldFrom")
    if hasattr(ast, name)
)
_FORBIDDEN_EXPR_NODES = tuple(
    getattr(ast, name)
    for name in ("NamedExpr", "Yield", "YieldFrom", "Await")
    if hasattr(ast, name)
)
_COMP_NODES = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)
_RUNTIME_VALUE_NODES = (
    ast.Name,
    ast.Call,
    ast.Attribute,
    ast.List,
    ast.Dict,
    ast.ListComp,
    ast.SetComp,
    ast.DictComp,
    ast.GeneratorExp,
    ast.Lambda,
    ast.IfExp,
)
_ATOMIC_WHAT_NODES = (ast.Name, ast.Subscript, ast.Attribute, ast.Call)
_ATOMIC_WHERE_NODES = (
    ast.Name,
    ast.Subscript,
    ast.Attribute,
    ast.Call,
    ast.List,
    ast.Dict,
    ast.Set,
    ast.ListComp,
    ast.SetComp,
    ast.DictComp,
    ast.GeneratorExp,
)
_PY_LT_38 = sys.version_info < (3, 8)
_AST_INDEX = getattr(ast, "Index", None) if sys.version_info < (3, 9) else None
_AST_EXT_SLICE = (
    getattr(ast, "ExtSlice", None) if sys.version_info < (3, 9) else None
)
_LEGACY_LITERAL_NODES = (
    tuple(
        getattr(ast, name)
        for name in ("Num", "Str", "Bytes", "NameConstant", "Ellipsis")
        if hasattr(ast, name)
    )
    if _PY_LT_38
    else ()
)

MAX_INLINE_LEN = 512
MAX_PAREN_DEPTH = 64


def lambda_walrus_names(body: ast.AST) -> FrozenSet[str]:
    """Collect ``NamedExpr`` target names bound in a lambda's scope."""
    if NAMED_EXPR is None:  # pragma: no cover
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
        if isinstance(node, NAMED_EXPR) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
        stack.extend(ast.iter_child_nodes(node))
    return frozenset(names)


def lambda_bound_names(node: ast.Lambda) -> FrozenSet[str]:
    """Collect parameter and walrus names bound in ``node``."""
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
    return frozenset(param_names) | lambda_walrus_names(node.body)


def comp_bound_names(generators) -> FrozenSet[str]:
    """Collect target names bound by comprehension ``generators``."""
    return frozenset(
        name.id
        for gen in generators
        for name in ast.walk(gen.target)
        if isinstance(name, ast.Name) and isinstance(name.ctx, ast.Store)
    )


def scoped_children(
    node: ast.AST, shadowed: FrozenSet[str]
) -> Iterator[Tuple[Any, Union[str, int], ast.AST, FrozenSet[str]]]:
    """Yield ``(parent, field_or_index, child, child_shadowed)`` in lexical scope."""
    if isinstance(node, ast.Lambda):
        yield (node, "args", node.args, shadowed)
        yield (node, "body", node.body, shadowed | lambda_bound_names(node))
        return
    if isinstance(node, _COMP_NODES):
        generators = node.generators
        inner = shadowed | comp_bound_names(generators)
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
    if isinstance(node, STRING_TEMPLATES):
        # literal segments are not expressions; only interpolated values are
        for part in node.values:
            if isinstance(part, INTERPOLATIONS):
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


def free_names(tree: ast.AST) -> FrozenSet[str]:
    """Iterative scope-aware collection of free names read in ``tree``."""
    free: set = set()
    stack: List[Tuple[ast.AST, FrozenSet[str]]] = [(tree, frozenset())]
    while stack:
        node, shadowed = stack.pop()
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            if node.id not in shadowed:
                free.add(node.id)
        else:
            if (
                isinstance(node, ast.AugAssign)
                and isinstance(node.target, ast.Name)
                and node.target.id not in shadowed
            ):
                free.add(node.target.id)
            for _, _, child, child_shadowed in scoped_children(node, shadowed):
                stack.append((child, child_shadowed))
    return frozenset(free)


def code_reads_name(code: str, name: str, mode: str) -> bool:
    """Return True if ``code`` reads ``name`` as a free variable."""
    if _HAS_STR_ISASCII and code.isascii() and name not in code:
        return False
    try:
        tree = ast.parse(code, mode=mode)
    except RecursionError:
        return True
    return name in free_names(tree)


def _max_nesting_depth(code: str) -> int:
    depth = 0
    max_depth = 0
    for ch in code:
        if ch in "([{":
            depth += 1
            max_depth = max(max_depth, depth)
        elif ch in ")]}" and depth:
            depth -= 1
    return max_depth


def _is_balanced_outer_parens(code: str) -> bool:
    if len(code) < 2 or code[0] != "(" or code[-1] != ")":
        return False
    try:
        ast.parse(code[1:-1], mode="eval")
    except (SyntaxError, RecursionError):
        return False
    return True


def _has_forbidden_expr(tree: ast.AST) -> bool:
    return any(
        isinstance(node, _FORBIDDEN_EXPR_NODES) for node in ast.walk(tree)
    )


def _has_runtime_node(tree: ast.AST) -> bool:
    # Exclude __debug__, which CPython constant-folds to True/False before
    # emitting literal SyntaxWarnings on Python 3.8+ (matching _reducers.py).
    return any(
        isinstance(node, _RUNTIME_VALUE_NODES)
        and not (isinstance(node, ast.Name) and node.id == "__debug__")
        for node in ast.walk(tree)
    )


def _is_numeric_literal(node: ast.AST) -> bool:
    if _PY_LT_38:  # pragma: no cover
        return isinstance(node, ast.Num)
    return isinstance(node, ast.Constant) and (
        isinstance(node.value, (int, float, complex))
        and not isinstance(node.value, bool)
    )


def _str_literal_value(node: ast.AST) -> Optional[str]:
    if _PY_LT_38:  # pragma: no cover
        return (
            node.s
            if isinstance(node, ast.Str) and isinstance(node.s, str)
            else None
        )
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _is_literal(node: ast.AST) -> bool:
    if _PY_LT_38:  # pragma: no cover
        if isinstance(node, _LEGACY_LITERAL_NODES):
            return True
    elif isinstance(node, ast.Constant):
        return True
    return (
        isinstance(node, ast.UnaryOp)
        and isinstance(node.op, (ast.UAdd, ast.USub))
        and _is_numeric_literal(node.operand)
    )


def _unwrap_index(node: ast.AST) -> ast.AST:
    if _AST_INDEX is not None and isinstance(
        node, _AST_INDEX
    ):  # pragma: no cover
        return node.value
    return node


def _is_naive_lookup(node: ast.AST, naive_keys: Container[str]) -> bool:
    if (
        isinstance(node, ast.Subscript)
        and isinstance(node.value, ast.Name)
        and isinstance(node.value.ctx, ast.Load)
        and node.value.id == "__naive_values__"
    ):
        key = _str_literal_value(_unwrap_index(node.slice))
        return key is not None and key in naive_keys
    return False


def _is_input_load(node: ast.AST, var_input: str) -> bool:
    return (
        isinstance(node, ast.Name)
        and isinstance(node.ctx, ast.Load)
        and node.id == var_input
    )


def _is_pure_operand(
    node: ast.AST,
    pure_local_names: FrozenSet[str],
    naive_keys: Container[str],
) -> bool:
    if _is_literal(node):
        return True
    if (
        isinstance(node, ast.Name)
        and isinstance(node.ctx, ast.Load)
        and node.id in pure_local_names
    ):
        return True
    return _is_naive_lookup(node, naive_keys)


def _is_pure_callable(
    node: ast.AST,
    pure_local_names: FrozenSet[str],
    naive_keys: Container[str],
    helper_names: Container[str],
    builtin_names: Container[str],
) -> bool:
    if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
        name = node.id
        return (
            name in pure_local_names
            or name in helper_names
            or name in builtin_names
        )
    return _is_naive_lookup(node, naive_keys)


def _is_pure_slice(
    node: ast.AST,
    pure_local_names: FrozenSet[str],
    naive_keys: Container[str],
) -> bool:
    if _AST_EXT_SLICE is not None and isinstance(
        node, _AST_EXT_SLICE
    ):  # pragma: no cover
        return False
    inner = _unwrap_index(node)
    if _is_pure_operand(inner, pure_local_names, naive_keys):
        return True
    if isinstance(inner, ast.Slice):
        return all(
            part is None
            or _is_pure_operand(part, pure_local_names, naive_keys)
            for part in (inner.lower, inner.upper, inner.step)
        )
    return (
        isinstance(inner, ast.Call)
        and isinstance(inner.func, ast.Name)
        and isinstance(inner.func.ctx, ast.Load)
        and inner.func.id == "slice"
        and not inner.keywords
        and all(
            not isinstance(arg, ast.Starred)
            and _is_pure_operand(arg, pure_local_names, naive_keys)
            for arg in inner.args
        )
    )


def _matches_rule1(
    where_tree: ast.expr,
    what_tree: ast.expr,
    var_input: str,
    pure_local_names: FrozenSet[str],
    naive_keys: Container[str],
    helper_names: Container[str],
    builtin_names: Container[str],
) -> bool:
    """Return True if ``where_tree`` matches Rule 1's terminal grammar."""
    if not _has_runtime_node(what_tree):
        return False

    if _is_input_load(where_tree, var_input):
        return True

    if isinstance(where_tree, ast.Subscript):
        return _is_input_load(where_tree.value, var_input) and _is_pure_slice(
            where_tree.slice, pure_local_names, naive_keys
        )

    if isinstance(where_tree, ast.Attribute):
        return _is_input_load(where_tree.value, var_input)

    if isinstance(where_tree, ast.UnaryOp):
        return _is_input_load(where_tree.operand, var_input)

    if isinstance(where_tree, ast.BinOp):
        return (
            _is_input_load(where_tree.left, var_input)
            and _is_pure_operand(
                where_tree.right, pure_local_names, naive_keys
            )
        ) or (
            _is_pure_operand(where_tree.left, pure_local_names, naive_keys)
            and _is_input_load(where_tree.right, var_input)
        )

    if isinstance(where_tree, ast.Compare):
        if len(where_tree.ops) != 1:
            return False
        comp = where_tree.comparators[0]
        return (
            _is_input_load(where_tree.left, var_input)
            and _is_pure_operand(comp, pure_local_names, naive_keys)
        ) or (
            _is_pure_operand(where_tree.left, pure_local_names, naive_keys)
            and _is_input_load(comp, var_input)
        )

    if isinstance(where_tree, ast.Call):
        if any(isinstance(arg, ast.Starred) for arg in where_tree.args) or any(
            kw.arg is None for kw in where_tree.keywords
        ):
            return False
        all_arg_nodes = list(where_tree.args) + [
            kw.value for kw in where_tree.keywords
        ]
        if isinstance(where_tree.func, ast.Attribute) and _is_input_load(
            where_tree.func.value, var_input
        ):
            return all(
                _is_pure_operand(arg, pure_local_names, naive_keys)
                for arg in all_arg_nodes
            )
        if _is_pure_callable(
            where_tree.func,
            pure_local_names,
            naive_keys,
            helper_names,
            builtin_names,
        ):
            input_hits = 0
            for arg in all_arg_nodes:
                if _is_input_load(arg, var_input):
                    input_hits += 1
                elif not _is_pure_operand(arg, pure_local_names, naive_keys):
                    return False
            return input_hits == 1
        return False

    if isinstance(where_tree, _COMP_NODES):
        return _is_input_load(where_tree.generators[0].iter, var_input)

    return False


def _collect_and_validate_walk(
    root: ast.AST,
    var_input: str,
    what_name: Optional[str],
    subst_map: Dict[str, str],
    shadowed_outer_names: FrozenSet[str],
    pure_local_names: FrozenSet[str],
    builtin_names: Container[str],
    outer_globals: Optional[Container[str]],
) -> Optional[Tuple[List[Tuple[ast.Name, Optional[str]]], int]]:
    """Validate hygiene and collect ``ast.Name`` spans to replace.

    Returns ``(spans, var_input_count)`` where each span is ``(name_node,
    subst_replacement_or_None_for_var_input)``, or ``None`` if any check fails.
    """
    spans: List[Tuple[ast.Name, Optional[str]]] = []
    var_input_count = 0
    stack: List[Tuple[ast.AST, FrozenSet[str], bool, bool]] = [
        (root, frozenset(), False, False)
    ]

    while stack:
        node, shadowed, in_deferred, in_string_template = stack.pop()
        if isinstance(node, _FORBIDDEN_EXPR_NODES):
            return None

        if isinstance(node, ast.Name):
            name = node.id
            if name in shadowed:
                continue
            if name == var_input:
                if (
                    not isinstance(node.ctx, ast.Load)
                    or in_deferred
                    or in_string_template
                ):
                    return None
                if shadowed and (what_name is None or what_name in shadowed):
                    return None
                spans.append((node, None))
                var_input_count += 1
            elif name in subst_map:
                if not isinstance(node.ctx, ast.Load) or in_string_template:
                    return None
                replacement = subst_map[name]
                if replacement in shadowed:
                    return None
                spans.append((node, replacement))
            elif name in shadowed_outer_names or (
                outer_globals is not None
                and name not in pure_local_names
                and name not in builtin_names
                and name not in outer_globals
            ):
                return None
            continue

        child_in_string = in_string_template or isinstance(
            node, STRING_TEMPLATES
        )
        for parent, field, child, child_shadowed in scoped_children(
            node, shadowed
        ):
            child_deferred = in_deferred
            if (isinstance(node, ast.Lambda) and field == "body") or (
                isinstance(node, ast.GeneratorExp)
                and not (parent is node.generators[0] and field == "iter")
            ):
                child_deferred = True
            stack.append(
                (child, child_shadowed, child_deferred, child_in_string)
            )

    return spans, var_input_count


def _splice_name_spans(
    where_code: str,
    spans: List[Tuple[ast.Name, Optional[str]]],
    what_rep: str,
) -> Optional[str]:
    code_bytes = where_code.encode("utf-8")
    line_offsets = [0]
    for line in code_bytes.splitlines(keepends=True):
        line_offsets.append(line_offsets[-1] + len(line))

    what_rep_bytes = what_rep.encode("utf-8")
    byte_spans: List[Tuple[int, int, bytes]] = []
    delta = 0

    for node, replacement in spans:
        expected_bytes = node.id.encode("utf-8")
        start = line_offsets[node.lineno - 1] + node.col_offset
        end_lineno = getattr(node, "end_lineno", None)
        end_col_offset = getattr(node, "end_col_offset", None)
        end = (
            line_offsets[end_lineno - 1] + end_col_offset
            if end_lineno is not None and end_col_offset is not None
            else start + len(expected_bytes)
        )
        if code_bytes[start:end] != expected_bytes:
            return None
        rep_bytes = (
            what_rep_bytes
            if replacement is None
            else replacement.encode("utf-8")
        )
        delta += len(rep_bytes) - (end - start)
        byte_spans.append((start, end, rep_bytes))

    if len(code_bytes) + delta > MAX_INLINE_LEN:
        return None

    byte_spans.sort(key=lambda item: item[0], reverse=True)
    result = bytearray(code_bytes)
    for start, end, rep_bytes in byte_spans:
        result[start:end] = rep_bytes
    return result.decode("utf-8")


def try_inline_pipe(
    *,
    what_code: str,
    where_code: str,
    var_input: str,
    is_bound_local: bool,
    subst_map: Dict[str, str],
    pure_local_names: FrozenSet[str],
    naive_keys: Container[str],
    helper_names: Container[str],
    builtin_names: Container[str],
    shadowed_outer_names: FrozenSet[str],
    outer_globals: Optional[Container[str]] = None,
) -> Optional[str]:
    """Return an inlined expression for ``what.pipe(where)`` or ``None``."""
    if (
        len(what_code) > MAX_INLINE_LEN
        or len(where_code) > MAX_INLINE_LEN
        or _max_nesting_depth(what_code) + _max_nesting_depth(where_code)
        > MAX_PAREN_DEPTH
    ):
        return None

    try:
        what_tree = ast.parse(what_code, mode="eval").body
        where_tree = ast.parse(where_code, mode="eval").body
    except (SyntaxError, RecursionError):
        return None

    if _has_forbidden_expr(what_tree):
        return None

    rule1 = _matches_rule1(
        where_tree,
        what_tree,
        var_input,
        pure_local_names,
        naive_keys,
        helper_names,
        builtin_names,
    )

    spans: Optional[List[Tuple[ast.Name, Optional[str]]]] = None
    if rule1:
        walk_result = _collect_and_validate_walk(
            where_tree,
            var_input=var_input,
            what_name=None,
            subst_map=subst_map,
            shadowed_outer_names=shadowed_outer_names,
            pure_local_names=pure_local_names,
            builtin_names=builtin_names,
            outer_globals=outer_globals,
        )
        if walk_result is not None and walk_result[1] == 1:
            spans = walk_result[0]

    if (
        spans is None
        and is_bound_local
        and isinstance(what_tree, ast.Name)
        and what_tree.id == what_code
    ):
        walk_result = _collect_and_validate_walk(
            where_tree,
            var_input=var_input,
            what_name=what_tree.id,
            subst_map=subst_map,
            shadowed_outer_names=shadowed_outer_names,
            pure_local_names=pure_local_names,
            builtin_names=builtin_names,
            outer_globals=outer_globals,
        )
        if walk_result is not None and walk_result[1] >= 1:
            spans = walk_result[0]

    if spans is None:
        return None

    has_comment_char = "#" in what_code or "#" in where_code
    if (
        not has_comment_char
        and what_code == what_code.strip()
        and (
            isinstance(what_tree, _ATOMIC_WHAT_NODES)
            or _is_balanced_outer_parens(what_code)
        )
    ):
        what_rep = what_code
    else:
        what_rep = f"({what_code})"

    spliced = _splice_name_spans(where_code, spans, what_rep)
    if spliced is None:
        return None

    if (
        not has_comment_char
        and where_code == where_code.strip()
        and (
            isinstance(where_tree, _ATOMIC_WHERE_NODES)
            or _is_balanced_outer_parens(where_code)
        )
    ):
        result = spliced
    else:
        result = f"({spliced})"

    if has_comment_char:
        try:
            ast.parse(result, mode="eval")
        except (SyntaxError, RecursionError):
            return None

    return result
