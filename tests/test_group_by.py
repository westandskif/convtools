from datetime import date
from types import GeneratorType

import pytest

from convtools import conversion as c
from convtools._base import LazyEscapedString, Namespace

from .utils import get_code_str


def test_group_by_with_attr_lookups():
    converter = (
        c.group_by(c.attr("original_payment", "source", default=None))
        .aggregate(
            (
                c.attr("original_payment", "source", default=None),
                c.ReduceFuncs.Max(c.attr("date_original")),
            )
        )
        .gen_converter()
    )

    class A:
        class original_payment:
            source = 1

        date_original = 100

    class B:
        date_original = 10

    assert converter([A, B]) == [(1, 100), (None, 10)]

    converter = (
        c.group_by(c.call_func(int, c.this).pipe((c.this, c.this)))
        .aggregate(
            (
                c.call_func(int, c.this).pipe((c.this, c.this)),
                c.ReduceFuncs.Count(),
            )
        )
        .gen_converter()
    )
    assert converter(["1", "2"]) == [((1, 1), 1), ((2, 2), 1)]


def test_manually_defined_reducers():
    data = [
        {"name": "John", "category": "Games", "debit": 10, "balance": 90},
        {"name": "John", "category": "Games", "debit": 200, "balance": -110},
        {"name": "John", "category": "Food", "debit": 30, "balance": -140},
        {"name": "John", "category": "Games", "debit": 300, "balance": 0},
        {"name": "Nick", "category": "Food", "debit": 7, "balance": 50},
        {"name": "Nick", "category": "Games", "debit": 18, "balance": 32},
        {"name": "Bill", "category": "Games", "debit": 18, "balance": 120},
    ]
    grouper_base = c.group_by(c.item("name")).aggregate(
        c.reduce(
            lambda a, b: a + b,
            c.item(c.input_arg("group_key")),
            initial=int,
            default=int,
            where=None,
        )
    )
    grouper = grouper_base.filter(c.this > 20).gen_converter(
        signature="data_, group_key='debit'"
    )
    assert grouper(data) == [540, 25]
    assert list(grouper(data, group_key="balance")) == [82, 120]

    grouper = grouper_base.filter((c.this > 20), cast=list).gen_converter(
        signature="data_, group_key='debit'", debug=False
    )
    assert grouper(data) == [540, 25]

    grouper = grouper_base.filter((c.this > 20), cast=set).gen_converter(
        signature="data_, group_key='debit'", debug=False
    )
    assert grouper(data, group_key="balance") == {82, 120}

    assert c.group_by(c.item("name")).aggregate(
        {
            "name": c.item("name"),
            "value": c.reduce(
                lambda a, b: max(a, b),
                c.item(c.input_arg("group_key")),
                initial=int,
                default=int,
                where=c.item(c.input_arg("group_key")) > 10,
            ),
        }
    ).execute(data, group_key="debit") == [
        {"name": "John", "value": 300},
        {"name": "Nick", "value": 18},
        {"name": "Bill", "value": 18},
    ]


def test_grouping():
    data = [
        {"name": "John", "category": "Games", "debit": 10, "balance": 90},
        {"name": "John", "category": "Games", "debit": 200, "balance": -110},
        {"name": "John", "category": "Food", "debit": 30, "balance": -140},
        {"name": "John", "category": "Games", "debit": 300, "balance": 0},
        {"name": "Nick", "category": "Food", "debit": 7, "balance": 50},
        {"name": "Nick", "category": "Games", "debit": 18, "balance": 32},
        {"name": "Bill", "category": "Games", "debit": 18, "balance": 120},
    ]
    result = (
        c.group_by(c.item("name"))
        .aggregate(
            (
                c.item("name"),
                c.item("name").call_method("lower"),
                c.call_func(str.lower, c.item("name")),
                c.reduce(
                    lambda a, b: a + b,
                    c.item("debit"),
                    initial=c.input_arg("arg1"),
                    unconditional_init=True,
                ),
                c.reduce(
                    c.inline_expr("{0} + {1}"),
                    c.item("debit"),
                    initial=lambda: 100,
                    unconditional_init=True,
                ),
                c.reduce(
                    max,
                    c.item("debit"),
                    initial=c.item("debit"),
                    default=c.input_arg("arg1"),
                    where=c.call_func(lambda x: x < 0, c.item("balance")),
                ),
                c.call_func(
                    lambda max_debit, n: max_debit * n,
                    c.reduce(
                        max,
                        c.item("debit"),
                        initial=c.item("debit"),
                        default=0,
                        where=c.call_func(lambda x: x < 0, c.item("balance")),
                    ),
                    1000,
                ),
                c.call_func(
                    lambda max_debit, n: max_debit * n,
                    c.reduce(
                        c.ReduceFuncs.Max,
                        c.item("debit"),
                        default=1000,
                        where=c.inline_expr("{0} > {1}").pass_args(
                            c.item("balance"),
                            c.input_arg("arg2"),
                        ),
                    ),
                    -1,
                ),
                c.reduce(c.ReduceFuncs.MaxRow, c.item("debit")).item(
                    "balance"
                ),
                c.reduce(c.ReduceFuncs.MinRow, c.item("debit")).item(
                    "balance"
                ),
            )
        )
        .sort(key=lambda t: t[0].lower(), reverse=True)
        .execute(data, arg1=100, arg2=0, debug=False)
    )

    # fmt: off
    assert result == [('Nick', 'nick', 'nick', 125, 125, 100, 0, -18, 32, 50),
                     ('John', 'john', 'john', 640, 640, 200, 200000, -10, 0, 90),
                     ('Bill', 'bill', 'bill', 118, 118, 100, 0, -18, 120, 120),]
    # fmt: on

    with pytest.raises(c.ConversionException):
        # there's a single group by field, while we use separate items
        # of this tuple in aggregate
        result = (
            c.group_by(c.item("name"))
            .aggregate(
                (
                    c.item("category"),
                    c.reduce(c.ReduceFuncs.Sum, c.item("debit")),
                )
            )
            .execute(data, debug=False)
        )

    aggregation = {
        c.call_func(
            tuple,
            c.ReduceFuncs.Array(c.item("name"), default=None),
        ): c.item("category").call_method("lower"),
        "count": c.ReduceFuncs.Count(),
        "max": c.ReduceFuncs.Max(c.item("debit")),
        "min": c.ReduceFuncs.Min(c.item("debit")),
        "count_distinct": c.ReduceFuncs.CountDistinct(c.item("name")),
        "array_agg_distinct": c.ReduceFuncs.ArrayDistinct(c.item("name")),
        "dict": c.ReduceFuncs.Dict(c.item("debit"), c.item("name")),
    }
    result = (
        c.group_by(c.item("category"))
        .aggregate(aggregation)
        .execute(data, debug=False)
    )
    result2 = (
        c.group_by(c.item("category"))
        .aggregate(c.dict(*aggregation.items()))
        .execute(data, debug=False)
    )
    # fmt: off
    assert result == result2 == [{'array_agg_distinct': ['John', 'Nick', 'Bill'],
          'count': 5,
          'count_distinct': 3,
          'dict': {10: 'John', 18: 'Bill', 200: 'John', 300: 'John'},
          'max': 300,
          'min': 10,
          ('John', 'John', 'John', 'Nick', 'Bill'): 'games'},
         {'array_agg_distinct': ['John', 'Nick'],
          'count': 2,
          'count_distinct': 2,
          'dict': {7: 'Nick', 30: 'John'},
          'max': 30,
          'min': 7,
          ('John', 'Nick'): 'food'}]
    # fmt: on
    result3 = (
        c.aggregate(c.ReduceFuncs.Sum(c.item("debit") + 0))
        .pipe(c.inline_expr("{0} + {1}").pass_args(c.this, c.this))
        .execute(data, debug=False)
    )
    assert result3 == 583 * 2

    by = c.item("name"), c.item("category")
    result4 = (
        c.group_by(*by)
        .aggregate(by + (c.ReduceFuncs.Sum(c.item("debit")),))
        .execute(data, debug=False)
    )
    # fmt: off
    assert result4 == [('John', 'Games', 510),
         ('John', 'Food', 30),
         ('Nick', 'Food', 7),
         ('Nick', 'Games', 18),
         ('Bill', 'Games', 18)]
    # fmt: on
    result5 = (
        c.group_by()
        .aggregate(c.ReduceFuncs.Sum(c.item("debit")))
        .execute(data, debug=False)
    )
    assert result5 == 583

    with pytest.raises(c.ConversionException):
        # there's a single group by field, while we use separate items
        # of this tuple in aggregate
        (
            c.group_by(by)
            .aggregate(by + (c.reduce(c.ReduceFuncs.Sum, c.item("debit")),))
            .execute(data, debug=False)
        )

    assert Namespace(
        c.aggregate(c.ReduceFuncs.Array(c.this.or_(LazyEscapedString("foo"))))
        + c.input_arg("tst"),
        {"foo": "tst"},
    ).execute(range(3), tst=[]) == [[], 1, 2]


