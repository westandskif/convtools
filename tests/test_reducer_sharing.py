import ast
import functools
import json
import sys
from datetime import timedelta
from decimal import Decimal
from fractions import Fraction

import pytest

from convtools import conversion as c
from convtools._base import BaseConversion, ConversionException, Namespace
from convtools._columns import ColumnScope
from convtools._reducer_sharing import is_pure_projection, is_pure_where
from convtools._reducers import (
    ListSortedOnceWrapper,
    SingleExpressionReducer,
    SumReducer,
)


class _CountingDict(dict):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.n = 0

    def __getitem__(self, key):
        self.n += 1
        return super().__getitem__(key)


def _get_func_ast(converter, prefix):
    storage = converter.__globals__["__convtools__code_storage"]
    for piece in storage.key_to_code_piece.values():
        src = "".join(piece.code_parts).lstrip()
        if src.startswith(f"def {prefix}"):
            tree = ast.parse(src)
            return tree.body[0]
    raise AssertionError(f"function starting with {prefix!r} not found")


def _count_agg_slots(converter, prefix):
    """Count distinct accumulator slots in generated group_by/aggregate."""
    if prefix == "group_by":
        for name, obj in converter.__globals__.items():
            if name.startswith("AggData") and isinstance(obj, type):
                return len(obj.__slots__)
        return 0
    fn = _get_func_ast(converter, "aggregate")
    if fn.body and isinstance(fn.body[0], ast.Assign):
        if (
            isinstance(fn.body[0].value, ast.Name)
            and fn.body[0].value.id == "_none"
        ):
            return len(fn.body[0].targets)
    return 0


def test_pure_projection_and_where_allowlist():
    # Pure projections
    assert is_pure_projection(c.this)
    assert is_pure_projection(c.item())
    assert is_pure_projection(Namespace(c.item("a"), {}))
    assert is_pure_projection(c.item("a", default=0))
    assert is_pure_projection(c.item("a", default=c.input_arg("d")))
    assert is_pure_projection(c.attr("a", default=c.input_arg("d")))
    assert is_pure_projection(c.item("a").attr("b").item(0))

    assert not is_pure_projection(c.item(c.input_arg("k")))
    assert not is_pure_projection(c.item(slice(1)))
    assert not is_pure_projection(c.item("a", default=c.call_func(list)))
    assert not is_pure_projection(c.call_func(list, c.this))
    assert not is_pure_projection(ColumnScope(c.item("a"), {}))
    assert not is_pure_projection(c.item("a").add_label("lbl"))

    # Pure where predicates
    assert is_pure_where(c.item("status") == "paid")
    assert is_pure_where(c.item("x") != 0)
    assert is_pure_where((c.item("x") > 0) & (c.item("y") <= Decimal("10.5")))
    assert is_pure_where(
        (c.item("x") < Fraction(1, 2)) | (c.item("z") >= c.input_arg("lo"))
    )
    assert is_pure_where(c.item("x").is_(None))
    assert is_pure_where(c.item("x").is_not(None))
    assert is_pure_where(~c.item("deleted"))
    assert is_pure_where(c.not_(c.item("deleted")))
    assert is_pure_where(c.and_(default=True))
    assert is_pure_where(c.item("status").in_(("paid", "settled")))
    assert is_pure_where(c.item("status").in_({"paid", "settled"}))
    assert is_pure_where(c.item("status").in_(["paid", "settled"]))
    assert is_pure_where(c.item("status").not_in(c.naive(frozenset(("x",)))))
    assert is_pure_where(c.item("tag").in_(c.naive("abc")))
    assert is_pure_where(c.item("b").in_(c.naive(b"abc")))

    # Excluded from pure where
    assert not is_pure_where(c.call_func(bool, c.item("x")))
    assert not is_pure_where(c.item(c.input_arg("k")) == 1)
    assert not is_pure_where(c.item("status").in_(c.input_arg("allowed")))
    assert not is_pure_where(c.item("status").in_(c.naive(["paid"])))
    assert not is_pure_where(c.item("status").in_(c.naive({"paid"})))
    assert not is_pure_where(c.item("status").in_(c.naive(("paid", []))))
    assert not is_pure_where(c.item("status").in_({"a": 1}))
    assert not is_pure_where(c.item("status").in_((c.item("other"),)))
    assert not is_pure_where(c("c").in_(c.this))
    assert not is_pure_where((c.item("x") == 1).add_label("lbl"))
    assert not is_pure_where(c.naive(object()))
    assert not is_pure_where(c.inline_expr("{0} + {1}").pass_args(c.this, 1))


def test_adjacent_pure_projection_sharing_and_explicit_iter_pipe():
    R = c.ReduceFuncs
    # Adjacent built-in reducers on the same pure projection read row["x"]
    # once per row, strictly in declaration order.
    data = [_CountingDict({"x": i}) for i in range(4)]
    spec = c.aggregate(
        {
            "s": R.Sum(c.item("x")),
            "avg": R.Average(c.item("x")),
            "min": R.Min(c.item("x")),
            "m": R.Max(c.item("x")),
        }
    )
    assert spec.execute(data) == {"s": 6, "avg": 1.5, "min": 0, "m": 3}
    assert all(row.n == 1 for row in data)

    # Interleaving a different projection preserves order without hoisting
    # across the intervening reducer.
    interleaved = [_CountingDict({"x": i, "y": i * 2}) for i in range(3)]
    assert c.aggregate(
        {
            "s": R.Sum(c.item("x")),
            "y": R.Sum(c.item("y")),
            "m": R.Max(c.item("x")),
        }
    ).execute(interleaved) == {"s": 3, "y": 6, "m": 2}
    assert all(row.n == 3 for row in interleaved)

    # Arbitrary calls stay independent; explicit iter().pipe() shares.
    calls = []

    def f(x):
        calls.append(x)
        return x

    rows = [{"x": i} for i in range(4)]
    assert c.aggregate(
        {
            "s": R.Sum(c.call_func(f, c.item("x"))),
            "m": R.Max(c.call_func(f, c.item("x"))),
        }
    ).execute(rows) == {"s": 6, "m": 3}
    assert len(calls) == 2 * len(rows)

    calls.clear()
    assert c.iter(c.call_func(f, c.item("x"))).pipe(
        c.aggregate({"s": R.Sum(c.this), "m": R.Max(c.this)})
    ).execute(rows) == {"s": 6, "m": 3}
    assert calls == [0, 1, 2, 3]


def test_pure_where_coalescing_and_structural_dedup(monkeypatch):
    R = c.ReduceFuncs

    # 1. 4 paid metrics grouped by merchant: 1 top-level `if` in loop,
    # Count shared with Average (4 slots: Sum, Count, Avg-sum, Max), and
    # cents read once per paid row (0 times for non-paid rows).
    paid = c.item("status") == "paid"
    gb_spec = c.group_by(c.item("merchant")).aggregate(
        {
            "merchant": c.item("merchant"),
            "sum": R.Sum(c.item("cents"), where=paid),
            "count": R.Count(c.item("cents"), where=paid),
            "avg": R.Average(c.item("cents"), where=paid),
            "max": R.Max(c.item("cents"), where=paid),
        }
    )
    gb_conv = gb_spec.gen_converter()
    assert _count_agg_slots(gb_conv, "group_by") == 4
    gb_fn = _get_func_ast(gb_conv, "group_by")
    loop = next(n for n in gb_fn.body if isinstance(n, ast.For))
    top_ifs = [n for n in loop.body if isinstance(n, ast.If)]
    assert len(top_ifs) == 1

    rows = [
        _CountingDict({"merchant": "a", "status": "paid", "cents": 100}),
        _CountingDict({"merchant": "a", "status": "refund", "cents": 999}),
        _CountingDict({"merchant": "a", "status": "paid", "cents": 300}),
        _CountingDict({"merchant": "a", "status": "paid", "cents": None}),
    ]
    assert gb_conv(rows) == [
        {"merchant": "a", "sum": 400, "count": 2, "avg": 200.0, "max": 300}
    ]
    # merchant + status + 1 shared cents lookup for paid rows; merchant + status for refund
    assert [row.n for row in rows] == [3, 2, 3, 3]

    # 2. 5 filtered Percentiles share 1 accumulator slot and sort 1 list.
    sort_calls = 0
    orig_get = ListSortedOnceWrapper.get

    def counting_get(self):
        nonlocal sort_calls
        if not self.sorted:
            sort_calls += 1
        return orig_get(self)

    monkeypatch.setattr(ListSortedOnceWrapper, "get", counting_get)
    ok = c.item("status") == "ok"
    pct_spec = c.aggregate(
        tuple(
            R.Percentile(p, c.item("x"), where=ok)
            for p in (10, 25, 50, 75, 90)
        )
    )
    pct_conv = pct_spec.gen_converter()
    assert _count_agg_slots(pct_conv, "aggregate") == 1
    assert pct_conv(
        [{"status": "ok", "x": i} for i in range(5)]
        + [{"status": "bad", "x": 100}]
    ) == (0.4, 1.0, 2.0, 3.0, 3.6)
    assert sort_calls == 1

    # 3. Average(x, where=x) looks up x once per row.
    counting_rows = [
        _CountingDict({"x": 2}),
        _CountingDict({"x": 0}),
        _CountingDict({"x": None}),
        _CountingDict({"x": 4}),
    ]
    assert (
        c.aggregate(R.Average(c.item("x"), where=c.item("x"))).execute(
            counting_rows
        )
        == 3.0
    )
    assert [row.n for row in counting_rows] == [1, 1, 1, 1]

    # 4. Non-pure where= neither coalesces nor structurally deduplicates.
    where_calls = []

    def check(x):
        where_calls.append(x)
        return x > 0

    pred = c.call_func(check, c.item("x"))
    sep_sum_conv = c.aggregate(
        (R.Sum(c.item("x"), where=pred), R.Sum(c.item("x"), where=pred))
    ).gen_converter()
    assert _count_agg_slots(sep_sum_conv, "aggregate") == 2
    assert sep_sum_conv([{"x": -1}, {"x": 2}, {"x": 3}]) == (5, 5)
    assert where_calls == [-1, -1, 2, 2, 3, 3]

    # in_(c.input_arg(...)) is non-pure -> does not structurally dedup.
    in_arg_where = c.item("status").in_(c.input_arg("allowed"))
    in_arg_conv = c.aggregate(
        (
            R.Sum(c.item("x"), where=in_arg_where),
            R.Sum(c.item("x"), where=in_arg_where),
        )
    ).gen_converter()
    assert _count_agg_slots(in_arg_conv, "aggregate") == 2
    assert in_arg_conv([{"status": "a", "x": 3}], allowed={"a"}) == (3, 3)


