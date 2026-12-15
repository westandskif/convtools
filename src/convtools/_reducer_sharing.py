"""Share repeated pure row projections and intra-reducer values in aggregate/group_by.

Safety: cross-reducer sharing is opt-in for pure row projections rooted at the
loop row (literal non-slice item/attr lookups with optional constant/input-arg
defaults); arbitrary computed expressions bind only locally within a single
reducer (or paired unweighted Average) and never above their guards; initial=
expressions are never shared across reducers.
"""

import re
from itertools import chain
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple, Union

from ._base import (
    And,
    BaseCollectionConversion,
    BaseConversion,
    Call,
    Dict_,
    DictComp,
    Eq,
    GetItem,
    If,
    IfMultiple,
    InlineExpr,
    InputArg,
    ListComp,
    NaiveConversion,
    Namespace,
    Not,
    Or,
    OrAndEqBaseConversion,
    PipeConversion,
    SetComp,
    Spread,
    ThisConversion,
    TupleComp,
    _None,
)

_TMP_NAME_RE = re.compile(r"\b_tmp\d+_\b")
_CONDITIONAL_EXPR_RE = re.compile(r"\b(?:if|and|or|lambda|for)\b")
_COMPARE_OP_RE = re.compile(r"==|!=|<=|>=|<|>|\b(?:in|is)\b")

BlockSharing = Tuple[Tuple[bool, ...], Tuple[int, ...]]
BindingKey = Union[str, Tuple[Any, ...]]
GuardKey = Tuple[Any, ...]
PipeBinding = Tuple[Any, Optional[object], str, str]


def is_pure_projection(conv: BaseConversion) -> bool:
    """Return True iff conv is a pure row projection (This / literal GetItem / GetAttr)."""
    if isinstance(conv, ThisConversion):
        return True
    if isinstance(conv, Namespace):
        return is_pure_projection(conv.conversion)
    if isinstance(conv, GetItem):
        if not conv.indexes:
            return is_pure_projection(conv.hardcoded_version)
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


def is_trivial_sharing_expr(conv: BaseConversion, code: Optional[str]) -> bool:
    """Return True iff binding code to a temporary would be pointless."""
    if not code or code.isidentifier():
        return True
    while True:
        if isinstance(conv, Namespace):
            conv = conv.conversion
        elif isinstance(conv, GetItem) and not conv.indexes:
            conv = conv.hardcoded_version
        else:
            break
    return isinstance(conv, (NaiveConversion, InputArg)) or (
        isinstance(conv, OrAndEqBaseConversion) and not conv.args
    )


def always_uses_input(conv: BaseConversion) -> bool:
    """Return True only when evaluating conv unconditionally evaluates its input."""
    if isinstance(conv, ThisConversion):
        return True
    if isinstance(conv, Namespace):
        return always_uses_input(conv.conversion)
    if isinstance(conv, Not):
        return always_uses_input(conv.arg)
    if isinstance(conv, GetItem):
        if not conv.indexes:
            return always_uses_input(conv.hardcoded_version)
        return (
            isinstance(conv.self_conv, _None)
            or always_uses_input(conv.self_conv)
            or (conv.default is None and always_uses_input(conv.indexes[0]))
        )
    if isinstance(conv, (And, Or)):
        return bool(conv.args) and always_uses_input(conv.args[0])
    if isinstance(conv, Eq):
        return any(always_uses_input(a) for a in conv.args[:2])
    if isinstance(conv, If):
        return always_uses_input(conv.conversion.kwargs["if_cond"])
    if isinstance(conv, IfMultiple):
        if conv.condition_to_value_pairs:
            return always_uses_input(conv.condition_to_value_pairs[0][0])
        return always_uses_input(conv.else_)
    if isinstance(conv, InlineExpr):
        if _CONDITIONAL_EXPR_RE.search(conv.code_str):
            return False
        if len(_COMPARE_OP_RE.findall(conv.code_str)) >= 2:
            return False
        return any(
            always_uses_input(a)
            for a in chain(conv.args, conv.kwargs.values())
        )
    if isinstance(conv, Call):
        return (
            isinstance(conv.self_conv, _None)
            or always_uses_input(conv.self_conv)
            or any(
                always_uses_input(a)
                for a in chain(conv.args, conv.kwargs.values())
            )
        )
    if isinstance(conv, BaseCollectionConversion):
        if conv.conditions is not None:
            return False
        if isinstance(conv, Dict_):
            for pair in conv.pairs or ():
                if isinstance(pair, Spread):
                    if always_uses_input(pair.conversion):
                        return True
                elif always_uses_input(pair[0]) or always_uses_input(pair[1]):
                    return True
            return False
        for elem in conv.conversions or ():
            if isinstance(elem, Spread):
                if always_uses_input(elem.conversion):
                    return True
            elif always_uses_input(elem):
                return True
        return False
    if isinstance(conv, (ListComp, SetComp, TupleComp, DictComp)):
        return isinstance(conv.self_conv, _None) or always_uses_input(
            conv.self_conv
        )
    if isinstance(conv, PipeConversion):
        return always_uses_input(conv.what) and (
            not conv.to_be_inlined or always_uses_input(conv.where)
        )
    return False


