import functools
import math
import random
import statistics
import sys
import warnings
from collections import Counter
from datetime import date, datetime, timedelta
from decimal import Decimal
from fractions import Fraction
from itertools import chain, cycle
from operator import eq
from typing import List, Tuple

import pytest

from convtools import conversion as c
from convtools._base import BaseConversion, ConversionException
from convtools._columns import ColumnScope
from convtools._reducers import SingleExpressionReducer, SumReducer

from .utils import get_code_str


@pytest.fixture
def dict_series():
    return [
        {"name": "Nick", "value": 1},
        {"name": "Nick", "value": 2},
        {"name": "John", "value": 20},
        {"name": "John", "value": 21},
        {"name": "John", "value": 22},
    ]


@pytest.fixture
def series():
    random.seed(73)
    return [
        (random.randint(0, 100), random.randint(0, 10**9))
        for _ in range(10000)
    ]


def ordered_set(data):
    return list({x: 1 for x in data})


def weighted_average(samples: List[Tuple]):
    pairs = [(v, w) for v, w in samples if v is not None and w is not None]
    return sum(v * w for v, w in pairs) / sum(w for _, w in pairs)


def test_custom_reduce_initialization():
    with pytest.raises(TypeError):
        # initial is not provided
        c.reduce(lambda a, b: a + b, c.this)
    with pytest.raises(ValueError):
        # default is not provided, initial is a conversion, so it cannot be
        # used as default
        c.reduce(lambda a, b: a + b, c.this, initial=c.this)


def test_legacy_dict_reduce_approach(dict_series):
    output = c.aggregate(
        c.reduce(
            c.ReduceFuncs.DictSum,
            (c.item("name"), c.item("value")),
        )
    ).execute(dict_series)
    assert output == {
        "Nick": 3,
        "John": 63,
    }
    with pytest.raises(ValueError):
        c.ReduceFuncs.DictSum(c.this, c.this, c.this)
    with pytest.raises(ValueError):
        c.ReduceFuncs.DictSum({c.this, c.this})


def test_reducer_reuse(dict_series):
    f = lambda a, b: a + b
    reducer = c.reduce(f, c.item("value"), initial=0)
    reducer2 = c.reduce(
        f, c.item("value"), initial=0, where=c.or_(default=True)
    )
    output = (
        c.group_by(c.item("name"))
        .aggregate(
            (
                c.item("name"),
                reducer + 10,
                reducer2 + 20,
            )
        )
        .execute(dict_series)
    )
    assert output == [
        ("Nick", 13, 23),
        ("John", 73, 83),
    ]


def test_blank_aggregate(series):
    assert eq(
        c.group_by(c.item(0)).aggregate(c.item(0)).execute(series),
        list({x[0]: 1 for x in series}),
    )


def test_average(series):
    assert eq(
        c.aggregate(c.ReduceFuncs.Average(c.item(1))).execute(series),
        statistics.mean(x[1] for x in series),
    )


def test_average_with_group_by(series):
    assert eq(
        c.group_by(c.item(0))
        .aggregate(c.ReduceFuncs.Average(c.item(1)))
        .execute(series, debug=True),
        [
            statistics.mean(x[1] for x in series if x[0] == key)
            for key in ordered_set(x[0] for x in series)
        ],
    )


def test_average_of_empty_collection():
    assert c.aggregate(c.ReduceFuncs.Average(c.item(1))).execute([]) is None