def test_strict_user_written_execution_order():
    R = c.ReduceFuncs

    # Guarded reducer written first runs before unguarded reducer written second.
    with pytest.raises(KeyError, match="missing_first"):
        c.aggregate(
            {
                "first": R.Sum(c.item("missing_first"), where=c.item("x") > 0),
                "second": R.Sum(c.item("missing_second")),
            }
        ).execute([{"x": 1}])

    # Unguarded reducer written first runs before guarded reducer written second.
    with pytest.raises(KeyError, match="missing_first"):
        c.aggregate(
            {
                "first": R.Sum(c.item("missing_first")),
                "second": R.Sum(
                    c.item("missing_second"), where=c.item("x") > 0
                ),
            }
        ).execute([{"x": 1}])

    # Piped guarded reducer written first runs before piped unguarded reducer.
    with pytest.raises(KeyError, match="guarded"):
        c.aggregate(
            {
                "guarded": c.item("guarded")
                .pipe(c.list_comp(c.this))
                .pipe(R.Last(c.item(0), where=c.this)),
                "unguarded": c.item("unguarded")
                .pipe(c.list_comp(c.this))
                .pipe(R.DictSum(c.item(0), c.item(1))),
            }
        ).execute([{}])

    # Interleaved identical pure where= guards do NOT reorder.
    events = []

    def rec(tag):
        def _fn(x):
            events.append(tag)
            return x

        return _fn

    paid = c.item("status") == "paid"
    spec = c.aggregate(
        {
            "a": R.Sum(c.call_func(rec("a"), c.item("x")), where=paid),
            "b": R.Sum(c.call_func(rec("b"), c.item("x"))),
            "c": R.Sum(c.call_func(rec("c"), c.item("x")), where=paid),
        }
    )
    assert spec.execute([{"status": "paid", "x": 1}]) == {
        "a": 1,
        "b": 1,
        "c": 1,
    }
    assert events == ["a", "b", "c"]


def test_init_only_and_first_n_laziness():
    R = c.ReduceFuncs

    # 1. Grouped piped First with json.loads over 1,000 rows in 2 groups calls
    # json.loads exactly 2 times (and never crashes on later raw=None rows).
    load_calls = 0

    def tracked_loads(s):
        nonlocal load_calls
        load_calls += 1
        return json.loads(s)

    rows = [
        {
            "g": i % 2,
            "raw": json.dumps({"x": i}) if i < 2 else None,
        }
        for i in range(1000)
    ]
    res = (
        c.group_by(c.item("g"))
        .aggregate(
            {
                "g": c.item("g"),
                "first_x": c.call_func(tracked_loads, c.item("raw")).pipe(
                    R.First(c.item("x"))
                ),
            }
        )
        .execute(rows)
    )
    assert res == [{"g": 0, "first_x": 0}, {"g": 1, "first_x": 1}]
    assert load_calls == 2

    # 2. First(v, where=v) stops calling next(values) after first truthy value.
    it = iter([0, "", 7, 99, 100])
    v_next = c.call_func(next, c.input_arg("it"))
    assert (
        c.aggregate(R.First(v_next, where=v_next)).execute(range(5), it=it)
        == 7
    )
    assert list(it) == [99, 100]

    # 3. First is NOT coalesced into a preceding pure-where block, so its
    # where= does not run after initialization.
    counting = [_CountingDict({"ok": True, "x": i}) for i in range(5)]
    res = (
        c.group_by(c.naive(1))
        .aggregate(
            {
                "s": R.Sum(c.item("x"), where=c.item("ok")),
                "f": R.First(c.item("x"), where=c.item("ok")),
            }
        )
        .execute(counting)
    )
    assert res == [{"s": 10, "f": 0}]
    # Row 0: Sum checks ok + reads x (2), First checks ok + reads x (2) => 4.
    # Rows 1..4: Sum checks ok + reads x (2), First skips completely => 2.
    assert [row.n for row in counting] == [4, 2, 2, 2, 2]

    # 4. First, FirstN, DictFirst, DictFirstN evaluate values lazily.
    calls = []

    def f(x):
        calls.append(x)
        return x

    data = [
        {"g": 1, "k": "a", "x": 10},
        {"g": 1, "k": "a", "x": 11},
        {"g": 1, "k": "b", "x": 12},
        {"g": 2, "k": "a", "x": 20},
        {"g": 2, "k": "a", "x": 21},
    ]
    assert c.group_by(c.item("g")).aggregate(
        {
            "g": c.item("g"),
            "first": R.First(c.call_func(f, c.item("x"))),
            "first_n": R.FirstN(1, c.call_func(f, c.item("x"))),
            "sum": R.Sum(c.item("x")),
        }
    ).execute(data) == [
        {"g": 1, "first": 10, "first_n": [10], "sum": 33},
        {"g": 2, "first": 20, "first_n": [20], "sum": 41},
    ]
    assert calls == [10, 10, 20, 20]

    calls.clear()
    assert c.group_by(c.item("g")).aggregate(
        {
            "g": c.item("g"),
            "d": R.DictFirst(c.item("k"), c.call_func(f, c.item("x"))),
            "dn": R.DictFirstN(1, c.item("k"), c.call_func(f, c.item("x"))),
        }
    ).execute(data) == [
        {"g": 1, "d": {"a": 10, "b": 12}, "dn": {"a": [10], "b": [12]}},
        {"g": 2, "d": {"a": 20}, "dn": {"a": [20]}},
    ]
    assert calls == [10, 10, 12, 12, 20, 20]


def test_unified_lazy_pipe_scope():
    R = c.ReduceFuncs

    # 1. Disabled input-independent where= (plain InputArg and comprehension
    # over InputArg) skips piped producer completely.
    loads_calls = 0

    def tracked_loads(s):
        nonlocal loads_calls
        loads_calls += 1
        return json.loads(s)

    spec_disabled = c.aggregate(
        c.call_func(tracked_loads, c.this).pipe(
            R.Sum(c.item("x"), where=c.input_arg("enabled"))
        )
    )
    assert spec_disabled.execute(["NOT_JSON"], enabled=False) == 0
    assert loads_calls == 0
    assert spec_disabled.execute(['{"x": 7}'], enabled=True) == 7
    assert loads_calls == 1

    loads_calls = 0
    rules_guard = c.call_func(
        any, c.input_arg("rules").iter(c.item("enabled"))
    )
    spec_comp_where = c.aggregate(
        c.call_func(tracked_loads, c.this).pipe(
            R.Sum(c.item("x"), where=rules_guard)
        )
    )
    assert spec_comp_where.execute(["NOT_JSON"], rules=[]) == 0
    assert loads_calls == 0
    assert (
        spec_comp_where.execute(['{"x": 7}'], rules=[{"enabled": True}]) == 7
    )
    assert loads_calls == 1

    loads_calls = 0
    assert (
        c.aggregate(
            c.call_func(tracked_loads, c.this).pipe(R.Count(where=rules_guard))
        ).execute(["NOT_JSON"], rules=[{"enabled": True}])
        == 1
    )
    assert loads_calls == 0

    # 2. Multi-reducer pipe evaluates producer once per row on one-shot iterators.
    sum_calls = 0

    def tracked_sum(it):
        nonlocal sum_calls
        sum_calls += 1
        return sum(it)

    assert c.aggregate(
        c.call_func(tracked_sum, c.this).pipe((R.Sum(c.this), R.Max(c.this)))
    ).execute([iter([1, 2]), iter([3, 4])]) == (10, 7)
    assert sum_calls == 2

    # 3. Multi-reducer pipe with First + disabled where= evaluates producer
    # only on rows where at least one consumer executes.
    loads_calls = 0
    spec_multi_lazy = c.aggregate(
        c.call_func(tracked_loads, c.this).pipe(
            {
                "first": R.First(c.item("x")),
                "sum": R.Sum(c.item("x"), where=c.input_arg("enabled")),
            }
        )
    )
    assert spec_multi_lazy.execute(
        ['{"x": 5}', "NOT_JSON", "ALSO_NOT_JSON"], enabled=False
    ) == {"first": 5, "sum": 0}
    assert loads_calls == 1

    loads_calls = 0
    assert spec_multi_lazy.execute(
        ['{"x": 5}', '{"x": 10}'], enabled=True
    ) == {"first": 5, "sum": 15}
    assert loads_calls == 2

    # 4. In c.aggregate Loop 2, a pipe shared only with First only has 1
    # remaining consumer (Sum), so it continues running once per row with
    # zero extra producer calls when enabled=True or enabled=False.
    loads_calls = 0
    assert spec_multi_lazy.execute(
        ['{"x": 5}', '{"x": 10}', '{"x": 15}'], enabled=True
    ) == {"first": 5, "sum": 30}
    assert loads_calls == 3

    # 5. Reused piped reducer (including comprehension-based pipes) deduplicates
    # even after arithmetic/item/comparison, while distinct ColumnScope mappings
    # stay isolated.
    sum_calls = 0
    total = c.call_func(tracked_sum, c.this).pipe(R.Sum(c.this))
    assert c.aggregate((total, total * 2)).execute(
        [iter([1, 2]), iter([3, 4])]
    ) == (10, 20)
    assert sum_calls == 2

    p_comp = c.list_comp(c.this).pipe(
        (R.Sum(c.this.len()), R.Max(c.this.len()))
    )
    assert c.aggregate((p_comp.item(0), p_comp.item(1))).execute(
        [iter([10, 20]), iter([30])]
    ) == (3, 2)

    # Reused piped reducer whose own operand is a comprehension deduplicates
    # its slot without exhausting its memoized iterator (Sum & Average).
    p_iter_sum = c.call_func(iter, c.this).pipe(
        R.Sum(c.list_comp(c.this).len())
    )
    assert c.aggregate((p_iter_sum, p_iter_sum * 2)).execute(
        [[1, 2], [3]]
    ) == (
        3,
        6,
    )
    p_iter_avg = c.call_func(iter, c.this).pipe(
        R.Average(c.list_comp(c.this).len())
    )
    assert c.aggregate((p_iter_avg, p_iter_avg * 2)).execute(
        [[1, 2], [3]]
    ) == (
        1.5,
        3.0,
    )

    p_col = c.col("xs").pipe(R.Sum(c.this))
    assert c.aggregate(
        (
            ColumnScope(p_col, {(None, "xs"): "a"}),
            ColumnScope(p_col, {(None, "xs"): "b"}),
        )
    ).execute([{"a": 1, "b": 10}, {"a": 2, "b": 20}]) == (3, 30)

    r_col_comp = R.Sum(c.col("x").pipe(c.list_comp(c.this)).len())
    assert c.aggregate(
        (
            ColumnScope(r_col_comp, {(None, "x"): "a"}),
            ColumnScope(r_col_comp, {(None, "x"): "b"}),
        )
    ).execute([{"a": [1, 2], "b": [9]}]) == (2, 1)

    sum_calls = 0
    gb_total = c.call_func(tracked_sum, c.this).pipe(R.Sum(c.this))
    res_sorted = (
        c.group_by(c.this)
        .aggregate(
            {
                "total": gb_total,
                "sorted": c.this.sort(reverse=gb_total > 10),
            }
        )
        .execute([(1, 3, 2), (1, 3, 2)])
    )
    assert res_sorted == [{"total": 12, "sorted": [3, 2, 1]}]
    assert sum_calls == 2

    # 6. Branched non-reducer prefix stays independent across sibling reducers.
    p = c.item("xs").pipe(iter)
    first_it, last_it = c.aggregate(
        (p.pipe(R.First(c.this)), p.pipe(R.Last(c.this)))
    ).execute([{"xs": [1, 2]}])
    assert list(first_it) == [1, 2]
    assert list(last_it) == [1, 2]

    # 7. Nested pipes (with dependent inner stage, constant inner stage, and
    # trivial inner stage).
    outer_calls = 0
    inner_calls = 0

    def outer_fn(it):
        nonlocal outer_calls
        outer_calls += 1
        return list(it)

    def inner_fn(lst):
        nonlocal inner_calls
        inner_calls += 1
        return sum(lst)

    nested_res = c.aggregate(
        c.call_func(outer_fn, c.this).pipe(
            {
                "len_sum": R.Sum(c.this.len()),
                "total_max": c.call_func(inner_fn, c.this).pipe(R.Max(c.this)),
                "const": c.naive(10).pipe(R.Sum(c.this)),
                "same": c.this.pipe(R.First(c.item(0))),
            }
        )
    ).execute([iter([1, 2]), iter([3, 4, 5])])
    assert nested_res == {
        "len_sum": 5,
        "total_max": 12,
        "const": 20,
        "same": 1,
    }
    assert outer_calls == 2
    assert inner_calls == 2

    # Nested independent comprehension stage does not trigger outer pipe producer.
    loads_calls = 0
    assert c.aggregate(
        c.call_func(tracked_loads, c.this).pipe(
            (
                R.Sum(c.item("x"), where=c.input_arg("enabled")),
                rules_guard.pipe(R.Last(c.this)),
            )
        )
    ).execute(["NOT_JSON"], enabled=False, rules=[]) == (0, False)
    assert loads_calls == 0


