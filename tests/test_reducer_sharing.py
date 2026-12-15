import functools
import sys
from itertools import chain

import pytest

from convtools import conversion as c
from convtools._base import BaseConversion
from convtools._reducer_sharing import SharingPlan
from convtools._reducers import SingleExpressionReducer, SumReducer

from .utils import get_code_str


def test_call_sharing_aggregate_and_group_by():
    calls = []

    def f(x):
        calls.append(x)
        return x

    data = [{"x": i} for i in range(10)]
    spec = c.aggregate(
        {
            "s": c.ReduceFuncs.Sum(c.call_func(f, c.item("x"))),
            "m": c.ReduceFuncs.Max(c.call_func(f, c.item("x"))),
        }
    )
    assert spec.execute(data) == {"s": 45, "m": 9}
    assert calls == [row["x"] for row in data]

    calls.clear()
    spec = c.group_by(c.item("g")).aggregate(
        {
            "g": c.item("g"),
            "s": c.ReduceFuncs.Sum(c.call_func(f, c.item("x"))),
            "m": c.ReduceFuncs.Max(c.call_func(f, c.item("x"))),
        }
    )
    grouped = [{"g": i % 2, "x": i} for i in range(10)]
    spec.execute(grouped)
    assert calls == [row["x"] for row in grouped]


def test_guard_laziness_and_shared_unguarded():
    def boom(x):
        if x is None:
            raise ValueError("excluded row")
        return x

    data = [None, 1, 2, None, 3]
    assert (
        c.aggregate(
            c.ReduceFuncs.Sum(
                c.call_func(boom, c.this), where=c.this.is_not(None)
            )
        ).execute(data)
        == 6
    )

    counts = []

    def counted(x):
        counts.append(x)
        return x

    data = [{"ok": True, "x": 1}, {"ok": False, "x": 2}, {"ok": True, "x": 3}]
    result = c.aggregate(
        {
            "all_": c.ReduceFuncs.Sum(c.call_func(counted, c.item("x"))),
            "ok": c.ReduceFuncs.Sum(
                c.call_func(counted, c.item("x")), where=c.item("ok")
            ),
        }
    ).execute(data)
    assert result == {"all_": 6, "ok": 4}
    assert counts == [1, 2, 3]


def test_init_only_laziness():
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
    result = (
        c.group_by(c.item("g"))
        .aggregate(
            {
                "g": c.item("g"),
                "first": c.ReduceFuncs.First(c.call_func(f, c.item("x"))),
                "sum": c.ReduceFuncs.Sum(c.item("x")),
            }
        )
        .execute(data)
    )
    assert result == [
        {"g": 1, "first": 10, "sum": 33},
        {"g": 2, "first": 20, "sum": 41},
    ]
    assert calls == [10, 20]

    calls.clear()
    result = (
        c.group_by(c.item("g"))
        .aggregate(
            {
                "g": c.item("g"),
                "d": c.ReduceFuncs.DictFirst(
                    c.item("k"), c.call_func(f, c.item("x"))
                ),
            }
        )
        .execute(data)
    )
    assert result == [
        {"g": 1, "d": {"a": 10, "b": 12}},
        {"g": 2, "d": {"a": 20}},
    ]
    assert calls == [10, 12, 20]


def test_where_value_and_signature_sharing():
    class CountingDict(dict):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.n = 0

        def __getitem__(self, key):
            self.n += 1
            return super().__getitem__(key)

    data = [CountingDict({"a": 1, "x": 10}), CountingDict({"a": 1, "x": 20})]
    result = (
        c.group_by(c.item("a"))
        .aggregate(
            {
                "a": c.item("a"),
                "s": c.ReduceFuncs.Sum(c.item("a")),
            }
        )
        .execute(data)
    )
    assert result == [{"a": 1, "s": 2}]
    assert data[0].n == 1
    assert data[1].n == 1

    # Multi-key group_by shares c.item("a") with Sum(c.item("a")).
    multi = [
        CountingDict({"a": 1, "b": "x"}),
        CountingDict({"a": 1, "b": "x"}),
    ]
    result = (
        c.group_by(c.item("a"), c.item("b"))
        .aggregate(
            {
                "a": c.item("a"),
                "b": c.item("b"),
                "s": c.ReduceFuncs.Sum(c.item("a")),
            }
        )
        .execute(multi)
    )
    assert result == [{"a": 1, "b": "x", "s": 2}]
    assert multi[0].n == 2  # once for "a", once for "b"
    assert multi[1].n == 2

    counts = []

    def counted(x):
        counts.append(x)
        return x > 0

    result = c.aggregate(
        {
            "n": c.ReduceFuncs.Count(),
            "s": c.ReduceFuncs.Sum(
                c.call_func(counted, c.this),
                where=c.call_func(counted, c.this),
            ),
        }
    ).execute([1, -1, 2])
    assert result == {"n": 3, "s": 2}
    assert counts == [1, -1, 2]