# fmt: off
reducer_data1 = [
    {"name": "Bill", "debit": 100},
    {"name": "Bill", "debit": 50},
    {"name": "Nick", "debit": 1},
]
reducer_data2 = [
    {"name": "Bill", "debit": None},
    {"name": "Nick", "debit": 2},
]
reducer_data3 = [
    {"name": "Bill", "debit": 50},
    {"name": "Nick", "debit": 2},
    {"name": "Nick", "debit": 2},
]
reducer_data4 = [
    {"name": "Bill", "debit": 25},
    {"name": "Nick", "debit": 3},
]
@pytest.fixture
def reducers_in_out():
    return [
    dict(
        groupby=c.item("name"),
        reduce=c.reduce(lambda a, b: a + b, c.item("debit"), initial=0),
        data=reducer_data1,
        output=[('Bill', 150), ('Nick', 1)],
        raises=None,
    ),
    dict(
        groupby=c.item("name"),
        reduce=c.reduce(c.inline_expr("{} + {}"), c.item("debit"), initial=0),
        data=reducer_data1,
        output=[('Bill', 150), ('Nick', 1)],
        raises=None,
    ),
    dict(
        groupby=c.item("name"),
        reduce=c.ReduceFuncs.Sum(c.item("debit")),
        data=reducer_data1,
        output=[('Bill', 150), ('Nick', 1)],
        raises=None,
    ),
    dict(
        groupby=c.item("name"),
        reduce=c.ReduceFuncs.Sum(c.item("debit")),
        data=reducer_data1 + reducer_data2,
        output=[('Bill', 150), ('Nick', 3)],
        raises=None,
    ),
    dict(
        groupby=c.item("name"),
        reduce=c.ReduceFuncs.SumOrNone(c.item("debit")),
        data=reducer_data1 + reducer_data2,
        output=[('Bill', None), ('Nick', 3)],
        raises=None,
    ),
    dict(
        groupby=c.item("name"),
        reduce=c.ReduceFuncs.Max(c.item("debit")),
        data=reducer_data1,
        output=[('Bill', 100), ('Nick', 1)],
        raises=None,
    ),
    dict(
        groupby=c.item("name"),
        reduce=c.ReduceFuncs.Max(c.item("debit")),
        data=reducer_data1 + reducer_data2,
        output=[('Bill', 100), ('Nick', 2)],
        raises=None,
    ),
    dict(
        groupby=c.item("name"),
        reduce=c.ReduceFuncs.MaxRow(c.item("debit")),
        data=reducer_data1 + reducer_data2,
        output=[('Bill', {'debit': 100, 'name': 'Bill'}),
                 ('Nick', {'debit': 2, 'name': 'Nick'})],
        raises=None,
    ),
    dict(
        groupby=c.item("name"),
        reduce=c.ReduceFuncs.Min(c.item("debit")),
        data=reducer_data1,
        output=[('Bill', 50), ('Nick', 1)],
        raises=None,
    ),
    dict(
        groupby=c.item("name"),
        reduce=c.ReduceFuncs.Min(c.item("debit")),
        data=reducer_data1 + reducer_data2,
        output=[('Bill', 50), ('Nick', 1)],
        raises=None,
    ),
    dict(
        groupby=c.item("name"),
        reduce=c.ReduceFuncs.MinRow(c.item("debit")),
        data=reducer_data1 + reducer_data2,
        output=[('Bill', {'debit': 50, 'name': 'Bill'}),
                 ('Nick', {'debit': 1, 'name': 'Nick'})],
        raises=None,
    ),
    dict(
        groupby=c.item("name"),
        reduce=c.ReduceFuncs.Count(c.item("debit")),
        data=reducer_data1 + reducer_data2,
        output=[('Bill', 2), ('Nick', 2)],
        raises=None,
    ),
    dict(
        groupby=c.item("name"),
        reduce=c.ReduceFuncs.Count(c.item("debit"), where=c.item("debit").is_(None)),
        data=reducer_data1 + reducer_data2,
        output=[('Bill', 0), ('Nick', 0)],
        raises=None,
    ),
    dict(
        groupby=c.item("name"),
        reduce=c.ReduceFuncs.Count(where=c.item("debit").is_(None)),
        data=reducer_data1 + reducer_data2,
        output=[('Bill', 1), ('Nick', 0)],
        raises=None,
    ),
    dict(
        groupby=c.item("name"),
        reduce=c.ReduceFuncs.CountDistinct(c.item("debit")),
        data=reducer_data1 + reducer_data2 + reducer_data3 + reducer_data4,
        output=[('Bill', 3), ('Nick', 3)],
        raises=None,
    ),
    dict(
        groupby=c.item("name"),
        reduce=c.ReduceFuncs.First(c.item("debit")),
        data=reducer_data1 + reducer_data2,
        output=[('Bill', 100), ('Nick', 1)],
        raises=None,
    ),
    dict(
        groupby=c.item("name"),
        reduce=c.ReduceFuncs.Last(c.item("debit")),
        data=reducer_data1 + reducer_data2,
        output=[('Bill', None), ('Nick', 2)],
        raises=None,
    ),
    dict(
        groupby=c.item("name"),
        reduce=c.ReduceFuncs.FirstN(2, c.item("debit")),
        data=reducer_data1 + reducer_data2,
        output=[("Bill", [100, 50]), ("Nick", [1, 2])],
        raises=None,
    ),
    dict(
        groupby=c.item("name"),
        reduce=c.ReduceFuncs.FirstN(2, c.item("debit"), where=c.and_(c.item("debit").is_not(None), c.item("debit") < 100),),
        data=reducer_data1 + reducer_data2,
        output=[("Bill", [50]), ("Nick", [1, 2])],
        raises=None,
    ),
    dict(
        groupby=c.item("name"),
        reduce=c.ReduceFuncs.LastN(2, c.item("debit")),
        data=reducer_data1 + reducer_data2,
        output=[("Bill", [50, None]), ("Nick", [1, 2])],
        raises=None,
    ),
    dict(
        groupby=c.item("name"),
        reduce=c.ReduceFuncs.LastN(2, c.item("debit"), where=c.item("debit").is_not(None)),
        data=reducer_data1 + reducer_data2,
        output=[("Bill", [100, 50]), ("Nick", [1, 2])],
        raises=None,
    ),
    dict(
        groupby=c.item("name"),
        reduce=c.ReduceFuncs.Array(c.item("debit")),
        data=reducer_data1 + reducer_data2 + reducer_data3,
        output=[('Bill', [100, 50, None, 50]), ('Nick', [1, 2, 2, 2])],
        raises=None,
    ),
    dict(
        groupby=c.item("name"),
        reduce=c.ReduceFuncs.ArrayDistinct(c.item("debit")),
        data=reducer_data1 + reducer_data2 + reducer_data3,
        output=[('Bill', [100, 50, None]), ('Nick', [1, 2])],
        raises=None,
    ),
    dict(
        groupby=True,
        reduce=c.ReduceFuncs.Dict(c.item("name"), c.item("debit")),
        data=reducer_data1 + reducer_data2 + reducer_data3,
        output=[(True, {'Bill': 50, 'Nick': 2})],
        raises=None,
    ),
    dict(
        groupby=True,
        reduce=c.ReduceFuncs.DictArray(c.item("name"), c.item("debit")),
        data=reducer_data1 + reducer_data2 + reducer_data3,
        output=[(True, {'Bill': [100, 50, None, 50], 'Nick': [1, 2, 2, 2]})],
        raises=None,
    ),
    dict(
        groupby=True,
        reduce=c.ReduceFuncs.DictArrayDistinct(c.item("name"), c.item("debit")),
        data=reducer_data1 + reducer_data2 + reducer_data3,
        output=[(True, {'Bill': [100, 50, None], 'Nick': [1, 2]})],
        raises=None,
    ),
    dict(
        groupby=True,
        reduce=c.ReduceFuncs.DictSum(c.item("name"), c.item("debit")),
        data=reducer_data1 + reducer_data2 + reducer_data3,
        output=[(True, {'Bill': 200, 'Nick': 7})],
        raises=None,
    ),
    dict(
        groupby=True,
        reduce=c.ReduceFuncs.DictSumOrNone(c.item("name"), c.item("debit")),
        data=reducer_data1 + reducer_data2 + reducer_data3,
        output=[(True, {'Bill': None, 'Nick': 7})],
        raises=None,
    ),
    dict(
        groupby=True,
        reduce=c.ReduceFuncs.DictMax(c.item("name"), c.item("debit")),
        data=reducer_data1 + reducer_data2 + reducer_data3,
        output=[(True, {'Bill': 100, 'Nick': 2})],
        raises=None,
    ),
    dict(
        groupby=True,
        reduce=c.ReduceFuncs.DictMin(c.item("name"), c.item("debit")),
        data=reducer_data1 + reducer_data2 + reducer_data3,
        output=[(True, {'Bill': 50, 'Nick': 1})],
        raises=None,
    ),
    dict(
        groupby=True,
        reduce=c.ReduceFuncs.DictCount(c.item("name")),
        data=reducer_data1 + reducer_data2 + reducer_data3,
        output=[(True, {'Bill': 4, 'Nick': 4})],
        raises=None,
    ),
    dict(
        groupby=True,
        reduce=c.ReduceFuncs.DictCount(c.item("name"), c.item("debit")),
        data=reducer_data1 + reducer_data2 + reducer_data3,
        output=[(True, {'Bill': 3, 'Nick': 4})],
        raises=None,
    ),
    dict(
        groupby=True,
        reduce=c.ReduceFuncs.DictCountDistinct(c.item("name"), c.item("debit")),
        data=reducer_data1 + reducer_data2 + reducer_data3 + reducer_data4,
        output=[(True, {'Bill': 3, 'Nick': 3})],
        raises=None,
        debug=False,
    ),
    dict(
        groupby=True,
        reduce=c.ReduceFuncs.DictFirst(c.item("name"), c.item("debit")),
        data=reducer_data1 + reducer_data2 + reducer_data3,
        output=[(True, {'Bill': 100, 'Nick': 1})],
        raises=None,
    ),
    dict(
        groupby=True,
        reduce=c.ReduceFuncs.DictLast(c.item("name"), c.item("debit")),
        data=reducer_data1 + reducer_data2 + reducer_data3 + reducer_data4,
        output=[(True, {'Bill': 25, 'Nick': 3})],
        raises=None,
    ),
    dict(
        groupby=True,
        reduce=c.ReduceFuncs.DictFirstN(2, c.item("name"), c.item("debit")),
        data=reducer_data1 + reducer_data2 + reducer_data3,
        output=[(True, {'Bill': [100, 50], 'Nick': [1, 2]})],
        raises=None,
    ),
    dict(
        groupby=True,
        reduce=c.ReduceFuncs.DictFirstN(2, c.item("name"), c.item("debit"), where=c.item("debit").is_not(None)),
        data=reducer_data1 + reducer_data2 + reducer_data3,
        output=[(True, {'Bill': [100, 50], 'Nick': [1, 2]})],
        raises=None,
    ),
    dict(
        groupby=True,
        reduce=c.ReduceFuncs.DictLastN(2, c.item("name"), c.item("debit")),
        data=reducer_data1 + reducer_data2 + reducer_data3,
        output=[(True, {'Bill': [None, 50], 'Nick': [2, 2]})],
        raises=None,
    ),
    dict(
        groupby=True,
        reduce=c.ReduceFuncs.DictLastN(2, c.item("name"), c.item("debit"), where=c.item("debit").is_not(None)),
        data=reducer_data1 + reducer_data2 + reducer_data3,
        output=[(True, {'Bill': [50, 50], 'Nick': [2, 2]})],
        raises=None,
    ),

]
# fmt: on
def test_reducers(reducers_in_out):
    for config in reducers_in_out:
        converter = (
            c.group_by(config["groupby"])
            .aggregate((config["groupby"], config["reduce"]))
            .gen_converter(debug=config.get("debug", True))
        )

        if config["raises"]:
            with pytest.raises(config["raises"]):
                converter(config["data"])
        else:
            data = converter(config["data"])
            assert data == config["output"]