class ReducerRecord(object):
    """One reducer's generated snippets, template lines, and sharing metadata."""

    __slots__ = [
        "slot",
        "where_code",
        "where_is_projection",
        "where_bindable",
        "where_key",
        "value_codes",
        "value_is_projection",
        "value_bindable",
        "value_keys",
        "not_none_flags",
        "prepare_first_lines",
        "reduce_lines",
        "row_code",
        "init_sharing",
        "reduce_sharing",
        "guard_chain",
        "structural_dedup_eligible",
        "dedup_identity",
        "paired_value_keys",
        "pipe_binding",
    ]

    def __init__(
        self,
        where_code: Optional[str],
        where_is_projection: bool,
        where_bindable: bool,
        value_codes: Tuple[str, ...],
        value_is_projection: Tuple[bool, ...],
        value_bindable: Tuple[bool, ...],
        not_none_flags: Tuple[bool, ...],
        prepare_first_lines: Tuple[str, ...],
        reduce_lines: Tuple[str, ...],
        row_code: str,
        init_sharing: BlockSharing,
        reduce_sharing: BlockSharing,
        structural_dedup_eligible: bool,
        dedup_identity: Any,
        paired_value_keys: Optional[Tuple[BindingKey, ...]] = None,
        pipe_binding: Optional[PipeBinding] = None,
    ):
        self.slot: Optional[str] = None
        self.where_code = where_code
        self.where_is_projection = where_is_projection
        self.where_bindable = where_bindable
        self.where_key: Optional[BindingKey] = where_code
        self.value_codes = value_codes
        self.value_is_projection = value_is_projection
        self.value_bindable = value_bindable
        self.value_keys: Tuple[BindingKey, ...] = value_codes
        self.not_none_flags = not_none_flags
        self.prepare_first_lines = prepare_first_lines
        self.reduce_lines = reduce_lines
        self.row_code = row_code
        self.init_sharing = init_sharing
        self.reduce_sharing = reduce_sharing
        self.guard_chain: Tuple[GuardKey, ...] = ()
        self.structural_dedup_eligible = structural_dedup_eligible
        self.dedup_identity = dedup_identity
        self.paired_value_keys = paired_value_keys
        self.pipe_binding = pipe_binding

    def dedup_key(self):
        return (
            self.where_code,
            self.value_codes,
            self.not_none_flags,
            self.prepare_first_lines,
            self.reduce_lines,
            self.row_code,
        )


class GuardScope(object):
    """Tree node grouping reducers that share a prefix of guards."""

    __slots__ = ["reducers", "children"]

    def __init__(self):
        self.reducers: List[ReducerRecord] = []
        self.children: Dict[GuardKey, "GuardScope"] = {}


class SharingPlan(object):
    """Per-scope temporaries, pipe bind names, and resolved group_by signatures."""

    __slots__ = ["temps", "signature_codes", "bind_names"]

    def __init__(self, signature_codes: Optional[List[str]] = None):
        self.temps: Dict[int, List[Tuple[str, BindingKey, str]]] = {}
        self.signature_codes = signature_codes
        self.bind_names: Dict[int, str] = {}


def build_guard_tree(records: Iterable[ReducerRecord]) -> GuardScope:
    root = GuardScope()
    for record in records:
        node = root
        for guard in record.guard_chain:
            child = node.children.get(guard)
            if child is None:
                child = GuardScope()
                node.children[guard] = child
            node = child
        node.reducers.append(record)
    return root


def collect_tmp_names(
    records: Iterable[ReducerRecord],
    extra_names: Iterable[str] = (),
    signature_codes: Iterable[str] = (),
) -> Set[str]:
    names: Set[str] = set(extra_names)
    for sig_code in signature_codes:
        names.update(_TMP_NAME_RE.findall(sig_code))
    for record in records:
        if record.where_code is not None:
            names.update(_TMP_NAME_RE.findall(record.where_code))
        for code in record.value_codes:
            names.update(_TMP_NAME_RE.findall(code))
        names.update(_TMP_NAME_RE.findall(record.row_code))
        if record.pipe_binding is not None:
            names.update(_TMP_NAME_RE.findall(record.pipe_binding[3]))
        for line in record.prepare_first_lines:
            names.update(_TMP_NAME_RE.findall(line))
        for line in record.reduce_lines:
            names.update(_TMP_NAME_RE.findall(line))
    return names


