"""Share repeated eager complete expressions in aggregate/group_by code.

Safety: an expression is evaluated only on rows where some naive
per-reducer use would have evaluated it, never above its guards, and
initial expressions are never shared. Reducer where/value expressions
are treated as deterministic and free of side effects on the row;
shared values are the same object in every reducer; reducer callables
must not mutate the values they receive.
"""

import re
from typing import Dict, Iterable, List, Optional, Set, Tuple

_TMP_NAME_RE = re.compile(r"\b_tmp\d+_\b")


class ReducerRecord(object):
    """One reducer's generated snippets, template lines, and sharing flags."""

    __slots__ = [
        "slot",
        "where_code",
        "where_shareable",
        "value_codes",
        "value_shareable",
        "not_none_flags",
        "prepare_first_lines",
        "reduce_lines",
        "row_code",
        "row_shareable",
        "init_eager",
        "init_weights",
        "init_row_eager",
        "init_row_weight",
        "reduce_eager",
        "reduce_weights",
        "reduce_row_eager",
        "reduce_row_weight",
        "guard_chain",
    ]

    def __init__(
        self,
        where_code,
        where_shareable,
        value_codes,
        value_shareable,
        not_none_flags,
        prepare_first_lines,
        reduce_lines,
        row_code,
        row_shareable,
        init_eager,
        init_weights,
        init_row_eager,
        init_row_weight,
        reduce_eager,
        reduce_weights,
        reduce_row_eager,
        reduce_row_weight,
    ):
        self.slot = None
        self.where_code = where_code
        self.where_shareable = where_shareable
        self.value_codes = value_codes
        self.value_shareable = value_shareable
        self.not_none_flags = not_none_flags
        self.prepare_first_lines = prepare_first_lines
        self.reduce_lines = reduce_lines
        self.row_code = row_code
        self.row_shareable = row_shareable
        self.init_eager = init_eager
        self.init_weights = init_weights
        self.init_row_eager = init_row_eager
        self.init_row_weight = init_row_weight
        self.reduce_eager = reduce_eager
        self.reduce_weights = reduce_weights
        self.reduce_row_eager = reduce_row_eager
        self.reduce_row_weight = reduce_row_weight
        self.guard_chain: Tuple[Tuple[bool, str], ...] = ()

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
        self.children: Dict[Tuple[bool, str], "GuardScope"] = {}


class SharingPlan(object):
    """Per-scope temporaries plus resolved group_by signature codes."""

    __slots__ = ["temps", "signature_codes"]

    def __init__(self, signature_codes: Optional[List[str]] = None):
        self.temps: Dict[int, List[Tuple[str, str]]] = {}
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


def _record_usage(
    record: ReducerRecord, with_init: bool
) -> Tuple[Tuple[bool, ...], Tuple[int, ...], bool, int]:
    if with_init:
        reduce_empty = not record.reduce_lines
        eager = tuple(
            bool(ie and not reduce_empty and re_)
            for ie, re_ in zip(record.init_eager, record.reduce_eager)
        )
        weights = tuple(
            max(iw, rw)
            for iw, rw in zip(record.init_weights, record.reduce_weights)
        )
        row_eager = bool(
            record.init_row_eager
            and not reduce_empty
            and record.reduce_row_eager
        )
        row_weight = max(record.init_row_weight, record.reduce_row_weight)
        return eager, weights, row_eager, row_weight
    return (
        record.reduce_eager,
        record.reduce_weights,
        record.reduce_row_eager,
        record.reduce_row_weight,
    )


def plan_sharing(
    root: GuardScope,
    with_init: bool,
    signature_codes: Optional[List[str]] = None,
    signature_shareable: Optional[List[bool]] = None,
    forbidden_names: Iterable[str] = (),
) -> SharingPlan:
    """Bind repeated eager complete expressions into per-scope temporaries."""
    plan = SharingPlan()
    used_names: Set[str] = set(forbidden_names)
    non_shareable: Set[str] = set()
    usage_by_record: Dict[
        int, Tuple[Tuple[bool, ...], Tuple[int, ...], bool, int]
    ] = {}
    subtree_counts: Dict[int, Dict[str, int]] = {}

    def _collect_counts(scope: GuardScope) -> Dict[str, int]:
        counts: Dict[str, int] = {}
        for record in scope.reducers:
            usage = _record_usage(record, with_init)
            usage_by_record[id(record)] = usage
            _, weights, _, row_weight = usage
            if record.where_code is not None and not record.where_shareable:
                non_shareable.add(record.where_code)
            for code, shareable, weight in zip(
                record.value_codes, record.value_shareable, weights
            ):
                if not shareable:
                    non_shareable.add(code)
                if weight > 0:
                    counts[code] = counts.get(code, 0) + weight
            if not record.row_shareable:
                non_shareable.add(record.row_code)
            if row_weight > 0:
                counts[record.row_code] = (
                    counts.get(record.row_code, 0) + row_weight
                )
        for (_, guard_expr), child in scope.children.items():
            counts[guard_expr] = counts.get(guard_expr, 0) + 1
            for expr, cnt in _collect_counts(child).items():
                counts[expr] = counts.get(expr, 0) + cnt
        subtree_counts[id(scope)] = counts
        return counts

    root_counts = _collect_counts(root)
    if signature_codes is not None:
        for sig_code, sig_shareable in zip(
            signature_codes, signature_shareable or ()
        ):
            if not sig_shareable:
                non_shareable.add(sig_code)
            root_counts[sig_code] = root_counts.get(sig_code, 0) + 1

    tmp_index = 0

    def _next_tmp() -> str:
        nonlocal tmp_index
        while True:
            name = "_tmp{}_".format(tmp_index)
            tmp_index += 1
            if name not in used_names:
                return name

    active_bindings: Dict[str, str] = {}

    def _bind_scope(scope: GuardScope) -> None:
        eager_candidates: List[str] = []
        if scope is root and signature_codes is not None:
            eager_candidates.extend(signature_codes)
        for record in scope.reducers:
            eager, _, row_eager, _ = usage_by_record[id(record)]
            for code, is_eager in zip(record.value_codes, eager):
                if is_eager:
                    eager_candidates.append(code)
            if row_eager:
                eager_candidates.append(record.row_code)
        for _, guard_expr in scope.children:
            eager_candidates.append(guard_expr)

        scope_counts = subtree_counts[id(scope)]
        local_temps: List[Tuple[str, str]] = []
        for expr in eager_candidates:
            if (
                expr in active_bindings
                or expr in non_shareable
                or expr.isidentifier()
            ):
                continue
            if scope_counts.get(expr, 0) >= 2:
                tmp_name = _next_tmp()
                local_temps.append((tmp_name, expr))
                active_bindings[expr] = tmp_name

        if local_temps:
            plan.temps[id(scope)] = local_temps
        if scope is root and signature_codes is not None:
            plan.signature_codes = [
                active_bindings.get(code, code) for code in signature_codes
            ]
        for child in scope.children.values():
            _bind_scope(child)
        for _, expr in local_temps:
            del active_bindings[expr]

    _bind_scope(root)
    return plan