def test_base_reducer():
    assert c.aggregate(
        (
            c.reduce(lambda a, b: a + b, c.this, initial=0),
            c.reduce(c.naive(lambda a, b: a + b), c.this, initial=int),
            c.reduce(
                c.inline_expr("{0} + {1}"),
                c.this,
                initial=c.inline_expr("int()"),
                default=0,
            ),
            c.reduce(
                c.inline_expr("{0} + {1}"),
                c.this,
                initial=c(int),
                default=0,
            ),
            c.reduce(
                c.inline_expr("{0} + {1}"),
                c.this,
                initial=int,
                default=0,
            ),
        )
    ).filter(c.this > 5).as_type(list).gen_converter(debug=False)(
        [1, 2, 3]
    ) == [
        6,
        6,
        6,
        6,
        6,
    ]

    with pytest.raises(ValueError):
        c.aggregate(
            c.ReduceFuncs.Sum(c.reduce(c.ReduceFuncs.Count))
        ).gen_converter()
    with pytest.raises(ValueError):
        c.aggregate(
            c.ReduceFuncs.Sum(c.ReduceFuncs.Count() + 1)
        ).gen_converter()
    with pytest.raises(ValueError):
        c.aggregate(
            (c.ReduceFuncs.Count() + 2).pipe(c.ReduceFuncs.Sum(c.this) + 1)
        ).gen_converter()

    conv = c.aggregate(
        c.ReduceFuncs.DictArray(c.item(0), c.item(1))
    ).gen_converter(debug=False)
    data = [
        ("a", 1),
        ("a", 2),
        ("b", 3),
    ]
    result = {"a": [1, 2], "b": [3]}
    assert conv(data) == result
    assert conv([]) is None

    conv2 = c.aggregate(
        {"key": c.ReduceFuncs.DictArray(c.item(0), c.item(1))}
    ).gen_converter(debug=False)
    assert conv2([]) == {"key": None}
    assert conv2(data) == {"key": result}

    def two():
        return 2

    assert (
        c.aggregate(c.ReduceFuncs.Sum(c.this * c.naive(two).call())).execute(
            range(4)
        )
        == 12
    )


def test_piped_group_by():
    input_data = [
        {"a": 5, "b": "foo", "amount": 1},
        {"a": 10, "b": "bar", "amount": 2},
        {"a": 10, "b": "bar", "amount": 3},
    ]
    assert c.group_by(c.item("a"), c.item("b")).aggregate(
        {
            "a": c.item("a"),
            "b": c.item("b"),
            "amount": c.ReduceFuncs.Sum(c.item("amount")),
        }
    ).pipe(
        c.group_by(c.item("b")).aggregate(
            {
                "b": c.item("b"),
                "set_a": c.ReduceFuncs.ArrayDistinct(c.item("a")),
                "min_amount": c.ReduceFuncs.Min(c.item("amount")),
            }
        )
    ).execute(
        input_data, debug=False
    ) == [
        {"b": "foo", "set_a": [5], "min_amount": 1},
        {"b": "bar", "set_a": [10], "min_amount": 5},
    ]


def test_group_by_with_pipes():
    # fmt: off
    input_data = [
        {"name": "John", "started_at": date(2020, 1, 1), "stopped_at": None, "product": "A"},
        {"name": "John", "started_at": date(2020, 1, 1), "stopped_at": date(2020, 1, 2), "product": "B"},
        {"name": "John", "started_at": date(2020, 1, 1), "stopped_at": None, "product": "C"},
        {"name": "Nick", "started_at": date(2020, 1, 1), "stopped_at": None, "product": "D"},
        {"name": "Nick", "started_at": date(2020, 2, 1), "stopped_at": None, "product": "D"},
        {"name": "Nick", "started_at": date(2020, 2, 1), "stopped_at": None, "product": "E"},
    ]
    # fmt: on
    output = (
        c.group_by(
            c.item("name"),
            c.item("started_at"),
        )
        .aggregate(
            {
                "name": c.item("name"),
                "started_at": c.item("started_at"),
                "products": c.ReduceFuncs.ArrayDistinct(
                    c.if_(
                        c.item("stopped_at").is_(None),
                        c.item("product"),
                        None,
                    ),
                )
                .pipe(c.filter(c.this))
                .pipe(
                    c.call_func(sorted, c.this).pipe(
                        c(", ").call_method("join", c.this)
                    )
                )
                .pipe(c.this),
            }
        )
        .execute(input_data)
    )
    # fmt: off
    assert output == [
        {'name': 'John', 'products': 'A, C', 'started_at': date(2020, 1, 1)},
        {'name': 'Nick', 'products': 'D', 'started_at': date(2020, 1, 1)},
        {'name': 'Nick', 'products': 'D, E', 'started_at': date(2020, 2, 1)}]
    # fmt: on

    reducer = c.ReduceFuncs.Array(c.this, default=list)
    output = (
        c.group_by(
            c.this["name"],
            c.this["started_at"],
        )
        .aggregate(
            {
                "name": c.this["name"],
                "started_at": c.this["started_at"],
                "products": c.this["product"].pipe(reducer)[:3],
            }
        )
        .execute(input_data)
    )
    assert output == [
        {
            "name": "John",
            "products": ["A", "B", "C"],
            "started_at": date(2020, 1, 1),
        },
        {
            "name": "Nick",
            "products": ["D"],
            "started_at": date(2020, 1, 1),
        },
        {
            "name": "Nick",
            "products": ["D", "E"],
            "started_at": date(2020, 2, 1),
        },
    ]


def test_group_by_with_double_ended_pipes():
    input_data = [
        {"value": 1},
        {"value": 2},
    ]
    # fmt: off
    conv = c.aggregate(
        c.item("value")
        .pipe(c.ReduceFuncs.Sum(c.this))
        .pipe(c.this * 2)
    ).gen_converter()
    # fmt: on
    result = conv(input_data)
    assert result == 6

    input_data = [
        {"k": "A", "v": 1},
        {"k": "A", "v": 2},
    ]
    reducer = c.ReduceFuncs.Sum(c.item("v"))
    conv = (
        c.group_by(c.item("k"))
        .aggregate(
            {
                "v1": c.input_arg("test").pipe(reducer),
                "v2": reducer,
            }
        )
        .gen_converter()
    )
    assert conv(input_data, test={"v": 7}) == [{"v1": 14, "v2": 3}]


def test_simple_label():
    conv1 = (
        c.tuple(c.item(2).add_label("a"), c.this)
        .pipe(c.item(1).pipe(c.list_comp((c.this, c.label("a")))))
        .gen_converter(debug=False)
    )
    assert conv1([1, 2, 3, 4]) == [(1, 3), (2, 3), (3, 3), (4, 3)]

    conv2 = (
        c.tuple(c.item(1).add_label("a"), c.this)
        .pipe(
            c.item(1),
            label_input={"aa": c.item(0), "bb": c.item(0)},
            label_output="collection1",
        )
        .pipe(
            c.label("collection1").pipe(
                c.aggregate(
                    c.ReduceFuncs.Sum(
                        c.this
                        + c.label("a")
                        + c.label("aa")
                        + c.input_arg("x")
                        + c.label("collection1").item(0),
                    )
                )
            ),
            label_output="b",
        )
        .pipe(c.this + c.label("b"))
        .gen_converter()
    )
    assert conv2([1, 2, 3, 4], x=10) == 140

    conv3 = (
        c.tuple(c.item("default").add_label("default"), c.this)
        .pipe(c.item(1).pipe(c.item("abc", default=c.label("default"))))
        .gen_converter(debug=False)
    )
    assert conv3({"default": 1}) == 1

    with pytest.raises(c.ConversionException):
        c.this.pipe(c.this, label_input=1)


def test_aggregate_func():
    input_data = [
        {"a": 5, "b": "foo"},
        {"a": 10, "b": "bar"},
        {"a": 10, "b": "bar"},
    ]

    conv = c.aggregate(
        {
            "a": c.ReduceFuncs.Array(c.item("a")),
            "a_sum": c.ReduceFuncs.Array(c.item("a")).pipe(
                c.aggregate(c.ReduceFuncs.Sum(c.this))
            ),
            "ab_sum": c.ReduceFuncs.Sum(c.item("a")) + c.ReduceFuncs.Count(),
            "b": c.ReduceFuncs.ArrayDistinct(c.item("b")),
            "b_max_a": c.ReduceFuncs.MaxRow(c.item("a")).item(
                "b", default=None
            ),
        }
    ).gen_converter(debug=False)

    assert conv(input_data) == {
        "a": [5, 10, 10],
        "a_sum": 25,
        "ab_sum": 28,
        "b": ["foo", "bar"],
        "b_max_a": "bar",
    }


def test_group_by_delegate():
    converter = (
        c.group_by(c.item("a"))
        .aggregate({"a": c.item("a"), "b": c.ReduceFuncs.Sum(c.item("b"))})
        .iter(c.item("b"))
        .as_type(set)
        .gen_converter()
    )
    assert converter(
        [
            {"a": 1, "b": 0},
            {"a": 1, "b": 3},
            {"a": 2, "b": 0},
            {"a": 2, "b": 3},
            {"a": 3, "b": 1},
            {"a": 3, "b": 3},
        ]
    ) == {3, 4}
    converter = (
        c.group_by(c.item("a"))
        .aggregate({"a": c.item("a"), "b": c.ReduceFuncs.Sum(c.item("b"))})
        .iter_mut(c.Mut.set_item("c", c.item("a") + c.item("b")))
        .gen_converter()
    )
    assert list(converter([{"a": 1, "b": 0}, {"a": 1, "b": 3}])) == [
        {"a": 1, "b": 3, "c": 4},
    ]

    with c.OptionsCtx() as options:
        options.debug = True
        converter = c.aggregate(
            {
                "a": c.ReduceFuncs.Sum(c.item(1)),
                "b": c.ReduceFuncs.Sum(c.item(0)),
                "c": c.ReduceFuncs.Sum(c.item(1), where=c.item(1) > 1),
                "d": c.ReduceFuncs.Sum(c.item(0), where=c.item(1) > 1),
                "e": c.ReduceFuncs.Sum(c.item(1), where=c.item(1) > 2),
            }
        ).gen_converter()
        assert converter(zip(range(10), range(100, 110))) == {
            "a": 1045,
            "b": 45,
            "c": 1045,
            "d": 45,
            "e": 1045,
        }

        converter = c.aggregate(
            c.ReduceFuncs.SumOrNone(c.this)
        ).gen_converter()
        assert converter(range(10)) == 45

    result = (
        c.group_by(c.item(0))
        .aggregate(c.ReduceFuncs.Sum(c.item(1)))
        .to_iter()
        .execute([(1, 1), (1, 2), (3, 4)])
    )
    assert isinstance(result, GeneratorType) and list(result) == [3, 4]