def test_single_reducer_piped_producer_binding():
    R = c.ReduceFuncs

    assert c.aggregate(c.list_comp(c.this).pipe(R.MaxRow(c.item(0)))).execute(
        [iter([2, 3]), iter([1, 4])]
    ) == [2, 3]
    assert c.aggregate(
        c.list_comp(c.this).pipe(R.MaxRow(c.item(0) + 1))
    ).execute([iter([2, 3]), iter([1, 4])]) == [2, 3]
    assert c.aggregate(
        c.list_comp(c.this).pipe(R.MaxRow(c.item(0), where=c.item(1)))
    ).execute([iter([9, 0]), iter([2, 1]), iter([1, 1])]) == [2, 1]
    assert c.aggregate(
        c.list_comp(c.this).pipe(R.MaxRow(1, where=c.this))
    ).execute([iter([]), iter([1, 2])]) == [1, 2]
    assert c.aggregate(c.list_comp(c.this).pipe(R.MaxRow(c.this))).execute(
        [iter([1]), iter([3]), iter([2])]
    ) == [3]
    assert (
        c.aggregate(
            c.list_comp(c.this).pipe(R.Last(c.item(0), where=c.this))
        ).execute([iter([1, 2]), iter([])])
        == 1
    )
    assert (
        c.aggregate(
            c.list_comp(c.this).pipe(
                R.Last(c.item(0, default=-1), where=c.this.not_())
            )
        ).execute([iter([1]), iter([])])
        == -1
    )
    assert c.aggregate(
        c.list_comp(c.this).pipe(R.DictSum(c.item(0), c.item(1)))
    ).execute([iter(["a", 2]), iter(["a", 3]), iter(["b", 5])]) == {
        "a": 5,
        "b": 5,
    }
    assert (
        c.aggregate(
            c.list_comp(c.this).pipe(R.Average(c.item(0), c.item(1)))
        ).execute([iter([10, 1]), iter([20, 3])])
        == 17.5
    )
    assert (
        c.aggregate(c.list_comp(c.this).pipe(R.Average(c.item(0)))).execute(
            [iter([2, 9]), iter([4, 9])]
        )
        == 3.0
    )
    assert (
        c.aggregate(
            c.list_comp(c.this).pipe(R.Average(c.item(0) + c.item(1)))
        ).execute([iter([1, 2]), iter([3, 4])])
        == 5.0
    )
    assert (
        c.aggregate(
            c.list_comp(c.this).pipe(R.Average(c.item(0), where=c.item(1)))
        ).execute([iter([10, 0]), iter([2, 1]), iter([4, 1])])
        == 3.0
    )
    assert (
        c.aggregate(
            c.list_comp(c.this).pipe(
                R.Average(c.item(0) + c.item(1), where=c.input_arg("flag"))
            )
        ).execute([iter([1, 2]), iter([3, 4])], flag=True)
        == 5.0
    )
    assert (
        c.aggregate(
            c.list_comp(c.this).pipe(
                R.Average(c.item(0) + c.item(1), where=c.input_arg("flag"))
            )
        ).execute([iter([1, 2])], flag=False)
        is None
    )
    assert (
        c.aggregate(
            c.list_comp(c.this).pipe(R.Sum(c.item(0), initial=c.item(1)))
        ).execute([iter([2, 10]), iter([3, 99])])
        == 15
    )

    # Chained 2-stage and 3-stage intermediate pipes evaluate producer once.
    assert (
        c.aggregate(
            c.call_func(sum, c.this).pipe(c.this + c.this).pipe(R.Last(c.this))
        ).execute([iter([1, 2]), iter([3, 4])])
        == 14
    )
    assert (
        c.aggregate(
            c.list_comp(c.this)
            .pipe(c.item(0))
            .pipe(c.this + c.this)
            .pipe(R.Last(c.this))
        ).execute([iter([5, 6])])
        == 10
    )
    assert (
        c.aggregate(
            c.call_func(sum, c.this)
            .pipe(c.this + c.this)
            .pipe(c.this * c.this)
            .pipe(R.Last(c.this))
        ).execute([iter([1, 2])])
        == 36
    )

    # ColumnScope reuse of the same piped Average with two mappings.
    piped_avg = R.Average(c.col("x") + c.col("y"))
    assert c.aggregate(
        (
            ColumnScope(
                c.list_comp(c.this).pipe(piped_avg),
                {(None, "x"): 0, (None, "y"): 1},
            ),
            ColumnScope(
                c.list_comp(c.this).pipe(piped_avg),
                {(None, "x"): 1, (None, "y"): 2},
            ),
        )
    ).execute([[1, 2, 3], [4, 5, 6]]) == (6.0, 8.0)

    # Conditional keys, IfMultiple, %(row)s, string-literal keys, lambda params.
    assert c.aggregate(
        c.list_comp(c.this).pipe(
            R.MaxRow(c.if_(c.input_arg("enabled"), c.item(0), None))
        )
    ).execute([iter([1, 2])], enabled=True) == [1, 2]

    assert (
        c.aggregate(
            c.list_comp(c.this).pipe(
                R.Last(
                    c.if_multiple((c.input_arg("flag"), 1), else_=0)
                    + c.this.len()
                )
            )
        ).execute([iter([1, 2])], flag=True)
        == 3
    )

    class _RowUsingReducer(SingleExpressionReducer):
        default = c.naive(0)
        internals_are_public = False
        works_with_not_none_only = (False,)
        prepare_first_lines = ("%(result)s = %(value0)s + %(row)s[0]",)
        reduce_lines = ("%(result)s = %(result)s + %(value0)s + %(row)s[0]",)

    assert (
        c.aggregate(
            c.list_comp(c.this).pipe(_RowUsingReducer(c.item(1)))
        ).execute([iter([10, 5]), iter([20, 7])])
        == 42
    )

    assert (
        c.aggregate(
            c.list_comp(c.this).pipe(
                R.Last(c.item(0, "_pipe0_"), where=c.this)
            )
        ).execute([[{"_pipe0_": 55}]])
        == 55
    )

    assert (
        c.aggregate(
            c.list_comp(c.this).pipe(
                R.Last(
                    c.inline_expr(
                        "(lambda _pipe0_: _pipe0_[0] + {0})([10])"
                    ).pass_args(c.item(0)),
                    where=c.this,
                )
            )
        ).execute([[2]])
        == 12
    )

    # Piped c.item("a").pipe(R.MaxRow(c.this)) evaluates lookup once per row.
    rows = [
        _CountingDict({"a": 1}),
        _CountingDict({"a": 3}),
        _CountingDict({"a": 2}),
    ]
    assert c.aggregate(c.item("a").pipe(R.MaxRow(c.this))).execute(rows) == 3
    assert [row.n for row in rows] == [1, 1, 1]


def test_same_object_two_operand_and_where_sharing():
    R = c.ReduceFuncs
    not_none = BaseConversion.OutputHints.NOT_NONE

    # 1. Built-in numeric 2-operand reducers share expr_1 is expr_0 (both
    # NOT_NONE-hinted sum and unhinted callable).
    def plain_sum(it):
        return sum(it)

    for fn_expr in (
        c.call_func(sum, c.this),
        c.call_func(sum, c.this).add_hint(not_none),
        c.call_func(plain_sum, c.this),
    ):
        assert c.aggregate(R.Average(fn_expr, weight=fn_expr)).execute(
            [iter([1, 2]), iter([3, 4])]
        ) == pytest.approx(5.8)
        assert c.aggregate(R.Covariance(fn_expr, fn_expr)).execute(
            [iter([1, 2]), iter([3, 4])]
        ) == pytest.approx(8.0)
        assert c.aggregate(R.Correlation(fn_expr, fn_expr)).execute(
            [iter([1, 2]), iter([3, 4])]
        ) == pytest.approx(1.0)
        assert c.aggregate(
            R.Average(fn_expr, weight=fn_expr, where=fn_expr)
        ).execute([iter([]), iter([1, 2]), iter([3, 4])]) == pytest.approx(5.8)

    # 2. DictCount(v, v) shares active key with guard-only value.
    next_v = c.call_func(next, c.input_arg("it"))
    assert c.aggregate(R.DictCount(next_v, next_v)).execute(
        [None, None], it=iter([7, None])
    ) == {7: 1}
    comp_v = c.tuple_comp(c.this)
    assert c.aggregate(R.DictCount(comp_v, comp_v)).execute(
        [iter([1, 2]), iter([1, 2])]
    ) == {(1, 2): 2}

    # 3. Dict* active operands and custom c.reduce keep expr_1 is expr_0
    # independent.
    it_v = c.call_func(iter, c.this)
    d = c.aggregate(R.Dict(it_v, it_v)).execute([[1, 2]])
    assert len(d) == 1
    k, val = next(iter(d.items()))
    assert list(k) == [1, 2] and list(val) == [1, 2]

    next_row = c.call_func(next, c.this)
    assert c.aggregate(R.DictSum(next_row, next_row)).execute(
        [iter(["a", 3]), iter(["a", 4])]
    ) == {"a": 7}

    assert (
        c.aggregate(
            c.reduce(
                lambda acc, a, b: acc + sum(a) + sum(b),
                it_v,
                it_v,
                initial=0,
            )
        ).execute([[1, 2]])
        == 6
    )

    # 4. expression is self.where shares across Count, Last, Average, Sum.
    calls = []

    def track_sum(x):
        calls.append(x)
        return sum(x)

    v_cnt = c.list(c.call_func(track_sum, c.this))
    assert (
        c.aggregate(R.Count(v_cnt, where=v_cnt)).execute(
            [iter([1]), iter([2])]
        )
        == 2
    )
    assert len(calls) == 2

    v_list = c.list_comp(c.this)
    assert c.aggregate(R.Last(v_list, where=v_list)).execute(
        [iter([1, 2]), iter([])]
    ) == [1, 2]

    v_sum = c.call_func(sum, c.list_comp(c.this))
    assert (
        c.aggregate(R.Average(v_sum, where=v_sum)).execute(
            [iter([1, 2]), iter([]), iter([3, 4])]
        )
        == 5.0
    )

    # 5. Exact-object where precedence when value and weight have equal code,
    # and distinct non-projection where/value expressions stay independent.
    value = c.call_func(next, c.this)
    weight = c.call_func(next, c.this)
    assert (
        c.aggregate(R.Average(value, weight=weight, where=weight)).execute(
            [iter([2, 10])]
        )
        == 10.0
    )

    v_shared = c.call_func(next, c.this)
    assert (
        c.aggregate(R.Sum(v_shared, where=v_shared)).execute([iter([10])])
        == 10
    )
    assert (
        c.aggregate(
            R.Sum(c.call_func(next, c.this), where=c.call_func(next, c.this))
        ).execute([iter([True, 10])])
        == 10
    )
    assert c.aggregate(
        R.Array(c.call_func(next, c.this), where=c.call_func(next, c.this))
    ).execute([iter([True, 10])]) == [10]
    assert (
        c.aggregate(
            c.reduce(
                c.inline_expr("{0} + {1}"),
                c.call_func(next, c.this),
                initial=0,
                where=c.call_func(next, c.this),
            )
        ).execute([iter([True, 10])])
        == 10
    )

    # 6. WeightedAverage preserves left-to-right operand evaluation order even
    # when both value and weight carry NOT_NONE hints.
    v_nn = c.call_func(int, c.call_func(next, c.this)).add_hint(not_none)
    w_nn = c.call_func(int, c.call_func(next, c.this)).add_hint(not_none)
    assert (
        c.aggregate(R.Average(v_nn, weight=w_nn)).execute([iter([10, 2])])
        == 10.0
    )
    assert (
        c.aggregate(R.Average(v_nn, weight=w_nn)).execute(
            [iter([10, 2]), iter([20, 6])]
        )
        == 17.5
    )