def test_weighted_average(series):
    assert eq(
        c.aggregate(c.ReduceFuncs.Average(c.item(0), c.item(1))).execute(
            series
        ),
        weighted_average(series),
    )
    result = (
        c.group_by(c.item(0) // 5)
        .aggregate(
            [
                c.item(0) // 5,
                c.ReduceFuncs.Average(c.item(1)),
                c.ReduceFuncs.Average(
                    c.item(1), where=c.item(0) > 10, default=-1
                ),
            ]
        )
        .execute(zip(range(10), range(10)), debug=False)
    )
    assert result == [
        [0, 2, -1],
        [1, 7, -1],
    ]
    result = (
        c.group_by(c.item(0) // 5)
        .aggregate(
            [
                c.item(0) // 5,
                c.ReduceFuncs.Average(c.item(1), c.item(2)),
                c.ReduceFuncs.Average(
                    c.item(1), c.item(2), where=c.item(0) > 10, default=-1
                ),
            ]
        )
        .execute(zip(range(10), range(10), cycle([1, 2])), debug=False)
    )

    assert result == [
        [0, 2, -1],
        [1, 7, -1],
    ]


def test_weighted_average_with_group_by(series):
    assert eq(
        c.group_by(c.item(0))
        .aggregate(c.ReduceFuncs.Average(c.item(0), c.item(1)))
        .execute(series),
        [
            weighted_average([x for x in series if x[0] == key])
            for key in ordered_set(x[0] for x in series)
        ],
    )


def test_weighted_average_none_weight():
    """None weights skip the row (excluded from numerator and denominator)."""
    data = [
        {"v": 10, "w": None},
        {"v": 20, "w": 1},
    ]
    assert (
        c.aggregate(
            c.ReduceFuncs.Average(c.item("v"), weight=c.item("w"))
        ).execute(data)
        == 20.0
    )

    # None weight combined with where= filter still works
    data_where = [
        {"v": 10, "w": None, "ok": True},
        {"v": 30, "w": 1, "ok": False},
        {"v": 20, "w": 1, "ok": True},
    ]
    assert (
        c.aggregate(
            c.ReduceFuncs.Average(
                c.item("v"), weight=c.item("w"), where=c.item("ok")
            )
        ).execute(data_where)
        == 20.0
    )

    # group_by path uses different reducer codegen
    data_grouped = [
        {"g": "a", "v": 10, "w": None},
        {"g": "a", "v": 20, "w": 1},
        {"g": "b", "v": 5, "w": None},
        {"g": "b", "v": 15, "w": 2},
    ]
    result = (
        c.group_by(c.item("g"))
        .aggregate(
            {
                "g": c.item("g"),
                "avg": c.ReduceFuncs.Average(c.item("v"), weight=c.item("w")),
            }
        )
        .execute(data_grouped)
    )
    assert {row["g"]: row["avg"] for row in result} == {"a": 20.0, "b": 15.0}

    # All weights None → weight sum is 0, returns default
    assert (
        c.aggregate(
            c.ReduceFuncs.Average(c.item("v"), weight=c.item("w"))
        ).execute([{"v": 1, "w": None}, {"v": 2, "w": None}])
        is None
    )
    assert (
        c.aggregate(
            c.ReduceFuncs.Average(c.item("v"), weight=c.item("w"), default=-1)
        ).execute([{"v": 1, "w": None}, {"v": 2, "w": None}])
        == -1
    )


def test_weighted_average_where_skips_row_before_value():
    assert (
        c.aggregate(
            c.ReduceFuncs.Average(c.item("v"), c.item("w"), where=c.item("ok"))
        ).execute([{"ok": False}])
        is None
    )

    def boom(_x):
        raise AssertionError("value evaluated on excluded row")

    assert (
        c.aggregate(
            c.ReduceFuncs.Average(
                c.call_func(boom, c.item("v")),
                c.item("w"),
                where=c.item("ok"),
            )
        ).execute([{"ok": False, "v": 1, "w": 1}])
        is None
    )


def test_weighted_average_skips_none_value_and_weight():
    avg = c.aggregate(c.ReduceFuncs.Average(c.item(0), c.item(1)))
    assert avg.execute([(None, 2), (None, 3)]) is None
    assert avg.execute([(1, 2), (None, 3), (3, 1)]) == 5 / 3
    assert avg.execute([(1, None), (3, 1)]) == 3.0

    data = [(None, 1), (1, 1), (None, 1), (2, 1), (0, 1), (3, 1)]
    assert c.aggregate(c.ReduceFuncs.Average(c.item(0))).execute(
        data
    ) == c.aggregate(c.ReduceFuncs.Average(c.item(0), c.item(1))).execute(data)


def test_weighted_average_group_key_and_callable_default():
    assert c.group_by(c.item(0)).aggregate(
        c.ReduceFuncs.Average(c.item(1), weight=c.item(2), default=c.item(0))
    ).execute([(1, 2, 0)]) == [1]
    # a callable default is called, like every other reducer
    assert (
        c.aggregate(
            c.ReduceFuncs.Average(c.item(0), weight=c.item(1), default=list)
        ).execute([])
        == []
    )
    assert (
        c.aggregate(c.ReduceFuncs.Average(c.item(0), default=list)).execute([])
        == []
    )


class _MutatingWeight:
    def __init__(self, value):
        self.value = value
        self.iadd_called = False

    def __iadd__(self, other):
        self.iadd_called = True
        self.value += getattr(other, "value", other)
        return self

    def __add__(self, other):
        return _MutatingWeight(self.value + getattr(other, "value", other))

    def __mul__(self, other):
        return _MutatingWeight(self.value * getattr(other, "value", other))

    def __rmul__(self, other):
        return _MutatingWeight(getattr(other, "value", other) * self.value)

    def __truediv__(self, other):
        return self.value / getattr(other, "value", other)


def test_weighted_average_does_not_mutate_weight_objects():
    weights = [_MutatingWeight(1), _MutatingWeight(3)]
    data = [{"v": 2, "w": weights[0]}, {"v": 4, "w": weights[1]}]
    result = c.aggregate(
        {
            "avg": c.ReduceFuncs.Average(c.item("v"), weight=c.item("w")),
            "ws": c.ReduceFuncs.Array(c.item("w")),
        }
    ).execute(data)
    assert result["avg"] == 3.5
    assert result["ws"] is not None
    assert [w.value for w in weights] == [1, 3]
    assert not any(w.iadd_called for w in weights)
    assert [w.value for w in result["ws"]] == [1, 3]
    assert not any(w.iadd_called for w in result["ws"])


def _count_row_item(code_str, key):
    return code_str.count('row_["%s"]' % key) + code_str.count(
        "row_['%s']" % key
    )


def test_weighted_average_evaluates_value_and_weight_once():
    R = c.ReduceFuncs
    v, w = c.item("v"), c.item("w")
    spec = c.aggregate(R.Average(v, weight=w))
    code_str = get_code_str(spec.gen_converter())
    n_loops = code_str.count("for row_")
    assert n_loops >= 1
    assert _count_row_item(code_str, "v") == n_loops
    assert _count_row_item(code_str, "w") == n_loops

    spec = c.group_by(c.item("g")).aggregate(
        R.Average(v, weight=w, where=c.item("ok"))
    )
    code_str = get_code_str(spec.gen_converter())
    n_loops = code_str.count("for row_")
    assert n_loops >= 1
    assert _count_row_item(code_str, "v") == n_loops
    assert _count_row_item(code_str, "w") == n_loops

    spec = c.group_by(c.item("g")).aggregate(
        {
            "g": c.item("g"),
            "avg": R.Average(v, weight=w),
            "s": R.Sum(v),
        }
    )
    assert spec.execute(
        [
            {"g": "a", "v": 10, "w": 1},
            {"g": "a", "v": 20, "w": 3},
        ]
    ) == [{"g": "a", "avg": 17.5, "s": 30}]


def test_sum_aggregate_group_by_parity():
    data = [timedelta(1), timedelta(2)]
    expected = timedelta(days=3)
    assert c.aggregate(c.ReduceFuncs.Sum(c.this)).execute(data) == expected
    assert (
        c.group_by().aggregate(c.ReduceFuncs.Sum(c.this)).execute(data)
        == expected
    )
    assert c.aggregate(c.ReduceFuncs.Sum(c.this)).execute([]) == 0
    assert c.aggregate(c.ReduceFuncs.Sum(c.this)).execute([None]) == 0
    assert (
        c.aggregate(c.ReduceFuncs.Sum(c.this, where=c.this > 1)).execute(
            [1, 2, 3]
        )
        == 5
    )
    assert c.aggregate(c.ReduceFuncs.Sum(c.this)).execute(
        [Decimal("1.1"), Decimal("2.2")]
    ) == Decimal("3.3")
    assert c.aggregate(c.ReduceFuncs.Sum(c.this)).execute(["a", "b"]) == "ab"
    assert (
        c.group_by().aggregate(c.ReduceFuncs.Sum(c.this)).execute(["a", "b"])
        == "ab"
    )


def test_mode(series):
    assert eq(
        c.aggregate(c.ReduceFuncs.Mode(c.item(0))).execute(series),
        statistics.mode(x[0] for x in series),
    )


def test_mode_tie_first_encountered():
    assert c.aggregate(c.ReduceFuncs.Mode(c.this)).execute([1, 2, 2, 1]) == 1


def test_mode_with_groupby():
    series = [(0, 1), (0, 1), (0, 2), (1, 1), (1, 2), (1, 2)]

    assert eq(
        (
            c.group_by(c.item(0))
            .aggregate(c.ReduceFuncs.Mode(c.item(1)))
            .execute(series)
        ),
        [
            statistics.mode([x[1] for x in series if x[0] == key])
            for key in ordered_set(x[0] for x in series)
        ],
    )


@pytest.mark.parametrize("k", [1, 5, 10**9])
def test_top_k(series, k):
    assert eq(
        c.aggregate(c.ReduceFuncs.TopK(k, c.item(1))).execute(series),
        [x[0] for x in Counter(x[1] for x in series).most_common(k)],
    )


def test_top_k_extra():
    assert c.aggregate(c.ReduceFuncs.TopK(2, c.this)).execute(
        [None] * 4 + [3, 3, 3, 2, 2, 1],
        debug=False,
    ) == [3, 2]


def test_topk_tie_insertion_order():
    assert c.aggregate(c.ReduceFuncs.TopK(2, c.this)).execute(
        ["a", "b", "b", "a", "c"]
    ) == ["a", "b"]


@pytest.mark.parametrize("k", [0, -1])
def test_top_k_non_positive_int(k):
    with pytest.raises(ValueError):
        c.aggregate(c.ReduceFuncs.TopK(k, c.this)).execute([1, 2]),


@pytest.mark.parametrize("k", [c.item(1), "abc"])
def test_top_k_invalid_input(k):
    with pytest.raises(TypeError):
        c.aggregate(c.ReduceFuncs.TopK(k, c.this)).execute([1, 2]),


@pytest.mark.parametrize("k", [1, 5])
def test_top_k_with_group_by(series, k):
    assert eq(
        c.group_by(c.item(0))
        .aggregate(c.ReduceFuncs.TopK(k, c.item(1)))
        .execute(series),
        [
            [
                x[0]
                for x in Counter(
                    x[1] for x in series if x[0] == key
                ).most_common(k)
            ]
            for key in ordered_set(x[0] for x in series)
        ],
    )


def test_median(series):
    assert eq(
        c.aggregate(c.ReduceFuncs.Median(c.item(1))).execute(series),
        statistics.median(x[1] for x in series),
    )


def test_median_with_group_by(series):
    assert eq(
        c.group_by(c.item(0))
        .aggregate(c.ReduceFuncs.Median(c.item(1)))
        .execute(series),
        [
            statistics.median(x[1] for x in series if x[0] == key)
            for key in ordered_set(x[0] for x in series)
        ],
    )


def test_multiple_aggregations(dict_series):
    assert (
        c.aggregate(c.ReduceFuncs.Array(c.item("name")))
        .pipe(
            c.aggregate(c.ReduceFuncs.ArrayDistinct(c.this)).pipe(
                c.aggregate(c.ReduceFuncs.Max(c.this))
            )
        )
        .execute(dict_series, debug=False)
        == "Nick"
    )


def test_reducer_inlining(dict_series):
    def f():
        f.number_of_calls += 1
        if f.number_of_calls > f.max_number_of_calls:
            raise Exception
        return []

    f.max_number_of_calls = 1
    f.number_of_calls = 0

    converter = c.aggregate(
        c.ReduceFuncs.Array(
            c.item("name"), default=f, where=c.item("value") < 0
        ).pipe(
            c.if_(
                if_true=c.this,
                if_false=c.this,
            )
        )
    ).gen_converter()
    assert converter(dict_series) == []


def test_group_by_key_edge_case():
    with pytest.raises(ValueError):
        c.this.add_label("row").pipe(c.ReduceFuncs.Count())
    with pytest.raises(ValueError):
        (c.this.add_label("row") + 1).pipe(c.ReduceFuncs.Count() + 1)
    with pytest.raises(ValueError):
        c.this.pipe(c.ReduceFuncs.Count(), label_input="row")
    data = [
        (0, 1),
        (1, 2),
    ]
    assert c.group_by(c.item(0)).aggregate(
        c.if_(c.item(1), c.item(1), c.item(1)).pipe(
            (c.ReduceFuncs.Sum(c.this) / c.ReduceFuncs.Count(c.this)).pipe(
                c.this + 10
            )
        )
    ).gen_converter(debug=False)(data) == [11, 12]
    assert c.group_by(c.item(0)).aggregate(
        c.item(1)
        .pipe(c.ReduceFuncs.Sum(c.this))
        .pipe(c.this, label_output="count")
    ).gen_converter(debug=False)(data) == [1, 2]
    assert c.group_by().aggregate(1).execute([0]) == 1


def test_nested_group_by():
    data = [
        [0, [1, 2, 3]],
        [0, [4, 5, 6]],
        [1, [2, 3, 4]],
    ]
    assert c.group_by(c.item(0)).aggregate(
        (
            c.item(0),
            c.ReduceFuncs.Sum(
                c.item(1).pipe(c.aggregate(c.ReduceFuncs.Sum(c.this)))
            ),
        )
    ).execute(data, debug=False) == [
        (0, 21),
        (1, 9),
    ]
    agg_conv = c.aggregate(c.ReduceFuncs.Sum(c.this))
    assert c.group_by(c.item(0)).aggregate(
        (
            c.item(0),
            c.if_(
                c.item(1),
                c.item(1),
                c.item(1),
            ).pipe(
                c.if_(
                    c.this,
                    c.this,
                    c.this,
                ).pipe(
                    c.ReduceFuncs.Sum(
                        c.if_(
                            c.this,
                            c.this,
                            c.this,
                        )
                        .pipe((agg_conv, agg_conv))
                        .pipe(c.item(1))
                    ).pipe(
                        c.if_(
                            c.this,
                            c.this,
                            c.this,
                        )
                    ),
                )
            ),
        )
    ).execute(data, debug=False) == [
        (0, 21),
        (1, 9),
    ]

    summer = c.aggregate(c.ReduceFuncs.Sum(c.this))

    merger = c.aggregate(
        {
            "value1": c.ReduceFuncs.First(
                c.item("value1"), where=c("value1").in_(c.this)
            ),
            "value2": c.ReduceFuncs.First(
                c.item("value2"), where=c("value2").in_(c.this)
            ).pipe(c.if_(c.this, c.this.pipe(summer))),
        }
    )
    converter = (
        c.group_by(c.item("id_"))
        .aggregate(
            {
                "id_": c.item("id_"),
                "data": c.ReduceFuncs.Array(c.this).pipe(merger),
            }
        )
        .gen_converter(debug=False)
    )
    assert converter(
        [
            {"id_": 1, "value1": 2},
            {"id_": 2, "value1": 3},
            {"id_": 2, "value2": [1, 2, 3]},
        ]
    ) == [
        {"id_": 1, "data": {"value1": 2, "value2": None}},
        {"id_": 2, "data": {"value1": 3, "value2": 6}},
    ]

    def g():
        yield 1
        raise Exception

    assert (
        c.aggregate(c.ReduceFuncs.First(c.this)).execute(g(), debug=False)
    ) == 1


def test_aggregate_no_init_loops():
    converter = c.aggregate(
        {
            "first_a": c.ReduceFuncs.First(c.item("a"), where=c.item("b") > 0),
            "list_b": c.ReduceFuncs.Array(c.item("b"), where=c.item("a") > 0),
        }
    ).gen_converter(debug=False)
    assert converter(
        [
            {"a": 1, "b": 0},
            {"a": 2, "b": 1},
            {"a": 3, "b": 2},
            {"a": 4, "b": 3},
        ],
    ) == {
        "first_a": 2,
        "list_b": [0, 1, 2, 3],
    }


def test_array_sorted():
    assert c.aggregate(c.ReduceFuncs.ArraySorted(c.this)).execute(
        [3, 1, 2]
    ) == [1, 2, 3]
    assert c.aggregate(
        c.ReduceFuncs.ArraySorted(c.this, reverse=True)
    ).execute([3, 1, 2]) == [3, 2, 1]
    assert c.aggregate(
        c.ReduceFuncs.ArraySorted(c.this, key=c.sorting_key(c.this.desc()))
    ).execute([3, 1, 2]) == [3, 2, 1]


def test_aggregate_percentile():
    converter = c.aggregate(
        (
            c.ReduceFuncs.Percentile(50, c.this),
            c.ReduceFuncs.Percentile(100, c.this),
        )
    ).gen_converter()
    assert converter(range(10)) == (4.5, 9)
    assert converter(range(11)) == (5, 10)
    converter = c.aggregate(
        (
            c.ReduceFuncs.Percentile(0, c.this, interpolation="linear"),
            c.ReduceFuncs.Percentile(49, c.this, interpolation="linear"),
            c.ReduceFuncs.Percentile(50, c.this, interpolation="linear"),
            c.ReduceFuncs.Percentile(51, c.this, interpolation="linear"),
            c.ReduceFuncs.Percentile(100, c.this, interpolation="linear"),
            #
            c.ReduceFuncs.Percentile(0, c.this, interpolation="lower"),
            c.ReduceFuncs.Percentile(49, c.this, interpolation="lower"),
            c.ReduceFuncs.Percentile(50, c.this, interpolation="lower"),
            c.ReduceFuncs.Percentile(51, c.this, interpolation="lower"),
            c.ReduceFuncs.Percentile(100, c.this, interpolation="lower"),
            #
            c.ReduceFuncs.Percentile(0, c.this, interpolation="higher"),
            c.ReduceFuncs.Percentile(49, c.this, interpolation="higher"),
            c.ReduceFuncs.Percentile(50, c.this, interpolation="higher"),
            c.ReduceFuncs.Percentile(51, c.this, interpolation="higher"),
            c.ReduceFuncs.Percentile(100, c.this, interpolation="higher"),
            #
            c.ReduceFuncs.Percentile(0, c.this, interpolation="midpoint"),
            c.ReduceFuncs.Percentile(49, c.this, interpolation="midpoint"),
            c.ReduceFuncs.Percentile(50, c.this, interpolation="midpoint"),
            c.ReduceFuncs.Percentile(51, c.this, interpolation="midpoint"),
            c.ReduceFuncs.Percentile(100, c.this, interpolation="midpoint"),
            #
            c.ReduceFuncs.Percentile(0, c.this, interpolation="nearest"),
            c.ReduceFuncs.Percentile(49, c.this, interpolation="nearest"),
            c.ReduceFuncs.Percentile(50, c.this, interpolation="nearest"),
            c.ReduceFuncs.Percentile(51, c.this, interpolation="nearest"),
            c.ReduceFuncs.Percentile(100, c.this, interpolation="nearest"),
        )
    ).gen_converter()
    assert converter(range(9, -1, -1)) == (
        # linear
        0,
        4.41,
        4.5,
        4.59,
        9,
        # lower
        0,
        4,
        4,
        4,
        9,
        # higher
        0,
        5,
        5,
        5,
        9,
        # midpoint
        0,
        4.5,
        4.5,
        4.5,
        9,
        # nearest
        0,
        4,
        4,
        5,
        9,
    )

    with pytest.raises(TypeError):
        c.ReduceFuncs.Percentile("asd", c.this)
    with pytest.raises(ValueError):
        c.ReduceFuncs.Percentile(200, c.this)
    with pytest.raises(ValueError):
        c.ReduceFuncs.Percentile(10, c.this, interpolation="asd")

    f = c.aggregate(c.ReduceFuncs.Percentile(50, c.this)).gen_converter()
    assert f([4, 2, 3, 1]) == 2.5
    assert f([None, 4, 2, 3, 1]) == 2.5

    assert (
        c.aggregate(
            c.ReduceFuncs.Percentile(70, c.this, interpolation="higher")
        ).execute(list(range(11)))
        == 7
    )


def _percentile_index_fraction(n, p):
    return Fraction((n - 1) * p, 100)


def _ref_percentile_lower(data, p):
    return data[int(_percentile_index_fraction(len(data), p))]


def _ref_percentile_higher(data, p):
    index = _percentile_index_fraction(len(data), p)
    left_index = int(index)
    if Fraction(left_index) == index:
        return data[left_index]
    return data[left_index + 1]


def _ref_percentile_nearest(data, p):
    return data[round((len(data) - 1) * p / 100)]


def _ref_percentile_midpoint(data, p):
    index = _percentile_index_fraction(len(data), p)
    left_index = int(index)
    if Fraction(left_index) == index:
        return data[left_index]
    left_value = data[left_index]
    return left_value + (data[left_index + 1] - left_value) / 2


def test_percentile_integer_index_matches_fraction():
    interpolations = (
        ("lower", _ref_percentile_lower),
        ("higher", _ref_percentile_higher),
        ("nearest", _ref_percentile_nearest),
        ("midpoint", _ref_percentile_midpoint),
    )
    converters = {
        (interpolation, p): c.aggregate(
            c.ReduceFuncs.Percentile(p, c.this, interpolation=interpolation)
        ).gen_converter()
        for interpolation, _ in interpolations
        for p in range(101)
    }
    for n in range(1, 151):
        data = list(range(n))
        for interpolation, reference in interpolations:
            for p in range(101):
                got = converters[(interpolation, p)](data)
                expected = reference(data, p)
                if interpolation == "midpoint":
                    assert got == pytest.approx(expected)
                else:
                    assert got == expected


@pytest.mark.parametrize("n", range(1, 12))
@pytest.mark.parametrize("p", range(0, 101, 5))
def test_percentile_nearest_half_to_even(n, p):
    data = list(range(n))
    got = c.aggregate(
        c.ReduceFuncs.Percentile(p, c.this, interpolation="nearest")
    ).execute(data)
    assert got == data[round((n - 1) * p / 100)]


def test_group_by_percentile():
    input_data = [
        {"key": key, "value": value}
        for index, key in enumerate("abc")
        for value in range(index + 90, -1, -1)
    ]
    c_round = c.call_func(round, c.this, 2)
    result = (
        c.group_by(c.item("key"))
        .aggregate(
            {
                "key": c.item("key"),
                "min": c.ReduceFuncs.Percentile(0, c.item("value")).pipe(
                    c_round
                ),
                "min2": c.ReduceFuncs.Percentile(
                    0, c.item("value"), where=c.and_(default=True)
                ).pipe(c_round),
                "percentile_5": c.ReduceFuncs.Percentile(
                    5, c.item("value")
                ).pipe(c_round),
                "median": c.ReduceFuncs.Percentile(50, c.item("value")).pipe(
                    c_round
                ),
                "percentile_95": c.ReduceFuncs.Percentile(
                    95, c.item("value")
                ).pipe(c_round),
                "max": c.ReduceFuncs.Percentile(100, c.item("value")).pipe(
                    c_round
                ),
            }
        )
        .execute(input_data, debug=False)
    )

    assert result == [
        {
            "key": "a",
            "max": 90,
            "median": 45.0,
            "min": 0.0,
            "min2": 0.0,
            "percentile_5": 4.5,
            "percentile_95": 85.5,
        },
        {
            "key": "b",
            "max": 91,
            "median": 45.5,
            "min": 0.0,
            "min2": 0.0,
            "percentile_5": 4.55,
            "percentile_95": 86.45,
        },
        {
            "key": "c",
            "max": 92,
            "median": 46.0,
            "min": 0.0,
            "min2": 0.0,
            "percentile_5": 4.6,
            "percentile_95": 87.4,
        },
    ]


def test_conditional_init_merges():
    converter = (
        c.group_by(c.item(0))
        .aggregate(
            [
                c.ReduceFuncs.First(c.item(1)),
                c.ReduceFuncs.First(c.item(2)),
                c.ReduceFuncs.Min(c.item(1)),
                c.ReduceFuncs.Max(c.item(1)),
                c.ReduceFuncs.Min(c.item(2)),
                c.ReduceFuncs.Max(c.item(2)),
                c.ReduceFuncs.DictMin(c.item(0), c.item(1)),
                c.ReduceFuncs.DictMin(c.item(0), c.item(2)),
                c.ReduceFuncs.DictMax(c.item(0), c.item(1)),
                c.ReduceFuncs.DictMax(c.item(0), c.item(2)),
                c.ReduceFuncs.MaxRow(c.item(2)),
                c.ReduceFuncs.MaxRow(c.item(2), where=c.item(0) == 1).item(-1),
            ]
        )
        .gen_converter(debug=False)
    )
    result = converter(
        [
            [1, 2, None],
            [1, 1, 4],
            [1, None, 3],
        ]
    )
    assert result == [
        [2, None, 1, 2, 3, 4, {1: 1}, {1: 3}, {1: 2}, {1: 4}, [1, 1, 4], 4]
    ]

    min_1 = c.ReduceFuncs.Min(c.item(1))
    converter = (
        c.group_by(c.item(0))
        .aggregate(
            [
                min_1,
                min_1 + 1,
            ]
        )
        .gen_converter(debug=False)
    )
    assert converter([[1, 5], [1, 2]]) == [[2, 3]]


def test_reducer_defaultdict_locking():
    result = c.aggregate(
        (
            c.ReduceFuncs.DictArray(c.this, c.this),
            c.ReduceFuncs.DictSum(c.this, c.this),
            c.ReduceFuncs.DictSumOrNone(c.this, c.this),
        )
    ).execute(range(10))
    for data in result:
        with pytest.raises(KeyError):
            data[11]


def test_reducer_bad_number_of_expressions():
    with pytest.raises(ValueError):
        c.aggregate(c.ReduceFuncs.Sum()).gen_converter()

    with pytest.raises(ValueError):
        c.aggregate(
            c.ReduceFuncs.DictLast(c.this, c.this, c.this)
        ).gen_converter()

    assert c.aggregate(c.ReduceFuncs.DictCount((c.this, c.this))).execute(
        [1, 1, 2]
    ) == {1: 2, 2: 1}
    with pytest.raises(ValueError):
        c.aggregate(
            c.ReduceFuncs.DictCount(c.this, c.this, c.this)
        ).gen_converter()

    with pytest.raises(TypeError):
        c.reduce(lambda a, b: a + b, default=0)


# test_group_by_reducers_reuse
# test_aggregate_reducers_reuse
def test_group_by_dict_reducer_optimization():
    def gen_reducers(idx_start, number, *, with_side_effect):
        return {
            f"f{idx_start+i:02}": (
                c.ReduceFuncs.DictSum(
                    c.item(0, idx_start + i), c.item(1, idx_start + i)
                )
                if with_side_effect
                else c.ReduceFuncs.Sum(c.item(1, idx_start + i))
            )
            for i in range(number)
        }

    get_data_by_purchaser = c.aggregate(
        {
            **gen_reducers(0, 3, with_side_effect=False),
            **gen_reducers(3, 3, with_side_effect=True),
            **gen_reducers(6, 3, with_side_effect=False),
            **gen_reducers(9, 3, with_side_effect=True),
        }
    )

    converter = get_data_by_purchaser.gen_converter(debug=False)
    data = [
        [
            list(range(12)),
            list(range(12, 24)),
        ],
        [
            list(range(24, 36)),
            list(range(36, 48)),
        ],
    ]
    result = converter(data)
    assert result == {
        "f00": 48,
        "f01": 50,
        "f02": 52,
        "f03": {3: 15, 27: 39},
        "f04": {4: 16, 28: 40},
        "f05": {5: 17, 29: 41},
        "f06": 60,
        "f07": 62,
        "f08": 64,
        "f09": {9: 21, 33: 45},
        "f10": {10: 22, 34: 46},
        "f11": {11: 23, 35: 47},
    }


# FirstN / LastN reducer tests


@pytest.mark.parametrize("n", [0, -1, -100])
def test_firstn_lastn_invalid_n(n):
    with pytest.raises(ValueError):
        c.ReduceFuncs.FirstN(n, c.this)
    with pytest.raises(ValueError):
        c.ReduceFuncs.LastN(n, c.this)


@pytest.mark.parametrize("n", ["abc", 1.5, c.item(0)])
def test_firstn_lastn_non_integer_n(n):
    with pytest.raises(TypeError):
        c.ReduceFuncs.FirstN(n, c.this)
    with pytest.raises(TypeError):
        c.ReduceFuncs.LastN(n, c.this)


def test_firstn_aggregate():
    assert c.aggregate(c.ReduceFuncs.FirstN(3, c.this)).execute(range(10)) == [
        0,
        1,
        2,
    ]


def test_lastn_aggregate():
    assert c.aggregate(c.ReduceFuncs.LastN(3, c.this)).execute(range(10)) == [
        7,
        8,
        9,
    ]


def test_firstn_empty():
    assert c.aggregate(c.ReduceFuncs.FirstN(5, c.this)).execute([]) is None


def test_lastn_empty():
    assert c.aggregate(c.ReduceFuncs.LastN(5, c.this)).execute([]) is None


def test_firstn_n_exceeds_items():
    assert c.aggregate(c.ReduceFuncs.FirstN(100, c.this)).execute(
        range(5)
    ) == [0, 1, 2, 3, 4]


def test_lastn_n_exceeds_items():
    assert c.aggregate(c.ReduceFuncs.LastN(100, c.this)).execute(range(5)) == [
        0,
        1,
        2,
        3,
        4,
    ]


def test_firstn_with_default():
    assert (
        c.aggregate(c.ReduceFuncs.FirstN(3, c.this, default=[])).execute([])
        == []
    )


def test_lastn_with_default():
    assert (
        c.aggregate(c.ReduceFuncs.LastN(3, c.this, default=[])).execute([])
        == []
    )


def test_minrow_initial_warns_once():
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        c.aggregate(c.ReduceFuncs.MinRow(c.this, initial=1))
    deprecations = [
        w for w in caught if issubclass(w.category, DeprecationWarning)
    ]
    assert len(deprecations) == 1


def test_firstn_initial_no_longer_seeds():
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        conv = c.aggregate(
            c.ReduceFuncs.FirstN(2, c.this, initial=[0])
        ).gen_converter()
    deprecations = [
        w for w in caught if issubclass(w.category, DeprecationWarning)
    ]
    assert len(deprecations) == 1
    assert conv([1, 2, 3]) == [1, 2]
    assert conv([]) == [0]


def test_lastn_initial_empty_input():
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        conv = c.aggregate(
            c.ReduceFuncs.LastN(2, c.this, initial=[0])
        ).gen_converter()
    deprecations = [
        w for w in caught if issubclass(w.category, DeprecationWarning)
    ]
    assert len(deprecations) == 1
    assert conv([1, 2, 3]) == [2, 3]
    assert conv([]) == [0]


# DictFirstN / DictLastN reducer tests


@pytest.mark.parametrize("n", [0, -1, -100])
def test_dictfirstn_dictlastn_invalid_n(n):
    with pytest.raises(ValueError):
        c.ReduceFuncs.DictFirstN(n, c.item(0), c.item(1))
    with pytest.raises(ValueError):
        c.ReduceFuncs.DictLastN(n, c.item(0), c.item(1))


@pytest.mark.parametrize("n", ["abc", 1.5, c.item(0)])
def test_dictfirstn_dictlastn_non_integer_n(n):
    with pytest.raises(TypeError):
        c.ReduceFuncs.DictFirstN(n, c.item(0), c.item(1))
    with pytest.raises(TypeError):
        c.ReduceFuncs.DictLastN(n, c.item(0), c.item(1))


def test_dictfirstn_aggregate():
    data = [("a", 1), ("a", 2), ("a", 3), ("b", 10), ("b", 20)]
    result = c.aggregate(
        c.ReduceFuncs.DictFirstN(2, c.item(0), c.item(1))
    ).execute(data)
    assert result == {"a": [1, 2], "b": [10, 20]}


def test_dictlastn_aggregate():
    data = [("a", 1), ("a", 2), ("a", 3), ("b", 10), ("b", 20)]
    result = c.aggregate(
        c.ReduceFuncs.DictLastN(2, c.item(0), c.item(1))
    ).execute(data)
    assert result == {"a": [2, 3], "b": [10, 20]}


def test_dictfirstn_empty():
    assert (
        c.aggregate(c.ReduceFuncs.DictFirstN(5, c.item(0), c.item(1))).execute(
            []
        )
        is None
    )


def test_dictlastn_empty():
    assert (
        c.aggregate(c.ReduceFuncs.DictLastN(5, c.item(0), c.item(1))).execute(
            []
        )
        is None
    )


def test_dictfirstn_n_exceeds_items():
    data = [("a", 1), ("a", 2), ("b", 10)]
    result = c.aggregate(
        c.ReduceFuncs.DictFirstN(100, c.item(0), c.item(1))
    ).execute(data)
    assert result == {"a": [1, 2], "b": [10]}


def test_dictlastn_n_exceeds_items():
    data = [("a", 1), ("a", 2), ("b", 10)]
    result = c.aggregate(
        c.ReduceFuncs.DictLastN(100, c.item(0), c.item(1))
    ).execute(data)
    assert result == {"a": [1, 2], "b": [10]}


def test_dictfirstn_with_default():
    assert (
        c.aggregate(
            c.ReduceFuncs.DictFirstN(3, c.item(0), c.item(1), default={})
        ).execute([])
        == {}
    )


def test_dictlastn_with_default():
    assert (
        c.aggregate(
            c.ReduceFuncs.DictLastN(3, c.item(0), c.item(1), default={})
        ).execute([])
        == {}
    )


def test_dictfirstn_with_where():
    data = [("a", 1), ("a", 2), ("a", 3), ("a", 4), ("b", 10), ("b", 20)]
    result = c.aggregate(
        c.ReduceFuncs.DictFirstN(2, c.item(0), c.item(1), where=c.item(1) > 1)
    ).execute(data)
    assert result == {"a": [2, 3], "b": [10, 20]}


def test_dictlastn_with_where():
    data = [("a", 1), ("a", 2), ("a", 3), ("a", 4), ("b", 10), ("b", 20)]
    result = c.aggregate(
        c.ReduceFuncs.DictLastN(2, c.item(0), c.item(1), where=c.item(1) < 20)
    ).execute(data)
    assert result == {"a": [3, 4], "b": [10]}


def test_reducer_percent_in_generated_code():
    """Literal % in generated expressions must not break template % kwargs."""
    data = [1, 2, 3, 4]

    # Bug A: % inside an expression arg
    assert (
        c.aggregate(
            c.reduce(lambda a, b: a + b, c.this % 3, initial=0)
        ).execute(data)
        == 4
    )

    # Bug A: % inside the reduce InlineExpr itself
    assert (
        c.aggregate(
            c.reduce(c.inline_expr("({0} + {1}) % 100"), c.this, initial=0)
        ).execute(data)
        == 10
    )

    # Bug B: % inside initial (via call_func so it is not an InlineExpr)
    assert (
        c.aggregate(
            c.reduce(
                lambda a, b: a + b,
                c.this,
                initial=c.call_func(lambda x: x, c.this % 3),
                default=0,
            )
        ).execute(data)
        == 11
    )

    # Bug B: built-in reducer initial with % via group_by
    # (bare c.aggregate(Sum(...)) shortcut ignores row-dependent initial)
    assert c.group_by(c.item(0)).aggregate(
        c.ReduceFuncs.Sum(
            c.item(1),
            initial=c.call_func(lambda x: x, c.item(1) % 3),
            default=0,
        )
    ).execute([(1, 1), (1, 2), (2, 5)]) == [4, 7]

    # Bug C: operator-built InlineExpr as initial must keep its args
    # (depends on input → default is required; auto-calling it would wipe args)
    assert (
        c.aggregate(
            c.reduce(
                lambda a, b: a + b,
                c.this,
                initial=c.this % 3,
                default=0,
            )
        ).execute(data)
        == 11
    )
    with pytest.raises(ValueError):
        c.reduce(lambda a, b: a + b, c.this, initial=c.this % 3)

    # Emitted code should contain a single % (not escaped %%)
    code_str = get_code_str(
        c.aggregate(
            c.reduce(lambda a, b: a + b, c.this % 3, initial=0)
        ).gen_converter()
    )
    assert "(row_ % (3))" in code_str
    assert " %% 3" not in code_str


def test_single_reducer_aggregate_honors_initial():
    """Bare reducer shortcut must not drop initial= (tuple form already works)."""
    R = c.ReduceFuncs
    data = [1, 2]
    assert c.aggregate(R.Sum(c.this, initial=100)).execute(data) == 103
    assert c.aggregate((R.Sum(c.this, initial=100),)).execute(data) == (103,)
    assert c.aggregate(R.Array(c.this, initial=lambda: [100])).execute(
        data
    ) == [100, 1, 2]
    assert (
        c.group_by().aggregate(R.Sum(c.this, initial=100)).execute(data) == 103
    )


def test_sum_owned_list_accumulator():
    R = c.ReduceFuncs
    n = 32
    data = [[i] for i in range(n)]
    snapshot = [row[:] for row in data]
    assert c.aggregate(R.Sum(c.this, initial=list)).execute(data) == list(
        range(n)
    )
    assert data == snapshot
    assert c.aggregate(R.SumOrNone(c.this, initial=list)).execute(
        data
    ) == list(range(n))
    assert data == snapshot

    grouped = (
        c.group_by(c.item(0))
        .aggregate(R.Sum(c.item(1), initial=list))
        .execute([(0, [1]), (0, [2]), (1, [10]), (1, [20])])
    )
    assert grouped == [[1, 2], [10, 20]]

    owned_code = get_code_str(
        c.aggregate(R.Sum(c.this, initial=list)).gen_converter()
    )
    assert "agg_data__v0 += " in owned_code
    unowned_code = get_code_str(c.aggregate(R.Sum(c.this)).gen_converter())
    assert "agg_data__v0 += " not in unowned_code
    const_initial_code = get_code_str(
        c.aggregate(R.Sum(c.this, initial=[])).gen_converter()
    )
    assert "agg_data__v0 += " not in const_initial_code


def test_sum_owned_accumulator_not_none_hint():
    R = c.ReduceFuncs
    spec = c.aggregate(R.Sum(c.call_func(len, c.this), initial=lambda: 0))
    assert spec.execute([[1], [1, 2]]) == 3
    plus_line = next(
        line
        for line in get_code_str(spec.gen_converter()).splitlines()
        if "agg_data__v0 += " in line
    )
    assert "or 0" not in plus_line


def test_reducer_callable_initial_and_default():
    """Plain Python callables used as initial/default still get auto-called."""
    assert (
        c.aggregate(
            c.reduce(lambda a, b: a + b, c.this, initial=lambda: 0)
        ).execute([1, 2, 3])
        == 6
    )
    assert (
        c.aggregate(
            c.reduce(lambda a, b: a + b, c.this, initial=int, default=0)
        ).execute([1, 2, 3])
        == 6
    )
    assert (
        c.aggregate(c.ReduceFuncs.Array(c.this, default=list)).execute([])
        == []
    )


def test_piped_reducer_where_initial_and_maxrow():
    R = c.ReduceFuncs
    data = [{"a": 1}, {"a": 2}, {"a": 3}]
    assert c.aggregate(
        c.item("a").pipe(R.Array(c.this, where=c.this > 1))
    ).execute(data) == [2, 3]
    assert (
        c.aggregate(c.item("a").pipe(R.Sum(c.this, where=c.this > 1))).execute(
            data
        )
        == 5
    )
    assert c.group_by(c.item("g")).aggregate(
        c.item("a").pipe(R.Array(c.this, where=c.this > 1))
    ).execute([{"g": 0, "a": 1}, {"g": 0, "a": 2}, {"g": 0, "a": 3}]) == [
        [2, 3]
    ]
    assert c.group_by(c.item("g")).aggregate(
        c.item("a").pipe(R.Sum(c.this, where=c.this > 1))
    ).execute([{"g": 0, "a": 1}, {"g": 0, "a": 2}, {"g": 0, "a": 3}]) == [5]
    assert (
        c.aggregate(
            c.item("a").pipe(
                c.reduce(lambda a, b: a + b, c.this, initial=0, default=0)
            )
        ).execute([{"a": 1}, {"a": 2}])
        == 3
    )
    assert (
        c.aggregate(
            c.item("a").pipe(
                c.reduce(
                    lambda a, b: a + b,
                    c.this,
                    initial=c.this * 10,
                    default=0,
                )
            )
        ).execute([{"a": 1}, {"a": 2}])
        == 13
    )
    assert c.aggregate(c.item("a").pipe(R.MaxRow(c.item("x")))).execute(
        [{"a": {"x": 1}}, {"a": {"x": 5}}]
    ) == {"x": 5}


def test_initial_is_the_empty_input_result():
    R = c.ReduceFuncs
    assert c.aggregate(R.Sum(c.this, initial=list)).execute([]) == []
    assert c.aggregate(R.Sum(c.this, initial=100)).execute([]) == 100
    assert c.aggregate(R.Array(c.this, initial=lambda: [0])).execute([]) == [0]
    # an explicit default still wins
    assert (
        c.aggregate(R.Sum(c.this, initial=100, default=-1)).execute([]) == -1
    )
    # a factory is called fresh per group; all-rejected groups get initial
    result = (
        c.group_by(c.item(0))
        .aggregate(R.Array(c.item(1), initial=list, where=c.item(1) > 0))
        .execute([(1, 0), (2, 1), (3, 0)])
    )
    assert result == [[], [1], []]
    assert result[0] is not result[2]
    # initial that reads the input cannot be the default
    assert c.aggregate(R.Sum(c.this, initial=c.this)).execute([]) == 0


def test_not_none_hint_only_for_never_none_calls():
    R = c.ReduceFuncs
    assert (
        c.aggregate(R.Max(c.call_func(max, c.this, default=None))).execute(
            [[], [1], []]
        )
        == 1
    )
    assert c.aggregate(R.Max(c.this.pipe(max))).execute([[None], [1]]) == 1
    assert c.aggregate(R.Min(c.this.pipe(min))).execute([[None], [1]]) == 1
    assert (
        c.aggregate(R.Sum(c.this.pipe(max, default=None))).execute([[], [1]])
        == 1
    )
    not_none = c.BaseConversion.OutputHints.NOT_NONE
    assert c.call_func(sum, c.this).has_hint(not_none)
    assert c.call_func(len, c.this).has_hint(not_none)
    assert not c.call_func(sum, c.this, 0).has_hint(not_none)
    assert not c.call_func(sum, c.this, start=0).has_hint(not_none)
    assert not c.call_func(max, c.this).has_hint(not_none)


def test_percentile_interpolation_with_infinities_and_overflow():
    R = c.ReduceFuncs
    inf = float("inf")
    assert c.aggregate(R.Percentile(0, c.this)).execute([1.0, inf]) == 1.0
    assert c.aggregate(R.Median(c.this)).execute([1.0, 2.0, inf]) == 2.0
    assert c.aggregate(R.Median(c.this)).execute([1.0, inf]) == inf
    assert c.aggregate(R.Median(c.this)).execute([-inf, 1.0]) == -inf
    assert math.isnan(c.aggregate(R.Median(c.this)).execute([-inf, inf]))
    assert c.aggregate(R.Median(c.this)).execute([-1e308, 1e308]) == 0.0
    assert (
        c.aggregate(
            R.Percentile(50, c.this, interpolation="midpoint")
        ).execute([-1e308, 1e308])
        == 0.0
    )
    assert (
        c.aggregate(
            R.Percentile(25, c.this, interpolation="midpoint")
        ).execute([1.0, inf, 3.0, 4.0])
        == 2.0
    )
    assert c.aggregate(
        R.Percentile(50, c.this, interpolation="midpoint")
    ).execute([Decimal(1), Decimal(4)]) == Decimal("2.5")
    # orderable non-numeric types keep working via `left + (right - left) * f`
    assert c.aggregate(R.Median(c.this)).execute(
        [datetime(2020, 1, 1), datetime(2020, 1, 3)]
    ) == datetime(2020, 1, 2)
    assert c.aggregate(
        R.Percentile(50, c.this, interpolation="midpoint")
    ).execute([date(2020, 1, 1), date(2020, 1, 3)]) == date(2020, 1, 2)


def test_row_substring_in_output_is_not_a_row_read():
    R = c.ReduceFuncs
    assert (
        c.aggregate(R.Sum(c.item(1)) + c.input_arg("row_limit")).execute(
            [(1, 2)], row_limit=10
        )
        == 12
    )
    assert c.group_by(c.item("a")).aggregate(
        {"label": "row_ count", "n": R.Count()}
    ).execute([{"a": 1}]) == [{"label": "row_ count", "n": 1}]

    def row_x(v):
        return v * 2

    assert c.group_by(c.item("a")).aggregate(
        c.call_func(row_x, R.Sum(c.item("b")))
    ).execute([{"a": 1, "b": 2}]) == [4]


def test_nested_grouper_reused_as_key_and_output():
    R = c.ReduceFuncs
    agg = c.aggregate(R.Sum(c.this))
    assert c.group_by(c.item("xs").pipe(agg)).aggregate(
        {"k": c.item("xs").pipe(agg), "n": R.Count()}
    ).execute([{"xs": [1, 2]}, {"xs": [3]}]) == [{"k": 3, "n": 2}]
    with pytest.raises(
        c.ConversionException,
        match="something other than group_by keys and reducers",
    ):
        c.group_by(c.item("xs").pipe(c.aggregate(R.Sum(c.this)))).aggregate(
            {
                "k": c.item("xs").pipe(c.aggregate(R.Sum(c.this))),
                "n": R.Count(),
            }
        ).gen_converter()


def test_custom_reduce_does_not_rewrite_sentinel_literals():
    from convtools._reducers import _substitute_names

    sentinels = [
        "__reduce_result_sentinel__",
        "__reduce_row_sentinel__",
        "__reduce_value_0_sentinel__",
        "x__reduce_result_sentinel__y",
        "100%",
    ]
    literal = '["{}"]'.format('", "'.join(sentinels))
    conv = c.aggregate(
        c.reduce(c.inline_expr("{} + " + literal), c.this, initial=list)
    )
    assert conv.execute([1, 2]) == sentinels * 2

    assert (
        c.aggregate(
            c.reduce(c.inline_expr('f"{{{}}}:{{{}}}"'), c.this, initial="")
        ).execute([1, 2, 3])
        == ":1:2:3"
    )

    code = (
        "__reduce_result_sentinel__ + (\n    '__reduce_result_sentinel__'\n)\n"
    )
    assert (
        _substitute_names(code, {"__reduce_result_sentinel__": "%(result)s"})
        == "%(result)s + (\n    '__reduce_result_sentinel__'\n)\n"
    )

    # U+2028 is a str.splitlines boundary but not a tokenize line break.
    ls = "\u2028"
    code_ls = (
        "__reduce_result_sentinel__ + len('" + ls + "') + (\n"
        "__reduce_value_0_sentinel__\n)"
    )
    assert (
        _substitute_names(
            code_ls,
            {
                "__reduce_result_sentinel__": "%(result)s",
                "__reduce_value_0_sentinel__": "%(value0)s",
            },
        )
        == "%(result)s + len('" + ls + "') + (\n%(value0)s\n)"
    )
    assert (
        c.aggregate(
            c.reduce(
                c.inline_expr("{} + len('\u2028') + (\n{}\n)"),
                c.this,
                initial=0,
            )
        ).execute([1, 2])
        == 5
    )


def test_group_by_key_not_substituted_inside_string_literals():
    class Row(tuple):
        def __getitem__(self, k):
            return {"row_": 1, "signature_": 2}[k]

    assert c.group_by(c.this).aggregate({"v": c.item("row_")}).execute(
        [Row()]
    ) == [{"v": 1}]


def test_group_by_key_not_substituted_inside_fstring_literals():
    assert c.group_by("hello").aggregate(
        c.inline_expr('f"hello{{1}}"')
    ).execute([0]) == ["hello1"]
    assert c.group_by(".2f").aggregate(
        c.inline_expr('f"{{1.5:.2f}}"')
    ).execute([0]) == ["1.50"]
    assert c.group_by(c.item("a")).aggregate(
        c.inline_expr('f"x{{{k}}}"').pass_args(k=c.item("a"))
    ).execute([{"a": 1}]) == ["x1"]


@pytest.mark.skipif(
    sys.version_info < (3, 14), reason="t-strings need Python 3.14+"
)
def test_group_by_key_substituted_inside_tstring_interpolations():
    assert c.group_by(c.item("a")).aggregate(
        c.inline_expr(
            "(lambda i: (i.value, i.expression))"
            "(t'{{{x} + 1!r:>3}}'.interpolations[0])"
        ).pass_args(x=c.item("a"))
    ).execute([{"a": 1}, {"a": 2}]) == [
        (2, "signature_ + 1"),
        (3, "signature_ + 1"),
    ]


def test_group_by_key_substitution_ast_shapes():
    # the rewritten result keeps its parentheses when spliced downstream
    assert c.group_by(c.item("a")).aggregate(c.item("a") + 1).iter(
        c.this * 2
    ).as_type(list).execute([{"a": 1}]) == [4]

    # keys are substituted inside comprehension interiors too
    assert c.group_by(c.item("a")).aggregate(
        {
            "xs": c.inline_expr("[{v} for _ in range(2)]").pass_args(
                v=c.item("a")
            )
        }
    ).execute([{"a": 1}]) == [{"xs": [1, 1]}]

    # overlapping keys, in both orders
    data = [{"a": "x1"}, {"a": "x2"}, {"a": "x1"}]
    for by in [
        (c.item("a"), c.item("a", 1)),
        (c.item("a", 1), c.item("a")),
    ]:
        assert c.group_by(*by).aggregate(
            {"b": c.item("a", 1), "n": c.ReduceFuncs.Count()}
        ).execute(data) == [{"b": "1", "n": 2}, {"b": "2", "n": 1}]


def test_deferred_group_results_keep_their_group():
    key = c.item("k")
    total = c.ReduceFuncs.Sum(c.item("v"))
    rows = [{"k": "a", "v": 1}, {"k": "b", "v": 4}, {"k": "a", "v": 2}]

    generators = (
        c.group_by(key)
        .aggregate(
            c.inline_expr("(({k}, {v}) for _ in range(1))").pass_args(
                k=key, v=total
            )
        )
        .execute(rows)
    )
    assert [list(gen) for gen in generators] == [[("a", 3)], [("b", 4)]]

    callbacks = list(
        c.group_by(key)
        .aggregate(c.inline_expr("(lambda: {v})").pass_args(v=total))
        .to_iter()
        .execute(rows)
    )
    assert [callback() for callback in callbacks] == [3, 4]

    # Immediately invoked generator lambda still captures per-group bindings
    gens = (
        c.group_by(c.this)
        .aggregate(
            c.inline_expr("(lambda: (yield {v}))()").pass_args(v=c.this)
        )
        .execute([1, 2, 3])
    )
    assert [next(g) for g in gens] == [1, 2, 3]


def test_group_by_key_substitution_respects_binder_scopes():
    # a binder that rebinds the row / a name a key reads hides that key
    assert c.group_by(c.this).aggregate(
        c.inline_expr("(lambda {v}: {v} + 1)(10)").pass_args(v=c.this)
    ).execute([1]) == [11]
    assert c.group_by(c.this).aggregate(
        c.inline_expr("[{v} for {v} in range(2)]").pass_args(v=c.this)
    ).execute([1]) == [[0, 1]]
    assert c.group_by(c.item("a")).aggregate(
        c.inline_expr("(lambda {x}: {x}['a'])({y})").pass_args(
            x=c.this, y=c.naive({"a": 5})
        )
    ).execute([{"a": 1}]) == [5]
    assert c.group_by(c.item("a")).aggregate(
        c.inline_expr("[{x}['a'] for {x} in {y}]").pass_args(
            x=c.this, y=c.naive([{"a": 5}])
        )
    ).execute([{"a": 1}]) == [[5]]

    # every target binds across the whole comprehension but its first iter
    assert c.group_by(c.this).aggregate(
        c.inline_expr(
            "[f() for _ in [0] for f in [lambda: {v}] for {v} in range(2)]"
        ).pass_args(v=c.this)
    ).execute([7]) == [[0, 1]]
    # a subscript target binds nothing; its index still reads the key
    assert c.group_by(c.this).aggregate(
        c.inline_expr("[a[:] for a in [[0, 0]] for a[{v}] in [9]]").pass_args(
            v=c.this
        )
    ).execute([0, 1]) == [[[9, 0]], [[0, 9]]]
    # names a key binds itself do not hide it under an outer binder
    key = c.inline_expr("(lambda x: {v} + x)(1)").pass_args(v=c.this)
    assert c.group_by(key).aggregate(
        c.inline_expr("(lambda x: {k})(10)").pass_args(k=key)
    ).execute([1]) == [2]
    key = c.inline_expr("tuple([x for x in {r}])").pass_args(r=c.item("a"))
    assert c.group_by(key).aggregate(
        c.inline_expr("[{k} for x in [0]]").pass_args(k=key)
    ).execute([{"a": [1]}]) == [[(1,)]]

    # lambda defaults and the first iterable are evaluated outside
    assert c.group_by(c.item("a")).aggregate(
        c.inline_expr("[{x} for {x} in [{k}]]").pass_args(
            x=c.this, k=c.item("a")
        )
    ).execute([{"a": 1}]) == [[1]]
    with pytest.raises(
        c.ConversionException,
        match="something other than group_by keys and reducers",
    ):
        c.group_by(c.item("a")).aggregate(
            c.inline_expr("(lambda z={x}: z)()").pass_args(x=c.this)
        ).gen_converter()

    # IIFE keyword arguments and lambda group keys still substitute cleanly
    assert (
        c.group_by(c.this)
        .aggregate(c.inline_expr("(lambda x=0: x)(x={v})").pass_args(v=c.this))
        .execute([1, 2])
    ) == [1, 2]
    lambda_key = c.inline_expr("lambda v={}: v").pass_args(c.this)
    assert c.group_by(lambda_key).aggregate(lambda_key.call()).execute(
        [1, 2]
    ) == [1, 2]


class NoInitLinesReducer(SingleExpressionReducer):
    default = c.naive(None)
    internals_are_public = False
    works_with_not_none_only = (False,)
    prepare_first_lines = ()
    reduce_lines = ("%(result)s = %(value0)s",)


@pytest.mark.parametrize(
    "agg",
    [c.aggregate, lambda r: c.group_by(c.item("k")).aggregate(r)],
)
def test_reducer_without_init_lines_raises(agg):
    with pytest.raises(c.ConversionException, match="NoInitLinesReducer"):
        agg(
            (
                c.ReduceFuncs.Sum(c.item("v")),
                c.reduce(NoInitLinesReducer, c.item("v")),
            )
        ).gen_converter()


def test_strict_user_declaration_execution_order():
    R = c.ReduceFuncs
    order = []

    def mark(tag):
        def _fn(x):
            order.append(tag)
            return x

        return _fn

    spec = {
        "a": R.Sum(
            c.call_func(mark("a_val"), c.item("x")),
            where=c.call_func(mark("a_where"), c.item("ok")),
        ),
        "b": R.Sum(c.call_func(mark("b_val"), c.item("x"))),
        "c": R.Sum(
            c.call_func(mark("c_val"), c.item("x")),
            where=c.call_func(mark("c_where"), c.item("ok")),
        ),
    }
    rows = [{"g": 1, "x": 2, "ok": True}, {"g": 1, "x": 3, "ok": False}]

    order.clear()
    assert c.aggregate(spec).execute(rows) == {"a": 2, "b": 5, "c": 2}
    assert order == [
        "a_where",
        "a_val",
        "b_val",
        "c_where",
        "c_val",
        "a_where",
        "b_val",
        "c_where",
    ]

    order.clear()
    assert c.group_by(c.item("g")).aggregate(spec).execute(rows) == [
        {"a": 2, "b": 5, "c": 2}
    ]
    assert order == [
        "a_where",
        "a_val",
        "b_val",
        "c_where",
        "c_val",
        "a_where",
        "b_val",
        "c_where",
    ]


def test_first_and_lazy_reducers_skip_after_satisfied():
    R = c.ReduceFuncs
    where_calls = []
    val_calls = []

    def track_where(x):
        where_calls.append(x)
        return x > 0

    def track_val(x):
        val_calls.append(x)
        return x

    # Init-only First checks uninitialized slot outermost so where and value
    # stop executing once captured (both aggregate two-loop and group_by).
    first_spec = {
        "first": R.First(
            c.call_func(track_val, c.item("x")),
            where=c.call_func(track_where, c.item("x")),
        ),
        "s": R.Sum(c.item("x")),
        "m": R.Max(c.item("x"), where=c.item("x") > 2),
    }
    rows = [{"g": 1, "x": i} for i in range(5)]

    assert c.aggregate(first_spec).execute(rows) == {
        "first": 1,
        "s": 10,
        "m": 4,
    }
    assert where_calls == [0, 1]
    assert val_calls == [1]

    where_calls.clear()
    val_calls.clear()
    assert c.group_by(c.item("g")).aggregate(first_spec).execute(rows) == [
        {"first": 1, "s": 10, "m": 4}
    ]
    assert where_calls == [0, 1]
    assert val_calls == [1]

    # FirstN, DictFirst, and DictFirstN keep values lazy once full / key exists.
    sparse_rows = [{"g": 1, "x": 1}, {"g": 1}]
    for reducer, expected in (
        (R.FirstN(1, c.item("x")), [1]),
        (R.DictFirst("a", c.item("x")), {"a": 1}),
        (R.DictFirstN(1, "a", c.item("x")), {"a": [1]}),
    ):
        assert c.aggregate(reducer).execute(sparse_rows) == expected
        assert c.group_by(c.item("g")).aggregate(reducer).execute(
            sparse_rows
        ) == [expected]

    # Full FirstN(1) does not drain iterators needed by subsequent reducers.
    assert c.aggregate(
        (
            R.FirstN(1, c.call_func(sum, c.this)),
            R.Array(c.call_func(list, c.this)),
        )
    ).execute([iter([1, 2]), iter([3, 4])]) == ([3], [[], [3, 4]])


def test_single_reducer_operand_evaluated_once_and_key_first_dict():
    R = c.ReduceFuncs
    not_none = BaseConversion.OutputHints.NOT_NONE
    calls = []

    def track(x):
        calls.append(x)
        return x

    v = c.call_func(track, c.item("v"))
    v_nn = c.call_func(track, c.item("v")).add_hint(not_none)
    rows = [{"v": 1, "k": "a"}, {"v": 3, "k": "b"}, {"v": 2, "k": "a"}]
    nullable_rows = [{"v": None, "k": "z"}, *rows]
    for reducer, data, expected, expected_calls in (
        (R.Max(v), nullable_rows, 3, [None, 1, 3, 2]),
        (R.Min(v), nullable_rows, 1, [None, 1, 3, 2]),
        (R.Max(v_nn), rows, 3, [1, 3, 2]),
        (R.SumOrNone(v), rows, 6, [1, 3, 2]),
        (R.CountDistinct(v), nullable_rows, 3, [None, 1, 3, 2]),
        (R.Average(v), nullable_rows, 2.0, [None, 1, 3, 2]),
        (R.Variance(v), nullable_rows, 1.0, [None, 1, 3, 2]),
        (R.Mode(v), nullable_rows, 1, [None, 1, 3, 2]),
        (R.TopK(2, v), nullable_rows, [1, 3], [None, 1, 3, 2]),
        (R.Percentile(50, v), nullable_rows, 2.0, [None, 1, 3, 2]),
        (R.MaxRow(v), nullable_rows, {"v": 3, "k": "b"}, [None, 1, 3, 2]),
        (R.ArraySorted(v, reverse=c.this > 0), rows, [3, 2, 1], [1, 3, 2]),
    ):
        calls.clear()
        assert c.aggregate(reducer).execute(data) == expected
        assert calls == expected_calls

    assert (
        c.aggregate(R.MaxRow(c.this)).execute([1, 3, 2]) == 3
        and c.aggregate(R.MinRow(c.this)).execute([1, 3, 2]) == 1
    )

    # Two-operand built-ins evaluate each operand once per row.
    k_calls = []
    v_calls = []
    fk = c.call_func(lambda x: k_calls.append(x) or x, c.item("k"))
    fv = c.call_func(lambda x: v_calls.append(x) or x, c.item("v"))
    dict_rows = [{"k": "a", "v": 1}, {"k": "a", "v": 3}, {"k": "b", "v": 2}]
    for make_reducer, expected in (
        (lambda: R.Dict(fk, fv), {"a": 3, "b": 2}),
        (lambda: R.DictLast(fk, fv), {"a": 3, "b": 2}),
        (lambda: R.DictSum(fk, fv), {"a": 4, "b": 2}),
        (lambda: R.DictSumOrNone(fk, fv), {"a": 4, "b": 2}),
        (lambda: R.DictMax(fk, fv), {"a": 3, "b": 2}),
        (lambda: R.DictMin(fk, fv), {"a": 1, "b": 2}),
        (lambda: R.DictCount(fk), {"a": 2, "b": 1}),
        (lambda: R.DictCountDistinct(fk, fv), {"a": 2, "b": 1}),
        (lambda: R.DictFirstN(2, fk, fv), {"a": [1, 3], "b": [2]}),
    ):
        k_calls.clear()
        v_calls.clear()
        assert c.aggregate(make_reducer()).execute(dict_rows) == expected
        assert k_calls == ["a", "a", "b"]
        if v_calls:
            assert v_calls == [1, 3, 2]

    # WeightedAverage / Covariance / Correlation evaluate each operand once.
    for reducer, expected in (
        (R.Average(fk, fv), (1 * 2 + 3 * 4) / 6),
        (R.Covariance(fk, fv), 2.0),
        (R.Correlation(fk, fv), 1.0),
    ):
        k_calls.clear()
        v_calls.clear()
        assert (
            c.aggregate(reducer).execute([{"k": 1, "v": 2}, {"k": 3, "v": 4}])
            == expected
        )
        assert k_calls == [1, 3]
        assert v_calls == [2, 4]

    # Key-first evaluation order across init and reduce for Dict, DictLast,
    # DictSum, and DictSumOrNone (including poisoned None key in DictSumOrNone).
    nxt = c.call_func(next, c.this)
    assert c.aggregate(R.Dict(nxt, nxt)).execute(
        [iter(["k1", 1]), iter(["k2", 2])]
    ) == {"k1": 1, "k2": 2}
    assert c.aggregate(R.DictLast(nxt, nxt)).execute(
        [iter(["k1", 1]), iter(["k2", 2])]
    ) == {"k1": 1, "k2": 2}
    assert c.aggregate(R.DictSum(nxt, nxt)).execute(
        [iter(["k1", 1]), iter(["k1", 2])]
    ) == {"k1": 3}
    assert c.aggregate(R.DictSumOrNone(nxt, nxt)).execute(
        [iter(["k1", 1]), iter(["k1", None]), iter(["k1", 5])]
    ) == {"k1": None}
    assert c.aggregate(R.DictSumOrNone(nxt, nxt.add_hint(not_none))).execute(
        [iter(["k1", 1]), iter(["k1", 2])]
    ) == {"k1": 3}

    # Public Mode(conv=...) keyword compatibility and 2-tuple keys.
    assert (
        c.aggregate(R.Mode(conv=c.item("x"))).execute(
            [{"x": "a"}, {"x": "b"}, {"x": "a"}]
        )
        == "a"
    )
    assert c.aggregate(
        (
            R.Mode((c.item("a"), c.item("b"))),
            R.TopK(2, (c.item("a"), c.item("b"))),
        )
    ).execute([{"a": 1, "b": 2}, {"a": 1, "b": 2}, {"a": 3, "b": 4}]) == (
        (1, 2),
        [(1, 2), (3, 4)],
    )


def test_average_typed_zeros_defaults_and_piped_label_isolation():
    R = c.ReduceFuncs

    # Typed zeros and None skipping in unweighted Average.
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

    # Reducer-containing defaults (including 0.0 preservation) and ignores_input.
    assert R.Average(c.naive(1), default=R.Count()).ignores_input()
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
    assert (
        c.aggregate(
            R.Average(
                c.item("v"),
                c.item("w"),
                where=c.item("ok"),
                default=R.Average(c.item("v"), c.item("w")),
            )
        ).execute(
            [{"ok": False, "v": 2, "w": 1}, {"ok": False, "v": 8, "w": 3}]
        )
        == 6.5
    )

    # Piped Average evaluates default= against the outer row and enforces
    # cross-phase label isolation (including piped reducers inside default=).
    data = [{"fallback": 30, "inner": {"fallback": 42, "v": None, "w": None}}]
    for make_avg in (
        lambda default: R.Average(c.item("v"), default=default),
        lambda default: R.Average(c.item("v"), c.item("w"), default=default),
    ):
        assert c.group_by(
            c.item("fallback"), c.item("inner", "fallback")
        ).aggregate(
            c.item("inner").pipe(make_avg(c.item("fallback")))
        ).execute(
            data
        ) == [
            30
        ]
        assert c.group_by(
            c.item("fallback"), c.item("inner", "fallback")
        ).aggregate(
            c.item("inner").pipe(make_avg(c.item("fallback") + R.Count() * 0))
        ).execute(
            data
        ) == [
            30
        ]

    for bad_spec in (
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
        c.aggregate(
            R.Average(
                c.this,
                where=c.this > 10,
                default=c.call_func(
                    max,
                    R.Sum(c.this.add_label("fb")),
                    c.label("fb"),
                ),
            )
        ),
        R.Average(c.this),
    ):
        with pytest.raises(ConversionException):
            bad_spec.gen_converter()

    # Reused Average across distinct pipes and ColumnScopes stays isolated.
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


def test_custom_reducer_subclasses_and_inline_expr_macro_semantics():
    class _SingleLineConditional(SingleExpressionReducer):
        default = c.naive(0)
        internals_are_public = False
        works_with_not_none_only = (False,)
        prepare_first_lines = ("%(result)s = %(value0)s",)
        reduce_lines = (
            "%(result)s = %(result)s if %(result)s else "
            "(%(value0)s + %(value0)s)",
        )

    class _CustomNotNone(SingleExpressionReducer):
        default = c.naive(0)
        internals_are_public = False
        works_with_not_none_only = (True,)
        prepare_first_lines = ("%(result)s = %(value0)s",)
        reduce_lines = ("%(result)s = %(result)s + %(value0)s",)

    class _IndentedConditional(SumReducer):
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
                return _IndentedConditional.reduce_lines
            raise AttributeError(name)

    # Custom subclass single-line and indented conditionals never eagerly hoist.
    assert (
        c.aggregate(_SingleLineConditional(c.item("x"))).execute(
            [{"x": 5}, {}]
        )
        == 5
    )
    for reducer in (
        _IndentedConditional(c.item("x")),
        _DynamicReduceLines(c.item("x")),
    ):
        assert c.group_by(c.item("g")).aggregate(
            {"g": c.item("g"), "v": reducer}
        ).execute([{"g": 1, "x": 1}, {"g": 1}]) == [{"g": 1, "v": 0}]

    # Custom subclass with works_with_not_none_only=(True,) binds operand once.
    calls = []
    assert (
        c.aggregate(
            _CustomNotNone(c.call_func(lambda x: calls.append(x) or x, c.this))
        ).execute([1, None, 2, 3])
        == 6
    )
    assert calls == [1, None, 2, 3]

    # c.reduce(c.inline_expr(...), ...) substitutes conservatively like a macro.
    assert c.group_by(c.item("g")).aggregate(
        {
            "g": c.item("g"),
            "v": c.reduce(
                c.inline_expr("{0} if {0} > 0 else {1}"),
                c.item("x"),
                initial=0,
            ),
        }
    ).execute([{"g": 1, "x": 5}, {"g": 1}]) == [{"g": 1, "v": 5}]

    calls.clear()
    assert (
        c.aggregate(
            c.reduce(
                c.inline_expr("{0} + {1} + {1}"),
                c.call_func(lambda x: calls.append(x) or x, c.this),
                initial=0,
            )
        ).execute([1, 2])
        == 6
    )
    assert calls == [1, 1, 2, 2]


def test_reducer_isolation_and_piped_reducer_value_passing():
    R = c.ReduceFuncs

    # Every reducer occurrence accumulates independently (no implicit slot
    # deduplication), while a single piped producer evaluates lazily once per
    # row across all consumers of that pipe.
    piped_sum = c.list_comp(c.this).pipe(R.Sum(c.this.len()))
    assert c.aggregate((piped_sum, piped_sum)).execute(
        [iter([1, 2]), iter([3])]
    ) == (3, 3)
    assert c.aggregate((piped_sum, piped_sum + 1)).execute(
        [iter([1, 2]), iter([3])]
    ) == (3, 4)

    shared_p = R.Percentile(50, c.this)
    assert c.aggregate((shared_p, shared_p)).execute([3, 1, 2]) == (2, 2)

    # Distinct reducer instances (and reused instances) never alias mutable
    # accumulators or share slots implicitly.
    a, b = c.aggregate((R.Array(c.item("x")), R.Array(c.item("x")))).execute(
        [{"x": 1}, {"x": 2}]
    )
    assert a == [1, 2] and b == [1, 2] and a is not b

    it = c.call_func(iter, c.this)
    first, last = c.aggregate((R.First(it), R.Last(it))).execute([[1, 2]])
    assert list(first) == [1, 2] and list(last) == [1, 2]

    next_it = c.call_func(next, c.input_arg("it"))
    res = c.aggregate({"a": R.Array(next_it), "b": R.Sum(next_it)}).execute(
        [None, None, None], it=iter(range(6))
    )
    assert res == {"a": [0, 2, 4], "b": 1 + 3 + 5}

    # Piped MaxRow evaluates its producer once per row (no exhausted iterator
    # or mismatched row/score).
    assert c.aggregate(c.list_comp(c.this).pipe(R.MaxRow(c.item(0)))).execute(
        [iter([2, 3]), iter([1, 4])]
    ) == [2, 3]
    assert c.aggregate(
        c.call_func(next, c.this).pipe(R.MaxRow(c.item("score")))
    ).execute(
        [
            iter([{"score": 5}, {"score": 1}]),
            iter([{"score": 4}, {"score": 4}]),
        ]
    ) == {
        "score": 5
    }

    # Chained pipes into reducers evaluate each stage once (no 2^k blowup).
    assert (
        c.aggregate(
            c.call_func(sum, c.this).pipe(c.this + c.this).pipe(R.Last(c.this))
        ).execute([iter([1, 2]), iter([3, 4])])
        == 14
    )
    stage_calls = 0

    def track_stage(x):
        nonlocal stage_calls
        stage_calls += 1
        return x

    chain_conv = c.call_func(track_stage, c.this)
    for _ in range(6):
        chain_conv = chain_conv.pipe(c.this + c.this)
    assert c.aggregate(chain_conv.pipe(R.Sum(c.this))).execute([1, 2]) == 192
    assert stage_calls == 2

    # Independent pipes feeding the same reducer instance stay independent.
    r_arr = R.Array(c.this)
    ind_a, ind_b = c.aggregate(
        (
            c.call_func(next, c.this).pipe(r_arr),
            c.call_func(next, c.this).pipe(r_arr),
        )
    ).execute([iter([1, 2]), iter([3, 4])])
    assert (ind_a, ind_b) == ([1, 3], [2, 4]) and ind_a is not ind_b

    # Same pipe reused under distinct enclosing inputs / ColumnScopes stays
    # isolated.
    inner_pipe = c.item(0).pipe(R.Sum(c.this))
    assert c.aggregate(
        (c.item("a").pipe(inner_pipe), c.item("b").pipe(inner_pipe))
    ).execute([{"a": [2], "b": [10]}]) == (2, 10)

    # Compound pipe via and_then with reducer in group_by.
    assert c.group_by(c.item("x")).aggregate(
        c.item("x").and_then(R.Sum(c.this))
    ).execute([{"x": 2}, {"x": 2}]) == [4]

    # Legacy Python <3.12 f-string with piped reducer operand compiles cleanly.
    assert c.aggregate(
        c.item("x").pipe(
            R.Array(c.inline_expr("f'{{{0}}}'").pass_args(c.this))
        )
    ).execute([{"x": 1}]) == ["1"]

    # Reused Grouper across distinct ColumnScopes respects each scope mapping.
    scoped_agg = c.aggregate(R.Sum(c.col("v")))
    assert c(
        (
            ColumnScope(scoped_agg, {(None, "v"): "v"}),
            ColumnScope(scoped_agg, {(None, "v"): "w"}),
        )
    ).execute([{"v": 1, "w": 10}, {"v": 2, "w": 20}, {"v": 3, "w": 30}]) == (
        6,
        60,
    )

    # Explicit c.iter(...).pipe(c.aggregate(...)) shares across siblings cleanly.
    parse_calls = 0

    def parse(x):
        nonlocal parse_calls
        parse_calls += 1
        return x * 10

    assert c.iter(c.call_func(parse, c.this)).pipe(
        c.aggregate((R.Sum(c.this), R.Max(c.this)))
    ).execute([1, 2, 3]) == (60, 30)
    assert parse_calls == 3


def test_aggregate_row_leak_unicode_deep_lookups_and_tmp_collisions():
    R = c.ReduceFuncs

    # String literal "row_" is valid; ASCII row_ and NFKC ｒow_ are rejected.
    assert c.aggregate({"k": c.naive("row_"), "s": R.Sum(c.this)}).execute(
        [1, 2]
    ) == {"k": "row_", "s": 3}

    with pytest.raises(ConversionException):
        c.aggregate(
            {"bad": c.item("x"), "s": R.Sum(c.item("x"))}
        ).gen_converter()

    with pytest.raises(ConversionException):
        c.aggregate(
            {"bad": c.inline_expr("ｒow_"), "s": R.Sum(c.this)}
        ).gen_converter()

    # Deep 500-level lookup both inside operand and post-reduction result.
    nested = 7
    for _ in range(500):
        nested = [nested]
    deep_path = c.item(*([0] * 500))
    assert c.aggregate({"a": R.Sum(deep_path), "b": R.Max(deep_path)}).execute(
        [nested, nested]
    ) == {"a": 14, "b": 7}
    assert (
        c.aggregate(R.First(c.this).item(*([0] * 500))).execute([nested]) == 7
    )

    # Unhashable callables, partials, and diamond nested aggregates compile.
    class _Unhashable:
        __hash__ = None

        def __call__(self, x):
            return x + 1

    partial_fn = functools.partial(lambda cfg, x: x + cfg["d"], {"d": 2})
    assert c.aggregate(
        {
            "u": R.Max(c.call_func(_Unhashable(), c.this)),
            "p": R.Max(c.call_func(partial_fn, c.this)),
        }
    ).execute([1, 2, 3]) == {"u": 4, "p": 5}

    v = c.item("x")
    for _ in range(10):
        v = c.aggregate((R.First(v), R.Last(v)))
    assert c.aggregate((R.First(v), R.Last(v))).gen_converter() is not None

    # Temporary _tv0_ names never collide with user input_args or inline_exprs.
    assert c.aggregate(
        {"a": R.Max(c.item("y")), "arg": c.input_arg("_tv0_")}
    ).execute([{"y": 1}, {"y": 3}], _tv0_=77) == {"a": 3, "arg": 77}

    if sys.version_info >= (3, 8):
        data = [{"x": 100, "y": 1}, {"x": 200, "y": 2}, {"x": 300, "y": 3}]
        first_gen = c.inline_expr(
            "((_tv0_ := {}), (_tv0_ + i for i in range(2)))[1]"
        ).pass_args(c.item("x"))
        res = c.aggregate(
            {"first": R.First(first_gen), "max_y": R.Max(c.item("y"))}
        ).execute(data)
        assert list(res["first"]) == [100, 101] and res["max_y"] == 3