def test_group_by_with_labels():
    converter = (
        c.this.pipe(c.this, label_input={"label_d": c.item(0, "b")})
        .pipe(
            c.group_by(c.item("a"))
            .aggregate(
                {
                    "a": c.item("a"),
                    "sum": c.ReduceFuncs.Sum(c.item("b")),
                }
            )
            .iter_mut(
                c.Mut.set_item("c", c.input_arg("input_c")),
                c.Mut.set_item("d", c.label("label_d")),
            )
            .as_type(list)
        )
        .gen_converter(debug=True)
    )
    assert converter(
        [
            {"a": 1, "b": 0},
            {"a": 1, "b": 1},
            {"a": 1, "b": 2},
        ],
        input_c=7,
    ) == [{"a": 1, "sum": 3, "c": 7, "d": 0}]


def test_group_by_none_counts():
    converter = c.aggregate(c.ReduceFuncs.Count()).gen_converter()
    assert converter((1,) * 10) == 10
    assert converter((None,) * 10) == 10

    converter = c.aggregate(c.ReduceFuncs.Count(c.this)).gen_converter()
    assert converter((1,) * 10) == 10
    assert converter((None,) * 10) == 0

    converter = c.aggregate(c.ReduceFuncs.DictCount(c.this)).gen_converter()
    assert converter((1,) * 10) == {1: 10}
    assert converter((None,) * 10) == {None: 10}
    converter = c.aggregate(
        c.ReduceFuncs.DictCount(c.this, c.this)
    ).gen_converter()
    assert converter((1,) * 10) == {1: 10}
    assert converter((None,) * 10) is None


def test_group_by_reducers_reuse():
    converter = (
        c.group_by(c.item("a"))
        .aggregate(
            {
                "a": c.item("a"),
                "number": c.ReduceFuncs.Count(),
                "sum": c.ReduceFuncs.Sum(c.item("b")),
                "avg": c.ReduceFuncs.Average(c.item("b")).pipe(round, 1),
                "min": c.ReduceFuncs.Min(c.item("b")),
                "c_avg": c.ReduceFuncs.Average(
                    c.item("c"), where=c("c").in_(c.this)
                ).pipe(round, 1),
                "c_squared_avg": c.ReduceFuncs.Average(
                    c.item("c") * c.item("c"), where=c("c").in_(c.this)
                ).pipe(round, 1),
                "c_squared_max": c.ReduceFuncs.Max(
                    c.item("c") * c.item("c"), where=c("c").in_(c.this)
                ),
            }
        )
        .gen_converter(debug=False)
    )
    data = [
        {"a": 1, "b": 2, "c": 3},
        {"a": 1, "b": 3, "c": 5},
        {"a": 1, "b": 4, "c": 7},
        {"a": 2, "b": 5, "c": 9},
        {"a": 2, "b": 6, "c": 11},
        {"a": 2, "b": 7, "c": 13},
        {"a": 3, "b": 8, "c": 15},
        {"a": 3, "b": 9, "c": 17},
        {"a": 3, "b": 10, "c": 19},
    ]
    result = converter(data)
    assert result == [
        {
            "a": 1,
            "number": 3,
            "sum": 9,
            "avg": 3.0,
            "min": 2,
            "c_avg": 5.0,
            "c_squared_avg": 27.7,
            "c_squared_max": 49,
        },
        {
            "a": 2,
            "number": 3,
            "sum": 18,
            "avg": 6.0,
            "min": 5,
            "c_avg": 11.0,
            "c_squared_avg": 123.7,
            "c_squared_max": 169,
        },
        {
            "a": 3,
            "number": 3,
            "sum": 27,
            "avg": 9.0,
            "min": 8,
            "c_avg": 17.0,
            "c_squared_avg": 291.7,
            "c_squared_max": 361,
        },
    ]

    converter = (
        c.group_by(c.item("x"))
        .aggregate(
            {
                "x": c.item("x"),
                "y": c.ReduceFuncs.Sum(c.item("obj", "y")),
                "z": c.ReduceFuncs.Sum(c.item("obj", "z")),
            }
        )
        .gen_converter(debug=False)
    )
    assert converter(
        [
            {"x": 1, "obj": {"y": 2, "z": 3}},
            {"x": 1, "obj": {"y": 3, "z": 4}},
            {"x": 2, "obj": {"y": 10, "z": 20}},
        ]
    ) == [{"x": 1, "y": 5, "z": 7}, {"x": 2, "y": 10, "z": 20}]


def test_aggregate_reducers_reuse():
    converter = c.aggregate(
        {
            "number": c.ReduceFuncs.Count(),
            "sum": c.ReduceFuncs.Sum(c.item("b")),
            "count": c.ReduceFuncs.Count(c.item("b")),
            "avg": c.ReduceFuncs.Average(c.item("b")).pipe(round, 1),
            "min": c.ReduceFuncs.Min(c.item("b")),
            "max": c.ReduceFuncs.Max(c.item("b")),
            "c_avg": c.ReduceFuncs.Average(
                c.item("c"), where=c("c").in_(c.this)
            ).pipe(round, 1),
            "c_squared_avg": c.ReduceFuncs.Average(
                c.item("c") * c.item("c"), where=c("c").in_(c.this)
            ).pipe(round, 1),
            "c_squared_max": c.ReduceFuncs.Max(
                c.item("c") * c.item("c"), where=c("c").in_(c.this)
            ),
        }
    ).gen_converter(debug=False)

    data = [
        {"a": 1, "b": 2, "c": 3},
        {"a": 1, "b": 3, "c": 5},
        {"a": 1, "b": 4, "c": 7},
        {"a": 2, "b": 5, "c": 9},
        {"a": 2, "b": 6, "c": 11},
        {"a": 2, "b": 7, "c": 13},
        {"a": 3, "b": 8, "c": 15},
        {"a": 3, "b": 9, "c": 17},
        {"a": 3, "b": 10, "c": 19},
    ]
    result = converter(data)
    assert result == {
        "number": 9,
        "sum": 54,
        "count": 9,
        "avg": 6.0,
        "min": 2,
        "max": 10,
        "c_avg": 11.0,
        "c_squared_avg": 147.7,
        "c_squared_max": 361,
    }

    converter = c.aggregate(
        {
            "a": c.ReduceFuncs.Sum(c.item(0, "data", "a").pipe(abs)),
            "b": c.ReduceFuncs.Sum(
                c.item(0, "data", "b") + c.item(0, "data", "c", "d")
            ),
            "c": c.ReduceFuncs.Sum(c.item(0, "data", "c").item("d")),
            "e": c.ReduceFuncs.Sum(
                c.item(0, "data", "e"), where=c("e").in_(c.item(0, "data"))
            ),
            "ee": c.ReduceFuncs.Sum(
                c.item(0, "data", "e") * c.item(0, "data", "e"),
                where=c("e").in_(c.item(0, "data")),
            ),
        }
    ).gen_converter(debug=False)
    assert converter(
        [
            [{"data": {"a": -2, "b": 1, "c": {"d": 3}}}],
            [{"data": {"a": -5, "b": 4, "c": {"d": 6}, "e": 3}}],
        ]
    ) == {"a": 7, "b": 14, "c": 9, "e": 3, "ee": 9}

    calls = []

    def track(x):
        calls.append(x)
        return x

    shared_77 = (
        c.item("a").and_(c.item("a", "b") + 1).and_(c.call_func(track, 77))
    )
    converter = c.aggregate(
        [
            c.ReduceFuncs.Array(c.item("a").and_(c.item("a", "b"))),
            c.ReduceFuncs.Array(c.item("a").and_(c.item("a", "b").and_(7))),
            c.ReduceFuncs.Array(shared_77),
            c.ReduceFuncs.Max(shared_77),
        ]
    ).gen_converter(debug=False)

    data = [
        {"a": 0},
        {"a": {"b": -1}},
        {"a": {"b": 0}},
    ]
    result = converter(data)
    assert result == [[0, -1, 0], [0, 7, 0], [0, 0, 77], 77]
    # Array and Max do not share across sibling reducers, while Max evaluates
    # its operand once per row.
    assert calls == [77, 77]

    converter = c.aggregate(
        [
            c.ReduceFuncs.Array(c.if_(c.item("a"), c.item("a", "b"), 7)),
            c.ReduceFuncs.Array(c.if_(c.item("a"), c.item("a", "b"), 17)),
        ]
    ).gen_converter(debug=False)
    result = converter(data)
    assert result == [[7, -1, 0], [17, -1, 0]]

    f = c.aggregate(c.ReduceFuncs.Average(c.this)).gen_converter()
    assert f([None, 1, 2, 3, 4]) == 2.5
    f = c.aggregate(
        c.ReduceFuncs.Average(c.this, c.this.or_(0))
    ).gen_converter()
    assert f([None, 1, 2, 3, 4]) == 3.0


def test_aggregate_ifexp_guards_not_merged():
    result = c.aggregate(
        {
            "z": c.ReduceFuncs.Min(
                c.if_(c.item("a").is_(None), None, c.item("a").item("b"))
            ),
            "m": c.ReduceFuncs.Min(
                c.if_(c.item("a").is_(None), -1, c.item("a").item("b"))
            ),
        }
    ).execute([{"a": None}, {"a": {"b": 5}}])
    assert result == {"z": 5, "m": -1}