def test_bare_array_and_dictlast_match_tuple_wrapped_and_key_first_dict_order(
    monkeypatch,
):
    R = c.ReduceFuncs

    # 1. Bare Array(v, where=v) and DictLast(v, w, where=v) match tuple-wrapped.
    v_next = c.call_func(next, c.this)
    assert c.aggregate(R.Array(v_next, where=v_next)).execute(
        [iter([0]), iter([1]), iter([2])]
    ) == [1, 2]
    assert c.aggregate((R.Array(v_next, where=v_next),)).execute(
        [iter([0]), iter([1]), iter([2])]
    ) == ([1, 2],)

    rows = [
        _CountingDict({"x": 0}),
        _CountingDict({"x": 3}),
        _CountingDict({"x": 4}),
    ]
    x_proj = c.item("x")
    assert c.aggregate(R.Array(x_proj, where=x_proj)).execute(rows) == [3, 4]
    assert [r.n for r in rows] == [1, 1, 1]

    v_k = c.call_func(next, c.this)
    v_v = c.call_func(next, c.this)
    assert c.aggregate(R.DictLast(v_k, v_v, where=v_k)).execute(
        [iter([0, 99]), iter([1, 10]), iter([2, 20])]
    ) == {1: 10, 2: 20}
    assert c.aggregate((R.DictLast(v_k, v_v, where=v_k),)).execute(
        [iter([0, 99]), iter([1, 10]), iter([2, 20])]
    ) == ({1: 10, 2: 20},)

    # 2. Key-first evaluation order across init and reduce for Dict, DictLast,
    # DictSum, and DictSumOrNone.
    v = c.call_func(next, c.this)
    assert c.aggregate(R.Dict(v, v)).execute(
        [iter([1, 10]), iter([2, 20]), iter([1, 30])]
    ) == {1: 30, 2: 20}
    assert c.aggregate(R.DictLast(v, v)).execute(
        [iter([1, 10]), iter([2, 20]), iter([1, 30])]
    ) == {1: 30, 2: 20}
    assert c.aggregate(
        R.DictLast(v, v, where=c.call_func(bool, c.this))
    ).execute([iter([1, 10]), iter([2, 20])]) == {1: 10, 2: 20}
    assert c.aggregate(R.DictSum(v, v)).execute(
        [iter(["a", 10]), iter(["b", 20]), iter(["a", 5])]
    ) == {"a": 15, "b": 20}
    assert c.aggregate(R.DictSumOrNone(v, v)).execute(
        [iter(["a", 10]), iter(["a", 5]), iter(["b", None])]
    ) == {"a": 15, "b": None}
    assert c.aggregate(
        R.DictSumOrNone(v, v.add_hint(BaseConversion.OutputHints.NOT_NONE))
    ).execute([iter(["a", 10]), iter(["a", 5])]) == {"a": 15}

    # 3. Bare DictLast falls back to Grouper on Python < 3.8 for non-pure
    # expressions (since Py 3.6-3.7 DictComp evaluates value before key).
    monkeypatch.setattr("convtools._reducers.PY_VERSION", (3, 7))
    assert R.DictLast(v, v).get_single_agg_reduction() is None
    assert (
        R.DictLast(c.item("k"), c.item("v")).get_single_agg_reduction()
        is not None
    )
    assert c.aggregate(R.DictLast(v, v)).execute(
        [iter([1, 10]), iter([2, 20])]
    ) == {1: 10, 2: 20}


def test_single_reducer_intra_binding_and_mode_kwarg():
    R = c.ReduceFuncs
    calls = []

    def f(x):
        calls.append(x)
        return x

    # Max(f(x)) evaluates f once per row (both unhinted and NOT_NONE-hinted).
    assert (
        c.aggregate(R.Max(c.call_func(f, c.this))).execute([1, 2, None, 3])
        == 3
    )
    assert calls == [1, 2, None, 3]

    calls.clear()
    assert (
        c.aggregate(
            R.Max(
                c.call_func(f, c.this).add_hint(
                    BaseConversion.OutputHints.NOT_NONE
                )
            )
        ).execute([1, 2, 3, 2])
        == 3
    )
    assert calls == [1, 2, 3, 2]

    # Pure projection Average shares Count slot (not nullable Sum) and reads
    # row["x"] once per row when standalone or adjacent.
    avg_count_conv = c.aggregate(
        {
            "avg": R.Average(c.item("x")),
            "n": R.Count(c.item("x")),
        }
    ).gen_converter()
    assert _count_agg_slots(avg_count_conv, "aggregate") == 2
    assert avg_count_conv([{"x": 1}, {"x": None}, {"x": 3}]) == {
        "avg": 2.0,
        "n": 2,
    }

    avg_standalone_rows = [
        _CountingDict({"x": 1}),
        _CountingDict({"x": None}),
        _CountingDict({"x": 3}),
    ]
    assert (
        c.aggregate(R.Average(c.item("x"))).execute(avg_standalone_rows) == 2.0
    )
    assert [row.n for row in avg_standalone_rows] == [1, 1, 1]

    # Unweighted Average(f(x)) evaluates f once per row.
    calls.clear()
    avg_fn_conv = c.aggregate(
        R.Average(c.call_func(f, c.item("x")))
    ).gen_converter()
    assert avg_fn_conv([{"x": 1}, {"x": None}, {"x": 3}]) == 2.0
    assert calls == [1, None, 3]

    # Dict reducers & WeightedAverage evaluate repeated keys/values once/row.
    rows = [
        {"k": "a", "v": 1, "w": 2},
        {"k": "a", "v": 3, "w": 4},
        {"k": "b", "v": 2, "w": 1},
    ]
    for make_reducer, expected in [
        (lambda fk, fv: R.DictSum(fk, fv), {"a": 4, "b": 2}),
        (lambda fk, fv: R.DictMax(fk, fv), {"a": 3, "b": 2}),
        (lambda fk, fv: R.DictCount(fk, fv), {"a": 2, "b": 1}),
        (lambda fk, fv: R.DictCountDistinct(fk, fv), {"a": 2, "b": 1}),
        (lambda fk, fv: R.DictSumOrNone(fk, fv), {"a": 4, "b": 2}),
        (
            lambda fk, fv: R.Average(fv, weight=fk),
            (1 * 2 + 3 * 4 + 2 * 1) / (2 + 4 + 1),
        ),
    ]:
        k_calls = []
        v_calls = []

        def track_k(x, _log=k_calls):
            _log.append(x)
            return x

        def track_v(x, _log=v_calls):
            _log.append(x)
            return x

        key_field = "w" if expected == (1 * 2 + 3 * 4 + 2 * 1) / 7 else "k"
        spec = c.aggregate(
            make_reducer(
                c.call_func(track_k, c.item(key_field)),
                c.call_func(track_v, c.item("v")),
            )
        )
        assert spec.execute(rows) == expected
        assert len(k_calls) == len(rows)
        assert len(v_calls) == len(rows)

    # Public Mode(conv=...) keyword argument compatibility.
    assert (
        c.aggregate(R.Mode(conv=c.item("x"))).execute(
            [{"x": "a"}, {"x": "b"}, {"x": "a"}]
        )
        == "a"
    )


class _OneBranchValue(SumReducer):
    reduce_lines = (
        "if %(result)s < 0:",
        "    %(result)s = %(value0)s",
        "else:",
        "    %(result)s = 0",
    )


class _DynamicReduceLines(SingleExpressionReducer):
    default = c.naive(0)
    internals_are_public = True
    works_with_not_none_only = (False,)
    prepare_first_lines = ("%(result)s = %(value0)s",)

    def __getattr__(self, name):
        if name == "reduce_lines":
            return _OneBranchValue.reduce_lines
        raise AttributeError(name)


class _Idle(SumReducer):
    reduce_lines = ("pass",)


class _MutableSumSubclass(SumReducer):
    prepare_first_lines = ("%(result)s = [%(value0)s]",)
    reduce_lines = ("%(result)s.append(%(value0)s)",)


class _CustomNotNoneReducer(SingleExpressionReducer):
    default = c.naive(0)
    internals_are_public = False
    works_with_not_none_only = (True,)
    prepare_first_lines = ("%(result)s = %(value0)s",)
    reduce_lines = ("%(result)s = %(result)s + %(value0)s",)