def test_single_reducer_and_multi_metric_input_binding():
    R = c.ReduceFuncs
    calls = []

    def f(x):
        calls.append(x)
        return x

    # Max(f(x)) evaluates f once per row, including None rows.
    assert (
        c.aggregate(R.Max(c.call_func(f, c.this))).execute([1, 2, None, 3])
        == 3
    )
    assert calls == [1, 2, None, 3]

    # NOT_NONE-hinted Max(f(x)) still binds once per row.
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

    # Average + Sum + Count share accumulators and evaluate expression once.
    calls.clear()
    conv = c.aggregate(
        {
            "avg": R.Average(c.call_func(f, c.item("x"))),
            "s": R.Sum(c.call_func(f, c.item("x"))),
            "n": R.Count(c.call_func(f, c.item("x"))),
        }
    )
    assert conv.execute([{"x": 1}, {"x": None}, {"x": 3}]) == {
        "avg": 2.0,
        "s": 4,
        "n": 2,
    }
    assert calls == [1, None, 3]

    # Dict reducers & WeightedAverage evaluate repeated keys/values once/row.
    rows = [
        {"k": "a", "v": 1, "w": 2},
        {"k": "a", "v": 3, "w": 4},
        {"k": "b", "v": 2, "w": 1},
    ]
    for make_reducer, expected in [
        (
            lambda fk, fv: R.DictSum(fk, fv),
            {"a": 4, "b": 2},
        ),
        (
            lambda fk, fv: R.DictMax(fk, fv),
            {"a": 3, "b": 2},
        ),
        (
            lambda fk, fv: R.DictCount(fk, fv),
            {"a": 2, "b": 1},
        ),
        (
            lambda fk, fv: R.DictCountDistinct(fk, fv),
            {"a": 2, "b": 1},
        ),
        (
            lambda fk, fv: R.DictSumOrNone(fk, fv),
            {"a": 4, "b": 2},
        ),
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

    # Tuple composite key in DictSum binds once per row.
    code_str = get_code_str(
        c.aggregate(
            R.DictSum((c.item("a"), c.item("b")), c.item("v"))
        ).gen_converter()
    )
    assert "_tmp0_" in code_str


def test_custom_reduce_shares_with_sum():
    calls = []

    def f(x):
        calls.append(x)
        return x

    def add(acc, value):
        return acc + value

    result = c.aggregate(
        {
            "s": c.ReduceFuncs.Sum(c.call_func(f, c.this)),
            "r": c.reduce(add, c.call_func(f, c.this), initial=0),
        }
    ).execute([1, 2, 3])
    assert result == {"s": 6, "r": 6}
    assert calls == [1, 2, 3]


def test_reduce_with_inline_expr_is_conservative_and_reuses_sibling_temp():
    # InlineExpr reduce does not eagerly hoist conditional branch expressions.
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

    # When an eager sibling hoists the same expression, InlineExpr reuses it.
    calls = []

    def f(x):
        calls.append(x)
        return x

    spec = c.aggregate(
        {
            "s": c.ReduceFuncs.Sum(c.call_func(f, c.this)),
            "r": c.reduce(
                c.inline_expr("{0} + {1}"),
                c.call_func(f, c.this),
                initial=0,
            ),
        }
    )
    assert spec.execute([1, 2, 3]) == {"s": 6, "r": 6}
    assert calls == [1, 2, 3]


def test_aggregate_two_loop_skips_init_only_values():
    first_calls = []
    sum_calls = []

    def first_f(x):
        first_calls.append(x)
        return x

    def sum_f(x):
        sum_calls.append(x)
        return x

    data = list(range(5))
    result = c.aggregate(
        {
            "first": c.ReduceFuncs.First(c.call_func(first_f, c.this)),
            "s": c.ReduceFuncs.Sum(c.call_func(sum_f, c.this)),
            "m": c.ReduceFuncs.Max(c.this, where=c.this > 2),
        }
    ).execute(data)
    assert result == {"first": 0, "s": 10, "m": 4}
    assert first_calls == [0]
    assert sum_calls == [0, 1, 2, 3, 4]


def test_single_use_has_no_temporary():
    code_str = get_code_str(
        c.aggregate(c.ReduceFuncs.Sum(c.item("a"))).gen_converter()
    )
    assert "_tmp" not in code_str

    code_str = get_code_str(
        c.aggregate(c.ReduceFuncs.Count(c.item("a"))).gen_converter()
    )
    assert "_tmp" not in code_str

    code_str = get_code_str(
        c.aggregate(
            {
                "s": c.ReduceFuncs.Sum(c.this),
                "m": c.ReduceFuncs.Max(c.this),
                "c": c.ReduceFuncs.Sum(c.naive(1)),
                "d": c.ReduceFuncs.Max(c.naive(1)),
            }
        ).gen_converter()
    )
    assert "_tmp" not in code_str

    code_str = get_code_str(
        c.aggregate(
            c.ReduceFuncs.DictCountDistinct(
                c.this,
                c.item("v").add_hint(BaseConversion.OutputHints.NOT_NONE),
            )
        ).gen_converter()
    )
    assert "_tmp" not in code_str

    code_str = get_code_str(
        c.aggregate(
            c.ReduceFuncs.DictCountDistinct(c.this, c.item("v"))
        ).gen_converter()
    )
    assert "_tmp0_" in code_str

    code_str = get_code_str(
        c.aggregate(
            c.ReduceFuncs.DictCountDistinct(c.item("k"), c.item("v"))
        ).gen_converter()
    )
    assert "_tmp" in code_str


def test_lambda_with_rebinding_param_is_not_rewritten():
    R = c.ReduceFuncs
    key = c.inline_expr("(lambda row_: row_['a'])({})")
    conv = c.aggregate(
        {
            "s": R.Sum(key.pass_args(c.this)),
            "t": R.Sum(c.item("a")),
            "m": R.Max(c.item("a")),
        }
    )
    converter = conv.gen_converter()
    assert converter([{"a": 1}, {"a": 2}]) == {"s": 3, "t": 3, "m": 2}
    code_str = get_code_str(converter)
    assert (
        "lambda row_: row_['a']" in code_str
        or 'lambda row_: row_["a"]' in code_str
    )
    for line in code_str.splitlines():
        if "lambda" in line:
            assert "_tmp" not in line.split("lambda", 1)[1]


def test_piped_maxrow_does_not_share_row_slots():
    R = c.ReduceFuncs
    data = [{"a": 10, "b": 20}]
    spec = c.aggregate(
        (
            c.item("a").pipe(R.MaxRow(1)),
            c.item("b").pipe(R.MaxRow(1)),
        )
    )
    assert spec.execute(data) == (10, 20)
    code_str = get_code_str(spec.gen_converter())
    assert "agg_data__v0" in code_str
    assert "agg_data__v1" in code_str

    same = c.aggregate(
        {
            "a": R.MaxRow(c.item("x")),
            "b": R.MaxRow(c.item("x")),
        }
    )
    rows = [{"x": 1, "k": "first"}, {"x": 2, "k": "second"}]
    result = same.execute(rows)
    assert result["a"] is result["b"]
    assert result["a"]["k"] == "second"
    same_code = get_code_str(same.gen_converter())
    assert "agg_data__v0" in same_code
    assert "agg_data__v1" not in same_code


class _OneBranchValue(SumReducer):
    reduce_lines = (
        "if %(result)s < 0:",
        "    %(result)s = %(value0)s",
        "else:",
        "    %(result)s = 0",
    )


def test_one_branch_value_is_not_hoisted():
    spec = c.group_by(c.item("g")).aggregate(
        {
            "g": c.item("g"),
            "v": _OneBranchValue(c.item("x") + c.item("x")),
        }
    )
    assert spec.execute([{"g": 1, "x": 1}, {"g": 1}]) == [{"g": 1, "v": 0}]

    # Subclass overriding reduce_lines does not inherit SumReducer eagerness
    # even when a sibling shares the same expression.
    spec = c.group_by(c.item("g")).aggregate(
        {
            "g": c.item("g"),
            "v": _OneBranchValue(c.item("x")),
            "f": c.ReduceFuncs.First(c.item("x")),
        }
    )
    assert spec.execute([{"g": 1, "x": 1}, {"g": 1}]) == [
        {"g": 1, "v": 0, "f": 1}
    ]

    # Instance-level reduce_lines override also falls back conservatively.
    inst = SumReducer(c.item("x"))
    inst.reduce_lines = _OneBranchValue.reduce_lines
    spec = c.group_by(c.item("g")).aggregate(
        {
            "g": c.item("g"),
            "v": inst,
            "f": c.ReduceFuncs.First(c.item("x")),
        }
    )
    assert spec.execute([{"g": 1, "x": 1}, {"g": 1}]) == [
        {"g": 1, "v": 0, "f": 1}
    ]


class _DynamicReduceLines(SingleExpressionReducer):
    default = c.naive(0)
    internals_are_public = True
    works_with_not_none_only = (False,)
    prepare_first_lines = ("%(result)s = %(value0)s",)

    def __getattr__(self, name):
        if name == "reduce_lines":
            return (
                "if %(result)s < 0:",
                "    %(result)s = %(value0)s",
                "else:",
                "    %(result)s = 0",
            )
        raise AttributeError(name)


def test_dynamic_getattr_reduce_lines_is_conservative():
    spec = c.group_by(c.item("g")).aggregate(
        {
            "g": c.item("g"),
            "v": _DynamicReduceLines(c.item("x")),
            "f": c.ReduceFuncs.First(c.item("x")),
        }
    )
    assert spec.execute([{"g": 1, "x": 1}, {"g": 1}]) == [
        {"g": 1, "v": 0, "f": 1}
    ]


class _Idle(SumReducer):
    reduce_lines = ("pass",)


def test_unrecognized_template_stmt_contributes_zero():
    spec = c.group_by(c.item("g")).aggregate(
        {
            "g": c.item("g"),
            "v": _Idle(c.item("x")),
        }
    )
    assert spec.execute([{"g": 1, "x": 1}, {"g": 1, "x": 99}]) == [
        {"g": 1, "v": 1}
    ]


def test_shared_next_call_once_across_array_and_sum():
    next_it = c.call_func(next, c.input_arg("it"))
    spec = c.aggregate(
        {
            "a": c.ReduceFuncs.Array(next_it),
            "b": c.ReduceFuncs.Sum(next_it),
        }
    )
    assert spec.execute([None, None, None], it=iter(range(6))) == {
        "a": [0, 1, 2],
        "b": 3,
    }

    spec = c.group_by(c.item("g")).aggregate(
        {
            "g": c.item("g"),
            "a": c.ReduceFuncs.Array(next_it),
            "b": c.ReduceFuncs.Sum(next_it),
        }
    )
    data = [{"g": 1}, {"g": 1}, {"g": 1}]
    assert spec.execute(data, it=iter(range(6))) == [
        {"g": 1, "a": [0, 1, 2], "b": 3}
    ]


def test_shared_call_aliases_same_object():
    listed = c.call_func(list, c.this)
    result = c.aggregate(
        {
            "a": c.ReduceFuncs.First(listed),
            "b": c.ReduceFuncs.Array(listed),
        }
    ).execute([[1], [2]])
    assert result["a"] == [1]
    assert result["b"] == [[1], [2]]
    assert result["a"] is result["b"][0]


def test_unguarded_reducers_evaluated_before_guarded():
    with pytest.raises(KeyError, match="missing_a"):
        c.aggregate(
            {
                "a": c.ReduceFuncs.Sum(c.item("missing_a")),
                "b": c.ReduceFuncs.Sum(
                    c.item("missing_b"), where=c.item("x") > 0
                ),
            }
        ).execute([{"x": 1}])


def test_ternary_max_guard_is_parenthesized_or_hoisted():
    spec = c.aggregate(
        c.ReduceFuncs.Max(c.if_(c.item("ok"), c.item("x"), c.item("y")))
    )
    data = [
        {"ok": True, "x": 3, "y": 1},
        {"ok": False, "x": 0, "y": 9},
    ]
    converter = spec.gen_converter()
    assert converter(data) == 9
    code_str = get_code_str(converter)
    assert "else" not in code_str.split("is not None")[0].split("if ")[-1]
    assert "_tmp" in code_str or "(row_" in code_str


def test_piped_expressions_and_maxrow_laziness():
    R = c.ReduceFuncs
    calls = []

    def f(x):
        calls.append(x)
        return x

    # Piped producer into Max evaluates f once per row.
    assert (
        c.aggregate(c.call_func(f, c.this).pipe(R.Max(c.this))).execute(
            [1, 3, None, 2]
        )
        == 3
    )
    assert calls == [1, 3, None, 2]

    # Piped c.item("a").pipe(R.MaxRow(c.this)) shares row_["a"].
    class CountingDict(dict):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.n = 0

        def __getitem__(self, key):
            self.n += 1
            return super().__getitem__(key)

    rows = [
        CountingDict({"a": 1}),
        CountingDict({"a": 3}),
        CountingDict({"a": 2}),
    ]
    assert c.aggregate(c.item("a").pipe(R.MaxRow(c.this))).execute(rows) == 3
    assert [row.n for row in rows] == [1, 1, 1]

    # %(row)s is not eager in MaxRow/MinRow reduce (only the comparison body).
    losing = [{"a": 1}, {}]
    assert (
        c.aggregate((c.item("a") + c.item("a")).pipe(R.MaxRow(1))).execute(
            losing
        )
        == 2
    )
    assert (
        c.aggregate((c.item("a") + c.item("a")).pipe(R.MinRow(1))).execute(
            losing
        )
        == 2
    )

    # Piped iterators produce independent iterators across sibling reducers.
    for spec, data, expected in [
        (
            c.aggregate(
                c.iter(c.this).pipe((R.Array(c.this), R.Last(c.this)))
            ),
            [[1, 2]],
            [1, 2],
        ),
        (
            c.aggregate(
                c.call_func(map, int, c.this).pipe(
                    (R.Array(c.this), R.Last(c.this))
                )
            ),
            [["1", "2"]],
            [1, 2],
        ),
        (
            c.aggregate(
                (
                    R.Array(c.call_func(map, int, c.this).pipe(c.this)),
                    R.Last(c.call_func(map, int, c.this).pipe(c.this)),
                )
            ),
            [["1", "2"]],
            [1, 2],
        ),
    ]:
        assert "_tmp" not in get_code_str(spec.gen_converter())
        arr, last = spec.execute(data)
        assert [list(x) for x in arr] == [expected]
        assert list(last) == expected


def test_iterator_map_not_hoisted_or_exhausted():
    R = c.ReduceFuncs
    rows = [["1", "2"], ["0"], ["3"]]

    # Aggregate: interior map() in sum/any is never hoisted.
    spec = c.aggregate(
        (
            R.Sum(c.call_func(sum, c.call_func(map, int, c.this))),
            R.Sum(c.call_func(any, c.call_func(map, int, c.this))),
        )
    )
    assert spec.execute(rows) == (6, 2)

    # GroupBy: same bug fix.
    grouped_rows = [{"g": 1, "v": r} for r in rows]
    spec = c.group_by(c.item("g")).aggregate(
        (
            c.item("g"),
            R.Sum(c.call_func(sum, c.call_func(map, int, c.item("v")))),
            R.Sum(c.call_func(any, c.call_func(map, int, c.item("v")))),
        )
    )
    assert spec.execute(grouped_rows) == [(1, 6, 2)]

    # Single reducer with two interior map() calls.
    single = c.aggregate(
        R.Sum(
            c.call_func(sum, c.call_func(map, int, c.this))
            + c.call_func(sum, c.call_func(map, int, c.this))
        )
    )
    assert single.execute(rows) == 12


def test_complete_iterators_and_mutable_containers_not_shared():
    R = c.ReduceFuncs

    # Complete iterator expressions must produce fresh iterators per reducer.
    it = c.call_func(iter, c.this)
    it_a = c.call_func(iter, c.item("a"))
    it_b = c.call_func(iter, c.item("b"))
    agg_array_iter = c.aggregate(R.Array(c.this).to_iter())
    agg_last_it = c.aggregate(R.Last(it))
    agg_first_it = c.aggregate(R.First(it))
    agg_piped_last = c.aggregate(
        c.call_func(iter, c.this).pipe(R.Last(c.this))
    )
    agg_mode_it = c.aggregate(R.Mode(it))
    gb_iter = c.group_by(c.this).aggregate(c.this).to_iter()
    iter_cases = [
        (c.iter(c.this), [[1, 2]], [[1, 2]]),
        (c.this.flatten(), [[[1], [2]]], [[1, 2]]),
        (
            c.this.iter_windows(2),
            [[1, 2, 3]],
            [[(1,), (1, 2), (2, 3), (3,)]],
        ),
        (c.zip(c.this, c.this), [[1, 2]], [[(1, 1), (2, 2)]]),
        (c.repeat(c.this, 2), [5], [[5, 5]]),
        (c.iter_mut(c.Mut.set_item("k", 1)), [[{}]], [[{"k": 1}]]),
        (c.call_func(map, int, c.this), [["1", "2"]], [[1, 2]]),
        (
            c.inline_expr("int(x) for x in {0}").pass_args(c.this),
            [["1", "2"]],
            [[1, 2]],
        ),
        (
            c.inline_expr("(int(x) for x in {0})").pass_args(c.this),
            [["1", "2"]],
            [[1, 2]],
        ),
        (
            c.inline_expr("int(x) for x in {0}")
            .pass_args(c.this)
            .pipe(c.this),
            [["1", "2"]],
            [[1, 2]],
        ),
        (c.this.take_while(c.this > 0), [[1, 2, 0, 3]], [[1, 2]]),
        (c.this.drop_while(c.this > 0), [[1, 2, 0, 3]], [[0, 3]]),
        (c.this.iter_unique(), [[1, 1, 2]], [[1, 2]]),
        (c.chunk_by(size=2), [[1, 2, 3]], [[[1, 2], [3]]]),
        (c.join(c.this, c.this, True, how="inner"), [[1]], [[(1, 1)]]),
        (gb_iter, [[1, 2, 1]], [[1, 2]]),
        (agg_array_iter, [[1, 2]], [[1, 2]]),
        (agg_last_it, [[[1, 2]]], [[1, 2]]),
        (agg_first_it, [[[1, 2]]], [[1, 2]]),
        (agg_piped_last, [[[1, 2]]], [[1, 2]]),
        (agg_mode_it, [[[1, 2]]], [[1, 2]]),
        (it.pipe(c.item()), [[1, 2]], [[1, 2]]),
        (it.pipe(c.attr()), [[1, 2]], [[1, 2]]),
        (c.item("missing", default=it), [[1, 2]], [[1, 2]]),
        (c.attr("missing", default=it), [[1, 2]], [[1, 2]]),
        (
            c.item("missing", default=c.call_func(iter, c.naive([1, 2]))),
            [{}],
            [[1, 2]],
        ),
        (
            c.if_(c.item("f"), it_a, it_b),
            [{"f": True, "a": [1, 2], "b": [3, 4]}],
            [[1, 2]],
        ),
        (
            c.if_multiple((c.item("f"), it_a), else_=it_b),
            [{"f": True, "a": [1, 2], "b": [3, 4]}],
            [[1, 2]],
        ),
        (it_a | it_b, [{"a": [1, 2], "b": [3, 4]}], [[1, 2]]),
        (it_a & it_b, [{"a": [1, 2], "b": [3, 4]}], [[3, 4]]),
        (c.eq(it), [[1, 2]], [[1, 2]]),
        (c.apply_func(iter, [c.this], {}), [[1, 2]], [[1, 2]]),
        (c.naive(iter).apply([c.this], {}), [[1, 2]], [[1, 2]]),
        (
            c.try_(c.item("missing")).except_(KeyError, it_a),
            [{"a": [1, 2]}],
            [[1, 2]],
        ),
        (c.try_(it).except_(KeyError, ()), [[1, 2]], [[1, 2]]),
        (it.expect(c.this.is_not(None)), [[1, 2]], [[1, 2]]),
        (
            c.this.dispatch(c.item("k"), {"a": it_a}, default=it_b),
            [{"k": "a", "a": [1, 2], "b": [3, 4]}],
            [[1, 2]],
        ),
        (
            c.this.dispatch(c.item("k"), {"a": it_a}),
            [{"k": "a", "a": [1, 2]}],
            [[1, 2]],
        ),
        (
            c.try_multiple(
                (c.call_func(iter, c.item("a")), KeyError),
                (c.call_func(iter, c.item("b")), KeyError),
            ),
            [{"b": [1, 2]}],
            [[1, 2]],
        ),
        (
            c.try_multiple(
                (c.call_func(iter, c.item("a")), KeyError),
                default=it_b,
            ),
            [{"b": [1, 2]}],
            [[1, 2]],
        ),
        (
            c.aggregate(c.reduce(chain, c.this, initial=())),
            [[[1], [2]]],
            [[1, 2]],
        ),
    ]
    for expr, data, expected in iter_cases:
        res = c.aggregate({"a": R.Array(expr), "b": R.Last(expr)}).execute(
            data
        )
        assert [list(x) for x in res["a"]] == expected
        assert list(res["b"]) == expected[0]

    # Piped c.try_multiple fallback iterator stays unshared across siblings.
    try_mult_it = c.try_multiple(
        (c.call_func(iter, c.item("a")), KeyError),
        (c.call_func(iter, c.item("b")), KeyError),
    )
    arr, last = c.aggregate(
        try_mult_it.pipe((R.Array(c.this), R.Last(c.this)))
    ).execute([{"b": [1, 2]}])
    assert [list(x) for x in arr] == [[1, 2]]
    assert list(last) == [1, 2]

    # Tuple/TupleComp/Grouper-tuple wrappers over iterators stay unshared.
    arr, last = c.aggregate(
        c.iter(c.this).pipe(
            (R.Array(c.tuple(c.this)), R.Last(c.tuple(c.this)))
        )
    ).execute([[1, 2]])
    assert [list(t[0]) for t in arr] == [[1, 2]]
    assert list(last[0]) == [1, 2]

    opt_tup = c.tuple(c.optional(it))
    arr, last = c.aggregate((R.Array(opt_tup), R.Last(opt_tup))).execute(
        [[1, 2]]
    )
    assert [list(t[0]) for t in arr] == [[1, 2]]
    assert list(last[0]) == [1, 2]

    arr, last = c.aggregate(
        c.tuple_comp(it).pipe((R.Array(c.this), R.Last(c.this)))
    ).execute([[[1, 2]]])
    assert [[list(x) for x in t] for t in arr] == [[[1, 2]]]
    assert [list(x) for x in last] == [[1, 2]]

    gb_tuple_it = (
        c.group_by(c.item("k"))
        .aggregate(R.Last(c.call_func(iter, c.item("v"))))
        .as_type(tuple)
    )
    gb_filtered_tuple_it = (
        c.group_by(c.item("k"))
        .aggregate(R.Last(c.call_func(iter, c.item("v"))))
        .filter(c.this.is_not(None), cast=tuple)
    )
    for gb_expr in (gb_tuple_it, gb_filtered_tuple_it):
        arr, last = c.aggregate((R.Array(gb_expr), R.Last(gb_expr))).execute(
            [[{"k": 1, "v": [1, 2]}]]
        )
        assert [[list(x) for x in t] for t in arr] == [[[1, 2]]]
        assert [list(x) for x in last] == [[1, 2]]

    it_v = c.call_func(iter, c.item("v"))
    for sorted_expr in (
        c.dict_comp(c.item("k"), it_v).sort(),
        c.tuple_comp((c.item("k"), it_v)).sort(),
    ):
        arr, last = c.aggregate(
            sorted_expr.pipe((R.Array(c.this), R.Last(c.this)))
        ).execute([[{"k": "a", "v": [1, 2]}]])
        assert list(dict(arr[0])["a"]) == [1, 2]
        assert list(dict(last)["a"]) == [1, 2]

    # Mutable displays, comprehensions, sorts, windows, and nested aggregates
    # must not alias across sibling reducers.
    agg_list_sum = c.aggregate([R.Sum(c.this)])
    agg_sum_list = c.aggregate(R.Sum(c.list(c.this)))
    agg_sum_init_list = c.aggregate(R.Sum(c.this, initial=list))
    agg_sum_or_none_init_list = c.aggregate(R.SumOrNone(c.this, initial=list))
    agg_pct_list = c.aggregate(
        R.Percentile(50, c.list(c.this), interpolation="lower")
    )
    agg_max_list = c.aggregate(R.Max(c.list(c.this)))
    agg_maxrow_list = c.aggregate(c.list(c.this).pipe(R.MaxRow(c.this)))
    agg_minrow_list = c.aggregate(c.list(c.this).pipe(R.MinRow(c.this)))
    agg_count_def_list = c.aggregate(R.Count(default=c.list()))
    agg_count_def_factory = c.aggregate(R.Count(default=list))
    agg_reduce_init_list = c.aggregate(
        c.reduce(
            lambda acc, x: acc.append(x) or acc,
            c.this,
            initial=list,
            default=None,
        )
    )
    agg_min_init_list = c.aggregate(R.Min(c.this, initial=list, default=None))
    agg_avg_def_list = c.aggregate(R.Average(c.this, default=list))
    agg_wavg_def_list = c.aggregate(R.Average(c.this, c.this, default=list))
    agg_gb_list = c.group_by(c.this).aggregate(R.Sum(c.this))
    agg_gb_dict = (
        c.group_by(c.item("k"))
        .aggregate((c.item("k"), R.Sum(c.item("v"))))
        .as_type(dict)
    )
    mutable_cases = [
        (c.list(c.item("x")), [{"x": 1}]),
        (c.dict(("k", c.item("x"))), [{"x": 1}]),
        (c.set(c.item("x")), [{"x": 1}]),
        (c.list_comp(c.this), [[1, 2]]),
        (c.dict_comp(c.this, c.this), [[1, 2]]),
        (c.dict_comp(c.this, c.this).sort(), [[2, 1]]),
        (c.set_comp(c.this), [[1, 2]]),
        (c.this.sort(), [[2, 1]]),
        (c.this.window(c.ReduceFuncs.Sum(c.this)).over(), [[1, 2]]),
        (c.list(c.this).tap(c.Mut.custom(c.this)), [1]),
        (c.item("missing", default=c.list()), [{}]),
        (c.date_parse("%Y-%m-%d", default=c.list()), ["not-a-date"]),
        (agg_list_sum, [[1, 2]]),
        (agg_sum_list, [[1, 2]]),
        (agg_sum_init_list, [[[1], [2]]]),
        (agg_sum_or_none_init_list, [[[1], [2]]]),
        (agg_pct_list, [[1, 2]]),
        (agg_max_list, [[1, 2]]),
        (agg_maxrow_list, [[1, 2]]),
        (agg_minrow_list, [[1, 2]]),
        (agg_count_def_list, [[]]),
        (agg_count_def_factory, [[]]),
        (agg_reduce_init_list, [[1, 2]]),
        (agg_min_init_list, [[[1]]]),
        (agg_avg_def_list, [[]]),
        (agg_wavg_def_list, [[]]),
        (agg_gb_list, [[1, 2]]),
        (agg_gb_dict, [[{"k": "a", "v": 1}]]),
    ]
    for expr, data in mutable_cases:
        res = c.aggregate({"a": R.First(expr), "b": R.Last(expr)}).execute(
            data
        )
        assert res["a"] == res["b"]
        assert res["a"] is not res["b"]

    # Tuple and TupleComp wrapping mutable lists keep elements non-aliased.
    a, b = c.aggregate(
        (R.First(c.tuple(c.list(c.this))), R.Last(c.tuple(c.list(c.this))))
    ).execute([1])
    assert a == ([1],) and b == ([1],) and a[0] is not b[0]

    a, b = c.aggregate(
        c.tuple_comp(c.list(c.this)).pipe((R.First(c.this), R.Last(c.this)))
    ).execute([[1]])
    assert a == ([1],) and b == ([1],) and a[0] is not b[0]

    # Non-shareable where expression (e.g. list display) also stays unshared.
    code_str = get_code_str(
        c.aggregate(
            {
                "a": R.Sum(c.item("x"), where=c.list(c.item("x"))),
                "b": R.Array(c.list(c.item("x"))),
            }
        ).gen_converter()
    )
    assert "_tmp" not in code_str

    # Positive scalar/reusable cases remain shareable.
    nested_sum = c.aggregate(R.Sum(c.this))
    nested_pct = c.aggregate(R.Percentile(50, c.this))
    nested_gb_tuple = (
        c.group_by(c.this).aggregate(R.Sum(c.this)).as_type(tuple)
    )
    nested_gb_filtered_tuple = (
        c.group_by(c.this)
        .aggregate(R.Sum(c.this))
        .filter(c.this > 0, cast=tuple)
    )
    shareable_cases = [
        (
            c.tuple(c.naive(1), c.item("x")),
            [{"x": 2}],
            ([(1, 2)], (1, 2)),
        ),
        (
            c.if_(c.item("f"), c.item("x"), c.naive(None)),
            [{"f": True, "x": 2}],
            ([2], 2),
        ),
        (
            c.call_func(sum, c.call_func(map, int, c.this)),
            [["1", "2"]],
            ([3], 3),
        ),
        (c.eq(c.item("a"), c.item("b")), [{"a": 1, "b": 1}], ([True], True)),
        (
            c.item("x").tap(c.Mut.custom(c.this)),
            [{"x": 5}],
            ([5], 5),
        ),
        (nested_sum, [[1, 2], [3, 4]], ([3, 7], 7)),
        (nested_pct, [[1, 3], [2, 4]], ([2.0, 3.0], 3.0)),
        (nested_gb_tuple, [[1, 2], [3]], ([(1, 2), (3,)], (3,))),
        (nested_gb_filtered_tuple, [[0, 2], [3]], ([(2,), (3,)], (3,))),
    ]
    for expr, data, expected in shareable_cases:
        spec = c.aggregate((R.Array(expr), R.Last(expr)))
        assert "_tmp0_" in get_code_str(spec.gen_converter())
        assert spec.execute(data) == expected

    # Piped TupleComp over scalars stays shareable.
    spec = c.aggregate(
        c.tuple_comp(c.item("x")).pipe((R.Array(c.this), R.Last(c.this)))
    )
    assert "_tmp0_" in get_code_str(spec.gen_converter())
    assert spec.execute([[{"x": 1}, {"x": 2}]]) == ([(1, 2)], (1, 2))

    # Trivial expressions (direct, piped, empty And, InputArg, group_by key)
    # never allocate a temporary; non-droppable what piped to constant DOES.
    for spec in [
        c.aggregate(c.naive(1).pipe(R.Max(c.this))),
        c.aggregate(c.naive(1).pipe(c.item()).pipe(R.Max(c.this))),
        c.aggregate(c.and_(default=True).pipe(R.Max(c.this))),
        c.aggregate((R.Sum(c.input_arg("k")), R.Max(c.input_arg("k")))),
        c.aggregate(
            (R.Array(c.and_(default=True)), R.Last(c.and_(default=True)))
        ),
        c.group_by(c.naive(1)).aggregate((c.naive(1), R.Sum(c.this))),
    ]:
        assert "_tmp" not in get_code_str(spec.gen_converter())

    # Non-inlined labeled pipe is not misclassified as trivial.
    labeled = c.naive(1).add_label("lbl")
    labeled_spec = c.aggregate((R.Sum(labeled), R.Max(labeled)))
    assert "_tmp0_" in get_code_str(labeled_spec.gen_converter())
    assert labeled_spec.execute([0, 0]) == (2, 1)

    # Non-droppable what piped to a constant is bindable and shared.
    side_calls = []

    def side(x):
        side_calls.append(x)
        return x

    piped_const = c.call_func(side, c.this).pipe(c.naive(None))
    assert c.aggregate((R.Array(piped_const), R.Last(piped_const))).execute(
        [1, 2]
    ) == ([None, None], None)
    assert side_calls == [1, 2]

    # Trivial shareable guards and non-retained non-shareable predicates merge
    # guard scopes and share sibling value expressions beneath them.
    for where_expr, rows, kwargs in [
        (c.input_arg("flag"), [{"x": 1}, {"x": 2}], {"flag": True}),
        (c.this, [{"x": 1}, {"x": 2}], {}),
        (
            c.item("tags", default=c.list()),
            [{"tags": [1], "x": 1}, {"x": 2}, {"tags": [2], "x": 3}],
            {},
        ),
    ]:
        val_calls = []

        def track(x, _log=val_calls):
            _log.append(x)
            return x

        v_expr = c.call_func(track, c.item("x"))
        res = c.aggregate(
            {
                "s": R.Sum(v_expr, where=where_expr),
                "m": R.Max(v_expr, where=where_expr),
            }
        ).execute(rows, **kwargs)
        assert res["s"] == sum(val_calls)
        assert res["m"] == max(val_calls)
        assert len(val_calls) == (2 if len(rows) == 3 else len(rows))


def test_output_shareability_compilation_memo_and_cleanup(monkeypatch):
    R = c.ReduceFuncs
    calls = 0

    orig_tuple = c.tuple(1).__class__._is_output_shareable
    orig_grouper = c.aggregate(R.Sum(c.this)).__class__._is_output_shareable

    def count_tuple(self, input_shareable, check):
        nonlocal calls
        calls += 1
        return orig_tuple(self, input_shareable, check)

    def count_grouper(self, input_shareable, check):
        nonlocal calls
        calls += 1
        return orig_grouper(self, input_shareable, check)

    monkeypatch.setattr(
        c.tuple(1).__class__, "_is_output_shareable", count_tuple
    )
    monkeypatch.setattr(
        c.aggregate(R.Sum(c.this)).__class__,
        "_is_output_shareable",
        count_grouper,
    )

    # 1. Shared nested aggregate diamond DAG: 2^15 paths without memoization,
    # while grouper_function_by_id keeps generated code linear in depth.
    v = c.item("x")
    for _ in range(15):
        v = c.aggregate((R.First(v), R.Last(v)))
    spec_diamond = c.aggregate((R.First(v), R.Last(v)))
    calls = 0
    conv_diamond = spec_diamond.gen_converter()
    assert calls < 60
    assert "_sharing_output_memo" not in conv_diamond.__globals__

    # 2. Wide reused nested aggregate across n outer reducers: O(n), not O(n^2).
    n = 20
    wide = c.aggregate(tuple(R.Sum(c.item(i)) for i in range(n)))
    spec_wide = c.aggregate(
        tuple(R.Max(wide) if i % 2 else R.Min(wide) for i in range(n))
    )
    calls = 0
    conv_wide = spec_wide.gen_converter()
    assert calls < 10
    assert "_sharing_output_memo" not in conv_wide.__globals__


def test_reducer_local_binding_for_non_shareable_expressions():
    R = c.ReduceFuncs

    # Single-reducer evaluation on one-shot iterator rows.
    assert c.aggregate(R.Max(c.list(c.call_func(sum, c.this)))).execute(
        [iter([1]), iter([3]), iter([2])]
    ) == [3]
    assert c.aggregate(R.Max(c.group_by(c.this).aggregate(c.this))).execute(
        [iter([1]), iter([2])]
    ) == [2]
    assert c.aggregate(
        c.list(c.call_func(sum, c.this)).pipe(R.MaxRow(c.this))
    ).execute([iter([1]), iter([3]), iter([2])]) == [3]
    assert c.aggregate(
        c.list_comp(c.this).pipe(R.MaxRow(1, where=c.this))
    ).execute([iter([]), iter([1, 2])]) == [1, 2]
    assert c.aggregate(
        c.list_comp(c.this).pipe(R.Last(c.this, where=c.this))
    ).execute([iter([1, 2]), iter([])]) == [1, 2]

    # Count(v, where=v), Mode(v), TopK(1, v) evaluate non-shareable v once/row.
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

    calls.clear()
    v_mode = c.call_func(iter, c.list(c.call_func(track_sum, c.this)))
    res_mode = c.aggregate(R.Mode(v_mode)).execute([iter([1]), iter([2])])
    assert list(res_mode) == [1]
    assert len(calls) == 2

    calls.clear()
    res_topk = c.aggregate(R.TopK(1, v_mode)).execute([iter([1]), iter([2])])
    assert [list(x) for x in res_topk] == [[1]]
    assert len(calls) == 2

    # Deterministic evaluation counts: Max(v) = 3, Max(v) + Min(v) = 6, distinct.
    calls.clear()

    def f(x):
        calls.append(x)
        return x

    v = c.list(c.call_func(f, c.this))
    assert c.aggregate(R.Max(v)).execute([1, 3, 2]) == [3]
    assert len(calls) == 3

    calls.clear()
    r_max, r_min = c.aggregate((R.Max(v), R.Min(v))).execute([1, 3, 2])
    assert (r_max, r_min) == ([3], [1])
    assert r_max is not r_min
    assert len(calls) == 6

    # Identical reducers still deduplicate into a single accumulator.
    calls.clear()
    dup_spec = c.aggregate((R.Max(v), R.Max(v)))
    dup_conv = dup_spec.gen_converter()
    assert "agg_data__v1" not in get_code_str(dup_conv)
    assert dup_conv([1, 3, 2]) == ([3], [3])
    assert len(calls) == 3

    # Predicate-only is-not-None guards merge across sibling reducers when
    # neither reducer retains the non-shareable result or matches where==value.
    calls.clear()
    pred_v = c.item("xs").pipe(
        c.aggregate(R.ArrayDistinct(c.call_func(f, c.this)))
    )
    res_pred = c.aggregate(
        (R.Count(pred_v), R.DictCount(c.item("region"), pred_v))
    ).execute(
        [
            {"region": "a", "xs": [1, 1]},
            {"region": "b", "xs": []},
            {"region": "a", "xs": [2]},
        ]
    )
    assert res_pred == (2, {"a": 2})
    assert calls == [1, 1, 2]

    # Non-shareable expression under a where guard is never hoisted above it.
    def boom(x):
        if x is None:
            raise ValueError("excluded")
        return x

    assert c.aggregate(
        R.Max(c.list(c.call_func(boom, c.this)), where=c.this.is_not(None))
    ).execute([None, 1, 3, None, 2]) == [3]

    # Distinct active non-shareable slots in Reduce stay independent.
    it = c.call_func(iter, c.this)
    assert (
        c.aggregate(
            c.reduce(
                lambda acc, a, b: acc + sum(a) + sum(b),
                it,
                it,
                initial=0,
            )
        ).execute([[1, 2], [3]])
        == 12
    )

    # Non-shareable group_by signatures stay independent across key slots.
    res_gb = c.group_by(it, it).aggregate((it, R.Count())).execute([[1, 2]])
    assert len(res_gb) == 1 and res_gb[0][1] == 1


def test_inline_expr_top_level_genexpr_vs_scalar_comprehension():
    R = c.ReduceFuncs

    # Scalar inline_expr wrapping a genexpr (sum(x for x in ...)) stays
    # shareable and evaluates once per row (even on single-use iterators).
    spec = c.aggregate(
        R.Max(c.inline_expr("sum(x for x in {})").pass_args(c.this))
    )
    assert "_tmp0_" in get_code_str(spec.gen_converter())
    assert spec.execute([iter([3])]) == 3
    assert spec.execute([[1, 2], [3, 4]]) == 7

    # Balanced non-outer parens + "for" inside a string literal stay shareable.
    spec = c.aggregate(
        {
            "a": R.Array(
                c.inline_expr("('for') + ({})").pass_args(c.item("a"))
            ),
            "m": R.Max(c.inline_expr("('for') + ({})").pass_args(c.item("a"))),
        }
    )
    assert "_tmp0_" in get_code_str(spec.gen_converter())
    assert spec.execute([{"a": "1"}, {"a": "2"}]) == {
        "a": ["for1", "for2"],
        "m": "for2",
    }

    # Top-level genexpr with unbalanced literal bracket inside an f-string
    # (PEP 701 FSTRING_MIDDLE on Python 3.12+) must still not be shared.
    fstr_gen = c.inline_expr('f"({{x}}" for x in {}').pass_args(c.this)
    arr_res, last_res = c.aggregate(
        (R.Array(fstr_gen), R.Last(fstr_gen))
    ).execute([[1, 2]])
    assert [list(x) for x in arr_res] == [["(1", "(2"]]
    assert list(last_res) == ["(1", "(2"]


def test_unhashable_callable_in_call_func():
    class UnhashableCallable:
        __hash__ = None

        def __call__(self, x):
            return x + 1

    fn = UnhashableCallable()
    spec = c.aggregate(
        {
            "s": c.ReduceFuncs.Sum(c.call_func(fn, c.this)),
            "m": c.ReduceFuncs.Max(c.call_func(fn, c.this)),
        }
    )
    assert spec.execute([1, 2, 3]) == {"s": 9, "m": 4}

    # functools.partial holding an unhashable dict has non-None __hash__ that
    # raises TypeError when hashed.
    def add_with_cfg(cfg, x):
        return x + cfg.get("delta", 1)

    partial_fn = functools.partial(add_with_cfg, {"delta": 2})
    spec = c.aggregate(
        {
            "s": c.ReduceFuncs.Sum(c.call_func(partial_fn, c.this)),
            "m": c.ReduceFuncs.Max(c.call_func(partial_fn, c.this)),
        }
    )
    assert spec.execute([1, 2, 3]) == {"s": 12, "m": 5}

    # Unhashable callable passed as initial=/default= on nested reducers.
    class UnhashableZero:
        __hash__ = None

        def __call__(self):
            return 0

    zero_fn = UnhashableZero()
    nested_init = c.aggregate(c.ReduceFuncs.Sum(c.this, initial=zero_fn))
    nested_def = c.aggregate(c.ReduceFuncs.Count(default=zero_fn))
    assert c.aggregate(
        (
            c.ReduceFuncs.Sum(nested_init),
            c.ReduceFuncs.Max(nested_init),
            c.ReduceFuncs.Sum(nested_def),
            c.ReduceFuncs.Max(nested_def),
        )
    ).execute([[1, 2], []]) == (3, 3, 2, 2)


@pytest.mark.skipif(sys.version_info < (3, 8), reason="walrus requires 3.8+")
def test_tmp_name_collision_safety():
    R = c.ReduceFuncs
    data = [{"x": 100, "y": 1}, {"x": 200, "y": 2}]

    # _tmp0_ in value expression walrus.
    spec = c.aggregate(
        {
            "a": R.Sum(
                c.inline_expr("(_tmp0_ := {0}) + 1").pass_args(c.item("x"))
            ),
            "b": R.Max(c.item("y")),
            "c": R.Sum(c.item("y")),
        }
    )
    assert spec.execute(data) == {"a": 302, "b": 2, "c": 3}

    # _tmp0_ in initial=.
    spec = c.aggregate(
        {
            "a": R.Sum(
                c.item("y"),
                initial=c.inline_expr("(_tmp0_ := {0})").pass_args(
                    c.item("x")
                ),
            ),
            "b": R.Max(c.item("y")),
        }
    )
    assert spec.execute(data) == {"a": 103, "b": 2}

    # _tmp0_ in Reduce(InlineExpr).
    spec = c.aggregate(
        {
            "a": c.reduce(
                c.inline_expr("{0} + (_tmp0_ := {1})"),
                c.item("x"),
                initial=0,
            ),
            "b": R.Max(c.item("y")),
            "c": R.Sum(c.item("y")),
        }
    )
    assert spec.execute(data) == {"a": 300, "b": 2, "c": 3}

    # _tmp0_ in default= / post-loop result expression.
    spec = c.aggregate(
        {
            "a": R.Sum(
                c.item("x"),
                where=c.item("y") > 10,
                default=c.inline_expr("(_tmp0_ := 99)"),
            ),
            "b": R.Max(c.item("y")),
            "c": R.Sum(c.item("y")),
        }
    )
    code_str = get_code_str(spec.gen_converter())
    assert "_tmp0_ = " not in code_str
    assert spec.execute(data) == {"a": 99, "b": 2, "c": 3}

    # _tmp0_ bound in init-only First must not be overwritten in aggregate loop 2.
    first_gen_expr = c.inline_expr(
        "((_tmp0_ := {}), (_tmp0_ + i for i in range(2)))[1]"
    ).pass_args(c.item("x"))
    spec = c.aggregate(
        {
            "first": R.First(first_gen_expr),
            "max_y": R.Max(c.item("y")),
        }
    )
    assert "_tmp0_ = " not in get_code_str(spec.gen_converter())
    res = spec.execute(data)
    assert list(res["first"]) == [100, 101]
    assert res["max_y"] == 2

    # _tmp0_ in group_by key.
    spec = c.group_by(
        c.inline_expr("(_tmp0_ := {0})").pass_args(c.item("y"))
    ).aggregate(
        {
            "k": c.inline_expr("(_tmp0_ := {0})").pass_args(c.item("y")),
            "s": R.Sum(c.item("x")),
            "m": R.Max(c.item("x")),
        }
    )
    assert spec.execute(data) == [
        {"k": 1, "s": 100, "m": 100},
        {"k": 2, "s": 200, "m": 200},
    ]


def _spec_lambda_bind():
    return c.aggregate(
        {
            "s": c.ReduceFuncs.Sum(c.item("x")),
            "m": c.ReduceFuncs.Max(c.item("x")),
            "b": c.ReduceFuncs.Array(
                c.inline_expr("(lambda _tmp0_: _tmp0_ * 10)({v})").pass_args(
                    v=c.item("y")
                )
            ),
            "t": c.ReduceFuncs.Sum(c.item("y")),
        }
    )


def _spec_comprehension_bind():
    return c.aggregate(
        {
            "arr": c.ReduceFuncs.Array(
                c.inline_expr("[_tmp0_ for _tmp0_ in {0}]").pass_args(
                    c.item("k")
                )
            ),
            "m": c.ReduceFuncs.Max(c.item("k")),
        }
    )


def _spec_where_guards():
    return c.aggregate(
        {
            "all_": c.ReduceFuncs.Sum(c.item("x")),
            "ok": c.ReduceFuncs.Sum(c.item("x"), where=c.item("ok")),
        }
    )


def _spec_nested_aggregate():
    inner = c.item("xs").pipe(
        c.aggregate(
            {
                "s": c.ReduceFuncs.Sum(c.item("a")),
                "m": c.ReduceFuncs.Max(c.item("a")),
            }
        )
    )
    return c.aggregate(
        {
            "inner": c.ReduceFuncs.Array(inner),
            "n": c.ReduceFuncs.Count(),
        }
    )


def _spec_piped_deferred():
    return c.aggregate(
        (
            c.item("a").pipe(c.ReduceFuncs.MaxRow(c.item("x"))),
            c.item("a").pipe(c.ReduceFuncs.MinRow(c.item("x"))),
        )
    )


def _spec_group_by_signature():
    return c.group_by(c.item("g")).aggregate(
        {
            "g": c.item("g"),
            "s": c.ReduceFuncs.Sum(c.item("g")),
            "x": c.ReduceFuncs.Sum(c.item("x")),
            "m": c.ReduceFuncs.Max(c.item("x")),
        }
    )


def _spec_group_by_multi_key():
    return c.group_by(c.item("g1"), c.item("g2")).aggregate(
        c.dict(
            c.spread(c.ReduceFuncs.Dict(c.item("g2"), c.item("x"))),
            ("g1", c.item("g1")),
            ("g2", c.item("g2")),
            ("s", c.ReduceFuncs.Sum(c.item("g1"))),
            ("m", c.ReduceFuncs.Max(c.item("x"))),
            ("r", c.reduce(lambda a, b: a + b, c.item("x"), initial=0)),
        )
    )


def _spec_wrapped_iterators():
    R = c.ReduceFuncs
    it = c.call_func(iter, c.item("xs"))
    expr = c.if_(c.item("ok"), it, c.call_func(iter, c.item("ys")))
    return c.aggregate(
        {
            "arr": R.Array(expr),
            "last": R.Last(expr),
            "tup": R.Array(c.tuple(it)),
            "tup_last": R.Last(c.tuple(it)),
        }
    )


def _spec_mutable_siblings():
    R = c.ReduceFuncs
    expr = c.tuple(c.list(c.item("x")))
    return c.aggregate(
        {
            "first": R.First(expr),
            "last": R.Last(expr),
            "max": R.Max(c.list(c.item("x"))),
            "min": R.Min(c.list(c.item("x"))),
        }
    )


def _materialize_outputs(obj):
    if isinstance(obj, dict):
        return {k: _materialize_outputs(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_materialize_outputs(v) for v in obj]
    if isinstance(obj, tuple):
        return tuple(_materialize_outputs(v) for v in obj)
    if hasattr(obj, "__next__"):
        return list(obj)
    return obj


@pytest.mark.parametrize(
    "make_spec, data",
    [
        (
            _spec_lambda_bind,
            [{"x": 1, "y": 6}, {"x": 2, "y": 7}],
        ),
        (
            _spec_comprehension_bind,
            [{"k": [("a", 1), ("b", 2)]}, {"k": [("c", 3)]}],
        ),
        (
            _spec_where_guards,
            [
                {"ok": True, "x": 1},
                {"ok": False, "x": 2},
                {"ok": True, "x": 3},
            ],
        ),
        (
            _spec_nested_aggregate,
            [{"xs": [{"a": 1}, {"a": 2}]}, {"xs": [{"a": 3}]}],
        ),
        (
            _spec_piped_deferred,
            [
                {"a": {"x": 1, "k": "first"}},
                {"a": {"x": 3, "k": "second"}},
                {"a": {"x": 2, "k": "mid"}},
            ],
        ),
        (
            _spec_group_by_signature,
            [{"g": 1, "x": 10}, {"g": 1, "x": 11}, {"g": 2, "x": 20}],
        ),
        (
            _spec_group_by_multi_key,
            [
                {"g1": 1, "g2": "a", "x": 10},
                {"g1": 1, "g2": "a", "x": 20},
                {"g1": 2, "g2": "b", "x": 5},
            ],
        ),
        (
            _spec_wrapped_iterators,
            [
                {"ok": True, "xs": [1, 2], "ys": [9]},
                {"ok": False, "xs": [3, 4], "ys": [5, 6]},
            ],
        ),
        (
            _spec_mutable_siblings,
            [{"x": 1}],
        ),
    ],
)
def test_sharing_on_off_same_output(monkeypatch, make_spec, data):
    with_sharing = make_spec().execute(data)
    if make_spec is _spec_mutable_siblings:
        with_sharing["first"][0].append(99)
        assert with_sharing["last"][0] == [1]
        with_sharing["max"].append(99)
        assert with_sharing["min"] == [1]
        with_sharing["first"][0].pop()
        with_sharing["max"].pop()
    materialized_on = _materialize_outputs(with_sharing)

    monkeypatch.setattr(
        "convtools._aggregations.plan_sharing", lambda *a, **k: SharingPlan()
    )
    without_sharing = _materialize_outputs(make_spec().execute(data))
    assert materialized_on == without_sharing


def _deep_getitem_row(value, depth):
    obj = value
    for i in range(depth - 1, -1, -1):
        row = [0] * (i + 1)
        row[i] = obj
        obj = row
    return obj


def test_deep_shared_getitem_compiles():
    depth = 500
    chain = c.item(*range(depth))
    spec = c.aggregate(
        {
            "a": c.ReduceFuncs.Sum(chain),
            "b": c.ReduceFuncs.Max(chain),
        }
    )
    converter = spec.gen_converter()
    data = [_deep_getitem_row(1, depth), _deep_getitem_row(2, depth)]
    assert converter(data) == {"a": 3, "b": 2}