def test_group_by_and_aggregate_lambda_cse_scope():
    R = c.ReduceFuncs
    key = c.inline_expr("lambda x: x['a'] + x['a']")
    data = [{"k": 1, "xs": [{"a": 1}]}]

    group_by_conv = c.group_by(c.item("k")).aggregate(
        {
            "s": R.Sum(c.call_func(sum, c.call_func(map, key, c.item("xs")))),
            "n": R.Count(),
        }
    )
    group_by_converter = group_by_conv.gen_converter(debug=True)
    assert group_by_converter(data) == [{"s": 2, "n": 1}]

    aggregate_conv = c.aggregate(
        {
            "s": R.Sum(c.call_func(sum, c.call_func(map, key, c.item("xs")))),
            "n": R.Count(),
        }
    )
    aggregate_converter = aggregate_conv.gen_converter(debug=True)
    assert aggregate_converter(data) == {"s": 2, "n": 1}


def test_aggregate_single_reducer_reduction():
    converter = c.aggregate(c.ReduceFuncs.Sum(c.this)).gen_converter()
    result = converter(range(10))
    assert result == 45
    converter = c.aggregate(
        c.ReduceFuncs.Sum(c.this, where=c.this > 1)
    ).gen_converter()
    result = converter(range(10))
    assert result == 44

    assert c.aggregate(c.ReduceFuncs.Sum(c.this)).execute([]) == 0
    assert c.aggregate(c.ReduceFuncs.Sum(c.this, default=-1)).execute([]) == -1

    assert c.aggregate(c.ReduceFuncs.DictLast(c.this % 2, c.this)).execute(
        range(10)
    ) == {0: 8, 1: 9}
    assert c.aggregate(
        c.ReduceFuncs.DictLast(c.this % 2, c.this, where=c.this < 7)
    ).execute(range(10)) == {0: 6, 1: 5}
    assert (
        c.aggregate(c.ReduceFuncs.DictLast(c.this % 2, c.this)).execute([])
        is None
    )
    assert (
        c.aggregate(
            c.ReduceFuncs.DictLast(c.this % 2, c.this, default=-1)
        ).execute([])
        == -1
    )


@pytest.mark.parametrize(
    "make_sum, wrap_sum",
    [
        (c.ReduceFuncs.Sum, lambda s: s),
        (c.ReduceFuncs.SumOrNone, lambda s: s),
        (c.ReduceFuncs.DictSum, lambda s: {"k": s}),
        (c.ReduceFuncs.DictSumOrNone, lambda s: {"k": s}),
    ],
)
def test_sum_family_does_not_mutate_shared_values(make_sum, wrap_sum):
    to_list = c.call_func(lambda x: [x], c.this)
    if make_sum in (c.ReduceFuncs.DictSum, c.ReduceFuncs.DictSumOrNone):
        sum_conv = make_sum("k", to_list)
    else:
        sum_conv = make_sum(to_list)
    spec = {"sum": sum_conv, "array": c.ReduceFuncs.Array(to_list)}
    expected = {
        "sum": wrap_sum([1, 2, 3]),
        "array": [[1], [2], [3]],
    }
    assert c.aggregate(spec).execute([1, 2, 3]) == expected
    assert c.group_by(0).aggregate(spec).execute([1, 2, 3]) == [expected]

    data = [[1], [2], [3]]
    snapshot = [row[:] for row in data]
    if make_sum in (c.ReduceFuncs.DictSum, c.ReduceFuncs.DictSumOrNone):
        sum_this = make_sum("k", c.this)
    else:
        sum_this = make_sum(c.this)
    c.aggregate(
        {"sum": sum_this, "array": c.ReduceFuncs.Array(c.this)}
    ).execute(data)
    assert data == snapshot


def test_reducer_default_evaluated_like_output_expression():
    R = c.ReduceFuncs
    assert c.group_by(c.item(0)).aggregate(
        R.Max(c.item(1), where=c.item(1) > 10, default=c.item(0))
    ).execute([(1, 2)]) == [1]
    assert c.group_by(c.item(0), c.item(1)).aggregate(
        R.Max(c.item(2), where=c.item(2) > 10, default=c.item(1))
    ).execute([(1, 2, 3)]) == [2]

    with pytest.raises(c.ConversionException):
        c.aggregate(R.Max(c.this, default=c.this)).gen_converter()
    with pytest.raises(c.ConversionException):
        c.aggregate(R.Array(c.this, default=c.this)).gen_converter()

    assert (
        c.aggregate(R.Max(c.this, default=c.input_arg("d").item(0))).execute(
            [], d=[5]
        )
        == 5
    )
    assert c.aggregate(R.Max(c.this, default=list)).execute([]) == []
    assert (
        c.this.pipe(
            c.item("rows").pipe(
                c.aggregate(R.Max(c.this, default=c.label("d")))
            ),
            label_input={"d": c.item("d")},
        ).execute({"rows": [], "d": 99})
        == 99
    )

    from convtools._base import Dispatcher

    if_multiple_default = c.if_multiple((c.input_arg("flag"), 1), else_=2)
    item_default = c.input_arg("d").item(
        "k", default=c.input_arg("fb").item("k")
    )
    for reducer in (
        R.Max(c.this, default=if_multiple_default),
        R.Array(c.this, default=if_multiple_default),
        R.DictLast(c.this, c.this, default=if_multiple_default),
    ):
        conv = c.aggregate(reducer).gen_converter()
        assert conv([], flag=True) == 1
        assert conv([], flag=False) == 2

    for reducer in (
        R.Max(c.this, default=item_default),
        R.Array(c.this, default=item_default),
        R.DictLast(c.this, c.this, default=item_default),
    ):
        conv = c.aggregate(reducer).gen_converter()
        assert conv([], d={"k": 10}, fb={"k": 20}) == 10
        assert conv([], d={}, fb={"k": 20}) == 20

    assert R.MaxRow(1).ignores_input() is False
    assert R.MinRow(1).ignores_input() is False

    # Reducers nested inside standalone helper functions fail at compile time
    for invalid_agg in (
        c.aggregate(c.if_multiple((R.Count() > 1, True), else_=False)),
        c.aggregate(c.list(c.optional(R.Count()))),
        c.aggregate(Dispatcher(c.naive(1), {1: R.Count()})),
        c.aggregate(R.First(c.this).item("a", default=R.Count())),
    ):
        with pytest.raises(c.ConversionException):
            invalid_agg.gen_converter()

    code_str = get_code_str(
        c.aggregate(R.Max(c.this, default=-1)).gen_converter()
    )
    assert "is _none" in code_str


def test_variance_and_stddev():
    import statistics
    from math import isclose

    data = [2.0, 4.0, 4.0, 4.0, 5.0, 5.0, 7.0, 9.0]
    expected_var = statistics.variance(data)
    expected_std = statistics.stdev(data)
    expected_pvar = statistics.pvariance(data)
    expected_pstd = statistics.pstdev(data)

    # Simple aggregate - Variance
    f = c.aggregate(c.ReduceFuncs.Variance(c.this)).gen_converter()
    assert isclose(f(data), expected_var)

    # Simple aggregate - StdDev
    f = c.aggregate(c.ReduceFuncs.StdDev(c.this)).gen_converter()
    assert isclose(f(data), expected_std)

    # Simple aggregate - PopulationVariance
    f = c.aggregate(c.ReduceFuncs.PopulationVariance(c.this)).gen_converter()
    assert isclose(f(data), expected_pvar)

    # Simple aggregate - PopulationStdDev
    f = c.aggregate(c.ReduceFuncs.PopulationStdDev(c.this)).gen_converter()
    assert isclose(f(data), expected_pstd)

    # Edge cases: None for n<2 (sample variance/stddev)
    assert (
        c.aggregate(c.ReduceFuncs.Variance(c.this)).gen_converter()([5.0])
        is None
    )
    assert (
        c.aggregate(c.ReduceFuncs.StdDev(c.this)).gen_converter()([5.0])
        is None
    )
    # Edge cases: None for empty
    assert (
        c.aggregate(c.ReduceFuncs.Variance(c.this)).gen_converter()([]) is None
    )
    assert (
        c.aggregate(c.ReduceFuncs.StdDev(c.this)).gen_converter()([]) is None
    )

    # PopulationVariance: 0 for single value
    assert (
        c.aggregate(c.ReduceFuncs.PopulationVariance(c.this)).gen_converter()(
            [5.0]
        )
        == 0.0
    )
    # PopulationStdDev: 0 for single value
    assert (
        c.aggregate(c.ReduceFuncs.PopulationStdDev(c.this)).gen_converter()(
            [5.0]
        )
        == 0.0
    )

    # Group-by
    data = [
        {"g": "a", "v": 1},
        {"g": "a", "v": 2},
        {"g": "a", "v": 3},
        {"g": "b", "v": 10},
        {"g": "b", "v": 20},
    ]
    f = (
        c.group_by(c.item("g"))
        .aggregate(
            {
                "g": c.item("g"),
                "var": c.ReduceFuncs.Variance(c.item("v")),
            }
        )
        .gen_converter()
    )
    result = {r["g"]: r["var"] for r in f(data)}
    assert isclose(result["a"], 1.0)  # var([1,2,3]) = 1.0
    assert isclose(result["b"], 50.0)  # var([10,20]) = 50.0

    # Test with `where` filter
    data_with_filter = [1.0, 2.0, 3.0, 100.0, 4.0, 5.0]
    f = c.aggregate(
        c.ReduceFuncs.Variance(c.this, where=c.this < 50)
    ).gen_converter()
    expected = statistics.variance([1.0, 2.0, 3.0, 4.0, 5.0])
    assert isclose(f(data_with_filter), expected)