def test_custom_reducer_subclasses_and_inline_expr_semantics():
    R = c.ReduceFuncs

    # Subclass / instance overriding reduce_lines does not hoist branch values.
    for reducer in (
        _OneBranchValue(c.item("x")),
        _DynamicReduceLines(c.item("x")),
    ):
        spec = c.group_by(c.item("g")).aggregate(
            {
                "g": c.item("g"),
                "v": reducer,
                "f": R.First(c.item("x")),
            }
        )
        assert spec.execute([{"g": 1, "x": 1}, {"g": 1}]) == [
            {"g": 1, "v": 0, "f": 1}
        ]

    inst = SumReducer(c.item("x"))
    inst.reduce_lines = _OneBranchValue.reduce_lines
    assert c.group_by(c.item("g")).aggregate(
        {"g": c.item("g"), "v": inst, "f": R.First(c.item("x"))}
    ).execute([{"g": 1, "x": 1}, {"g": 1}]) == [{"g": 1, "v": 0, "f": 1}]

    assert c.group_by(c.item("g")).aggregate(
        {"g": c.item("g"), "v": _Idle(c.item("x"))}
    ).execute([{"g": 1, "x": 1}, {"g": 1, "x": 99}]) == [{"g": 1, "v": 1}]

    # Custom subclass with works_with_not_none_only=(True,) evaluates operand
    # once per row (bound by not_none guard).
    calls = []

    def track(x):
        calls.append(x)
        return x

    assert (
        c.aggregate(_CustomNotNoneReducer(c.call_func(track, c.this))).execute(
            [1, None, 2, 3]
        )
        == 6
    )
    assert calls == [1, None, 2, 3]

    # Mutable SumReducer subclass and bare CustomSum subclass never
    # structurally deduplicate across distinct instances.
    a, b = c.aggregate(
        (_MutableSumSubclass(c.item("x")), _MutableSumSubclass(c.item("x")))
    ).execute([{"x": 1}, {"x": 2}])
    assert a == [1, 2] and b == [1, 2] and a is not b

    class CustomSum(SumReducer):
        pass

    custom_conv = c.aggregate(
        (CustomSum(c.item("x")), CustomSum(c.item("x")))
    ).gen_converter()
    assert _count_agg_slots(custom_conv, "aggregate") == 2
    assert custom_conv([{"x": 1}, {"x": 2}]) == (3, 3)

    # InlineExpr reduce does not eagerly hoist conditional branch expressions
    # and substitutes repeated arguments conservatively like macros.
    spec = c.group_by(c.item("g")).aggregate(
        {
            "g": c.item("g"),
            "v": c.reduce(
                c.inline_expr("{0} if {0} > 0 else {1}"),
                c.item("x"),
                initial=0,
            ),
        }
    )
    assert spec.execute([{"g": 1, "x": 5}, {"g": 1}]) == [{"g": 1, "v": 5}]

    calls.clear()
    assert (
        c.aggregate(
            c.reduce(
                c.inline_expr("{0} + {1} + {1}"),
                c.call_func(track, c.this),
                initial=0,
            )
        ).execute([1, 2])
        == 6
    )
    assert calls == [1, 1, 2, 2]


def test_selective_accumulator_deduplication():
    R = c.ReduceFuncs
    not_none = BaseConversion.OutputHints.NOT_NONE

    # 1. Separately constructed mutable/non-dedup reducers never alias.
    for make_pair, data in [
        (lambda: (R.Array(c.this), R.Array(c.this)), [1, 2]),
        (lambda: (R.FirstN(2, c.this), R.FirstN(2, c.this)), [1, 2, 3]),
        (lambda: (R.ArraySorted(c.this), R.ArraySorted(c.this)), [2, 1]),
        (
            lambda: (
                R.Dict(c.item("k"), c.item("v")),
                R.Dict(c.item("k"), c.item("v")),
            ),
            [{"k": "a", "v": 1}],
        ),
        (
            lambda: (
                R.DictArray(c.item("k"), c.item("v")),
                R.DictArray(c.item("k"), c.item("v")),
            ),
            [{"k": "a", "v": 1}],
        ),
        (
            lambda: (
                R.DictSum(c.item("k"), c.item("v")),
                R.DictSum(c.item("k"), c.item("v")),
            ),
            [{"k": "a", "v": 1}],
        ),
        (
            lambda: (
                R.DictSumOrNone(c.item("k"), c.item("v")),
                R.DictSumOrNone(c.item("k"), c.item("v")),
            ),
            [{"k": "a", "v": 1}],
        ),
        (
            lambda: (R.DictCount(c.item("k")), R.DictCount(c.item("k"))),
            [{"k": "a"}],
        ),
        (
            lambda: (
                R.DictFirst(c.item("k"), c.item("v")),
                R.DictFirst(c.item("k"), c.item("v")),
            ),
            [{"k": "a", "v": 1}],
        ),
        (
            lambda: (
                R.DictLast(c.item("k"), c.item("v")),
                R.DictLast(c.item("k"), c.item("v")),
            ),
            [{"k": "a", "v": 1}],
        ),
        (
            lambda: (
                R.DictFirstN(2, c.item("k"), c.item("v")),
                R.DictFirstN(2, c.item("k"), c.item("v")),
            ),
            [{"k": "a", "v": 1}],
        ),
        (
            lambda: (
                c.reduce(
                    lambda acc, x: acc.append(x) or acc,
                    c.this,
                    initial=list,
                ),
                c.reduce(
                    lambda acc, x: acc.append(x) or acc,
                    c.this,
                    initial=list,
                ),
            ),
            [1, 2],
        ),
        (
            lambda: (
                R.Sum(c.this, initial=list),
                R.Sum(c.this, initial=list),
            ),
            [[1], [2]],
        ),
        (
            lambda: (
                R.Min(c.this, initial=list),
                R.Min(c.this, initial=list),
            ),
            [[1]],
        ),
        (
            lambda: (R.Max(c.list(c.this)), R.Max(c.list(c.this))),
            [1, 2],
        ),
    ]:
        a, b = c.aggregate(make_pair()).execute(data)
        assert a == b
        assert a is not b

    # Separately constructed First(iter(...)) and iter().pipe(MaxRow(1)) never
    # exhaust each other.
    it = c.call_func(iter, c.this)
    a, b = c.aggregate((R.First(it), R.First(it))).execute([[1, 2]])
    assert list(a) == [1, 2] and list(b) == [1, 2]

    a, b = c.aggregate((it.pipe(R.MaxRow(1)), it.pipe(R.MaxRow(1)))).execute(
        [[1, 2]]
    )
    assert list(a) == [1, 2] and list(b) == [1, 2]

    # ArraySorted(x) and Percentile(50, x) never share a slot even under NOT_NONE.
    x_nn = c.item("x").add_hint(not_none)
    sorted_pct_conv = c.aggregate(
        (R.ArraySorted(x_nn), R.Percentile(50, x_nn))
    ).gen_converter()
    assert _count_agg_slots(sorted_pct_conv, "aggregate") == 2
    assert sorted_pct_conv([{"x": 3}, {"x": 1}, {"x": 2}]) == ([1, 2, 3], 2)

    # DictCount(x) never shares a slot with Mode(x) or TopK(2, x); Mode & TopK share.
    dc_mode_conv = c.aggregate(
        (R.DictCount(x_nn), R.Mode(x_nn), R.TopK(2, x_nn))
    ).gen_converter()
    assert _count_agg_slots(dc_mode_conv, "aggregate") == 2
    assert dc_mode_conv([{"x": "a"}, {"x": "b"}, {"x": "a"}]) == (
        {"a": 2, "b": 1},
        "a",
        ["a", "b"],
    )

    # Piped MaxRow does not share row slots; unpiped MaxRow on pure projection does.
    piped_mr_conv = c.aggregate(
        (c.item("a").pipe(R.MaxRow(1)), c.item("b").pipe(R.MaxRow(1)))
    ).gen_converter()
    assert _count_agg_slots(piped_mr_conv, "aggregate") == 2
    assert piped_mr_conv([{"a": 10, "b": 20}]) == (10, 20)

    same_mr_conv = c.aggregate(
        {"a": R.MaxRow(c.item("x")), "b": R.MaxRow(c.item("x"))}
    ).gen_converter()
    assert _count_agg_slots(same_mr_conv, "aggregate") == 1
    mr_res = same_mr_conv([{"x": 1, "k": "first"}, {"x": 2, "k": "second"}])
    assert mr_res["a"] is mr_res["b"] and mr_res["a"]["k"] == "second"

    # 2. Safe built-ins deduplicate on pure projections + pure where.
    for spec, data, expected, expected_slots in [
        (
            c.aggregate((R.Count(c.item("x")), R.Average(c.item("x")))),
            [{"x": 2}, {"x": 4}],
            (2, 3.0),
            2,
        ),
        (
            c.aggregate(
                (
                    R.Count(c.item("x"), where=c.item("ok")),
                    R.Average(c.item("x"), where=c.item("ok")),
                )
            ),
            [
                {"x": 2, "ok": True},
                {"x": 9, "ok": False},
                {"x": 4, "ok": True},
            ],
            (2, 3.0),
            2,
        ),
        (
            c.aggregate(
                (
                    R.Average(c.item("x")),
                    R.Average(c.item("x")),
                )
            ),
            [{"x": 2}, {"x": 4}],
            (3.0, 3.0),
            2,
        ),
        (
            c.aggregate(
                (
                    R.Sum(c.item("x").add_hint(not_none)),
                    R.Average(c.item("x").add_hint(not_none)),
                )
            ),
            [{"x": 2}, {"x": 4}],
            (6, 3.0),
            2,
        ),
        (
            c.aggregate(
                tuple(
                    R.Percentile(p, c.item("x")) for p in (10, 25, 50, 75, 90)
                )
            ),
            [{"x": i} for i in range(5)],
            (0.4, 1.0, 2.0, 3.0, 3.6),
            1,
        ),
        (
            c.aggregate((R.Mode(c.item("x")), R.TopK(2, c.item("x")))),
            [{"x": "a"}, {"x": "b"}, {"x": "a"}],
            ("a", ["a", "b"]),
            1,
        ),
        (
            c.aggregate(
                (
                    R.Variance(c.item("x")),
                    R.PopulationVariance(c.item("x")),
                )
            ),
            [{"x": 2}, {"x": 4}],
            (2.0, 1.0),
            1,
        ),
        (
            c.aggregate(
                (
                    R.Covariance(c.item("x"), c.item("y")),
                    R.Correlation(c.item("x"), c.item("y")),
                )
            ),
            [{"x": 1, "y": 2}, {"x": 2, "y": 4}],
            (1.0, 1.0),
            1,
        ),
        (
            c.aggregate(
                (R.ArrayDistinct(c.item("x")), R.ArrayDistinct(c.item("x")))
            ),
            [{"x": 1}, {"x": 1}, {"x": 2}],
            ([1, 2], [1, 2]),
            1,
        ),
        (
            c.aggregate((R.LastN(2, c.item("x")), R.LastN(2, c.item("x")))),
            [{"x": 1}, {"x": 2}, {"x": 3}],
            ([2, 3], [2, 3]),
            1,
        ),
    ]:
        conv = spec.gen_converter()
        assert _count_agg_slots(conv, "aggregate") == expected_slots
        res = conv(data)
        assert res == expected
        if isinstance(res[0], list):
            assert res[0] is not res[1]

    # Dict post-converting reducers share accumulators yet return fresh dicts.
    for make_r in (
        lambda: R.DictCountDistinct(c.item("k"), c.item("v")),
        lambda: R.DictArrayDistinct(c.item("k"), c.item("v")),
        lambda: R.DictLastN(2, c.item("k"), c.item("v")),
    ):
        conv = c.aggregate((make_r(), make_r())).gen_converter()
        assert _count_agg_slots(conv, "aggregate") == 1
        d1, d2 = conv([{"k": "a", "v": 1}, {"k": "a", "v": 2}])
        assert d1 == d2 and d1 is not d2

    # 3. Same reducer instance reused under the same recipe always deduplicates.
    shared_arr = R.Array(c.item("x"))
    conv = c.aggregate((shared_arr, shared_arr)).gen_converter()
    assert _count_agg_slots(conv, "aggregate") == 1
    a, b = conv([{"x": 1}, {"x": 2}])
    assert a == [1, 2] and a is b


