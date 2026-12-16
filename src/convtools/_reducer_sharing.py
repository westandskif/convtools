"""Pure predicates and lean records for aggregation reducer emission.

Safety:
- Reducers emit top-to-bottom in user-written order; no guard-tree reordering or
  cross-reducer static temporary hoisting is performed.
- Adjacent identical pure-``where=`` guards (non-init-only records) coalesce
  strictly without reordering; structural accumulator deduplication is opt-in
  for safe built-ins on pure row projections and pure ``where=`` predicates.
- Temporaries bind only locally inside a single reducer's active branch;
  non-trivial piped stages bind lazily per row via ``PipeScope``.
"""

from decimal import Decimal
from fractions import Fraction
from typing import Any, Optional, Tuple

from ._base import (
    BaseConversion,
    GetItem,
    InlineExpr,
    InputArg,
    List_,
    NaiveConversion,
    Namespace,
    Not,
    OrAndEqBaseConversion,
    Set_,
    ThisConversion,
    Tuple_,
    _None,
)

_IMMUTABLE_SCALAR_TYPES = (
    type(None),
    bool,
    int,
    float,
    str,
    bytes,
    complex,
    Decimal,
    Fraction,
)

_PURE_COMPARISON_TEMPLATES = frozenset(
    {
        "{0} != {1}",
        "{0} < {1}",
        "{0} <= {1}",
        "{0} > {1}",
        "{0} >= {1}",
        "{0} is {1}",
        "{0} is not {1}",
    }
)


def _unwrap(conv: BaseConversion) -> BaseConversion:
    while True:
        if isinstance(conv, Namespace):
            conv = conv.conversion
        elif isinstance(conv, GetItem) and not conv.indexes:
            conv = conv.hardcoded_version
        else:
            return conv


def is_pure_projection(conv: BaseConversion) -> bool:
    """Return True iff conv is a pure row projection (This / literal GetItem / GetAttr)."""
    if conv.contents & BaseConversion.ContentTypes.NEW_LABEL:
        return False
    conv = _unwrap(conv)
    if isinstance(conv, ThisConversion):
        return True
    if isinstance(conv, GetItem):
        if conv.default is not None and not isinstance(
            conv.default, (NaiveConversion, InputArg)
        ):
            return False
        if not all(
            isinstance(idx, NaiveConversion)
            and not isinstance(idx.value, slice)
            for idx in conv.indexes
        ):
            return False
        return isinstance(conv.self_conv, _None) or is_pure_projection(
            conv.self_conv
        )
    return False


def _is_pure_in_container(conv: BaseConversion) -> bool:
    if conv.contents & BaseConversion.ContentTypes.NEW_LABEL:
        return False
    conv = _unwrap(conv)
    if isinstance(conv, NaiveConversion):
        value = conv.value
        value_type = type(value)
        if value_type in (str, bytes):
            return True
        if value_type in (tuple, frozenset):
            return all(type(elem) in _IMMUTABLE_SCALAR_TYPES for elem in value)
        return False
    if isinstance(conv, (Tuple_, Set_, List_)):
        return (
            conv.conditions is None
            and conv.conversions is not None
            and all(
                isinstance(elem, NaiveConversion)
                and type(elem.value) in _IMMUTABLE_SCALAR_TYPES
                for elem in conv.conversions
            )
        )
    return False