def test_covariance_and_correlation():
    from math import isclose

    x = [1.0, 2.0, 3.0, 4.0, 5.0]
    y = [2.0, 4.0, 6.0, 8.0, 10.0]  # y = 2x, perfect correlation
    data = [{"x": xi, "y": yi} for xi, yi in zip(x, y)]

    # Covariance
    f = c.aggregate(
        c.ReduceFuncs.Covariance(c.item("x"), c.item("y"))
    ).gen_converter()
    # cov(x, 2x) = 2 * var(x) = 2 * 2.5 = 5.0
    assert isclose(f(data), 5.0)

    # Correlation
    f = c.aggregate(
        c.ReduceFuncs.Correlation(c.item("x"), c.item("y"))
    ).gen_converter()
    assert isclose(f(data), 1.0)  # perfect positive correlation

    # Negative correlation
    y_neg = [10.0, 8.0, 6.0, 4.0, 2.0]
    data_neg = [{"x": xi, "y": yi} for xi, yi in zip(x, y_neg)]
    assert isclose(f(data_neg), -1.0)  # perfect negative correlation

    # Edge cases: None for n<2
    assert (
        c.aggregate(
            c.ReduceFuncs.Covariance(c.item("x"), c.item("y"))
        ).gen_converter()([{"x": 1, "y": 2}])
        is None
    )
    assert (
        c.aggregate(
            c.ReduceFuncs.Correlation(c.item("x"), c.item("y"))
        ).gen_converter()([{"x": 1, "y": 2}])
        is None
    )

    # Edge cases: None for empty
    assert (
        c.aggregate(
            c.ReduceFuncs.Covariance(c.item("x"), c.item("y"))
        ).gen_converter()([])
        is None
    )
    assert (
        c.aggregate(
            c.ReduceFuncs.Correlation(c.item("x"), c.item("y"))
        ).gen_converter()([])
        is None
    )

    # Correlation undefined when one variable is constant
    const_data = [{"x": 1, "y": 5}, {"x": 2, "y": 5}, {"x": 3, "y": 5}]
    assert (
        c.aggregate(
            c.ReduceFuncs.Correlation(c.item("x"), c.item("y"))
        ).gen_converter()(const_data)
        is None
    )

    # Group-by with covariance
    data = [
        {"g": "a", "x": 1, "y": 2},
        {"g": "a", "x": 2, "y": 4},
        {"g": "a", "x": 3, "y": 6},
        {"g": "b", "x": 1, "y": 10},
        {"g": "b", "x": 2, "y": 8},
    ]
    f = (
        c.group_by(c.item("g"))
        .aggregate(
            {
                "g": c.item("g"),
                "corr": c.ReduceFuncs.Correlation(c.item("x"), c.item("y")),
            }
        )
        .gen_converter()
    )
    result = {r["g"]: r["corr"] for r in f(data)}
    assert isclose(result["a"], 1.0)  # perfect positive for group a
    assert isclose(result["b"], -1.0)  # perfect negative for group b

    # Test with `where` filter
    data_with_outlier = [
        {"x": 1, "y": 2},
        {"x": 2, "y": 4},
        {"x": 3, "y": 6},
        {"x": 100, "y": 100},  # outlier that should be filtered
    ]
    f = c.aggregate(
        c.ReduceFuncs.Correlation(
            c.item("x"), c.item("y"), where=c.item("x") < 50
        )
    ).gen_converter()
    assert isclose(f(data_with_outlier), 1.0)


def test_variance_and_stddev_with_decimal():
    from decimal import Decimal

    data = [
        Decimal("2"),
        Decimal("4"),
        Decimal("4"),
        Decimal("4"),
        Decimal("5"),
        Decimal("5"),
        Decimal("7"),
        Decimal("9"),
    ]

    # Variance with Decimal
    f = c.aggregate(c.ReduceFuncs.Variance(c.this)).gen_converter()
    result = f(data)
    assert isinstance(result, Decimal)
    # Expected sample variance: 4.571428571428571...
    assert abs(result - Decimal("32") / Decimal("7")) < Decimal("0.0000000001")

    # StdDev with Decimal
    f = c.aggregate(c.ReduceFuncs.StdDev(c.this)).gen_converter()
    result = f(data)
    assert isinstance(result, Decimal)
    expected_std = (Decimal("32") / Decimal("7")).sqrt()
    assert abs(result - expected_std) < Decimal("0.0000000001")

    # PopulationVariance with Decimal
    f = c.aggregate(c.ReduceFuncs.PopulationVariance(c.this)).gen_converter()
    result = f(data)
    assert isinstance(result, Decimal)
    assert abs(result - Decimal("4")) < Decimal("0.0000000001")

    # PopulationStdDev with Decimal
    f = c.aggregate(c.ReduceFuncs.PopulationStdDev(c.this)).gen_converter()
    result = f(data)
    assert isinstance(result, Decimal)
    assert abs(result - Decimal("2")) < Decimal("0.0000000001")


def test_covariance_and_correlation_with_decimal():
    from decimal import Decimal

    x = [Decimal("1"), Decimal("2"), Decimal("3"), Decimal("4"), Decimal("5")]
    y = [
        Decimal("2"),
        Decimal("4"),
        Decimal("6"),
        Decimal("8"),
        Decimal("10"),
    ]  # y = 2x
    data = [{"x": xi, "y": yi} for xi, yi in zip(x, y)]

    # Covariance with Decimal
    f = c.aggregate(
        c.ReduceFuncs.Covariance(c.item("x"), c.item("y"))
    ).gen_converter()
    result = f(data)
    assert isinstance(result, Decimal)
    # cov(x, 2x) = 2 * var(x) = 2 * 2.5 = 5.0
    assert result == Decimal("5")

    # Correlation with Decimal
    f = c.aggregate(
        c.ReduceFuncs.Correlation(c.item("x"), c.item("y"))
    ).gen_converter()
    result = f(data)
    assert isinstance(result, Decimal)
    assert abs(result - Decimal("1")) < Decimal("0.0000000001")

    # Negative correlation with Decimal
    y_neg = [
        Decimal("10"),
        Decimal("8"),
        Decimal("6"),
        Decimal("4"),
        Decimal("2"),
    ]
    data_neg = [{"x": xi, "y": yi} for xi, yi in zip(x, y_neg)]
    result = f(data_neg)
    assert isinstance(result, Decimal)
    assert abs(result - Decimal("-1")) < Decimal("0.0000000001")


def test_welford_large_offsets():
    from decimal import Decimal
    from math import isclose

    corr_f = c.aggregate(
        c.ReduceFuncs.Correlation(c.item(0), c.item(1))
    ).gen_converter()
    cov_f = c.aggregate(
        c.ReduceFuncs.Covariance(c.item(0), c.item(1))
    ).gen_converter()
    var_f = c.aggregate(c.ReduceFuncs.Variance(c.this)).gen_converter()
    pvar_f = c.aggregate(
        c.ReduceFuncs.PopulationVariance(c.this)
    ).gen_converter()
    std_f = c.aggregate(c.ReduceFuncs.StdDev(c.this)).gen_converter()
    pstd_f = c.aggregate(
        c.ReduceFuncs.PopulationStdDev(c.this)
    ).gen_converter()

    # Reproducer: large offset 2**52 (both column orders and negative slope)
    assert corr_f([(0, 2**52), (1, 2**52 + 1)]) == 1.0
    assert corr_f([(2**52, 0), (2**52 + 1, 1)]) == 1.0
    assert corr_f([(0, 2**52 + 1), (1, 2**52)]) == -1.0
    assert cov_f([(0, 2**52), (1, 2**52 + 1)]) == 0.5
    assert cov_f([(2**52, 0), (2**52 + 1, 1)]) == 0.5

    # Large-offset int (2**52, 2**53, 2**100)
    for base in (2**52, 2**53, 2**100):
        vals = [base, base + 1]
        assert var_f(vals) == 0.5
        assert pvar_f(vals) == 0.25
        assert isclose(std_f(vals), 0.5**0.5)
        assert pstd_f(vals) == 0.5
    assert corr_f([(0, 2**100), (1, 2**100 + 1), (2, 2**100 + 2)]) == 1.0
    assert cov_f([(0, 2**100), (1, 2**100 + 1), (2, 2**100 + 2)]) == 1.0

    # Large-offset float where midpoint (1e15 + 0.0625) rounds to 1e15
    f_vals = [1e15, 1e15 + 0.125]
    assert var_f(f_vals) == 0.125**2 / 2
    assert pvar_f(f_vals) == 0.125**2 / 4
    assert isclose(std_f(f_vals), (0.125**2 / 2) ** 0.5)
    assert pstd_f(f_vals) == 0.0625
    assert cov_f([(0.0, 1e15), (0.125, 1e15 + 0.125)]) == 0.125**2 / 2
    assert cov_f([(1e15, 0.0), (1e15 + 0.125, 0.125)]) == 0.125**2 / 2
    assert corr_f([(0.0, 1e15), (0.125, 1e15 + 0.125)]) == 1.0
    assert corr_f([(1e15, 0.0), (1e15 + 0.125, 0.125)]) == 1.0

    # Large-offset Decimal
    dec_base = Decimal(10**30)
    dec_next = Decimal(10**30 + 1)
    assert var_f([dec_base, dec_next]) == Decimal("0.5")
    assert pvar_f([dec_base, dec_next]) == Decimal("0.25")
    dec_std = std_f([dec_base, dec_next])
    dec_pstd = pstd_f([dec_base, dec_next])
    assert isinstance(dec_std, Decimal) and dec_std == Decimal("0.5").sqrt()
    assert isinstance(dec_pstd, Decimal) and dec_pstd == Decimal("0.5")
    assert cov_f([(Decimal(0), dec_base), (Decimal(1), dec_next)]) == Decimal(
        "0.5"
    )
    dec_r = corr_f([(Decimal(0), dec_base), (Decimal(1), dec_next)])
    assert isinstance(dec_r, Decimal) and dec_r == Decimal(1)


def test_correlation_bounds_and_swap_symmetry():
    from decimal import Decimal
    from math import isclose

    corr_f = c.aggregate(
        c.ReduceFuncs.Correlation(c.item(0), c.item(1))
    ).gen_converter()
    cov_f = c.aggregate(
        c.ReduceFuncs.Covariance(c.item(0), c.item(1))
    ).gen_converter()

    # Swap symmetry within floating-point precision
    for pairs in (
        [(1.0, 3.0), (2.3, 7.1), (4.7, 2.9), (8.1, 15.3), (0.3, -4.2)],
        [(0, 10), (3, 1), (7, 4), (2, 9)],
        [(0.0, 0.0), (1.0, -1.0), (3.0, -3.0)],
    ):
        swapped = [(y, x) for x, y in pairs]
        assert isclose(cov_f(pairs), cov_f(swapped), rel_tol=1e-14)
        assert isclose(corr_f(pairs), corr_f(swapped), rel_tol=1e-14)

    dec_pairs = [
        (Decimal("1.1"), Decimal("3.7")),
        (Decimal("2.9"), Decimal("0.4")),
        (Decimal("5.3"), Decimal("8.2")),
    ]
    dec_swapped = [(y, x) for x, y in dec_pairs]
    assert abs(cov_f(dec_pairs) - cov_f(dec_swapped)) < Decimal("1e-25")
    assert abs(corr_f(dec_pairs) - corr_f(dec_swapped)) < Decimal("1e-25")

    # Clamping finite correlation within [-1, 1] for both float and Decimal
    collinear_f = [(i * 0.1, i * 0.9 + 1.0) for i in range(1, 30)]
    assert corr_f(collinear_f) == 1.0
    assert corr_f([(x, -y) for x, y in collinear_f]) == -1.0

    collinear_d = [
        (Decimal(i), Decimal(i) * Decimal(4) / Decimal(3))
        for i in range(1, 10)
    ]
    res_pos_d = corr_f(collinear_d)
    res_neg_d = corr_f([(x, -y) for x, y in collinear_d])
    assert isinstance(res_pos_d, Decimal) and res_pos_d == Decimal(1)
    assert isinstance(res_neg_d, Decimal) and res_neg_d == Decimal(-1)