def test_average_defaults_mode_and_arraysorted_invariants():
    R = c.ReduceFuncs
    not_none = BaseConversion.OutputHints.NOT_NONE

    with pytest.raises(ConversionException):
        R.Average(c.this).gen_converter()

    # _AverageDefault preserves ignores_input().
    assert R.Average(c.naive(1), default=R.Count()).ignores_input()

    # Reducer-containing defaults in Average and WeightedAverage (including
    # 0.0 result preservation).
    assert (
        c.aggregate(
            R.Average(c.this, where=c.this > 10, default=R.Average(c.this))
        ).execute([1, 2, 3])
        == 2.0
    )
    assert (
        c.aggregate(
            R.Average(c.this, where=c.this > -10, default=R.Average(c.this))
        ).execute([-1, 1])
        == 0.0
    )
    wavg_fallback = c.aggregate(
        R.Average(
            c.item("v"),
            c.item("w"),
            where=c.item("ok"),
            default=R.Average(c.item("v"), c.item("w")),
        )
    )
    assert (
        wavg_fallback.execute(
            [
                {"ok": False, "v": 2, "w": 1},
                {"ok": False, "v": 8, "w": 3},
            ]
        )
        == 6.5
    )
    assert (
        wavg_fallback.execute(
            [
                {"ok": True, "v": -1, "w": 1},
                {"ok": True, "v": 1, "w": 1},
            ]
        )
        == 0.0
    )

    # Mode / TopK on one-shot iterators and 2-tuple keys (no unpacking).
    calls = []

    def track_sum(x):
        calls.append(x)
        return sum(x)

    v_mode = c.call_func(iter, c.list(c.call_func(track_sum, c.this)))
    assert list(
        c.aggregate(R.Mode(v_mode)).execute([iter([1]), iter([2])])
    ) == [1]
    assert len(calls) == 2

    calls.clear()
    assert [
        list(x)
        for x in c.aggregate(R.TopK(1, v_mode)).execute([iter([1]), iter([2])])
    ] == [[1]]
    assert len(calls) == 2

    assert c.aggregate(
        (
            R.Mode((c.item("a"), c.item("b"))),
            R.TopK(2, (c.item("a"), c.item("b"))),
        )
    ).execute([{"a": 1, "b": 2}, {"a": 1, "b": 2}, {"a": 3, "b": 4}]) == (
        (1, 2),
        [(1, 2), (3, 4)],
    )

    # Unweighted Average with comprehensions in value & where, and NOT_NONE.
    assert (
        c.aggregate(
            R.Average(
                c.item("xs").pipe(c.call_func(sum, c.list_comp(c.this))),
                where=c.item("ys").pipe(c.list_comp(c.this)),
            )
        ).execute(
            [
                {"xs": iter([1, 3]), "ys": iter([1])},
                {"xs": iter([99]), "ys": iter([])},
                {"xs": iter([2, 4]), "ys": iter([1])},
            ]
        )
        == 5.0
    )

    calls.clear()
    assert (
        c.aggregate(
            R.Average(
                c.call_func(track_sum, c.this).add_hint(not_none),
                default=list,
            )
        ).execute([iter([1, 2]), iter([3, 4])])
        == 5.0
    )
    assert len(calls) == 2
    assert c.aggregate(R.Average(c.this, default=list)).execute([]) == []

    # Reused Average instance across different pipes and ColumnScope mappings.
    reused_avg = R.Average(c.item(0))
    assert c.aggregate(
        (c.item("a").pipe(reused_avg), c.item("b").pipe(reused_avg))
    ).execute([{"a": [2], "b": [10]}, {"a": [4], "b": [20]}]) == (3.0, 15.0)

    scoped_avg = R.Average(c.col("v"))
    assert c.aggregate(
        (
            ColumnScope(scoped_avg, {(None, "v"): "a"}),
            ColumnScope(scoped_avg, {(None, "v"): "b"}),
        )
    ).execute([{"a": 2, "b": 10}, {"a": 4, "b": 20}]) == (3.0, 15.0)

    # WeightedAverage on one-shot iterators and empty/zero-weight defaults.
    wavg_iter = c.aggregate(
        R.Average(
            c.item("v").pipe(c.call_func(sum, c.list_comp(c.this))),
            c.item("w").pipe(c.call_func(sum, c.list_comp(c.this))),
            default=-1,
        )
    )
    assert (
        wavg_iter.execute(
            [
                {"v": iter([2, 2]), "w": iter([1, 1])},
                {"v": iter([5, 5]), "w": iter([3])},
            ]
        )
        == (4 * 2 + 10 * 3) / 5
    )
    assert wavg_iter.execute([]) == -1
    assert wavg_iter.execute([{"v": iter([1]), "w": iter([0])}]) == -1

    res_gb = (
        c.group_by(c.item("g"))
        .aggregate(
            {
                "g": c.item("g"),
                "avg_g": R.Average(
                    c.item("v"), c.item("w"), default=c.item("g")
                ),
                "avg_list": R.Average(c.item("v"), c.item("w"), default=list),
            }
        )
        .execute(
            [
                {"g": "zero", "v": 10, "w": 0},
                {"g": "none", "v": None, "w": 1},
                {"g": "ok", "v": 10, "w": 2},
            ]
        )
    )
    assert res_gb == [
        {"g": "zero", "avg_g": "zero", "avg_list": []},
        {"g": "none", "avg_g": "none", "avg_list": []},
        {"g": "ok", "avg_g": 10.0, "avg_list": 10.0},
    ]
    assert res_gb[0]["avg_list"] is not res_gb[1]["avg_list"]

    # ArraySorted and Percentile with value-using key/reverse evaluate f once
    # on first row.
    calls.clear()
    assert c.aggregate(
        R.ArraySorted(c.call_func(track_sum, c.this), reverse=c.this > 0)
    ).execute([iter([1, 2]), iter([4, 5])]) == [9, 3]
    assert len(calls) == 2

    calls.clear()
    assert (
        c.aggregate(
            R.Percentile(
                50, c.call_func(track_sum, c.this), reverse=c.this > 0
            )
        ).execute([iter([1, 2]), iter([4, 5])])
        == 6.0
    )
    assert len(calls) == 2


def test_piped_average_default_scope_and_label_isolation():
    R = c.ReduceFuncs
    data = [{"fallback": 30, "inner": {"fallback": 42, "v": None, "w": None}}]

    for make_avg in (
        lambda default: R.Average(c.item("v"), default=default),
        lambda default: R.Average(c.item("v"), c.item("w"), default=default),
    ):
        plain = (
            c.group_by(c.item("fallback"), c.item("inner", "fallback"))
            .aggregate(c.item("inner").pipe(make_avg(c.item("fallback"))))
            .execute(data)
        )
        with_red = (
            c.group_by(c.item("fallback"), c.item("inner", "fallback"))
            .aggregate(
                c.item("inner").pipe(
                    make_avg(c.item("fallback") + R.Count() * 0)
                )
            )
            .execute(data)
        )
        assert plain == [30]
        assert with_red == [30]

    # Internal label within reducer-containing default works.
    assert (
        c.aggregate(
            R.Average(
                c.this,
                where=c.this > 10,
                default=R.Count().add_label("fb") + c.label("fb"),
            )
        ).execute([1, 2])
        == 4
    )

    for bad_spec in (
        c.aggregate(
            (
                R.Average(c.this, default=R.Count().add_label("fb")),
                c.label("fb"),
            )
        ),
        c.aggregate(
            R.Average(
                c.this,
                where=c.this > 10,
                default=c.naive(5).add_label("outer")
                + R.Sum(c.this + c.label("outer")),
            )
        ),
        c.aggregate(
            R.Average(
                c.this,
                where=c.this > 10,
                default=R.Sum(c.this.add_label("inner")) + c.label("inner"),
            )
        ),
        c.aggregate(
            R.Average(
                c.this,
                where=c.this > 10,
                default=c.call_func(
                    max,
                    R.Count().add_label("fb"),
                    c.label("fb").pipe(R.Sum(c.this)),
                ),
            )
        ),
    ):
        with pytest.raises(ConversionException):
            bad_spec.gen_converter()


def test_aggregate_row_leak_and_unicode_validation():
    R = c.ReduceFuncs

    # Ordinary ASCII c.aggregate compiles and runs cleanly.
    conv = c.aggregate(
        {f"s{i}": R.Sum(c.item(i)) for i in range(8)}
    ).gen_converter()
    assert conv([[1] * 8, [2] * 8]) == {f"s{i}": 3 for i in range(8)}

    # String literal "row_" is valid and not misclassified as a row leak.
    conv_lit = c.aggregate(
        {"k": c.naive("row_"), "s": R.Sum(c.this)}
    ).gen_converter()
    assert conv_lit([1, 2]) == {"k": "row_", "s": 3}

    # Leaked row_ (ASCII) and NFKC Unicode identifier ｒow_ are both rejected.
    with pytest.raises(ConversionException):
        c.aggregate(
            {"bad": c.item("x"), "s": R.Sum(c.item("x"))}
        ).gen_converter()

    with pytest.raises(ConversionException):
        c.aggregate(
            {"bad": c.inline_expr("ｒow_"), "s": R.Sum(c.this)}
        ).gen_converter()