def is_pure_where(conv: BaseConversion) -> bool:
    """Return True iff conv is a pure ``where=`` predicate safe to coalesce/dedup."""
    if conv.contents & BaseConversion.ContentTypes.NEW_LABEL:
        return False
    conv = _unwrap(conv)
    if is_pure_projection(conv):
        return True
    if isinstance(conv, NaiveConversion):
        return type(conv.value) in _IMMUTABLE_SCALAR_TYPES
    if isinstance(conv, InputArg):
        return True
    if isinstance(conv, Not):
        return is_pure_where(conv.arg)
    if isinstance(conv, OrAndEqBaseConversion):
        return not conv.args or all(is_pure_where(a) for a in conv.args)
    if isinstance(conv, InlineExpr) and not conv.kwargs:
        if conv.code_str == "not {0}" and len(conv.args) == 1:
            return is_pure_where(conv.args[0])
        if conv.code_str in _PURE_COMPARISON_TEMPLATES and len(conv.args) == 2:
            return is_pure_where(conv.args[0]) and is_pure_where(conv.args[1])
        if (
            conv.code_str in ("{0} in {1}", "{0} not in {1}")
            and len(conv.args) == 2
        ):
            return is_pure_where(conv.args[0]) and _is_pure_in_container(
                conv.args[1]
            )
    return False


def is_trivial_sharing_expr(conv: BaseConversion, code: Optional[str]) -> bool:
    """Return True iff binding code to a temporary would be pointless."""
    if not code or code.isidentifier():
        return True
    conv = _unwrap(conv)
    return isinstance(conv, (NaiveConversion, InputArg)) or (
        isinstance(conv, OrAndEqBaseConversion) and not conv.args
    )


class PipeScope(object):
    """One non-trivial piped stage inside an aggregation loop."""

    __slots__ = ("var", "expr_code", "chain")

    def __init__(
        self,
        var: str,
        expr_code: str,
        parent_chain: Tuple["PipeScope", ...] = (),
    ):
        self.var = var
        self.expr_code = expr_code
        self.chain: Tuple[PipeScope, ...] = parent_chain + (self,)


class ReducerRecord(object):
    """One reducer's generated snippets, template lines, and emission metadata."""

    __slots__ = (
        "slot",
        "where_code",
        "where_is_pure",
        "where_uses_input",
        "where_shared_value_index",
        "value_codes",
        "value_bindable",
        "value_aliases",
        "not_none_flags",
        "initial_line",
        "prepare_first_lines",
        "reduce_lines",
        "row_code",
        "auto_bind_values",
        "eager_reduce_operands",
        "structural_dedup_eligible",
        "dedup_identity",
        "pipe_scopes",
    )

    def __init__(
        self,
        where_code: Optional[str],
        where_is_pure: bool,
        where_uses_input: bool,
        where_shared_value_index: Optional[int],
        value_codes: Tuple[str, ...],
        value_bindable: Tuple[bool, ...],
        value_aliases: Tuple[int, ...],
        not_none_flags: Tuple[bool, ...],
        initial_line: Optional[str],
        prepare_first_lines: Tuple[str, ...],
        reduce_lines: Tuple[str, ...],
        row_code: str,
        auto_bind_values: bool,
        eager_reduce_operands: Tuple[int, ...],
        structural_dedup_eligible: bool,
        dedup_identity: Any,
        pipe_scopes: Tuple[PipeScope, ...] = (),
    ):
        self.slot: Optional[str] = None
        self.where_code = where_code
        self.where_is_pure = where_is_pure
        self.where_uses_input = where_uses_input
        self.where_shared_value_index = where_shared_value_index
        self.value_codes = value_codes
        self.value_bindable = value_bindable
        self.value_aliases = value_aliases
        self.not_none_flags = not_none_flags
        self.initial_line = initial_line
        self.prepare_first_lines = prepare_first_lines
        self.reduce_lines = reduce_lines
        self.row_code = row_code
        self.auto_bind_values = auto_bind_values
        self.eager_reduce_operands = eager_reduce_operands
        self.structural_dedup_eligible = structural_dedup_eligible
        self.dedup_identity = dedup_identity
        self.pipe_scopes = pipe_scopes

    def dedup_key(self):
        return (
            self.where_code,
            self.where_uses_input,
            self.value_codes,
            self.value_aliases,
            self.not_none_flags,
            self.initial_line,
            self.prepare_first_lines,
            self.reduce_lines,
            self.row_code,
            self.auto_bind_values,
            self.eager_reduce_operands,
            self.pipe_scopes,
        )