def count_reducer_nodes(node: GuardScope) -> int:
    total = 1 if node.reducers else 0
    for child in node.children.values():
        total += count_reducer_nodes(child)
    return total


def _record_usage(record: ReducerRecord, with_init: bool) -> BlockSharing:
    if with_init:
        reduce_empty = not record.reduce_lines
        init_eager, init_weights = record.init_sharing
        reduce_eager, reduce_weights = record.reduce_sharing
        eager = tuple(
            bool(ie and not reduce_empty and re_)
            for ie, re_ in zip(init_eager, reduce_eager)
        )
        weights = tuple(
            max(iw, rw) for iw, rw in zip(init_weights, reduce_weights)
        )
        return eager, weights
    return record.reduce_sharing


def plan_sharing(
    root: GuardScope,
    with_init: bool,
    signature_items: Optional[List[Tuple[BindingKey, str, bool]]] = None,
    forbidden_names: Iterable[str] = (),
) -> SharingPlan:
    """Bind repeated eager expressions into per-scope temporaries."""
    plan = SharingPlan()
    used_names: Set[str] = set(forbidden_names)
    non_bindable: Set[BindingKey] = set()
    usage_by_record: Dict[int, BlockSharing] = {}
    subtree_counts: Dict[int, Dict[BindingKey, int]] = {}

    def _collect_counts(scope: GuardScope) -> Dict[BindingKey, int]:
        counts: Dict[BindingKey, int] = {}
        for record in scope.reducers:
            usage = _record_usage(record, with_init)
            usage_by_record[id(record)] = usage
            _, weights = usage
            if record.where_key is not None and not record.where_bindable:
                non_bindable.add(record.where_key)
            for key, bindable, weight in zip(
                record.value_keys,
                record.value_bindable,
                weights,
            ):
                if not bindable:
                    non_bindable.add(key)
                if weight > 0:
                    counts[key] = counts.get(key, 0) + weight
        for guard, child in scope.children.items():
            if guard[0] != "bind":
                guard_key = guard[1]
                counts[guard_key] = counts.get(guard_key, 0) + 1
            for key, cnt in _collect_counts(child).items():
                counts[key] = counts.get(key, 0) + cnt
        subtree_counts[id(scope)] = counts
        return counts

    root_counts = _collect_counts(root)
    if signature_items is not None:
        for sig_key, _, sig_bindable in signature_items:
            if not sig_bindable:
                non_bindable.add(sig_key)
            root_counts[sig_key] = root_counts.get(sig_key, 0) + 1

    tmp_index = 0

    def _next_tmp() -> str:
        nonlocal tmp_index
        while True:
            name = "_tmp{}_".format(tmp_index)
            tmp_index += 1
            if name not in used_names:
                return name

    active_bindings: Dict[BindingKey, str] = {}

    def _bind_scope(scope: GuardScope) -> None:
        eager_candidates: List[Tuple[BindingKey, str]] = []
        if scope is root and signature_items is not None:
            for sig_key, sig_code, _ in signature_items:
                eager_candidates.append((sig_key, sig_code))
        for record in scope.reducers:
            eager, _ = usage_by_record[id(record)]
            for key, code, is_eager in zip(
                record.value_keys, record.value_codes, eager
            ):
                if is_eager:
                    eager_candidates.append((key, code))
        for guard in scope.children:
            if guard[0] != "bind":
                eager_candidates.append((guard[1], guard[2]))

        scope_counts = subtree_counts[id(scope)]
        local_temps: List[Tuple[str, BindingKey, str]] = []
        for key, expr in eager_candidates:
            if (
                key in active_bindings
                or key in non_bindable
                or expr.isidentifier()
            ):
                continue
            if scope_counts.get(key, 0) >= 2:
                tmp_name = _next_tmp()
                local_temps.append((tmp_name, key, expr))
                active_bindings[key] = tmp_name

        if local_temps:
            plan.temps[id(scope)] = local_temps
        if scope is root and signature_items is not None:
            plan.signature_codes = [
                active_bindings.get(sig_key, sig_code)
                for sig_key, sig_code, _ in signature_items
            ]
        for guard, child in scope.children.items():
            if guard[0] == "bind":
                plan.bind_names[id(child)] = _next_tmp()
            _bind_scope(child)
        for _, key, _ in local_temps:
            del active_bindings[key]

    _bind_scope(root)
    return plan