def test_opt_out_leaks_closed_no_exhaustion_or_aliasing():
    R = c.ReduceFuncs
    it = c.call_func(iter, c.this)

    # 1. Non-projection iterator expressions stay independent across siblings.
    for expr, data, expected in [
        (it, [[1, 2]], [1, 2]),
        (c.tuple(it).item(0), [[1, 2]], [1, 2]),
        (ColumnScope(it, {}), [[1, 2]], [1, 2]),
        (c.cumulative(it, it), [[1, 2]], [1, 2]),
        (c.iter(c.this), [[1, 2]], [1, 2]),
        (c.this.flatten(), [[[1], [2]]], [1, 2]),
        (c.call_func(map, int, c.this), [["1", "2"]], [1, 2]),
        (
            c.inline_expr("int(x) for x in {0}").pass_args(c.this),
            [["1", "2"]],
            [1, 2],
        ),
        (
            c.inline_expr('f"({{x}}" for x in {}').pass_args(c.this),
            [[1, 2]],
            ["(1", "(2"],
        ),
        (c.this.take_while(c.this > 0), [[1, 2, 0, 3]], [1, 2]),
        (c.this.drop_while(c.this > 0), [[1, 2, 0, 3]], [0, 3]),
        (c.this.iter_unique(), [[1, 1, 2]], [1, 2]),
        (c.chunk_by(size=2), [[1, 2, 3]], [[1, 2], [3]]),
        (c.join(c.this, c.this, True, how="inner"), [[1]], [(1, 1)]),
        (c.item("missing", default=it), [[1, 2]], [1, 2]),
        (c.if_(c.naive(True), it, it), [[1, 2]], [1, 2]),
        (
            c.try_(c.item("missing")).except_(
                KeyError, c.call_func(iter, c.item("a"))
            ),
            [{"a": [1, 2]}],
            [1, 2],
        ),
        (it.expect(c.this.is_not(None)), [[1, 2]], [1, 2]),
        (c.apply_func(iter, [c.this], {}), [[1, 2]], [1, 2]),
        (c.aggregate(R.Array(c.this).to_iter()), [[1, 2]], [1, 2]),
    ]:
        first, last = c.aggregate((R.First(expr), R.Last(expr))).execute(data)
        assert list(first) == expected
        assert list(last) == expected

    # 2. Mutable containers never alias across sibling reducers.
    for expr, data, kwargs in [
        (c.call_func(list, c.this), [[1, 2]], {}),
        (c.this.as_type(list), [[1, 2]], {}),
        (c.list(c.this), [1], {}),
        (c.dict(("k", c.this)), [1], {}),
        (c.set(c.this), [1], {}),
        (c.list_comp(c.this), [[1, 2]], {}),
        (c.this.sort(), [[2, 1]], {}),
        (c.this.window(R.Sum(c.this)).over(), [[1, 2]], {}),
        (c.tuple(c.list(c.this)), [1], {}),
        (c.item(c.input_arg("k")), [[1, 2, 3]], {"k": slice(2)}),
    ]:
        a, b = c.aggregate((R.First(expr), R.Last(expr))).execute(
            data, **kwargs
        )
        assert a == b
        if isinstance(a, tuple):
            assert a[0] is not b[0]
        else:
            assert a is not b

    # 3. Non-projection next() calls stay independent across distinct siblings.
    next_it = c.call_func(next, c.input_arg("it"))
    res = c.aggregate({"a": R.Array(next_it), "b": R.Sum(next_it)}).execute(
        [None, None, None], it=iter(range(6))
    )
    assert res["a"] == [0, 2, 4] and res["b"] == 1 + 3 + 5

    # 4. Interior map() in sum/any is never hoisted or exhausted.
    rows = [["1", "2"], ["0"], ["3"]]
    assert c.aggregate(
        (
            R.Sum(c.call_func(sum, c.call_func(map, int, c.this))),
            R.Sum(c.call_func(any, c.call_func(map, int, c.this))),
        )
    ).execute(rows) == (6, 2)

    # 5. Ternary Max guard works with both branches and short-circuits safely.
    assert (
        c.aggregate(
            R.Max(c.if_(c.item("ok"), c.item("x"), c.item("y")))
        ).execute(
            [{"ok": True, "x": 3, "y": 1}, {"ok": False, "x": 0, "y": 9}]
        )
        == 9
    )

    # 6. Lambda rebinding row_ is never corrupted.
    key = c.inline_expr("(lambda row_: row_['a'])({})")
    assert c.aggregate(
        {
            "s": R.Sum(key.pass_args(c.this)),
            "t": R.Sum(c.item("a")),
            "m": R.Max(c.item("a")),
        }
    ).execute([{"a": 1}, {"a": 2}]) == {"s": 3, "t": 3, "m": 2}


def test_aggregate_two_loop_skips_init_only_values():
    first_calls = []
    sum_calls = []

    def first_f(x):
        first_calls.append(x)
        return x

    def sum_f(x):
        sum_calls.append(x)
        return x

    result = c.aggregate(
        {
            "first": c.ReduceFuncs.First(c.call_func(first_f, c.this)),
            "s": c.ReduceFuncs.Sum(c.call_func(sum_f, c.this)),
            "m": c.ReduceFuncs.Max(c.this, where=c.this > 2),
        }
    ).execute(list(range(5)))
    assert result == {"first": 0, "s": 10, "m": 4}
    assert first_calls == [0]
    assert sum_calls == [0, 1, 2, 3, 4]


def test_diamond_wide_unhashable_and_deep_getitem():
    R = c.ReduceFuncs
    v = c.item("x")
    for _ in range(10):
        v = c.aggregate((R.First(v), R.Last(v)))
    spec_diamond = c.aggregate((R.First(v), R.Last(v)))
    assert spec_diamond.gen_converter() is not None

    n = 15
    wide = c.aggregate(tuple(R.Sum(c.item(i)) for i in range(n)))
    spec_wide = c.aggregate(
        tuple(R.Max(wide) if i % 2 else R.Min(wide) for i in range(n))
    )
    assert spec_wide.execute([[list(range(n))]]) == (tuple(range(n)),) * n

    class UnhashableCallable:
        __hash__ = None

        def __call__(self, x):
            return x + 1

    fn = UnhashableCallable()
    assert c.aggregate(
        {
            "s": R.Sum(c.call_func(fn, c.this)),
            "m": R.Max(c.call_func(fn, c.this)),
        }
    ).execute([1, 2, 3]) == {"s": 9, "m": 4}

    partial_fn = functools.partial(
        lambda cfg, x: x + cfg.get("delta", 1), {"delta": 2}
    )
    assert c.aggregate(
        {
            "s": R.Sum(c.call_func(partial_fn, c.this)),
            "m": R.Max(c.call_func(partial_fn, c.this)),
        }
    ).execute([1, 2, 3]) == {"s": 12, "m": 5}

    depth = 500
    path = c.item(*range(depth))

    def _deep_row(val):
        obj = val
        for i in range(depth - 1, -1, -1):
            row = [0] * (i + 1)
            row[i] = obj
            obj = row
        return obj

    assert c.aggregate({"a": R.Sum(path), "b": R.Max(path)}).execute(
        [_deep_row(1), _deep_row(2)]
    ) == {"a": 3, "b": 2}


@pytest.mark.skipif(sys.version_info < (3, 8), reason="walrus requires 3.8+")
def test_tmp_and_pipe_name_collision_safety():
    R = c.ReduceFuncs
    data = [{"x": 100, "y": 1}, {"x": 200, "y": 2}, {"x": 300, "y": 3}]

    # _tv0_ captured in init-only First survives into Loop 2 with Max(y).
    first_gen_expr = c.inline_expr(
        "((_tv0_ := {}), (_tv0_ + i for i in range(2)))[1]"
    ).pass_args(c.item("x"))
    res = c.aggregate(
        {"first": R.First(first_gen_expr), "max_y": R.Max(c.item("y"))}
    ).execute(data)
    assert list(res["first"]) == [100, 101] and res["max_y"] == 3

    # Collisions with initial=, default=, Reduce(InlineExpr), code_args,
    # self.by, self.conversion, and piped producer _pipe0_.
    assert c.aggregate(
        {
            "a": R.Sum(
                c.item("y"),
                initial=c.inline_expr("(_tv0_ := {0})").pass_args(c.item("x")),
            ),
            "b": R.Max(c.item("y")),
        }
    ).execute(data) == {"a": 106, "b": 3}

    assert c.aggregate(
        {
            "a": R.Sum(
                c.item("x"),
                where=c.item("y") > 10,
                default=c.inline_expr("(_tv0_ := 99)"),
            ),
            "b": R.Max(c.item("y")),
        }
    ).execute(data) == {"a": 99, "b": 3}

    assert c.aggregate(
        {
            "a": R.Max(c.item("y")),
            "arg": c.input_arg("_tv0_"),
        }
    ).execute(data, _tv0_=77) == {"a": 3, "arg": 77}

    assert c.group_by(
        c.inline_expr("(_tv0_ := {0})").pass_args(c.item("y"))
    ).aggregate(
        {
            "k": c.inline_expr("(_tv0_ := {0})").pass_args(c.item("y")),
            "m": R.Max(c.item("x")),
        }
    ).pipe(
        c.list_comp(c.inline_expr("(_tv0_ := {0})").pass_args(c.this))
    ).execute(
        data
    ) == [
        {"k": 1, "m": 100},
        {"k": 2, "m": 200},
        {"k": 3, "m": 300},
    ]

    assert c.aggregate(
        {
            "pipe_max": c.list_comp(c.this).pipe(
                R.MaxRow(
                    c.inline_expr(
                        "(lambda _pipe0_, _tv0_: _pipe0_ + _tv0_)({0}, {1})"
                    ).pass_args(c.item(0), c.item(1))
                )
            ),
            "arg": c.input_arg("_pipe0_"),
        }
    ).execute([[2, 3], [1, 1]], _pipe0_=42) == {
        "pipe_max": [2, 3],
        "arg": 42,
    }


def test_demand_site_pipe_laziness_and_memoization():
    R = c.ReduceFuncs

    # 1. Conditional reducer bodies never evaluate piped producers on skipped
    # rows (both aggregate and group_by).
    rows = [{"g": 1, "x": 1}, {"g": 1}]
    for reducer, expected in [
        (R.FirstN(1, c.this), [1]),
        (R.DictFirst("a", c.this), {"a": 1}),
        (R.DictFirstN(1, "a", c.this), {"a": [1]}),
        (R.Sum(1, initial=c.this), 3),
    ]:
        spec = c.item("x").pipe(reducer)
        assert c.aggregate(spec).execute(rows) == expected
        assert c.group_by(c.item("g")).aggregate(spec).execute(rows) == [
            expected
        ]

    # Disabled conditional value / short-circuit where= skips producer.
    assert (
        c.aggregate(
            c.item("x").pipe(R.Sum(c.if_(c.input_arg("flag"), c.this, 0)))
        ).execute(rows, flag=False)
        == 0
    )
    assert (
        c.aggregate(
            c.call_func(json.loads, c.this).pipe(
                R.Count(where=c.and_(c.input_arg("enabled"), c.item("ok")))
            )
        ).execute(["bad"], enabled=False)
        == 0
    )

    # Full FirstN(1) does not drain iterators needed by subsequent reducers.
    assert c.aggregate(
        (
            c.call_func(sum, c.this).pipe(R.FirstN(1, c.this)),
            R.Array(c.call_func(list, c.this)),
        )
    ).execute([iter([1, 2]), iter([3, 4])]) == ([3], [[], [3, 4]])

    # 2. Multi-reference, comprehension, macro InlineExpr, and chained pipes
    # evaluate at most once per row and only when demanded.
    calls = []

    def track(x):
        calls.append(x)
        return x

    p = c.call_func(track, c.this)

    calls.clear()
    assert c.aggregate(p.pipe(R.FirstN(1, c.item("a") + c.item("b")))).execute(
        [{"a": 1, "b": 2}, {"a": 3, "b": 4}]
    ) == [3]
    assert len(calls) == 1

    calls.clear()
    assert c.aggregate(p.pipe(R.MaxRow(c.item("a")))).execute(
        [{"a": 1}, {"a": 2}]
    ) == {"a": 2}
    assert len(calls) == 2

    calls.clear()
    assert c.aggregate(
        p.pipe(
            R.Array(
                c.inline_expr("sum({0} for _ in range(3))").pass_args(c.this)
            )
        )
    ).execute([1, 2]) == [3, 6]
    assert len(calls) == 2

    calls.clear()
    assert (
        c.aggregate(
            p.pipe(
                c.reduce(c.inline_expr("{0} + {1} + {1}"), c.this, initial=0)
            )
        ).execute([1, 2])
        == 6
    )
    assert len(calls) == 2

    calls.clear()
    assert c.aggregate(p.pipe(R.Count())).execute([1, 2, 3]) == 3
    assert calls == []

    # Multi-consumer pipe with comprehension iterable works on all Python >=3.6.
    calls.clear()
    assert c.aggregate(
        c.call_func(track, c.this).pipe(
            (R.Max(c.this.len()), R.Array(c.list_comp(c.this + 1)))
        )
    ).execute([[1, 2], [3]]) == (2, [[2, 3], [4]])
    assert len(calls) == 2

    # Explicit capture inside raw Python lambda works in aggregate and group_by.
    fns = (
        c.group_by(c.this)
        .aggregate(
            c.call_func(lambda x: x, c.this).pipe(
                R.First(c.inline_expr("lambda x={0}: x + x").pass_args(c.this))
            )
        )
        .execute([1, 2, 3])
    )
    assert [fn() for fn in fns] == [2, 4, 6]

    # Chained pipes: conditional consumer on outer + unconditional consumers on inner.
    outer_calls = []
    inner_calls = []
    res = c.aggregate(
        c.call_func(lambda r: outer_calls.append(r) or r, c.this).pipe(
            {
                "first": R.FirstN(1, c.item("a")),
                "inner": c.call_func(
                    lambda r: inner_calls.append(r) or r["b"], c.this
                ).pipe({"sum": R.Sum(c.this), "max": R.Max(c.this)}),
            }
        )
    ).execute([{"a": 1, "b": 10}, {"a": 2, "b": 20}, {"a": 3, "b": 5}])
    assert res == {"first": [1], "inner": {"sum": 35, "max": 20}}
    assert len(outer_calls) == 3 and len(inner_calls) == 3


