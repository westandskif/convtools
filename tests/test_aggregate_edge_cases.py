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
from convtools._base import ConversionException, DictComp, ThisConversion
from convtools._columns import ColumnScope
from convtools._reducers import (
    CountReducer,
    SingleExpressionReducer,
    SumReducer,
)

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


def test_grouped_weighted_average_and_sum():
    R = c.ReduceFuncs
    v, w = c.item("v"), c.item("w")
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


def test_reducer_calls(dict_series):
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


def test_first_breaks_early_on_ungrouped_aggregate():
    def gen():
        yield 1
        raise RuntimeError("should not advance past first match")

    assert c.aggregate(c.ReduceFuncs.First(c.this)).execute(gen()) == 1

    rows = iter([0, 2, 3, 4])
    assert (
        c.aggregate(c.ReduceFuncs.First(c.this, where=c.this > 0)).execute(
            rows
        )
        == 2
    )
    assert list(rows) == [3, 4]

    # Multiple First reducers break once every slot is filled.
    rows2 = iter([1, 2, -3, 4, 5])
    assert c.aggregate(
        {
            "pos": c.ReduceFuncs.First(c.this, where=c.this > 0),
            "neg": c.ReduceFuncs.First(c.this, where=c.this < 0),
        }
    ).execute(rows2) == {"pos": 1, "neg": -3}
    assert list(rows2) == [4, 5]

    # None is a valid matched value (distinct from _none sentinel).
    rows3 = iter([None, 1, 2])
    assert c.aggregate(c.ReduceFuncs.First(c.this)).execute(rows3) is None
    assert list(rows3) == [1, 2]

    # Instance-level _render_reduce_lines override on First is not treated as
    # init-only.
    custom_first = c.ReduceFuncs.First(c.this)
    custom_first._render_reduce_lines = lambda args, ctx: (
        f"{args['result']} = {args['result']} + {args['value0']}",
    )
    assert c.aggregate(custom_first).execute([1, 2, 3]) == 6

    # Mixing First with non-init-only reducers still scans full input.
    rows4 = iter([1, 2, 3])
    assert c.aggregate(
        (c.ReduceFuncs.First(c.this), c.ReduceFuncs.Sum(c.this))
    ).execute(rows4) == (1, 6)
    assert list(rows4) == []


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


def test_interleaved_sum_and_dict_sum():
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


def test_single_reducer_aggregate_honors_initial():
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


def test_sum_list_accumulator():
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


@pytest.mark.parametrize(
    "reducer", [c.ReduceFuncs.Sum, c.ReduceFuncs.SumOrNone]
)
def test_sum_uses_addition_with_factory_initial(reducer):
    initial = _MutatingWeight(10)
    result = c.aggregate(reducer(c.this, initial=lambda: initial)).execute(
        [1, 2]
    )
    assert result.value == 13
    assert initial.value == 10 and not initial.iadd_called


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


def test_reducers_handle_none_from_calls():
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


@pytest.mark.parametrize("grouped", [False, True])
def test_count_evaluates_its_argument(grouped):
    aggregate = c.group_by(1).aggregate if grouped else c.aggregate
    for reducer in (
        c.ReduceFuncs.Count,
        lambda v: c.ReduceFuncs.DictCount("k", v),
    ):
        with pytest.raises(KeyError):
            aggregate(reducer(c.item("missing").len())).execute([{}])


def test_average_applies_constant_weight_like_a_row_weight():
    R = c.ReduceFuncs
    rows = [1, 2]
    weight = Decimal("2")
    constant, dynamic = c.aggregate(
        (
            c.reduce(R.Average, c.this, weight),
            R.Average(c.this, c.input_arg("w")),
        )
    ).execute(rows, w=weight)
    assert isinstance(constant, Decimal)
    assert constant == dynamic == Decimal("1.5")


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
    key = c.item("xs").pipe(agg)
    rows = [{"xs": [1, 2]}, {"xs": [3]}]
    assert c.group_by(key).aggregate(R.Count()).execute(rows) == [2]
    with pytest.raises(
        c.ConversionException,
        match="something other than group_by keys and reducers",
    ):
        c.group_by(key).aggregate((key, R.Count())).gen_converter()


