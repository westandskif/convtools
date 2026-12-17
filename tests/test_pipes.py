from datetime import date, datetime
from decimal import Decimal

import pytest

from convtools import conversion as c
from convtools._base import BaseConversion, Namespace

from .utils import get_code_str


def test_pipes_base():
    assert (
        c.this.pipe(
            c.iter(c.this + 10).as_type(list),
            label_output="abc",
        )
        .filter(c.this > c.label("abc").item(0))
        .as_type(list)
        .execute([1, 2, 3])
    ) == [12, 13]

    assert c.list_comp(c.inline_expr("{0} ** 2").pass_args(c.this)).pipe(
        c.call_func(sum, c.this)
    ).pipe(
        c.call_func(
            lambda x, a: x + a,
            c.this,
            c.naive({"abc": 10}).item(c.input_arg("key_name")),
        )
    ).pipe(
        [c.this, c.this]
    ).execute(
        [1, 2, 3], key_name="abc", debug=False
    ) == [
        24,
        24,
    ]
    assert c.item(0).pipe(datetime.strptime, "%Y-%m-%d").pipe(
        c.call_func(lambda dt: dt.date(), c.this)
    ).execute(["2019-01-01"], debug=False) == date(2019, 1, 1)

    assert c.item(0).pipe(datetime.strptime, "%Y-%m-%d").pipe(
        c.this.call_method("date")
    ).execute(["2019-01-01"], debug=False) == date(2019, 1, 1)

    conv = c.dict_comp(
        c.item("name"),
        c.item("transactions").pipe(
            c.list_comp(
                {
                    "id": c.item(0).as_type(str),
                    "amount": c.item(1).pipe(
                        c.if_(c.this, c.this.as_type(Decimal), None)
                    ),
                }
            )
        ),
    ).gen_converter(debug=False)
    assert conv([{"name": "test", "transactions": [(0, 0), (1, 10)]}]) == {
        "test": [
            {"id": "0", "amount": None},
            {"id": "1", "amount": Decimal("10")},
        ]
    }

    assert c.this.pipe(lambda it: it).filter(c.this).sort().as_type(
        list
    ).execute((2, 1, 0)) == [1, 2]

    assert (
        c(1)
        .pipe(c.call_func(int), label_output="abc")
        .pipe(c.label("abc") + 10)
        .execute(None)
        == 10
    )
    assert (c.item(0).pipe(c.this + 1) + c.item(1)).execute([2, 3]) == 6

    for conversion, in_, out in [
        (c.item(0).pipe(c.this) + 2, (1,), 3),
        (c.item(0).pipe(c.this).add(2), (1,), 3),
        (c.item(0).pipe(c.this) & 2, (1,), 2),
        (c.item(0).pipe(c.this) == 2, (1,), False),
        (c.item(0).pipe(c.this) // 2, (3,), 1),
        (c.item(0).pipe(c.this).floor_div(2), (3,), 1),
        (c.item(0).pipe(c.this) >= 2, (2,), True),
        (c.item(0).pipe(c.this).gte(2), (2,), True),
        (c.item(0).pipe(c.this) > 2, (2,), False),
        (c.item(0).pipe(c.this).gt(2), (2,), False),
        (c.item(0).pipe(c.this) <= 2, (2,), True),
        (c.item(0).pipe(c.this).lte(2), (2,), True),
        (c.item(0).pipe(c.this) < 2, (2,), False),
        (c.item(0).pipe(c.this).lt(2), (2,), False),
        (c.item(0).pipe(c.this) % 2, (3,), 1),
        (c.item(0).pipe(c.this).mod(2), (3,), 1),
        (c.item(0).pipe(c.this) * 2, (3,), 6),
        (c.item(0).pipe(c.this).mul(2), (3,), 6),
        (c.item(0).pipe(c.this) ** 2, (3,), 9),
        (c.item(0).pipe(c.this).pow(2), (3,), 9),
        (c.item(0).pipe(c.this) != 2, (3,), True),
        (c.item(0).pipe(c.this).not_eq(2), (3,), True),
        (c.item(0).pipe(c.this) | 2, (0,), 2),
        (c.item(0).pipe(c.this) - 2, (5,), 3),
        (c.item(0).pipe(c.this).sub(2), (5,), 3),
        (c.item(0).pipe(c.this) / 2, (5,), 2.5),
        (c.item(0).pipe(c.this).div(2), (5,), 2.5),
        (c.item(0).pipe(c.iter(c.this)).as_type(list), ((5,),), [5]),
        (c.item(0).pipe(c.this).in_([2]), (2,), True),
        (c.item(0).pipe(c.this).not_in([2]), (3,), True),
        (c.item(0).pipe(c.this).is_(3), (3,), True),
        (c.item(0).pipe(c.this).is_not(3), (3,), False),
        (-c.item(0).pipe(c.this), (3,), -3),
        (c.item(0).pipe(c.this).neg(), (3,), -3),
        (~c.item(0).pipe(c.this), (True,), False),
        (c.item(0).pipe(c.this).not_(), (True,), False),
        (
            c.item(0).pipe(c.this).flatten().as_type(list),
            ([[1], [2]],),
            [1, 2],
        ),
        (c.item(0).pipe(c.this).len(), ([1, 2, 1],), 3),
    ]:
        assert conversion.execute(in_) == out

    conversion = c.item(0).pipe(c.this) + c.item(1)
    assert conversion.execute((1, 2)) == 3
    conversion = (
        c.item(0)
        .pipe(c.this, label_output={"abc": c.item(-1)})
        .iter(c.this + c.label("abc"))
        .as_type(list)
    )
    assert conversion.execute(((1, 2),)) == [3, 4]

    assert c.item("a").pipe(c.item("b")).iter(c.this + 1).iter(
        c.this + 2
    ).as_type(list).execute({"a": {"b": [1, 2, 3]}}) == [4, 5, 6]

    data = {"a": {"b": [[1], [2], [3]]}}
    c.item("a").pipe(c.item("b")).iter_mut(
        c.Mut.set_item(0, c.item(0) + c.item(0))
    ).as_type(list).execute(data)
    assert data["a"]["b"] == [[2], [4], [6]]

    assert c.item("a").pipe(c.item("b")).iter_windows(2).as_type(list).execute(
        {"a": {"b": [1, 2, 3]}}
    ) == [(1,), (1, 2), (2, 3), (3,)]

    assert c.item("a").pipe(c.item("b")).filter(c.this > 1).as_type(
        list
    ).execute({"a": {"b": [1, 2, 3]}}) == [2, 3]

    assert (
        c.item("a")
        .pipe(c.item("b"))
        .pipe(c.item(1))
        .execute({"a": {"b": [1, 2, 3]}})
        == 2
    )


def test_pipe_evaluates_producer_once():
    class _Counter:
        def __init__(self):
            self.n = 0

        @property
        def value(self):
            self.n += 1
            return self.n

    assert c.attr("value").pipe((c.this, c.this)).execute(_Counter()) == (1, 1)

    hidden = c.if_multiple((False, 1), else_=2)
    it = iter([3, 4, 5])
    assert c.call_func(next, c.this).pipe((c.this, hidden)).execute(it) == (
        3,
        2,
    )
    assert list(it) == [4, 5]

    it2 = iter([3, 4, 5])
    assert (
        c.call_func(next, c.this)
        .pipe(c.inline_expr("{0} + {0}").pass_args(c.this))
        .execute(it2)
        == 6
    )
    assert list(it2) == [4, 5]


def test_pipe_preserves_container_filter_semantics():
    assert c.item("a").pipe(c.list_comp(c.this + 1)).filter(
        c.this > 3
    ).execute({"a": [1, 2, 3, 4]}) == [4, 5]
    assert c.item("a").pipe(c.set_comp(c.this + 1)).filter(c.this > 3).execute(
        {"a": [1, 2, 3, 4]}
    ) == {4, 5}
    assert c.item("a").pipe(c.tuple_comp(c.this + 1)).filter(
        c.this > 3
    ).execute({"a": [1, 2, 3, 4]}) == (4, 5)
    assert c.item("a").pipe(c.dict_comp(c.item(0), c.item(1))).filter(
        c.item(1) > 1
    ).execute({"a": [("x", 1), ("y", 2)]}) == {"y": 2}
    assert c.item("a").pipe(
        c.group_by(c.item(0)).aggregate(c.ReduceFuncs.Sum(c.item(1)))
    ).filter(c.this > 3).execute({"a": [("x", 1), ("y", 5)]}) == [5]
    assert c.list_comp(c.this + 1).pipe(c.this).filter(c.this > 3).execute(
        [1, 2, 3, 4]
    ) == [4, 5]


def test_pipe_inlining():
    assert c.iter(
        (c.this() + 1).pipe(c.this() + 2).pipe(c.this() + 3).pipe(round)
    ).as_type(list).execute(range(3)) == [6, 7, 8]
    assert c.iter(
        (c.this() + 1).pipe(c.this() + c.this()).pipe(c.this() + 3).pipe(round)
    ).as_type(list).execute(range(3)) == [5, 7, 9]


def test_pipe_single_call_functions():
    class CustomException(Exception):
        pass

    def one_off_func():
        if one_off_func.first:
            one_off_func.first = False
            return 1
        raise CustomException

    one_off_func.first = True

    assert c.list_comp(
        c.call_func(one_off_func).pipe(
            (
                c.this + 1,
                c.this + 2,
            )
        )
    ).gen_converter(debug=False)([1]) == [(2, 3)]


def test_pipe_conversion():
    from convtools import conversion as c
    from convtools._base import PipeConversion

    assert PipeConversion(c.naive([1, 2, 3]), c.item(1)).execute(None) == 2
    assert (
        PipeConversion(c.item("key1"), c.item("key2")).execute(
            {"key1": {"key2": 3}}, debug=False
        )
        == 3
    )
    assert (
        c.this.pipe(c.list_comp(c.this + 1))
        .filter(c.this > 3)
        .execute([1, 2, 3, 4, 5, 6], debug=False)
    ) == [4, 5, 6, 7]

    c.aggregate(
        c.ReduceFuncs.Array(c.item("key"), default=list).pipe(
            c.if_(
                c.call_func(any, c.generator_comp(c.this.is_(None))),
                c.call_func(list),
                c.this,
            )
        )
    ).gen_converter(debug=False)


def test_iter_method():
    assert c.this.iter(c.this * 3).filter(c.this).as_type(list).execute(
        [1, 2, 3, 0, 1],
        debug=False,
    ) == [3, 6, 9, 3]

    assert c.group_by(c.item(0)).aggregate(
        c(
            [
                c.item(0),
                c.item(1).pipe(c.ReduceFuncs.Max(c.this)),
            ]
        )
        .iter(c.this * 100)
        .as_type(tuple)
    ).execute([(0, 1), (0, 2), (1, 7)], debug=False) == [
        (0, 200),
        (100, 700),
    ]


def test_pipe_filter_sort():
    assert (
        c.this.as_type(list)
        .pipe(c.iter(c.this + 1))
        .filter(c.this > 3)
        .sort(key=lambda x: x, reverse=True)
        .execute(range(7), debug=False)
    ) == [7, 6, 5, 4]

    assert c.this.sort().execute([3, 1, 2]) == [1, 2, 3]


def test_pipe_label_args():
    assert (
        c.this.pipe(
            c.this,
            label_input={"label1": c.input_arg("abc")},
            label_output={"label2": c.input_arg("cde")},
        ).execute(None, abc=1, cde=2)
        is None
    )


def test_and_then():
    conv = c.and_then(c.this + 1).gen_converter()
    assert conv(0) == 0
    assert conv(1) == 2

    conv = c.and_then(c.this + 1, condition=c.this >= 10).gen_converter()
    assert conv(9) == 9
    assert conv(10) == 11
    assert conv(11) == 12

    conv = (c.this + 1).and_then(c.this + 10).gen_converter()
    assert conv(-1) == 0
    assert conv(0) == 11
    assert conv(1) == 12

    conv = (
        (c.this + 1)
        .and_then(c.this + 10, condition=c.this <= 1)
        .gen_converter()
    )
    assert conv(-1) == 10
    assert conv(0) == 11
    assert conv(1) == 2

    conv = c.this.and_then(c.this + 1, condition=bool).gen_converter()
    assert conv(-1) == 0
    assert conv(0) == 0
    assert conv(1) == 2

    conv = c.this.and_then(c.this + 1, condition=lambda x: x).gen_converter()
    assert conv(-1) == 0
    assert conv(0) == 0
    assert conv(1) == 2

    conv = c.this.and_then(c.this + 1, condition=c.this).gen_converter()
    assert conv(0) == 0
    assert conv(1) == 2
    assert conv(None) is None

    conv = c.and_then(c.this + 1, condition=c.this).gen_converter()
    assert conv(0) == 0
    assert conv(1) == 2
    assert conv(None) is None

    conv = c.this.and_then(c.this + 1, condition=1).gen_converter()
    assert conv(0) == 1
    assert conv(5) == 6
    conv = c.this.and_then(c.this + 1, condition=0).gen_converter()
    assert conv(0) == 0
    assert conv(5) == 5


def test_pipe_keeps_left_side_effects():
    with pytest.raises(KeyError):
        c.iter(c.item("a")).iter(c.naive(1)).as_type(list).execute([{}])
    assert c.iter(c.item("a")).iter(c.naive(1)).as_type(list).execute(
        [{"a": 7}]
    ) == [1]

    with pytest.raises(KeyError):
        c.item("a").pipe(c.naive(1), label_output="x").execute({})
    assert (
        c.item("a")
        .pipe(c.naive(1), label_output="x")
        .pipe(c.label("x"))
        .execute({"a": 0})
        == 1
    )

    calls = []

    def counting(value):
        calls.append(value)
        return value

    assert c.call_func(counting, c.this).pipe(c.naive(1)).execute(10) == 1
    assert calls == [10]


def test_pipe_keeps_left_when_item_default_is_label():
    with pytest.raises(IndexError):
        c.item(0).pipe(
            c.naive({"a": 1}).item("a", default=c.label("prev"))
        ).execute([])

    calls = []

    def counting(value):
        calls.append(value)
        return value

    assert (
        c.call_func(counting, c.this)
        .pipe(c.naive({"a": 1}).item("a", default=c.label("prev")))
        .execute(3)
        == 1
    )
    assert calls == [3]


def test_pipe_method_conv_non_input_source_side_effects():
    data = {"a": 0}
    assert (
        c.this.tap(c.Mut.set_item("a", 1))
        .pipe(c.input_arg("d").item("k"))
        .execute(data, d={"k": 7})
        == 7
    )
    assert data == {"a": 1}

    calls = []

    def f(value):
        calls.append(value)
        return value

    obj = type("O", (), {"x": 9})()
    assert c.call_func(f, c.this).pipe(c.naive(obj).attr("x")).execute(3) == 9
    assert calls == [3]

    calls.clear()
    assert (
        c.call_func(f, c.this)
        .pipe(c.naive("s").call_method("upper"))
        .execute(3)
        == "S"
    )
    assert calls == [3]

    with pytest.raises(c.ExpectException, match="positive"):
        c.expect(c.this > 0, "positive").pipe(
            c.input_arg("d").item("k")
        ).execute(0, d={"k": 1})

    calls.clear()
    assert (
        c.call_func(f, c.this)
        .pipe(c.input_arg("d").item("k", default=c.input_arg("fb").item("z")))
        .execute({"a": 1}, d={"k": 5}, fb={})
        == 5
    )
    assert calls == [{"a": 1}]

    calls.clear()
    assert (
        c.call_func(f, c.this)
        .pipe(c.input_arg("d").item(c.input_arg("e").item("x"), default=0))
        .execute({"a": 1}, d={"k": 5}, e={"x": "k"})
        == 5
    )
    assert calls == [{"a": 1}]

    calls.clear()
    assert (
        c.call_func(f, c.this)
        .pipe(
            c.this
            + c.input_arg("d").item("k", default=c.input_arg("fb").item("z"))
        )
        .execute(10, d={"k": 5}, fb={})
        == 15
    )
    assert calls == [10]

    calls.clear()
    assert (
        c.call_func(f, c.this)
        .pipe(c.item("a").item("k", default=c.input_arg("fb").item("z")))
        .execute({"a": {"k": 5}}, fb={})
        == 5
    )
    assert calls == [{"a": {"k": 5}}]


@pytest.mark.parametrize(
    "conv, expected",
    [
        (c.input_arg("d").item("k"), True),
        (c.naive(type("O", (), {"x": 1})()).attr("x"), True),
        (c.naive("s").call_method("upper"), True),
        (c.input_arg("d").iter(c.naive(1)), True),
        (c.item("k"), False),
        (c.attr("a"), False),
        (c.this.item("k"), False),
        (c.item(c.input_arg("i")), False),
        (c.input_arg("d").item(c.this), False),
        (c.input_arg("d").item("k", default=c.this), False),
        (c.iter(c.naive(1)), False),
    ],
)
def test_method_conversion_ignores_input(conv, expected):
    assert conv.ignores_input() is expected


def test_left_item_propagates_hidden_input_usage():
    hidden = BaseConversion.ContentTypes.HIDDEN_INPUT_USAGE
    assert c.LEFT.item("k").contents & hidden == 0
    assert Namespace(c.LEFT.item("k"), {c.LEFT.name: True}).contents & hidden
    assert (
        Namespace(c.LEFT.item("k"), {c.LEFT.name: "left_item"}).contents
        & hidden
        == 0
    )


def test_reducer_initial_input_arg_item_shortcut():
    conv = c.aggregate(
        c.reduce(
            lambda a, b: a + b,
            c.this,
            initial=c.input_arg("x").item(0),
        )
    )
    assert conv.execute([1, 2], x=[10]) == 13
    assert conv.execute([], x=[10]) == 10


def test_pipe_identifier_rule_no_tuple_wrapper():
    conv = c.if_(c.input_arg("m"), c.naive(1), c.naive(2))
    assert ")[1]" not in get_code_str(conv.gen_converter())
    assert conv.execute(None, m=True) == 1
    assert conv.execute(None, m=False) == 2

    conv_iter = c.iter(
        c.if_(c.input_arg("m"), c.naive(1), c.naive(2))
    ).as_type(list)
    assert ")[1]" not in get_code_str(conv_iter.gen_converter())
    assert conv_iter.execute([0], m=True) == [1]

    for spec in (
        c.naive(5).pipe(c.naive(1)),
        c.input_arg("a").pipe(c.naive(1)),
        c.label("a").pipe(c.naive(1)),
        c.iter(c.this).iter(c.naive(1)).as_type(list),
    ):
        assert ")[1]" not in get_code_str(spec.gen_converter())

    assert c.naive(5).pipe(c.naive(1)).execute(None) == 1
    assert c.input_arg("a").pipe(c.naive(1)).execute(None, a=7) == 1
    assert c.iter(c.this).iter(c.naive(1)).as_type(list).execute([0, 0]) == [
        1,
        1,
    ]


def test_pipe_hidden_input_usage_once():
    calls = []

    def counting(value):
        calls.append(value)
        return value

    left = c.call_func(counting, c.this)

    assert (
        left.pipe(
            c.if_multiple((c.naive(True), c.naive("A")), else_=c.naive("B"))
        ).execute(10)
        == "A"
    )
    assert calls == [10]

    calls.clear()
    assert (
        left.dispatch(
            c.naive(1), {1: c.naive("A")}, default=c.naive("B")
        ).execute(10)
        == "A"
    )
    assert calls == [10]

    calls.clear()
    assert left.pipe(
        c.dict((1, c.optional(c.naive(1), skip_if=c.input_arg("m"))))
    ).execute(10, m=False) == {1: 1}
    assert calls == [10]


def test_pipe_into_dict_spread_once():
    calls = []

    def counting(value):
        calls.append(value)
        return {"v": value}

    assert c.call_func(counting, c.this).pipe(
        c.dict(c.spread(c.this))
    ).execute(10) == {"v": 10}
    assert calls == [10]
    assert ")[1]" not in get_code_str(
        c.call_func(counting, c.this)
        .pipe(c.dict(c.spread(c.this)))
        .gen_converter()
    )

    calls.clear()
    assert c.call_func(counting, c.this).pipe(
        c.dict(c.spread(c.naive({"a": 1})))
    ).execute(10) == {"a": 1}
    assert calls == [10]


def test_pipe_join_lazy_string_propagated_bit():
    calls = []

    def counting(value):
        calls.append(value)
        return True

    converter = (
        c.join(
            c.item(0),
            c.item(1),
            c.call_func(counting, c.LEFT).pipe(c.RIGHT),
            how="full",
        )
        .as_type(list)
        .gen_converter()
    )
    assert converter(([1, 2], [10, 0])) == [(1, 10), (2, 10), (None, 0)]
    assert calls == [1, 1, 2, 2]


def test_pipe_chunk_lazy_string_side_effect():
    calls = []

    def counting(value):
        calls.append(value)
        return value

    result = (
        c.chunk_by_condition(
            c.call_func(counting, c.this).pipe(c.CHUNK).len() > 1
        )
        .as_type(list)
        .execute([1, 2, 3])
    )
    assert result == [[1], [2], [3]]
    assert calls == [2, 3]


def test_pipe_reducer_initial_if_multiple_shortcut():
    assert (
        c.aggregate(
            c.reduce(
                lambda a, b: a + b,
                c.this,
                initial=c.if_multiple(
                    (c.naive(True), c.naive(0)), else_=c.naive(100)
                ),
                default=0,
            )
        ).execute([1, 2, 3])
        == 6
    )


def test_iter_fusion_preserves_callable_values():
    for conv in (
        c.iter(c.naive(str)),
        c.iter(str),
        c.iter(c.this + 1).iter(c.naive(str)),
        c.iter(c.this + 1).iter(str),
        c.iter(c.this + 1).iter(c.naive(str), where=True),
        c.iter(c.this).iter(c.naive(str)),
        c.iter(c.this).iter(str),
        c.iter(c.this).iter(c.naive(str), where=True),
        c.list_comp(c.this + 1).iter(c.naive(str)),
        c.tuple_comp(c.this + 1).iter(c.naive(str)),
    ):
        assert conv.as_type(list).execute([1, 2]) == [str, str]

    assert c.iter(c.this).iter(c.naive(str), where=c.this > 1).as_type(
        list
    ).execute([1, 2]) == [str]

    assert c.group_by(c.item(0)).aggregate(c.ReduceFuncs.Sum(c.item(1))).iter(
        c.naive(str)
    ).as_type(list).execute([("a", 1), ("b", 2)]) == [str, str]

    with pytest.raises(KeyError):
        c.iter(c.item("a")).iter(c.naive(str)).as_type(list).execute([{}])

    assert c.iter(c.this + 1).iter(c.this.pipe(str)).as_type(list).execute(
        [1, 2]
    ) == ["2", "3"]