def test_average_typed_zeros_timedelta_and_reused_instance():
    R = c.ReduceFuncs

    for expr in (c.item("x"), c.call_func(lambda v: v, c.item("x"))):
        agg = c.aggregate(R.Average(expr)).gen_converter()
        gb = c.group_by(c.item("g")).aggregate(R.Average(expr)).gen_converter()

        dec0 = agg([{"x": Decimal("0")}])
        assert dec0 == Decimal("0") and isinstance(dec0, Decimal)
        assert gb([{"g": 1, "x": Decimal("0")}]) == [Decimal("0")]

        frac0 = agg([{"x": Fraction(0)}])
        assert frac0 == Fraction(0) and isinstance(frac0, Fraction)

        assert agg([{"x": None}, {"x": timedelta(seconds=10)}]) == timedelta(
            seconds=10
        )
        assert agg(
            [{"x": timedelta(0)}, {"x": timedelta(seconds=10)}]
        ) == timedelta(seconds=5)
        assert agg([{"x": False}, {"x": 2}]) == 1.0
        assert agg([{"x": 0}, {"x": 2}]) == 1.0

    # Reusing the same pure-projection Average instance hits split slot memo.
    avg = R.Average(c.item("x"))
    conv = c.aggregate((avg, avg)).gen_converter()
    assert _count_agg_slots(conv, "aggregate") == 2
    assert conv([{"x": 2}, {"x": None}, {"x": 4}]) == (3.0, 3.0)


def test_piped_percentile_structural_dedup(monkeypatch):
    R = c.ReduceFuncs
    sort_calls = 0
    orig_get = ListSortedOnceWrapper.get

    def counting_get(self):
        nonlocal sort_calls
        if not self.sorted:
            sort_calls += 1
        return orig_get(self)

    monkeypatch.setattr(ListSortedOnceWrapper, "get", counting_get)

    val = c.item("x") + 1
    rows = [{"x": i} for i in range(5)]

    # 1. Multiple Percentiles on one shared pipe sort once.
    sort_calls = 0
    conv = c.aggregate(
        val.pipe(tuple(R.Percentile(p, c.this) for p in (10, 25, 50, 75, 90)))
    ).gen_converter()
    assert _count_agg_slots(conv, "aggregate") == 1
    assert conv(rows) == (1.4, 2.0, 3.0, 4.0, 4.6)
    assert sort_calls == 1

    # 2. Same pipe + pure where= deduplicates without hoisting predicate before pipe.
    sort_calls = 0
    res = c.aggregate(
        val.pipe(
            (
                R.Percentile(0, c.this, where=c.this > 1),
                R.Sum(c.this, where=c.this > 1),
                R.Percentile(100, c.this, where=c.this > 1),
            )
        )
    ).execute([{"x": 0}, {"x": 1}, {"x": 3}])
    assert res == (2, 6, 4)
    assert sort_calls == 1

    # 3. Distinct predicates or distinct pipes stay independent.
    sort_calls = 0
    assert c.aggregate(
        val.pipe(
            (
                R.Percentile(50, c.this, where=c.this > 1),
                R.Percentile(50, c.this, where=c.this > 2),
            )
        )
    ).execute(rows) == (3.5, 4.0)
    assert sort_calls == 2

    sort_calls = 0
    assert c.aggregate(
        (
            (c.item("x") + 1).pipe(R.Percentile(50, c.this)),
            (c.item("x") + 1).pipe(R.Percentile(90, c.this)),
        )
    ).execute(rows) == (3.0, 4.6)
    assert sort_calls == 2


def test_diff_review_regressions():
    R = c.ReduceFuncs
    not_none = BaseConversion.OutputHints.NOT_NONE

    # 1. Unconditional pipe binding must not hoist ahead of iterator-consuming
    # membership test or arbitrary preceding expressions.
    it = c.input_arg("it")
    assert c.aggregate(
        c.call_func(next, it).pipe(
            R.Array((c.naive("start").in_(it), c.this, c.this))
        )
    ).execute([0], it=iter(["start", 42])) == [(True, 42, 42)]

    # 2. Adjacent FirstN and FirstN + Count(NOT_NONE) preserve FirstN laziness.
    rows_fn = [{"g": 1, "x": 1}, {"g": 1, "x": 2}, {"g": 1}]
    fn_pair = (R.FirstN(1, c.item("x")), R.FirstN(2, c.item("x")))
    assert c.aggregate(fn_pair).execute(rows_fn) == ([1], [1, 2])
    assert c.group_by(c.item("g")).aggregate(fn_pair).execute(rows_fn) == [
        ([1], [1, 2])
    ]
    assert c.aggregate(
        (
            R.FirstN(1, c.item("x")),
            R.Count(c.item("x").add_hint(not_none)),
        )
    ).execute([{"x": 1}, {}]) == ([1], 2)

    # 3. Piped expressions inside f-strings compile on Python <3.12 (both
    # unconditional and conditional/getter paths), and .attr / kwarg= tokens
    # matching allocated pipe vars are preserved.
    assert c.aggregate(
        c.item("x").pipe(
            R.Array(c.inline_expr("f'{{{0}}}'").pass_args(c.this))
        )
    ).execute([{"x": 1}, {"x": 2}]) == ["1", "2"]
    assert c.aggregate(
        c.item("x").pipe(
            R.FirstN(1, c.inline_expr("f'{{{0}}}'").pass_args(c.this))
        )
    ).execute([{"x": 1}, {}]) == ["1"]

    class _AttrObj:
        def __init__(self, v):
            self._pipe0_ = v

    assert c.aggregate(
        c.call_func(_AttrObj, c.this).pipe(
            R.Array(
                c.call_func(
                    lambda **kw: kw["_pipe0_"],
                    _pipe0_=c.attr("_pipe0_"),
                )
            )
        )
    ).execute([10, 20]) == [10, 20]

    # 4. Leading unrelated Count() does not split adjacent projection sharing.
    counting = [_CountingDict({"x": i}) for i in range(4)]
    assert c.aggregate(
        (
            R.Count(),
            R.Sum(c.item("x")),
            R.Average(c.item("x")),
            R.Max(c.item("x")),
        )
    ).execute(counting) == (4, 6, 1.5, 3)
    assert all(row.n == 1 for row in counting)

    # 5. Deep 500-level lookup alongside a piped sibling and 100 independent
    # pipes compile and run cleanly without RecursionError or quadratic parse.
    nested_row = 7
    for _ in range(500):
        nested_row = [nested_row]
    deep_conv = c.aggregate(
        {
            "deep": R.Sum(c.item(*([0] * 500))),
            "piped": c.call_func(lambda x: 1, c.this).pipe(R.Sum(c.this)),
        }
    ).gen_converter()
    assert deep_conv([nested_row]) == {"deep": 7, "piped": 1}

    many_pipes = c.aggregate(
        {
            f"k{i}": c.call_func(lambda r, n=i: r["x"] + n, c.this).pipe(
                R.Sum(c.this)
            )
            for i in range(100)
        }
    ).gen_converter()
    assert many_pipes([{"x": 1}, {"x": 2}]) == {
        f"k{i}": 3 + 2 * i for i in range(100)
    }

    # 6. Custom accumulator attribute read precedes piped producer demand.
    class _Cursor:
        def __init__(self, items):
            self._items = items
            self.position = 0
            self.log = []

        def __iter__(self):
            return self

        def __next__(self):
            val = self._items[self.position]
            self.position += 1
            return val

        def record(self, pos, a, b):
            self.log.append((pos, a, b))
            return self

    cursor = c.input_arg("cursor")
    cur_obj = _Cursor(["a", "b"])
    res_cur = c.aggregate(
        c.call_func(next, cursor).pipe(
            c.reduce(
                c.inline_expr("{0}.record({0}.position, {1}, {1})"),
                c.this,
                initial=cursor,
            )
        )
    ).execute([0, 1], cursor=cur_obj)
    assert res_cur.log == [(0, "a", "a"), (1, "b", "b")]

    # 7. FirstN subclass inherits conditional-operand exclusion.
    class _Take(R.FirstN):
        pass

    assert c.aggregate((_Take(1, c.item("x")), _Take(2, c.item("x")))).execute(
        rows_fn
    ) == ([1], [1, 2])

    # 8. Legacy f-string quoted key matching _pipe0_ and Python 3.8+ f-string
    # debug fields (f'{x=}') preserve keys and evaluate producers properly.
    assert c.aggregate(
        c.item("payload").pipe(
            R.Array(c.inline_expr('f"{{{0}}}"').pass_args(c.item("_pipe0_")))
        )
    ).execute([{"payload": {"_pipe0_": 42}}]) == ["42"]

    if sys.version_info >= (3, 8):
        debug_fstr = c.aggregate(
            c.item("x").pipe(
                R.FirstN(1, c.inline_expr("f'{{{0}=}}'").pass_args(c.this))
            )
        ).execute([{"x": 7}, {}])
        assert len(debug_fstr) == 1 and debug_fstr[0].endswith("=7")