@pytest.mark.parametrize(
    "pairs,expected",
    [
        ([(0.0, 0.0), (1.8e-81, 1.8e-81)], 1.0),
        ([(0.0, 0.0), (2e-81, 2e-81)], 1.0),
        ([(0.0, 0.0), (1.8e-81, 3.6e-81)], 1.0),
        ([(0.0, 0.0), (3e-162, 3e-162)], 1.0),
        ([(0.0, 0.0), (1e100, 1e100)], 1.0),
        ([(0.0, 0.0), (1e100, 2e100)], 1.0),
        ([(0.0, 0.0), (1e-100, 1e-100)], 1.0),
        ([(0.0, 0.0), (1e-100, 2e-100)], 1.0),
        ([(0.0, 0.0), (1.5e154, 1.5e154)], 1.0),
    ],
)
def test_correlation_extreme_float_scales(pairs, expected):
    from math import isclose

    corr_f = c.aggregate(
        c.ReduceFuncs.Correlation(c.item(0), c.item(1))
    ).gen_converter()
    assert isclose(corr_f(pairs), expected, rel_tol=1e-14)


def test_correlation_subnormal_decimal_fraction_and_nan():
    import decimal
    from decimal import Decimal
    from fractions import Fraction
    from math import isclose, isnan

    corr_f = c.aggregate(
        c.ReduceFuncs.Correlation(c.item(0), c.item(1))
    ).gen_converter()
    cov_f = c.aggregate(
        c.ReduceFuncs.Covariance(c.item(0), c.item(1))
    ).gen_converter()
    var_f = c.aggregate(c.ReduceFuncs.Variance(c.this)).gen_converter()

    # Subnormal moments (equal and unequal) and near-overflow covariance
    assert cov_f([(0.0, 0.0), (3e-162, 3e-162)]) > 0.0
    assert cov_f([(0.0, 0.0), (1.5e154, 1.5e154)]) == 1.1250000000000002e308
    sub_a = 2.0**-537
    sub_pairs = [
        (sub_a, sub_a),
        (-sub_a, -sub_a),
        (0.0, 2 * sub_a),
        (0.0, -2 * sub_a),
    ]
    assert isclose(corr_f(sub_pairs), 5.0**-0.5, rel_tol=1e-14)
    assert isclose(
        corr_f([(y, x) for x, y in sub_pairs]), 5.0**-0.5, rel_tol=1e-14
    )

    # Tight Decimal context (Python 3.8+ compatible localcontext mutation)
    with decimal.localcontext() as ctx:
        ctx.Emax = 99
        ctx.Emin = -99
        for pairs in (
            [(Decimal(0), Decimal(0)), (Decimal("1e30"), Decimal("1e30"))],
            [(Decimal(0), Decimal(0)), (Decimal("1e-30"), Decimal("1e-30"))],
            [(Decimal(0), Decimal(0)), (Decimal("1e30"), Decimal("2e30"))],
            [(Decimal(0), Decimal(0)), (Decimal("1e-30"), Decimal("2e-30"))],
        ):
            r = corr_f(pairs)
            assert isinstance(r, Decimal) and r == Decimal(1)

    # Fraction inputs across normal, huge, tiny, and negative-slope scales
    assert var_f([Fraction(2**52), Fraction(2**52 + 1)]) == Fraction(1, 2)
    assert cov_f(
        [(Fraction(0), Fraction(2**52)), (Fraction(1), Fraction(2**52 + 1))]
    ) == Fraction(1, 2)
    for pairs, expected in (
        (
            [
                (Fraction(0), Fraction(2**52)),
                (Fraction(1), Fraction(2**52 + 1)),
            ],
            1.0,
        ),
        (
            [
                (Fraction(-(10**154)), Fraction(-(10**154))),
                (Fraction(0), Fraction(0)),
                (Fraction(10**154), Fraction(10**154)),
            ],
            1.0,
        ),
        (
            [
                (Fraction(0), Fraction(0)),
                (Fraction(1, 10**200), Fraction(1, 10**200)),
            ],
            1.0,
        ),
        (
            [(Fraction(0), Fraction(1)), (Fraction(1), Fraction(0))],
            -1.0,
        ),
    ):
        assert corr_f(pairs) == expected

    # Mixed (Fraction, float) columns use the float path symmetrically
    for pairs in (
        [(Fraction(0), 0.0), (Fraction(2**300), 2.0**300)],
        [(Fraction(0), 0.0), (Fraction(10), 1.5e154)],
        [(Fraction(0), 0.0), (Fraction(1, 2**300), 2.0**-300)],
    ):
        assert isclose(corr_f(pairs), 1.0, rel_tol=1e-14)
        assert isclose(corr_f([(y, x) for x, y in pairs]), 1.0, rel_tol=1e-14)
    mixed_sub = [(Fraction(0), 0.0), (Fraction(1), 3e-162)]
    assert isclose(
        corr_f(mixed_sub),
        corr_f([(y, x) for x, y in mixed_sub]),
        rel_tol=1e-14,
    )

    # NaN propagation without clamping or Decimal InvalidOperation
    assert isnan(corr_f([(1.0, float("nan")), (2.0, 3.0)]))
    assert isnan(corr_f([(float("nan"), 1.0), (3.0, 2.0)]))
    dec_nan = corr_f([(Decimal(1), Decimal("NaN")), (Decimal(2), Decimal(3))])
    assert isinstance(dec_nan, Decimal) and dec_nan.is_nan()
    dec_nan_swap = corr_f(
        [(Decimal("NaN"), Decimal(1)), (Decimal(3), Decimal(2))]
    )
    assert isinstance(dec_nan_swap, Decimal) and dec_nan_swap.is_nan()


def test_median_and_percentile_with_decimal():
    from decimal import Decimal

    data = [
        Decimal("1"),
        Decimal("2"),
        Decimal("3"),
        Decimal("4"),
        Decimal("5"),
    ]

    # Median with Decimal
    f = c.aggregate(c.ReduceFuncs.Median(c.this)).gen_converter()
    result = f(data)
    assert isinstance(result, Decimal)
    assert result == Decimal("3")

    # Percentile (linear interpolation) with Decimal
    f = c.aggregate(c.ReduceFuncs.Percentile(25, c.this)).gen_converter()
    result = f(data)
    assert isinstance(result, Decimal)
    assert result == Decimal("2")

    # Percentile 75 with Decimal
    f = c.aggregate(c.ReduceFuncs.Percentile(75, c.this)).gen_converter()
    result = f(data)
    assert isinstance(result, Decimal)
    assert result == Decimal("4")

    # Percentile with midpoint interpolation
    data_even = [Decimal("1"), Decimal("2"), Decimal("3"), Decimal("4")]
    f = c.aggregate(
        c.ReduceFuncs.Percentile(50, c.this, interpolation="midpoint")
    ).gen_converter()
    result = f(data_even)
    assert isinstance(result, Decimal)
    assert result == Decimal("2.5")


@pytest.mark.parametrize(
    "value", [c.this, c.this.as_type(int), c.call_func(lambda x: x, c.this)]
)
def test_grouped_and_ungrouped_reducers_agree(value):
    R = c.ReduceFuncs
    key = c.this % 2
    spec = (
        R.Sum(value),
        R.SumOrNone(value),
        R.Max(value),
        R.MaxRow(value),
        R.Min(value),
        R.MinRow(value),
        R.DictSum(key, value),
        R.DictSumOrNone(key, value),
        R.DictMax(key, value),
        R.DictMin(key, value),
        R.DictCountDistinct(key, value),
    )
    expected = (
        15,
        15,
        5,
        5,
        0,
        0,
        {0: 6, 1: 9},
        {0: 6, 1: 9},
        {0: 4, 1: 5},
        {0: 0, 1: 1},
        {0: 3, 1: 3},
    )
    assert c.aggregate(spec).execute(range(6)) == expected
    assert c.group_by(1).aggregate(spec).execute(range(6)) == [expected]