def test_custom_reduce_inline_strings():
    assert (
        c.aggregate(
            c.reduce(c.inline_expr('f"{{{}}}:{{{}}}"'), c.this, initial="")
        ).execute([1, 2, 3])
        == ":1:2:3"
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


def test_first_skips_where_after_match():
    R = c.ReduceFuncs
    where_calls = []
    val_calls = []

    def track_where(x):
        where_calls.append(x)
        return x > 0

    def track_val(x):
        val_calls.append(x)
        return x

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


def test_limited_reducers_skip_values_when_full():
    R = c.ReduceFuncs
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


@pytest.mark.parametrize("grouped", [False, True])
def test_builtin_reducer_operands_evaluated_once_per_row(grouped):
    R = c.ReduceFuncs
    aggregate = c.group_by(1).aggregate if grouped else c.aggregate

    calls = []
    value = c.call_func(lambda x: calls.append(x) or x, c.this)
    result = aggregate(R.Max(value)).execute([None, 2, 3])
    assert result == ([3] if grouped else 3)
    assert calls == [None, 2, 3]

    # Standalone weighted Average evaluates v and w once per row, and skips w
    # when v is None.
    v_calls = []
    w_calls = []
    avg_res = aggregate(
        R.Average(
            c.call_func(lambda x: v_calls.append(x) or x, c.item("v")),
            weight=c.call_func(lambda x: w_calls.append(x) or x, c.item("w")),
        )
    ).execute(
        [
            {"v": None, "w": 99},
            {"v": 2, "w": 3},
            {"v": 4, "w": 1},
        ]
    )
    assert avg_res == ([2.5] if grouped else 2.5)
    assert v_calls == [None, 2, 4]
    assert w_calls == [3, 1]

    # DictMax skips key when value is None and evaluates each once otherwise.
    k_calls = []
    dv_calls = []
    dmax_res = aggregate(
        R.DictMax(
            c.call_func(lambda x: k_calls.append(x) or x, c.item("k")),
            c.call_func(lambda x: dv_calls.append(x) or x, c.item("v")),
        )
    ).execute(
        [{"k": "skip", "v": None}, {"k": "a", "v": 1}, {"k": "a", "v": 5}]
    )
    assert dmax_res == ([{"a": 5}] if grouped else {"a": 5})
    assert k_calls == ["a", "a"]
    assert dv_calls == [None, 1, 5]

    # SumOrNone with explicit initial= keeps initial before value on row 1.
    assert (
        c.aggregate(
            R.SumOrNone(
                c.item("x"),
                initial=c.this.call_method("setdefault", "x", 10),
            )
        ).execute([{}])
        == 20
    )

    # Custom subclass and instance overrides of built-in reducers skip
    # inherited eager bind_operands so custom guards stay lazy.
    from convtools._reducers import SumOrNoneReducer

    class Guarded(SumOrNoneReducer):
        reduce_lines = (
            "if %(result)s < 5:",
            "    %(result)s += %(value0)s",
        )

    assert c.aggregate(Guarded(c.item("v"))).execute([{"v": 6}, {}]) == 6
    inst_guarded = SumOrNoneReducer(c.item("v"))
    inst_guarded.reduce_lines = (
        "if %(result)s < 5:",
        "    %(result)s += %(value0)s",
    )
    assert c.aggregate(inst_guarded).execute([{"v": 6}, {}]) == 6

    # DictSumOrNone evaluates live values once and skips poisoned keys.
    assert c.aggregate(
        R.DictSumOrNone("k", c.call_func(next, c.this))
    ).execute([iter([1]), iter([2, 9])]) == {"k": 3}
    assert c.aggregate(R.DictSumOrNone("k", c.item("v"))).execute(
        [{"v": None}, {}]
    ) == {"k": None}

    # ArraySorted with input-dependent reverse/key evaluates row 1 value once.
    assert c.aggregate(
        R.ArraySorted(c.call_func(next, c.this), reverse=c.this < 0)
    ).execute([iter([1, -1]), iter([2])]) == [1, 2]


def test_mode_keyword_and_tuple_keys():
    R = c.ReduceFuncs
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

    # Piped Average evaluates default= in the active piped scope (both
    # post-loop group keys and per-row reducer defaults).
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
            42
        ]
        assert c.group_by(
            c.item("fallback"), c.item("inner", "fallback")
        ).aggregate(
            c.item("inner").pipe(make_avg(c.item("fallback") + R.Count() * 0))
        ).execute(
            data
        ) == [
            42
        ]

    # Piped Average with reducer default reduces the piped input.
    assert (
        c.aggregate(
            c.item("a").pipe(
                R.Average(
                    c.this,
                    where=c.naive(False),
                    default=R.Sum(c.this),
                )
            )
        ).execute([{"a": 10}, {"a": 20}])
        == 30
    )

    # Bare reducer outside aggregate still fails to compile.
    with pytest.raises(ConversionException):
        R.Average(c.this).gen_converter()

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

    calls = []
    assert (
        c.aggregate(
            _CustomNotNone(c.call_func(lambda x: calls.append(x) or x, c.this))
        ).execute([1, None, 2, 3])
        == 6
    )
    assert calls == [1, 1, None, 2, 2, 3, 3]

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

    piped_sum = c.list_comp(c.this).pipe(R.Sum(c.this.len()))
    assert c.aggregate((piped_sum, piped_sum)).execute(
        [iter([1, 2]), iter([3])]
    ) == (3, 0)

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

    # Explicit pre-projection consumes each iterator before reduction.
    assert c.iter(c.list_comp(c.this)).pipe(
        c.aggregate(R.MaxRow(c.item(0)))
    ).execute([iter([2, 3]), iter([1, 4])]) == [2, 3]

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

    # Before Python 3.12 the f-string and the item key need distinct quotes.
    assert c.aggregate(
        c.item("x").pipe(
            R.Array(c.inline_expr('f"{{{0}}}"').pass_args(c.this))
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


def test_aggregate_row_leak_unicode_and_deep_lookups():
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

    # Unhashable callables and partials compile.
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


def test_piped_reducer_once_per_row_and_demand_checked_binding():
    R = c.ReduceFuncs

    # Multi-use reducer and compound multi-reducer pipe evaluate once per row.
    calls = []

    def track(x):
        calls.append(x)
        return x * 10

    assert c.aggregate(
        c.call_func(track, c.this).pipe(
            {"min": R.Min(c.this), "max": R.Max(c.this)}
        )
    ).execute([1, 3, 2]) == {"min": 10, "max": 30}
    assert calls == [1, 3, 2]

    # Stateful iterator consumption via pipe into multi-use Max/Average/DictMax.
    assert (
        c.aggregate(c.call_func(next, c.this).pipe(R.Max(c.this))).execute(
            [iter([10, 99]), iter([20, 88])]
        )
        == 20
    )
    assert (
        c.aggregate(c.call_func(next, c.this).pipe(R.Average(c.this))).execute(
            [iter([10, 99]), iter([20, 88])]
        )
        == 15.0
    )
    assert c.aggregate(
        c.call_func(next, c.this).pipe(R.DictMax(c.item(0), c.item(1)))
    ).execute([iter([("a", 1), ("a", 99)]), iter([("a", 2), ("a", 88)])]) == {
        "a": 2
    }

    # Chained pipes bind once per stage in declaration order.
    stage_calls = []

    def s1(x):
        stage_calls.append(("s1", x))
        return x + 1

    def s2(x):
        stage_calls.append(("s2", x))
        return x * 2

    assert (
        c.aggregate(
            c.call_func(s1, c.this).pipe(
                c.call_func(s2, c.this).pipe(R.Max(c.this))
            )
        ).execute([1, 2])
        == 6
    )
    assert stage_calls == [("s1", 1), ("s2", 2), ("s1", 2), ("s2", 3)]

    # Inner pipe ignoring outer pipe does not materialize the outer pipe.
    v_expect = c.input_arg("x").expect(c.this > 0)
    assert (
        c.aggregate(
            c.item("missing").pipe(v_expect.pipe(R.Sum(c.this)))
        ).execute([{}], x=4)
        == 4
    )

    # Unconsumed pipes (Count, input_arg/expect, unused Reduce template arg,
    # post-loop sort target) never evaluate in the loop.
    assert c.aggregate(c.item("missing").pipe(R.Count())).execute([{}]) == 1
    assert (
        c.aggregate(c.item("missing").pipe(R.Sum(v_expect))).execute([{}], x=3)
        == 3
    )
    assert (
        c.aggregate(c.item("missing").pipe(R.Count(where=v_expect))).execute(
            [{}], x=3
        )
        == 1
    )
    assert (
        c.aggregate(
            c.item("missing").pipe(
                c.reduce(c.inline_expr("{0} + 1"), c.this, initial=0)
            )
        ).execute([{}])
        == 1
    )
    make_calls = 0

    def make_list():
        nonlocal make_calls
        make_calls += 1
        return [1, 3, 2]

    assert c.aggregate(
        c.call_func(make_list).sort(reverse=R.Count() > 1)
    ).execute([0, 0, 0]) == [3, 2, 1]
    assert make_calls == 1

    # Bare This / non-singleton ThisConversion() skips redundant binding,
    # while a ThisConversion subclass keeps its overridden codegen.
    assert c.aggregate(c.this.pipe(R.Max(c.this))).execute([1, 3, 2]) == 3
    assert (
        c.aggregate(ThisConversion().pipe(R.Max(c.this))).execute([1, 3, 2])
        == 3
    )
    assert (
        c.aggregate(c.item("a").pipe(c.this.pipe(R.Max(c.this)))).execute(
            [{"a": 1}, {"a": 5}]
        )
        == 5
    )

    class DoubleThis(ThisConversion):
        def gen_code_and_update_ctx(self, code_input, ctx):
            return f"({code_input} * 2)"

    assert c.aggregate(DoubleThis().pipe(R.Sum(c.this))).execute([1, 2]) == 6

    # Earlier input-independent sibling inside the same pipe runs before the
    # deferred pipe binding materializes for the first consuming reducer.
    pipe_order = []

    def track_order(tag, x):
        pipe_order.append((tag, x))
        return x

    assert c.aggregate(
        c.call_func(track_order, "pipe", c.this).pipe(
            (
                R.Count(
                    where=c.call_func(track_order, "indep", c.input_arg("k"))
                ),
                R.Max(c.this),
            )
        )
    ).execute([1, 2], k=1) == (2, 2)
    assert pipe_order == [
        ("indep", 1),
        ("pipe", 1),
        ("indep", 1),
        ("pipe", 2),
    ]

    # Custom BaseReducer subclass referencing %(row)s still receives piped input.
    class LastRowInput(CountReducer):
        prepare_first_lines = reduce_lines = ("%(result)s = %(row)s",)

    assert (
        c.aggregate(c.item("x").pipe(LastRowInput())).execute(
            [{"x": 1}, {"x": 3}]
        )
        == 3
    )

    # Consumed pipe is eager once per row (even for First when mixed with
    # other reducers, or where=False). Standalone ungrouped First breaks early.
    assert (
        c.aggregate(c.item("x").pipe(R.First(c.this))).execute([{"x": 1}, {}])
        == 1
    )
    with pytest.raises(KeyError):
        c.aggregate((c.item("x").pipe(R.First(c.this)), R.Count())).execute(
            [{"x": 1}, {}]
        )
    with pytest.raises(KeyError):
        c.aggregate(c.item("x").pipe(R.Sum(c.this, where=False))).execute([{}])

    # Declaration order preserved across group_by keys, unpiped, and piped reducers.
    events = []

    def rec(tag, x):
        events.append((tag, x))
        return x

    res = (
        c.group_by(c.call_func(rec, "k", c.item("k")))
        .aggregate(
            (
                R.Sum(c.call_func(rec, "r1", c.item("v"))),
                c.call_func(rec, "p", c.item("v")).pipe(R.Max(c.this)),
            )
        )
        .execute([{"k": "a", "v": 1}, {"k": "a", "v": 2}])
    )
    assert res == [(3, 2)]
    assert events == [
        ("k", "a"),
        ("r1", 1),
        ("p", 1),
        ("k", "a"),
        ("r1", 2),
        ("p", 2),
    ]

    # Empty input with bimodal pipe (loop + post-loop).
    assert c.aggregate(c.input_arg("x").pipe((R.Sum(c.this), c.this))).execute(
        [], x=7
    ) == (0, 7)

    # Piped Average with piped fallback default compiles default in the active
    # piped scope (both when primary consumes the outer pipe and when it does
    # not).
    assert (
        c.aggregate(
            c.item("inner").pipe(
                R.Average(
                    c.item("v"), default=c.item("fb").pipe(R.Sum(c.this))
                )
            )
        ).execute(
            [
                {"inner": {"v": None, "fb": 4}},
                {"inner": {"v": None, "fb": 6}},
            ]
        )
        == 10
    )
    assert (
        c.aggregate(
            c.item("missing").pipe(
                R.Average(
                    c.input_arg("v"),
                    default=c.input_arg("fb").pipe(R.Sum(c.this)),
                )
            )
        ).execute([{}, {}], v=None, fb=5)
        == 10
    )

    # Lexical ColumnScope at producer is preserved across an inner ColumnScope.
    assert (
        c.aggregate(
            ColumnScope(
                c.col("x").pipe(
                    ColumnScope(R.Max(c.this), {(None, "x"): "other"})
                ),
                {(None, "x"): "real_x"},
            )
        ).execute([{"real_x": 5, "other": 99}, {"real_x": 8, "other": 1}])
        == 8
    )


def test_comprehension_body_rejects_outer_reducers():
    R = c.ReduceFuncs
    stuff = c.input_arg("stuff")

    for bad in (
        stuff.iter(R.Sum(c.this)),
        stuff.iter(R.Sum(c.this)).as_type(list),
        stuff.iter(R.Sum(c.this)).as_type(set),
        stuff.iter(R.Sum(c.this)).as_type(tuple),
        stuff.pipe(c.list_comp(R.Sum(c.this))),
        stuff.pipe(c.set_comp(R.Sum(c.this))),
        stuff.pipe(c.tuple_comp(R.Sum(c.this))),
        stuff.pipe(c.dict_comp(c.this, R.Sum(c.this))),
        stuff.pipe(c.dict_comp(R.Sum(c.this), c.this)),
        DictComp(c.this, R.Sum(c.this), None, stuff),
        DictComp(R.Sum(c.this), c.this, None, stuff),
        DictComp(c.this, c.this, R.Count() > 0, stuff),
        stuff.filter(R.Count() > 0).as_type(list),
        stuff.iter(c.this, where=R.Count() > 0).as_type(list),
        stuff.iter(c.item("x").pipe(R.Sum(c.this))).as_type(list),
    ):
        with pytest.raises(ConversionException):
            c.aggregate(bad).gen_converter()

    # Reducer as comprehension iterable and nested aggregations still work.
    assert c.aggregate(R.Array(c.this).iter(c.this + 1).as_type(list)).execute(
        [1, 2, 3]
    ) == [2, 3, 4]
    assert c.aggregate(
        DictComp(c.item(0), c.item(1), None, R.Array(c.this))
    ).execute([("a", 1), ("b", 2)]) == {"a": 1, "b": 2}
    assert c.aggregate(
        stuff.iter(c.aggregate(R.Sum(c.this))).as_type(list)
    ).execute([1, 2], stuff=[[10, 20], [30]]) == [30, 30]


def test_array_sorted_percent_and_custom_reducer_overrides():
    R = c.ReduceFuncs
    # `%` in reverse= and key= must not collide with template formatting.
    assert c.aggregate(
        R.ArraySorted(c.this, reverse=(c.input_arg("rev") % 2) == 0)
    ).execute([3, 1, 2], rev=2) == [3, 2, 1]
    assert c.group_by(c.item("g")).aggregate(
        (
            c.item("g"),
            R.ArraySorted(c.item("v"), reverse=(c.input_arg("rev") % 2) == 0),
        )
    ).execute([{"g": "a", "v": 3}, {"g": "a", "v": 1}], rev=2) == [
        ("a", [3, 1])
    ]
    assert c.aggregate(
        R.ArraySorted(
            c.this,
            key=c.inline_expr("lambda x: x % 3"),
            reverse=(c.input_arg("rev") % 2) == 1,
        )
    ).execute([5, 3, 4], rev=1) == [5, 4, 3]

    # Subclass overrides of reduce_lines / prepare_first_lines stay active.
    from convtools._reducers import (
        ArraySortedReducer,
        DictSumOrNoneReducer,
        SumOrNoneReducer,
    )

    class CustomSumOrNone(SumOrNoneReducer):
        reduce_lines = ("%(result)s = %(value0)s",)

    class CustomInstanceSumOrNone(SumOrNoneReducer):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.reduce_lines = ("%(result)s = %(value0)s",)

    class CustomDictSumOrNone(DictSumOrNoneReducer):
        reduce_lines = ("%(result)s[%(value0)s] = %(value1)s",)

    class CustomInstanceDictSumOrNone(DictSumOrNoneReducer):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.reduce_lines = ("%(result)s[%(value0)s] = %(value1)s",)

    class CustomArraySorted(ArraySortedReducer):
        prepare_first_lines = (
            "%(result)s = ([%(value0)s, %(value0)s], None, False)",
        )

    assert c.aggregate(CustomSumOrNone(c.this)).execute([1, 2]) == 2
    assert c.aggregate(CustomInstanceSumOrNone(c.this)).execute([1, 2]) == 2
    assert c.aggregate(CustomDictSumOrNone(c.item(0), c.item(1))).execute(
        [(0, 1), (0, 2)]
    ) == {0: 2}
    assert c.aggregate(
        CustomInstanceDictSumOrNone(c.item(0), c.item(1))
    ).execute([(0, 1), (0, 2)]) == {0: 2}
    assert c.aggregate(CustomArraySorted(c.this)).execute([2, 1]) == [1, 2, 2]


def test_excess_reducer_args_warn_without_index_error():
    R = c.ReduceFuncs
    for make_reducer in (
        lambda: R.Sum(c.item("x"), c.item("y")),
        lambda: R.Count(c.item("x"), c.item("y")),
    ):
        with pytest.warns(DeprecationWarning, match="more than 1 expression"):
            reducer = make_reducer()
        assert c.aggregate(reducer).execute([{"x": 2, "y": 9}]) == (
            2 if isinstance(reducer, SumReducer) else 1
        )


def test_group_by_deep_expressions_and_key_equality_edge_cases():
    R = c.ReduceFuncs
    nested = 7
    nested_tuple = 7
    for _ in range(500):
        nested = [nested]
        nested_tuple = (nested_tuple,)

    # Both untouched (changed=False) and key-substituted (changed=True) deep trees.
    assert c.group_by(c.naive(1)).aggregate(
        R.First(c.this).item(*([0] * 500))
    ).execute([nested]) == [7]
    if sys.version_info >= (3, 8):
        assert c.group_by(c.item("k")).aggregate(
            (c.item("k"), R.First(c.item("v")).item(*([0] * 500)))
        ).execute([{"k": "a", "v": nested}]) == [("a", 7)]
        assert c.group_by(c.item("k")).aggregate(
            c.item("k").item(*([0] * 500))
        ).execute([{"k": nested_tuple}]) == [7]
        # Token-boundary preservation during deep-tree span splicing.
        assert c.group_by(c.naive("a")).aggregate(
            (c.inline_expr("not'a'"), R.First(c.this).item(*([0] * 500)))
        ).execute([nested]) == [(False, 7)]
        assert c.group_by(c.naive("a")).aggregate(
            (
                c.inline_expr('"a"in("a",)'),
                R.First(c.this).item(*([0] * 500)),
            )
        ).execute([nested]) == [(True, 7)]
    if sys.version_info >= (3, 14):
        nested_tuple_2 = 8
        for _ in range(500):
            nested_tuple_2 = (nested_tuple_2,)
        assert [
            t.interpolations[0].value
            for t in c.group_by(c.item("k"))
            .aggregate(
                c.inline_expr('t"{{{x}}}"').pass_args(
                    x=c.item("k").item(*([0] * 500))
                )
            )
            .execute([{"k": nested_tuple}, {"k": nested_tuple_2}])
        ] == [7, 8]
        assert [
            t.interpolations[0].value()
            for t in c.group_by(c.item("k"))
            .aggregate(
                c.inline_expr('t"{{(lambda: {x})}}"').pass_args(x=c.item("k"))
            )
            .execute([{"k": 1}, {"k": 2}])
        ] == [1, 2]
        assert [
            t.interpolations[0].value.interpolations[0].value
            for t in c.group_by(c.item("k"))
            .aggregate(
                c.inline_expr("t\"{{t'{{{x}}}'}}\"").pass_args(x=c.item("k"))
            )
            .execute([{"k": 1}, {"k": 2}])
        ] == [1, 2]
        assert [
            (t.interpolations[0].value, t.interpolations[0].expression)
            for t in c.group_by(c.item("k"))
            .aggregate(
                c.inline_expr('t"{{(w := {x})}}"').pass_args(x=c.item("k"))
            )
            .execute([{"k": 1}, {"k": 2}])
        ] == [(1, "(w := signature_)"), (2, "(w := signature_)")]
        assert [
            t.interpolations[0].value
            for t in c.group_by(c.item("k"))
            .aggregate(
                c.inline_expr(
                    't"{{(1 if {x} else (lambda: {x}))}}"'
                ).pass_args(x=c.item("k"))
            )
            .execute([{"k": 1}, {"k": 2}])
        ] == [1, 1]

    # F-string format_spec is never replaced as a whole node even when matching a key.
    assert c.group_by(c.inline_expr("f'.2f'")).aggregate(
        c.inline_expr('f"{{1.5:.2f}}"')
    ).execute([0]) == ["1.50"]

    # Strict scalar type equality: True != 1 and 1.0 != 1 in key substitution.
    res = (
        c.group_by(c.naive(1))
        .aggregate((True, 1.0, 1, R.Count()))
        .execute(["x"])
    )
    assert res == [(True, 1.0, 1, 1)]
    assert type(res[0][0]) is bool and type(res[0][1]) is float

    # Walrus bindings inside lambdas and root expressions shadow keys (3.8+).
    if sys.version_info >= (3, 8):
        key = c.call_func(len, "abc")
        assert c.group_by(key).aggregate(
            c.inline_expr(
                "(lambda: ((len := lambda _: 7), {k})[1])()"
            ).pass_args(k=key)
        ).execute([1]) == [7]
        assert c.group_by(key).aggregate(
            c.inline_expr("((len := lambda _: 7), {k})[1]").pass_args(k=key)
        ).execute([1]) == [7]
        # Walrus inside group_by output stays isolated per group (no leak).
        with pytest.raises(UnboundLocalError):
            c.group_by(c.item("k")).aggregate(
                c.inline_expr("(tmp := 1) if {k} == 1 else tmp").pass_args(
                    k=c.item("k")
                )
            ).execute([{"k": 1}, {"k": 2}])


def test_none_checks_emit_no_syntax_warning_for_literals_and_debug():
    R = c.ReduceFuncs
    specs = [
        c.aggregate(R.Max(1)),
        c.aggregate(R.Count(None)),
        c.aggregate(R.Max(c.naive(1) + 2)),
        c.aggregate(R.Count(c.inline_expr("(__debug__,)"))),
        c.aggregate(R.SumOrNone(1)),
        c.aggregate(R.SumOrNone(None)),
        c.aggregate(R.SumOrNone(c.naive(1) + 2)),
        c.aggregate(R.DictSumOrNone(c.item("k"), 1)),
        c.aggregate(R.DictSumOrNone(c.item("k"), None)),
        c.aggregate(R.DictSumOrNone(c.item("k"), c.naive(1) + 2)),
        c.aggregate(R.Average(c.item("v"), weight=2)),
        c.aggregate(R.Average(c.item("v"), weight=None)),
    ]
    with warnings.catch_warnings():
        warnings.simplefilter("error", SyntaxWarning)
        converters = [spec.gen_converter() for spec in specs]

    assert converters[0]([10]) == 1
    assert converters[1]([10]) == 0
    assert converters[2]([10]) == 3
    assert converters[3]([10]) == 1
    assert converters[4]([10, 20]) == 2
    assert converters[5]([10, 20]) is None
    assert converters[6]([10, 20]) == 6
    assert converters[7]([{"k": "a"}, {"k": "a"}]) == {"a": 2}
    assert converters[8]([{"k": "a"}]) == {"a": None}
    assert converters[9]([{"k": "a"}, {"k": "a"}]) == {"a": 6}
    assert converters[10]([{"v": 4}, {"v": 6}]) == 5.0
    assert converters[11]([{"v": 4}, {"v": 6}]) is None


def test_unweighted_average_and_dict_key_first_and_zero_reducer_paths():
    R = c.ReduceFuncs

    # Unweighted Average avoids __mul__(1); explicit weight=1 still invokes it.
    class AddDivOnly:
        def __init__(self, v):
            self.v = v

        def __add__(self, other):
            return AddDivOnly(self.v + other.v)

        def __truediv__(self, n):
            return self.v / n

    assert (
        c.aggregate(R.Average(c.this)).execute(
            [AddDivOnly(2), None, AddDivOnly(6)]
        )
        == 4.0
    )
    with pytest.raises(TypeError):
        c.aggregate(R.Average(c.this, weight=1)).execute([AddDivOnly(2)])

    # Dict / DictLast keep key-first evaluation order on rows 2+, and
    # DictSumOrNone evaluates its key once per row (even with constant None).
    arg = c.call_func(next, c.this)
    for reducer_cls in (R.Dict, R.DictLast):
        assert c.aggregate(reducer_cls(arg, arg)).execute(
            [iter([1, 2]), iter([3, 4])]
        ) == {1: 2, 3: 4}
    assert c.aggregate(R.DictSumOrNone(arg, None)).execute(
        [iter([1]), iter([1]), iter([2])]
    ) == {1: None, 2: None}

    # Last without redundant is-_none branch still respects where= and defaults.
    assert c.group_by(c.item("g")).aggregate(
        (
            c.item("g"),
            R.Last(c.item("v"), where=c.item("v") > 0, default=-1),
        )
    ).execute(
        [{"g": "a", "v": -2}, {"g": "b", "v": 1}, {"g": "b", "v": 3}]
    ) == [
        ("a", -1),
        ("b", 3),
    ]

    # Zero-reducer group_by (1-key and 2-key) and ungrouped aggregate exhaustion.
    assert c.group_by(c.item("a"), c.item("b")).aggregate(
        (c.item("a"), c.item("b"))
    ).execute([{"a": 1, "b": 2}, {"a": 1, "b": 2}, {"a": 2, "b": 3}]) == [
        (1, 2),
        (2, 3),
    ]
    assert c.group_by(c.item("a")).aggregate(c.item("a")).execute([]) == []
    it = iter([1, 2, 3])
    assert c.aggregate(42).execute(it) == 42
    assert list(it) == []

    # Duplicate group_by keys deduplicate in key replacement; lambda kw_defaults
    # (including None entries and walrus) are traversed safely.
    assert c.group_by(c.item("a"), c.item("a")).aggregate(
        (c.item("a"), R.Count())
    ).execute([{"a": 1}, {"a": 1}, {"a": 2}]) == [(1, 2), (2, 1)]
    if sys.version_info >= (3, 8):
        fns = (
            c.group_by(c.item("a"))
            .aggregate(
                c.inline_expr(
                    "(lambda *, a, b=(w := {x}): (a, b, w))"
                ).pass_args(x=c.item("a"))
            )
            .execute([{"a": 1}, {"a": 2}])
        )
        assert [fn(a=9) for fn in fns] == [(9, 1, 1), (9, 2, 2)]


def test_grouper_lazy_iteration_and_materialization():
    R = c.ReduceFuncs

    # Per-group labels stream in lockstep with downstream .iter().
    assert list(
        c.group_by(c.this)
        .aggregate(c.this.add_label("k"))
        .iter((c.this, c.label("k")))
        .execute([1, 2])
    ) == [(1, 1), (2, 2)]

    # .to_iter() and .take_while() evaluate group outputs lazily.
    it = (
        c.group_by(c.this)
        .aggregate(c.naive(1) / c.this)
        .to_iter()
        .execute([1, 0])
    )
    assert next(it) == 1.0
    assert list(
        c.group_by(c.this)
        .aggregate(c.naive(1) / c.this)
        .take_while(c.this > 0.6)
        .execute([1, 2, 0])
    ) == [1.0]

    # .to_iter().to_iter() is idempotent; .filter() preserves list on Grouper
    # and stays lazy after .to_iter().
    g = c.group_by(c.this).aggregate(c.this)
    g_iter = g.to_iter()
    assert g_iter.to_iter() is g_iter
    assert g.filter(c.this > 1).execute([1, 2, 3]) == [2, 3]
    filtered_it = g.to_iter().filter(c.this > 1).execute([1, 2, 3])
    assert not isinstance(filtered_it, list)
    assert list(filtered_it) == [2, 3]

    # .as_type(list) returns self; other casts stream from the generator.
    assert g.as_type(list) is g
    assert g.as_type(tuple).execute([1, 2, 1]) == (1, 2)
    assert c.group_by(c.this).aggregate((c.this, R.Count())).as_type(
        dict
    ).execute([1, 2, 1]) == {1: 2, 2: 1}
    assert c.aggregate(R.Array(c.this)).as_type(tuple).execute([1, 2]) == (
        1,
        2,
    )
    assert list(c.aggregate(R.Array(c.this)).to_iter().execute([1, 2])) == [
        1,
        2,
    ]
    assert list(
        c.aggregate(R.Array(c.this)).iter(c.this * 2).execute([1, 2])
    ) == [2, 4]

    # Other lazy iterator methods stream from Grouper without materializing.
    assert list(
        c.group_by(c.this)
        .aggregate([c.this, c.this])
        .flatten()
        .execute([1, 2])
    ) == [1, 1, 2, 2]
    assert list(
        c.group_by(c.this)
        .aggregate(c.this)
        .drop_while(c.this < 2)
        .execute([1, 2, 3])
    ) == [2, 3]
    assert list(
        c.group_by(c.this)
        .aggregate({"v": c.this})
        .iter_mut(c.Mut.set_item("v", c.item("v") * 10))
        .execute([1, 2])
    ) == [{"v": 10}, {"v": 20}]
    assert list(
        c.group_by(c.this).aggregate(c.this).iter_windows(2).execute([1, 2, 3])
    ) == [(1,), (1, 2), (2, 3), (3,)]
    assert list(
        c.group_by(c.this)
        .aggregate(c.this % 2)
        .iter_unique()
        .execute([1, 2, 3])
    ) == [1, 0]

    # drop_while consumes through the first retained group (and stops before
    # later error groups); delayed closures still see shared _labels state.
    dw_it = (
        c.group_by(c.this)
        .aggregate(c.naive(1) / c.this)
        .drop_while(c.this > 0.6)
        .execute([1, 2, 0])
    )
    assert next(dw_it) == 0.5
    delayed_label_fns = (
        c.group_by(c.this)
        .aggregate(c.this.add_label("k"))
        .iter(c.inline_expr("lambda: {}").pass_args(c.label("k")))
        .as_type(list)
        .execute([1, 2])
    )
    assert [fn() for fn in delayed_label_fns] == [2, 2]

    # sort(reverse=...) and tap() keep receiving a concrete list.
    assert c.group_by(c.this).aggregate(c.this).sort(
        reverse=c.this.len() > 1
    ).execute([1, 2, 3]) == [3, 2, 1]
    assert c.group_by(c.this).aggregate(c.this).tap(
        c.Mut.custom(c.this.call_method("reverse"))
    ).execute([1, 2, 3]) == [3, 2, 1]


def test_cumulative_disallowed_inside_reducers():
    R = c.ReduceFuncs
    running = c.cumulative(c.this, c.this + c.PREV)
    reset = c.cumulative_reset("run")

    for bad_conv in (
        c.aggregate(R.Sum(running)),
        c.aggregate((R.Array(running), R.Last(running))),
        c.aggregate(R.Sum(c.this, where=running > 0)),
        c.aggregate(R.Sum(c.this, initial=running)),
        c.aggregate(R.Sum(c.this, default=running)),
        c.aggregate(R.ArraySorted(c.this, key=running)),
        c.aggregate(R.Sum(reset)),
        c.aggregate(
            R.Array(
                c.aggregate(R.Sum(c.this).cumulative(c.this, c.this + c.PREV))
            )
        ),
        c.aggregate(
            R.Array(c.aggregate(R.Sum(c.this).cumulative_reset("run")))
        ),
    ):
        with pytest.raises(
            c.ConversionException, match="cannot be used inside reducers"
        ):
            bad_conv.gen_converter()

    # Pre-computing before aggregate and post-loop group_by outputs still work.
    assert c.iter(running).pipe(
        c.aggregate((R.Array(c.this), R.Last(c.this)))
    ).execute([1, 2, 3]) == ([1, 3, 6], 6)
    assert c.group_by(c.item("k")).aggregate(
        {
            "k": c.item("k"),
            "run": R.Sum(c.item("v")).cumulative(c.this, c.this + c.PREV),
        }
    ).execute(
        [{"k": "a", "v": 1}, {"k": "a", "v": 2}, {"k": "b", "v": 4}]
    ) == [
        {"k": "a", "run": 3},
        {"k": "b", "run": 7},
    ]


def test_ast_and_reducer_recursion_fallbacks(monkeypatch):
    import ast as ast_mod

    from convtools._ast import code_reads_name
    from convtools._reducers import _has_runtime_name

    def _raise_recursion(*args, **kwargs):
        raise RecursionError("boom")

    monkeypatch.setattr(ast_mod, "parse", _raise_recursion)
    assert code_reads_name("x + 1", "x", "eval") is True
    assert _has_runtime_name("x + 1") is False


def test_grouper_naive_warming_and_gen_name_sanitization(monkeypatch):
    from convtools import _aggregations

    R = c.ReduceFuncs

    def add_one(x):
        return x + 1

    # Invalid/non-identifier prefixes work at top level and inside Grouper.
    for prefix in ("a b", "!!!", "123", 'a"b', ""):
        assert (
            c.naive(add_one, name_prefix=prefix).call(c.this).execute(4) == 5
        )
        assert (
            c.aggregate(
                R.Max(c.naive(add_one, name_prefix=prefix).call(c.this))
            ).execute([1, 4, 2])
            == 5
        )
        assert c.group_by(c.this % 2).aggregate(
            R.Max(c.naive(add_one, name_prefix=prefix).call(c.this))
        ).execute([1, 2, 3, 4]) == [4, 5]

    # Raw prefix stays in gen_name cache key: "a b" and "ab" do not alias in
    # _replace_keys, while matching "a b" and "a b" still deduplicate.
    calls = 0

    def tick():
        nonlocal calls
        calls += 1
        return 7

    def expr0(prefix):
        return c.naive(tick, name_prefix=prefix).call()

    assert c.group_by(c.this, expr0("a b")).aggregate(
        (c.this, expr0("ab"))
    ).execute([1, 2]) == [(1, 7), (2, 7)]
    assert calls == 4

    calls = 0
    assert c.group_by(c.this, expr0("a b")).aggregate(
        (c.this, expr0("a b"))
    ).execute([1, 2]) == [(1, 7), (2, 7)]
    assert calls == 2

    # Row-dependent "a b" vs "ab" must not falsely merge in _replace_keys.
    with pytest.raises(c.ConversionException):
        c.group_by(c.naive(add_one, name_prefix="a b").call(c.this)).aggregate(
            c.naive(add_one, name_prefix="ab").call(c.this)
        ).gen_converter()

    # IterUnique expression equality: distinct prefixes do not falsely merge,
    # identical prefixes still share `by_`.
    iu_calls = 0

    def tracked(x):
        nonlocal iu_calls
        iu_calls += 1
        return x

    assert c.iter_unique(
        c.naive(tracked, name_prefix="a b").call(c.this),
        by_=c.naive(tracked, name_prefix="ab").call(c.this),
    ).as_type(list).execute([1, 1, 2]) == [1, 2]
    assert iu_calls == 5  # 3 by_ calls + 2 yielded element calls

    iu_calls = 0
    assert c.iter_unique(
        c.naive(tracked, name_prefix="a b").call(c.this),
        by_=c.naive(tracked, name_prefix="a b").call(c.this),
    ).as_type(list).execute([1, 1, 2]) == [1, 2]
    assert iu_calls == 3

    # CodeStorage.add_sources: identical "a b" pipe helpers deduplicate,
    # "a b" vs "ab" stay distinct, and multi-naive helpers emit sorted warmed
    # parameters so deduplication is independent of evaluation order.
    pipe_ab_prefix = c.this.pipe(
        c.naive(add_one, name_prefix="a b").call(c.this)
    )
    pipe_ab_prefix2 = c.this.pipe(
        c.naive(add_one, name_prefix="a b").call(c.this)
    )
    pipe_compact_prefix = c.this.pipe(
        c.naive(add_one, name_prefix="ab").call(c.this)
    )
    assert c.group_by(pipe_ab_prefix).aggregate(
        (pipe_ab_prefix2, R.Count())
    ).execute([1, 1, 2]) == [(2, 2), (3, 1)]
    with pytest.raises(c.ConversionException):
        c.group_by(pipe_ab_prefix).aggregate(
            pipe_compact_prefix
        ).gen_converter()

    val_a = object()
    val_b = object()

    def pair_id(x, y):
        return (x is val_a, y is val_b)

    pipe_ab = c.this.pipe(
        c.inline_expr("({fn}({a}, {b}), {x})").pass_args(
            fn=c.naive(pair_id),
            a=c.naive(val_a, name_prefix="alpha"),
            b=c.naive(val_b, name_prefix="beta"),
            x=c.this,
        )
    )
    pipe_ba = c.this.pipe(
        c.inline_expr("({fn}({a}, {b}), {x})").pass_args(
            b=c.naive(val_b, name_prefix="beta"),
            a=c.naive(val_a, name_prefix="alpha"),
            fn=c.naive(pair_id),
            x=c.this,
        )
    )
    multi_pipe_conv = (
        c.group_by(pipe_ab).aggregate((pipe_ba, R.Count())).gen_converter()
    )
    assert multi_pipe_conv([1, 1, 2]) == [
        (((True, True), 1), 2),
        (((True, True), 2), 1),
    ]
    if sys.version_info >= (3, 7):
        multi_pipe_code = get_code_str(multi_pipe_conv)
        assert (
            "__alpha=__naive_values__['__alpha'], "
            "__beta=__naive_values__['__beta'], "
            "__pair_id=__naive_values__['__pair_id']"
        ) in multi_pipe_code

    # Builtin-name exclusion in gen_random_name prevents shadowing __import__
    # or __build_class__ and falsely merging with c.naive(__import__).
    sentinel = object()
    assert c.group_by(c.naive(sentinel, name_prefix="import__")).aggregate(
        c.naive(__import__)
    ).execute([1]) == [__import__]
    assert c.group_by(
        c.naive(sentinel, name_prefix="build_class__")
    ).aggregate(c.naive(__build_class__)).execute([1]) == [__build_class__]

    # Warmed params work with as_iter=True, deferred closures, and explicit
    # signature collisions.
    conv_iter = (
        c.group_by(c.this)
        .aggregate(
            c.inline_expr("lambda: {fn}({k})").pass_args(
                fn=c.naive(add_one, name_prefix="foo"), k=c.this
            )
        )
        .to_iter()
        .gen_converter(signature="data_, __foo")
    )
    fns = list(conv_iter([1, 2], 999))
    assert [fn() for fn in fns] == [2, 3]

    # On Python 3.7+, Grouper warms naive values; 260 distinct naive objects
    # compile and run both on 3.7+ and under the simulated 3.6 fallback.
    many_objs = [object() for _ in range(260)]
    many_conv = c.aggregate(tuple(R.First(c.naive(obj)) for obj in many_objs))
    assert many_conv.execute([1]) == tuple(many_objs)

    warmed_code = get_code_str(
        c.aggregate(R.Max(c.naive(add_one, name_prefix="fn").call(c.this)))
    )
    if sys.version_info >= (3, 7):
        assert "__fn=__naive_values__" in warmed_code
    else:  # pragma: no cover
        assert "__fn=__naive_values__" not in warmed_code

    monkeypatch.setattr(_aggregations, "PY_VERSION", (3, 6))
    assert many_conv.execute([1]) == tuple(many_objs)
    py36_code = get_code_str(
        c.aggregate(R.Max(c.naive(add_one, name_prefix="fn").call(c.this)))
    )
    assert "__fn=__naive_values__" not in py36_code


def test_count_reducer_zero_init_slot():
    from convtools._reducers import CountReducer

    R = c.ReduceFuncs

    # Ordinary ungrouped and grouped Count() / Count(expr)
    for data in (
        [],
        [{"k": "a", "v": None}],
        [{"k": "a", "v": 1}, {"k": "a", "v": None}, {"k": "b", "v": 2}],
    ):
        assert c.aggregate(R.Count()).execute(data) == len(data)
        assert c.aggregate(R.Count(c.item("v"))).execute(data) == sum(
            1 for r in data if r["v"] is not None
        )
        assert c.aggregate(
            R.Count(c.item("v"), where=c.item("k") == "a")
        ).execute(data) == sum(
            1 for r in data if r["k"] == "a" and r["v"] is not None
        )

    rows = [
        {"k": "a", "v": None},
        {"k": "a", "v": None},
        {"k": "b", "v": 10},
        {"k": "b", "v": 20},
    ]
    assert c.group_by(c.item("k")).aggregate(
        (
            c.item("k"),
            R.Count(),
            R.Count(c.item("v")),
            R.Count(
                c.item("v"),
                where=c.and_(c.item("v").is_not(None), c.item("v") > 15),
            ),
            R.Sum(c.item("v")),
        )
    ).execute(rows) == [
        ("a", 2, 0, 0, 0),
        ("b", 2, 2, 1, 30),
    ]

    # Constant-folded Count operands (`None` and non-None literals)
    assert c.aggregate(R.Count(c.naive(None))).execute([1, 2, 3]) == 0
    assert c.aggregate(R.Count(c.naive(1))).execute([1, 2, 3]) == 3
    assert c.aggregate(R.Count(c.naive(1))).execute([]) == 0

    # Reducer-feeding pipe
    assert c.aggregate(c.item("v").pipe(R.Count(c.this))).execute(rows) == 2

    # Custom/typed defaults, explicit initial, subclasses, and instance
    # overrides stay off the direct-init shortcut and preserve exact values.
    for custom_default in (None, 0.0, False, 0):
        res = c.aggregate(R.Count(default=custom_default)).execute([])
        assert res == custom_default and type(res) is type(custom_default)
        grp_res = (
            c.group_by(c.item("k"))
            .aggregate(R.Count(c.item("v"), default=custom_default))
            .execute([{"k": "a", "v": None}])
        )
        assert grp_res == [custom_default] and type(grp_res[0]) is type(
            custom_default
        )

    default_calls = 0

    def make_default():
        nonlocal default_calls
        default_calls += 1
        return -1

    assert c.aggregate(R.Count(default=make_default)).execute([1]) == 1
    assert default_calls == 0
    assert c.aggregate(R.Count(default=make_default)).execute([]) == -1
    assert default_calls == 1

    assert c.aggregate(R.Count(initial=10)).execute([1, 2]) == 12
    assert c.aggregate(R.Count(initial=10)).execute([]) == 10

    class DoubleCount(CountReducer):
        prepare_first_lines = ("%(result)s = 2",)
        reduce_lines = ("%(result)s += 2",)

    assert c.aggregate(DoubleCount()).execute([1, 2, 3]) == 6

    inst_post = R.Count()
    inst_post.post_conversion = c.this + 10
    assert c.aggregate(inst_post).execute([1, 2]) == 12
    assert c.aggregate(inst_post).execute([]) == 0

    inst_first = R.Count()
    inst_first.prepare_first_lines = ("%(result)s = 5",)
    assert c.aggregate(inst_first).execute([1, 2]) == 6

    # Ordinary Count emits zero-init without per-row `is _none` branch.
    assert "is _none" not in get_code_str(c.aggregate(R.Count()))
    assert "is _none" not in get_code_str(
        c.group_by(c.item("k")).aggregate(R.Count())
    )
    assert "is _none" in get_code_str(c.aggregate(R.Count(default=None)))


def test_array_reducer_ungrouped_empty_list_init():
    from convtools._aggregations import ReduceManager
    from convtools._reducers import ArrayReducer

    R = c.ReduceFuncs

    # Empty, falsy 1-element ([None], [False], [0], [""]), and multi-element
    assert c.aggregate(R.Array(c.this)).execute([]) is None
    for single in (None, False, 0, ""):
        assert c.aggregate(R.Array(c.this)).execute([single]) == [single]
    assert c.aggregate(R.Array(c.this)).execute([1, 2, 3]) == [1, 2, 3]
    assert (
        c.aggregate(R.Array(c.this, where=c.this > 10)).execute([1, 2]) is None
    )

    # Multiple ungrouped Array reducers in one aggregate must never alias.
    a, b = c.aggregate((R.Array(c.item(0)), R.Array(c.item(1)))).execute(
        [(1, 10), (2, 20)]
    )
    assert a == [1, 2] and b == [10, 20] and a is not b
    a2, b2 = c.aggregate(
        (R.Array(c.item(0), default=list), R.Array(c.item(1), default=list))
    ).execute([])
    assert a2 == [] and b2 == [] and a2 is not b2

    # Callable default is strictly lazy (not called when >= 1 row accepted,
    # even if the accepted element is None or False).
    default_calls = 0

    def make_empty():
        nonlocal default_calls
        default_calls += 1
        return ["fallback"]

    conv_lazy = c.aggregate(
        R.Array(c.this, default=make_empty)
    ).gen_converter()
    assert conv_lazy([None]) == [None]
    assert conv_lazy([False]) == [False]
    assert default_calls == 0
    assert conv_lazy([]) == ["fallback"]
    assert default_calls == 1

    # Default referencing an outer label / input_arg
    assert c.this.add_label("outer_fallback").pipe(
        c.aggregate(
            R.Array(
                c.this,
                where=c.this > 10,
                default=c.label("outer_fallback"),
            )
        )
    ).execute([1, 2, 3]) == [1, 2, 3]

    # Single-use self-returning iterator: __iter__ called exactly once (guards
    # CPython 3.13+ ListComp double-__iter__ hazard).
    class Once:
        def __init__(self, items):
            self._it = iter(items)
            self.iter_calls = 0

        def __iter__(self):
            self.iter_calls += 1
            if self.iter_calls > 1:
                raise RuntimeError("iterated twice")
            return self

        def __next__(self):
            return next(self._it)

    once = Once([10, 20, 30])
    assert c.aggregate(R.Array(c.this)).execute(once) == [10, 20, 30]
    assert once.iter_calls == 1

    # Mixed multi-reducer ungrouped aggregate
    assert c.aggregate(
        (R.Array(c.this), R.Count(), R.Sum(c.this), R.Max(c.this))
    ).execute([3, 1, 2]) == ([3, 1, 2], 3, 6, 3)

    # Grouped Array must stay independent per group (never shared via copy).
    grouped_arrays = (
        c.group_by(c.item(0))
        .aggregate(R.Array(c.item(1)))
        .execute([("a", 1), ("b", 2), ("a", 3)])
    )
    assert grouped_arrays == [[1, 3], [2]]
    assert grouped_arrays[0] is not grouped_arrays[1]

    # Guard against accidental mutable seed in grouped ReduceManager
    mgr = ReduceManager("row", "agg_data", "_s", grouped=True)
    with pytest.raises(AssertionError, match="immutable seeds"):
        mgr.next_slot("[]")

    # Subclass, explicit initial, deprecated multi-expr, instance overrides,
    # label scopes, and cumulative rejection.
    class CustomArray(ArrayReducer):
        prepare_first_lines = ("%(result)s = ['first', %(value0)s]",)

    assert c.aggregate(CustomArray(c.this)).execute([1, 2]) == ["first", 1, 2]
    assert c.aggregate(R.Array(c.this, initial=list)).execute([1, 2]) == [1, 2]
    assert c.aggregate(R.Array(c.this, initial=list)).execute([]) == []

    with pytest.warns(DeprecationWarning, match="more than 1 expression"):
        arr_2 = R.Array(c.item(0), c.item(1))
    assert c.aggregate(arr_2).execute([(1, 2)]) == [1]

    inst_arr = R.Array(c.this)
    inst_arr.prepare_first_lines = ("%(result)s = ['inst', %(value0)s]",)
    assert c.aggregate(inst_arr).execute([1, 2]) == ["inst", 1, 2]

    inst_arr_render = R.Array(c.this)
    inst_arr_render._render_reduce_lines = lambda args, ctx: (
        f"{args['result']}.append({args['value0']} * 2)",
    )
    assert c.aggregate(inst_arr_render).execute([1, 2, 3]) == [1, 4, 6]

    with pytest.raises(
        c.ConversionException, match="cannot be used inside reducers"
    ):
        c.aggregate(
            R.Array(c.cumulative(c.this, c.this + c.PREV))
        ).gen_converter()

    # Piped Array direct-init default receives active piped scope.
    assert (
        c.aggregate(
            c.input_arg("x").pipe(
                R.Array(c.this, where=False, default=c.this + 1)
            )
        ).execute([1], x=9)
        == 10
    )
    assert c.group_by(c.item("a")).aggregate(
        c.item("a").pipe(R.Array(c.this, where=False, default=c.this))
    ).execute([{"a": 7}]) == [7]

    assert "is _none" not in get_code_str(c.aggregate(R.Array(c.this)))


def test_frequency_reducers_prebuilt_itemgetter_and_topk1():
    from convtools._reducers import TopReducer

    R = c.ReduceFuncs

    # Ties preserve first-encountered order; non-orderable keys and NaN keys
    # work without comparing or re-hashing keys.
    o1, o2, o3 = object(), object(), object()
    nan1, nan2 = float("nan"), float("nan")

    for data, expected_mode, expected_top1, expected_top2 in (
        (["b", "a", "b", "a", "c"], "b", ["b"], ["b", "a"]),
        ([o2, o1, o2, o1, o3], o2, [o2], [o2, o1]),
        ([1 + 2j, 3 + 4j, 3 + 4j], 3 + 4j, [3 + 4j], [3 + 4j, 1 + 2j]),
        ([1, "a", "a", 1], 1, [1], [1, "a"]),
        ([None, "x", None, "y", "y"], "y", ["y"], ["y", "x"]),
        ([None, None], None, None, None),
        ([], None, None, None),
    ):
        assert c.aggregate(R.Mode(c.this)).execute(data) == expected_mode
        assert c.aggregate(R.TopK(1, c.this)).execute(data) == expected_top1
        assert c.aggregate(R.TopK(2, c.this)).execute(data) == expected_top2

    # NaN key identity is preserved (first NaN wins tie)
    nan_mode = c.aggregate(R.Mode(c.this)).execute([nan1, nan2])
    nan_top1 = c.aggregate(R.TopK(1, c.this)).execute([nan1, nan2])
    assert nan_mode is nan1
    assert len(nan_top1) == 1 and nan_top1[0] is nan1

    # Custom default and where=
    assert (
        c.aggregate(
            R.TopK(1, c.this, where=c.this > 10, default="empty")
        ).execute([1, 2])
        == "empty"
    )
    assert (
        c.aggregate(
            R.Mode(c.this, where=c.this > 10, default="empty")
        ).execute([1, 2])
        == "empty"
    )

    # Many small groups in group_by
    small_groups = [(i % 20, v) for i in range(60) for v in ("x", "y", "y")]
    grouped_res = (
        c.group_by(c.item(0))
        .aggregate((c.item(0), R.Mode(c.item(1)), R.TopK(1, c.item(1))))
        .execute(small_groups)
    )
    assert grouped_res == [(i, "y", ["y"]) for i in range(20)]

    # Exact-int guard on TopK(1): bool, int subclass, and TopReducer subclass
    # stay on sorted(...)[:k] while returning the same result.
    class MyInt(int):
        pass

    class CustomTop(TopReducer):
        pass

    for reducer in (
        R.TopK(True, c.this),
        R.TopK(MyInt(1), c.this),
        CustomTop(1, c.this),
    ):
        assert c.aggregate(reducer).execute(["a", "b", "b"]) == ["b"]
        code_str = get_code_str(c.aggregate(reducer))
        assert "sorted(" in code_str
        assert "operator_itemgetter_1" in code_str
        assert "operator_itemgetter(1)" not in code_str

    # Codegen checks: prebuilt operator_itemgetter_1 & linear max for TopK(1)
    mode_code = get_code_str(c.aggregate(R.Mode(c.this)))
    assert "operator_itemgetter_1" in mode_code
    assert "operator_itemgetter(1)" not in mode_code

    top1_code = get_code_str(c.aggregate(R.TopK(1, c.this)))
    assert "operator_itemgetter_1" in top1_code
    assert "operator_itemgetter(1)" not in top1_code
    assert "max(" in top1_code and "sorted(" not in top1_code

    top2_code = get_code_str(c.aggregate(R.TopK(2, c.this)))
    assert "operator_itemgetter_1" in top2_code
    assert "sorted(" in top2_code

    # InputArg / signature shadowing checks
    assert c.aggregate((R.TopK(1, c.this), c.input_arg("max"))).execute(
        [1, 2, 2], max=99
    ) == ([2], 99)
    assert c.aggregate(R.TopK(1, c.this)).gen_converter(
        signature="data_, max"
    )([1, 2, 2], 99) == [2]
    assert c.aggregate(
        (R.Mode(c.this), c.input_arg("operator_itemgetter_1"))
    ).execute([1, 1], operator_itemgetter_1=7) == (1, 7)
    with pytest.raises(
        c.ConversionException, match="signature parameter shadows"
    ):
        c.aggregate(R.Mode(c.this)).gen_converter(
            signature="data_, operator_itemgetter_1"
        )


def test_piped_grouper_laziness_and_walrus_keys():
    import types

    # Piped Grouper preserves lazy per-group labels, short-circuiting,
    # filter/as_type/to_iter idempotence, and identity-clone forwarding.
    g_label = c.group_by(c.this).aggregate(c.this.add_label("k"))
    assert list(
        c.this.pipe(g_label).iter((c.this, c.label("k"))).execute([1, 2])
    ) == [(1, 1), (2, 2)]
    assert list(
        c.item("xs")
        .pipe(g_label)
        .iter((c.this, c.label("k")))
        .execute({"xs": [1, 2]})
    ) == [(1, 1), (2, 2)]
    assert list(
        c.this.pipe(g_label)
        .pipe(c.this.asc())
        .iter((c.this, c.label("k")))
        .execute([1, 2])
    ) == [(1, 1), (2, 2)]

    g_div = c.group_by(c.this).aggregate(c.naive(1) / c.this)
    assert list(
        c.this.pipe(g_div).take_while(c.this > 0.6).execute([1, 2, 0])
    ) == [1.0]
    assert c.this.pipe(g_label).as_type(set).execute([1, 2]) == {1, 2}
    assert c.this.pipe(g_label).as_type(list).execute([1, 2]) == [1, 2]
    assert c.this.pipe(g_label).filter(c.this > 1).execute([1, 2]) == [2]
    it = c.this.pipe(g_label).to_iter().to_iter().execute([1, 2])
    assert isinstance(it, types.GeneratorType) and list(it) == [1, 2]
    it_clone = (
        c.this.pipe(g_label)
        .pipe(c.this.asc())
        .to_iter()
        .to_iter()
        .execute([1, 2])
    )
    assert isinstance(it_clone, types.GeneratorType) and list(it_clone) == [
        1,
        2,
    ]

    # Labeled pipe output (label_output or g.add_label) stays a materialized
    # list rather than binding a one-shot generator.
    assert c.this.pipe(g_label, label_output="all").iter(
        (c.this, c.label("all"))
    ).as_type(list).execute([1, 2]) == [(1, [1, 2]), (2, [1, 2])]
    assert g_label.add_label("all").iter((c.this, c.label("all"))).as_type(
        list
    ).execute([1, 2]) == [(1, [1, 2]), (2, [1, 2])]

    # Walrus group_by key matches itself when target is unread elsewhere,
    # and rejects dependent reads (including inside nested lambdas).
    if sys.version_info >= (3, 8):
        walrus_key = c.inline_expr("(x := {})").pass_args(c.this)
        assert c.group_by(walrus_key).aggregate(walrus_key).execute(
            [1, 2, 1]
        ) == [1, 2]
        with pytest.raises(c.ConversionException):
            c.group_by(walrus_key).aggregate(
                (walrus_key, c.inline_expr("x"))
            ).gen_converter()
        with pytest.raises(c.ConversionException):
            c.group_by(walrus_key).aggregate(
                c.inline_expr("(lambda: ({}, x))()").pass_args(walrus_key)
            ).gen_converter()

    # Window First / FrameFirstRow short-circuit on the first matching frame row.
    seen = []

    def track(x):
        seen.append(x)
        return x

    res = (
        c.this.window(c.ReduceFuncs.First(c.call_func(track, c.this)))
        .over()
        .execute([10, 20, 30])
    )
    assert res == [10, 10, 10]
    assert seen == [10, 10, 10]


@pytest.mark.parametrize("grouped", [False, True])
def test_public_initial_binds_operands_once_per_row(grouped):
    R = c.ReduceFuncs
    aggregate = c.group_by(1).aggregate if grouped else c.aggregate

    for reducer_cls, initial, expected in (
        (R.Max, 0, 4),
        (R.Min, 10, 4),
        (R.SumOrNone, 0, 4),
    ):
        it = iter([4, 5, 6])
        res = aggregate(
            reducer_cls(c.call_func(next, c.this), initial=initial)
        ).execute([it])
        assert res == ([expected] if grouped else expected)
        assert list(it) == [5, 6]

        # Single-element iterator must not raise StopIteration.
        single = iter([4])
        res_single = aggregate(
            reducer_cls(c.call_func(next, c.this), initial=initial)
        ).execute([single])
        assert res_single == ([expected] if grouped else expected)

    # Max/Min bind before initial so mutating row in initial preserves operand.
    assert aggregate(
        R.Max(c.item("x"), initial=c.this.call_method("pop", "x"))
    ).execute([{"x": 4}]) == ([4] if grouped else 4)
    assert aggregate(
        R.Min(c.item("x"), initial=c.this.call_method("pop", "x"))
    ).execute([{"x": 4}]) == ([4] if grouped else 4)

    # Max/Min with None rows skip side-effecting initial (explicit default=).
    init_calls = []
    assert aggregate(
        R.Max(
            c.this,
            initial=c.call_func(lambda: init_calls.append(1) or 0),
            default=-1,
        )
    ).execute([None, None]) == ([-1] if grouped else -1)
    assert init_calls == []

    # SumOrNone evaluates initial before row-1 value (exception order).
    def boom():
        raise RuntimeError("init failed")

    val_calls = []
    with pytest.raises(RuntimeError, match="init failed"):
        aggregate(
            R.SumOrNone(
                c.call_func(lambda x: val_calls.append(x) or x, c.this),
                initial=c.call_func(boom),
                default=0,
            )
        ).execute([1])
    assert val_calls == []

    # Stable-local InputArg skips binding cleanly.
    assert aggregate(R.Max(c.input_arg("x"), initial=0)).execute(
        [1, 2], x=5
    ) == ([5] if grouped else 5)


def test_reducer_stable_local_binding_and_coverage_guards(monkeypatch):
    import warnings

    from convtools._base import BaseConversion
    from convtools._reducers import FirstReducer, SumOrNoneReducer

    R = c.ReduceFuncs
    monkeypatch.setattr(BaseConversion, "ctx_factory", dict)

    # Mutating global `g` during comparison/key/reverse/add must not corrupt
    # a single-row read even when inlined via `c.escaped_string("g").pipe(...)`.
    class MutateOnLt:
        def __init__(self, val, globals_dict, new_val):
            self.val = val
            self.globals_dict = globals_dict
            self.new_val = new_val

        def __gt__(self, other):
            self.globals_dict["g"] = self.new_val
            return self.val > (
                other.val if isinstance(other, MutateOnLt) else other
            )

        def __lt__(self, other):
            self.globals_dict["g"] = self.new_val
            return True

    fn_max = c.aggregate(
        R.Max(c.escaped_string("g").pipe(c.this), initial=0)
    ).gen_converter()
    fn_max.__globals__["g"] = MutateOnLt(2, fn_max.__globals__, 99)
    res_max = fn_max([1])
    assert isinstance(res_max, MutateOnLt) and res_max.val == 2

    fn_max_no_init = c.aggregate(
        R.Max(c.escaped_string("g").pipe(c.this))
    ).gen_converter()
    fn_max_no_init.__globals__["g"] = MutateOnLt(
        2, fn_max_no_init.__globals__, 99
    )
    res_no_init = fn_max_no_init([1, 2])
    assert isinstance(res_no_init, MutateOnLt) and res_no_init.val == 2

    def mutate_in_key(val):
        fn_arr.__globals__["g"] = 1
        return None

    fn_arr = c.aggregate(
        R.ArraySorted(
            c.escaped_string("g"),
            key=c.call_func(mutate_in_key, c.this),
            reverse=c.this == 7,
        )
    ).gen_converter()
    fn_arr.__globals__["g"] = 7
    assert fn_arr([1, 2]) == [7, 1]

    class MutatingKey:
        def __init__(self, globals_dict):
            self.globals_dict = globals_dict
            self.hashes = 0

        def __hash__(self):
            self.hashes += 1
            if self.hashes == 3:
                self.globals_dict["g"] = 99
            return 42

        def __eq__(self, other):
            return isinstance(other, MutatingKey)

    fn_dsum = c.aggregate(
        R.DictSumOrNone(c.input_arg("k"), c.escaped_string("g"))
    ).gen_converter()
    fn_dsum.__globals__["g"] = 3
    key_obj = MutatingKey(fn_dsum.__globals__)
    assert fn_dsum([1, 2], k=key_obj) == {key_obj: 6}

    # Subclass overriding prepare_first_lines disables inherited bind_operands,
    # exercising _none_check_code(..., negated=False) operator_is fallback
    # without SyntaxWarning.
    class CustomFirstSumOrNone(SumOrNoneReducer):
        prepare_first_lines = ("%(result)s = %(value0)s",)

    with warnings.catch_warnings():
        warnings.simplefilter("error", SyntaxWarning)
        assert (
            c.aggregate(CustomFirstSumOrNone(c.inline_expr("1"))).execute(
                [1, 2]
            )
            == 2
        )

    # Dynamic _render_reduce_lines returning () skips emitting a dangling else:.
    custom_first = FirstReducer(c.this)
    custom_first._render_reduce_lines = lambda args, ctx: ()
    assert c.aggregate(custom_first).execute([10, 20]) == 10


def test_reduce_and_custom_template_disable_pipe_inlining():
    from convtools._reducers import SumReducer

    # c.reduce(c.inline_expr(...), ...) protects piped operands from binder
    # shadowing and Python < 3.12 f-string quote collisions.
    assert c.aggregate(
        c.reduce(
            c.inline_expr("[{1} for int in [str]]"),
            c.item("x").pipe(int),
            initial=0,
        )
    ).execute([{"x": "03"}]) == [3]
    assert (
        c.aggregate(
            c.reduce(
                c.inline_expr("f'{{{1}}}'"),
                c.this.pipe(c.item("x")),
                initial="",
            )
        ).execute([{"x": 42}])
        == "42"
    )

    # Custom reducer subclass and instance template overrides also protect
    # piped operands from binder shadowing.
    class ShadowingSum(SumReducer):
        prepare_first_lines = reduce_lines = (
            "%(result)s = [%(value0)s for int in [str]]",
        )

    assert c.aggregate(ShadowingSum(c.item("x").pipe(int))).execute(
        [{"x": "03"}]
    ) == [3]

    inst_shadow = SumReducer(c.item("x").pipe(int))
    inst_shadow.prepare_first_lines = inst_shadow.reduce_lines = (
        "%(result)s = [%(value0)s for int in [str]]",
    )
    assert c.aggregate(inst_shadow).execute([{"x": "03"}]) == [3]

    # Dynamic custom reducer templates supplied via __getattr__ are also
    # isolated from operand pipe inlining.
    from convtools._reducers import SingleExpressionReducer

    class DynamicShadowing(SingleExpressionReducer):
        default = c.naive(0)
        internals_are_public = True
        works_with_not_none_only = (False,)

        def __getattr__(self, name):
            if name == "reduce_lines":
                return ("%(result)s = [%(value0)s for int in [str]]",)
            raise AttributeError(name)

    assert c.aggregate(
        DynamicShadowing(c.item("x").pipe(int), initial=0)
    ).execute([{"x": "03"}]) == [3]
