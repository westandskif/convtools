"""Share repeated eager complete expressions in aggregate/group_by code.

Safety: an expression is evaluated only on rows where some naive
per-reducer use would have evaluated it, never above its guards, and
initial expressions are never shared. Reducer where/value expressions
are treated as deterministic and free of side effects on the row;
shared values are the same object in every reducer; reducer callables
must not mutate the values they receive.
"""

import re
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple, Union

_TMP_NAME_RE = re.compile(r"\b_tmp\d+_\b")

BlockSharing = Tuple[Tuple[bool, ...], Tuple[int, ...], int]
BindingKey = Union[str, Tuple[Any, ...]]
GuardKey = Tuple[bool, BindingKey, str]


class ReducerRecord(object):
    """One reducer's generated snippets, template lines, and sharing flags."""

    __slots__ = [
        "slot",
        "where_code",
        "where_bindable",
        "where_shareable",
        "where_key",
        "value_codes",
        "value_bindable",
        "value_shareable",
        "value_keys",
        "not_none_flags",
        "prepare_first_lines",
        "reduce_lines",
        "row_code",
        "row_bindable",
        "row_shareable",
        "row_key",
        "init_sharing",
        "reduce_sharing",
        "guard_chain",
    ]

    def __init__(
        self,
        where_code: Optional[str],
        where_bindable: bool,
        where_shareable: bool,
        value_codes: Tuple[str, ...],
        value_bindable: Tuple[bool, ...],
        value_shareable: Tuple[bool, ...],
        not_none_flags: Tuple[bool, ...],
        prepare_first_lines: Tuple[str, ...],
        reduce_lines: Tuple[str, ...],
        row_code: str,
        row_bindable: bool,
        row_shareable: bool,
        init_sharing: BlockSharing,
        reduce_sharing: BlockSharing,
    ):
        self.slot: Optional[str] = None
        self.where_code = where_code
        self.where_bindable = where_bindable
        self.where_shareable = where_shareable
        self.where_key: Optional[BindingKey] = where_code
        self.value_codes = value_codes
        self.value_bindable = value_bindable
        self.value_shareable = value_shareable
        self.value_keys: Tuple[BindingKey, ...] = value_codes
        self.not_none_flags = not_none_flags
        self.prepare_first_lines = prepare_first_lines
        self.reduce_lines = reduce_lines
        self.row_code = row_code
        self.row_bindable = row_bindable
        self.row_shareable = row_shareable
        self.row_key: BindingKey = row_code
        self.init_sharing = init_sharing
        self.reduce_sharing = reduce_sharing
        self.guard_chain: Tuple[GuardKey, ...] = ()

    def dedup_key(self):
        # row_code is part of identity because MaxRow/MinRow capture the piped
        # input; it also participates in sharing.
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
    """Per-scope temporaries plus resolved group_by signature codes."""

    __slots__ = ["temps", "signature_codes"]

    def __init__(self, signature_codes: Optional[List[str]] = None):
        self.temps: Dict[int, List[Tuple[str, BindingKey, str]]] = {}
        self.signature_codes = signature_codes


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
        init_eager, init_weights, init_row_weight = record.init_sharing
        reduce_eager, reduce_weights, reduce_row_weight = record.reduce_sharing
        eager = tuple(
            bool(ie and not reduce_empty and re_)
            for ie, re_ in zip(init_eager, reduce_eager)
        )
        weights = tuple(
            max(iw, rw) for iw, rw in zip(init_weights, reduce_weights)
        )
        row_weight = max(init_row_weight, reduce_row_weight)
        return eager, weights, row_weight
    return record.reduce_sharing


def plan_sharing(
    root: GuardScope,
    with_init: bool,
    signature_items: Optional[List[Tuple[BindingKey, str, bool]]] = None,
    forbidden_names: Iterable[str] = (),
) -> SharingPlan:
    """Bind repeated eager complete expressions into per-scope temporaries."""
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
            _, weights, row_weight = usage
            if record.where_key is not None and (
                not record.where_bindable
                or (
                    not record.where_shareable
                    and record.where_key == record.where_code
                )
            ):
                non_bindable.add(record.where_key)
            for key, code, bindable, shareable, weight in zip(
                record.value_keys,
                record.value_codes,
                record.value_bindable,
                record.value_shareable,
                weights,
            ):
                if not bindable or (not shareable and key == code):
                    non_bindable.add(key)
                if weight > 0:
                    counts[key] = counts.get(key, 0) + weight
            if not record.row_bindable:
                non_bindable.add(record.row_key)
            if row_weight > 0:
                counts[record.row_key] = (
                    counts.get(record.row_key, 0) + row_weight
                )
        for (_, guard_key, _), child in scope.children.items():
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
            eager, _, _ = usage_by_record[id(record)]
            for key, code, is_eager in zip(
                record.value_keys, record.value_codes, eager
            ):
                if is_eager:
                    eager_candidates.append((key, code))
        for _, guard_key, guard_expr in scope.children:
            eager_candidates.append((guard_key, guard_expr))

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
        for child in scope.children.values():
            _bind_scope(child)
        for _, key, _ in local_temps:
            del active_bindings[key]

    _bind_scope(root)
    return plan