def test_two_pass_stats_cancellation_overflow_types_and_fraction_corr():
    import decimal
    import sys
    from decimal import Decimal, InvalidOperation
    from fractions import Fraction
    from math import isclose, isnan

    cov_f = c.aggregate(
        c.ReduceFuncs.Covariance(c.item(0), c.item(1))
    ).gen_converter()
    corr_f = c.aggregate(
        c.ReduceFuncs.Correlation(c.item(0), c.item(1))
    ).gen_converter()
    var_f = c.aggregate(c.ReduceFuncs.Variance(c.this)).gen_converter()
    pvar_f = c.aggregate(
        c.ReduceFuncs.PopulationVariance(c.this)
    ).gen_converter()

    # Opposite-sign float cancellation (matches NumPy / statistics.covariance)
    # and permutation invariance across row orders.
    cancel_pairs = [(1e16, 0.0), (-1e16, 0.0), (1.0, 1.0)]
    assert isclose(cov_f(cancel_pairs), 2.0 / 9.0, rel_tol=1e-12)
    assert cov_f(list(reversed(cancel_pairs))) == cov_f(cancel_pairs)

    # Extreme finite float scale (both column orders, no overflow / NaN)
    assert isclose(
        cov_f([(1e308, 0.0), (0.0, 0.0), (-1e308, 1e-308)]),
        -0.5,
        rel_tol=1e-12,
    )
    assert isclose(
        cov_f([(0.0, 1e308), (0.0, 0.0), (1e-308, -1e308)]),
        -0.5,
        rel_tol=1e-12,
    )
    assert isclose(
        cov_f([(1e308, 0.0), (-1e308, 1e-308)]),
        -1.0,
        rel_tol=1e-12,
    )
    assert isclose(
        corr_f([(0.0, 0.0), (1e308, 1.5e308)]),
        1.0,
        rel_tol=1e-12,
    )
    assert var_f([1e308, 1e308]) == 0.0
    assert var_f([sys.float_info.max] * 3) == 0.0
    # Large-scale orthogonal covariance stays exact (0.0) and permutation-invariant
    for big in (1e154, 1e200):
        ortho = [(big, big), (-big, -big), (big, -big), (-big, big)]
        assert cov_f(ortho) == 0.0
        assert cov_f([ortho[0], ortho[2], ortho[1], ortho[3]]) == 0.0
    assert isclose(
        cov_f(
            list(zip([1.0, 3.0, 1e17, -1e17, 0.0], [0.0, 0.0, 0.0, 0.0, 1.0]))
        ),
        -0.28,
        rel_tol=1e-12,
    )

    # Huge integer cancellation, offsets, and cross-scale mixed int/float
    assert cov_f(list(zip([0, 10**100, -(10**100), 1], [0, 0, 0, 1]))) == 0.25
    assert isclose(
        cov_f(list(zip([1, 10**100, -(10**100), 1], [0, 0, 0, 1]))),
        1.0 / 6.0,
        rel_tol=1e-12,
    )
    assert var_f([10**400, 10**400 + 1, 10**400 + 2]) == 1.0
    assert corr_f([(0, 0), (10**400, 2 * 10**400)]) == 1.0
    assert isclose(cov_f([(0, 0.0), (10**400, 1e-300)]), 5e99, rel_tol=1e-12)
    assert cov_f([(0, 0.0), (2, 5e-324)]) == 5e-324
    mixed_cancel = [
        (3, 1.1e19),
        (4, -1e19),
        (-7, -1e18),
        (1, 2.0),
        (-1, -2.0),
    ]
    assert isclose(cov_f(mixed_cancel), 1.0, rel_tol=1e-12)
    assert isclose(
        cov_f([(y, x) for x, y in mixed_cancel]), 1.0, rel_tol=1e-12
    )

    # Decimal obeys active decimal.localcontext() (with CGL compensation),
    # handles constant >prec-digit values, huge exponents, NaN/Inf, and tight
    # exponent bounds on mixed (int, Decimal).
    n = 10**30 + 1
    assert var_f([n, Decimal(n + 1), Decimal(n + 2)]) == Decimal(1)
    assert var_f([Decimal(n), Decimal(n + 1), Decimal(n + 2)]) == Decimal(1)
    b = 10**60 + 10**30
    with decimal.localcontext() as ctx:
        ctx.prec = 70
        assert var_f([Decimal(b + i) for i in range(3)]) == Decimal(1)
    long_dec = Decimal("1.123456789123456789123456789123456789123456")
    assert var_f([long_dec, long_dec]) == Decimal(0)
    assert corr_f([(long_dec, Decimal(1)), (long_dec, Decimal(2))]) is None
    assert corr_f([(Decimal(1), long_dec), (Decimal(2), long_dec)]) is None
    assert cov_f([(1, Decimal(1)), (2, Decimal(2))]) == Decimal("0.5")
    assert cov_f([(Decimal(1), 1), (Decimal(2), 2)]) == Decimal("0.5")
    assert corr_f([(1, Decimal(1)), (2, Decimal(2))]) == Decimal(1)
    assert corr_f([(Decimal(0), Decimal(0)), (Decimal(17), Decimal(17))]) == (
        Decimal(1)
    )
    with decimal.localcontext() as ctx:
        ctx.Emax = 99
        ctx.Emin = -99
        assert cov_f([(0, Decimal(0)), (10**50, Decimal("1.2e50"))]) == (
            Decimal("6E+99")
        )
        assert corr_f([(0, Decimal(0)), (10**60, Decimal("1e-50"))]) == (
            Decimal(1)
        )
    with decimal.localcontext() as ctx:
        ctx.Emax = 2
        assert cov_f(
            [(0, Decimal(0)), (600, Decimal("0.003")), (0, Decimal(0))]
        ) == Decimal("0.6")
    with decimal.localcontext() as ctx:
        ctx.Emax = 1
        assert corr_f(
            [
                (Decimal("0.9"), Decimal("0.9")),
                (Decimal("-0.9"), Decimal("-0.9")),
            ]
        ) == Decimal(1)
    with decimal.localcontext() as ctx:
        ctx.Emax = 99
        ctx.Emin = -999
        assert corr_f(
            [
                (Decimal("1e-300"), Decimal("1e-300")),
                (Decimal("-1e-300"), Decimal("-1e-300")),
            ]
        ) == Decimal(1)
    with pytest.raises(InvalidOperation):
        var_f([Decimal("Infinity"), Decimal("Infinity")])
    assert cov_f([(1, Fraction(1)), (2, Fraction(2))]) == Fraction(1, 2)
    assert corr_f([(1, Fraction(1)), (2, Fraction(2))]) == 1.0
    assert var_f([Decimal("NaN"), Decimal(2)]).is_nan()
    assert var_f([Decimal(2), Decimal("NaN")]).is_nan()
    assert var_f([Decimal(10**500), Decimal(10**500 + 1)]) == Decimal("0.5")
    with pytest.raises(InvalidOperation):
        var_f([Decimal(1), Decimal("Inf")])
    assert var_f(
        [10**30, Fraction(10**30 * 2 + 1, 2), Fraction(10**30 + 1)]
    ) == Fraction(1, 4)
    assert isclose(var_f([1, 2, 3.5]), 19.0 / 12.0, rel_tol=1e-14)
    assert var_f([True, False]) == 0.5
    assert pvar_f([Decimal("5")]) == Decimal(0)
    assert pvar_f([Decimal("Infinity")]) == Decimal(0)
    assert pvar_f([Fraction(1, 2)]) == Fraction(0)
    assert pvar_f([float("inf")]) == 0.0

    # Mixing int/Fraction with float uses IEEE-754 float64 (matching float(x))
    m = 2**53
    assert var_f([m, m + 2, float(m)]) == var_f(
        [float(m), float(m + 2), float(m)]
    )
    assert var_f([m, float(m), m + 1]) == 0.0
    assert var_f([Fraction(m), Fraction(m + 1), float(m)]) == 0.0
    assert isclose(
        corr_f([(m, 0), (m + 2, 2), (float(m), 0)]), 1.0, rel_tol=1e-14
    )
    assert isnan(var_f([1.0, float("inf")]))
    assert isnan(var_f([float("inf"), float("-inf")]))
    assert isnan(var_f([1e308, 1e308, float("nan")]))
    extreme_finite = [1.5e308, -1.5e308, -1.5e308]
    assert var_f(extreme_finite) == float("inf")
    assert corr_f(list(zip(extreme_finite, extreme_finite))) == 1.0
    assert isclose(
        cov_f(list(zip(extreme_finite, [1e-308, 0.0, 0.0]))),
        1.0,
        rel_tol=1e-12,
    )
    assert var_f([1e200, -1e200]) == float("inf")
    assert cov_f([(1e200, 1e200), (-1e200, -1e200)]) == float("inf")
    assert isnan(cov_f([(float("inf"), 2.0), (1.0, 1.0), (2.0, 3.0)]))
    assert corr_f([(0.0, 1.0), (0.0, float("nan"))]) is None
    assert corr_f([(0.1, 1.0), (0.1, float("nan")), (0.1, 2.0)]) is None
    assert corr_f([(0.1, 1.0), (0.1, float("inf")), (0.1, 2.0)]) is None
    assert isnan(corr_f([(1.0, 0.0), (2.0, float("nan"))]))

    # Mixed Decimal with float/Fraction/str raises TypeError (including when
    # one column is constant), while paired int stays exact.
    for bad in (
        [Decimal("1.5"), 2.5],
        [Decimal("1.5"), Fraction(5, 2)],
        [Decimal("1.5"), "2.5"],
        [Decimal("1.5"), float("nan")],
        [Decimal(1), 1.0],
    ):
        with pytest.raises(TypeError):
            var_f(bad)
    for bad_pairs in (
        [(1.0, Decimal(1)), (2.0, Decimal(2))],
        [(1.0, Decimal(1)), (1.0, Decimal(2))],
        [(Fraction(1), Decimal(1)), (Fraction(2), Decimal(2))],
        [(Decimal(1), "1"), (Decimal(2), "2")],
    ):
        with pytest.raises(TypeError):
            cov_f(bad_pairs)
        with pytest.raises(TypeError):
            corr_f(bad_pairs)
    assert corr_f(
        [(Decimal("1e-1001"), 10**30), (Decimal(1), 10**30 + 1)]
    ) == Decimal(1)

    # StdDev / PopulationStdDev leave empty-input default= untouched and keep
    # conv= keyword compatibility.
    std_def = c.aggregate(
        c.ReduceFuncs.StdDev(conv=c.this, default=9)
    ).gen_converter()
    pstd_def = c.aggregate(
        c.ReduceFuncs.PopulationStdDev(conv=c.this, default=-1)
    ).gen_converter()
    assert std_def([]) == 9
    assert std_def([5.0]) is None
    assert pstd_def([]) == -1
    assert pstd_def([5.0]) == 0.0

    # Representable tiny Fraction correlation (< 1e-162) via scalar max-norm
    # normalization, plus zero and negative tiny correlation.
    tiny_pairs = [
        (Fraction(1), Fraction(1) + Fraction(1, 10**200)),
        (Fraction(-1), Fraction(1)),
        (Fraction(0), Fraction(-2)),
    ]
    assert isclose(corr_f(tiny_pairs), 2.886751345948129e-201, rel_tol=1e-12)
    assert isclose(
        corr_f([(x, -y) for x, y in tiny_pairs]),
        -2.886751345948129e-201,
        rel_tol=1e-12,
    )
    assert (
        corr_f(
            [
                (Fraction(1), Fraction(0)),
                (Fraction(-1), Fraction(0)),
                (Fraction(0), Fraction(1)),
                (Fraction(0), Fraction(-1)),
            ]
        )
        == 0.0
    )
