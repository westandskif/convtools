import warnings
from datetime import date, datetime
from decimal import Decimal

import pytest

from convtools import conversion as c
from convtools._base import Namespace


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

    const_if_multiple = c.if_multiple((False, 1), else_=2)
    it = iter([3, 4, 5])
    assert c.call_func(next, c.this).pipe((c.this, const_if_multiple)).execute(
        it
    ) == (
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


def test_chained_arithmetic_pipes():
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


def test_left_item_namespace_ignores_input():
    from convtools._base import DictComp

    assert c.LEFT.item("k").ignores_input() is True
    assert (
        Namespace(c.LEFT.item("k"), {c.LEFT.name: True}).ignores_input()
        is False
    )
    assert (
        Namespace(c.LEFT.item("k"), {c.LEFT.name: "left_item"}).ignores_input()
        is True
    )

    chained = c.naive([0]).iter(1).iter(c.this + 1).as_type(list)
    assert chained.ignores_input() is True
    agg = c.aggregate(c.ReduceFuncs.Array(c.this, initial=chained))
    assert agg.execute([]) == [2]
    assert agg.execute([5]) == [2, 5]

    dict_comp = DictComp(c.this, c.this + 1, None, c.naive([1, 2]))
    assert dict_comp.ignores_input() is True
    assert dict_comp.execute(None) == {1: 2, 2: 3}
    assert c.dict_comp(c.this, c.this + 1).ignores_input() is False


def test_reducer_initial_input_arg_item():
    conv = c.aggregate(
        c.reduce(
            lambda a, b: a + b,
            c.this,
            initial=c.input_arg("x").item(0),
        )
    )
    assert conv.execute([1, 2], x=[10]) == 13
    assert conv.execute([], x=[10]) == 10


def test_pipe_constant_results():
    conv = c.if_(c.input_arg("m"), c.naive(1), c.naive(2))
    assert conv.execute(None, m=True) == 1
    assert conv.execute(None, m=False) == 2

    conv_iter = c.iter(
        c.if_(c.input_arg("m"), c.naive(1), c.naive(2))
    ).as_type(list)
    assert conv_iter.execute([0], m=True) == [1]

    assert c.naive(5).pipe(c.naive(1)).execute(None) == 1
    assert c.input_arg("a").pipe(c.naive(1)).execute(None, a=7) == 1
    assert c.iter(c.this).iter(c.naive(1)).as_type(list).execute([0, 0]) == [
        1,
        1,
    ]


def test_pipe_helper_ignoring_input_evaluates_left_once():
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


def test_pipe_reducer_initial_if_multiple():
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


def _get_generated_sources(converter):
    storage = converter.__globals__["__convtools__code_storage"]
    return {
        piece.converter_name: "".join(piece.code_parts)
        for piece in storage.key_to_code_piece.values()
    }


def _gen_reference_converter(conv, monkeypatch, **kwargs):
    from convtools._base import BaseConversion, PipeConversion

    orig_as_func_ctx = BaseConversion.as_function_ctx

    def _disabled_inline(*_args, **_kwargs):
        return None

    def _no_pipe_warming(self, ctx, *args, **kw):
        if kw.get("optimize_naive"):
            kw["optimize_naive"] = False
        return orig_as_func_ctx(self, ctx, *args, **kw)

    with monkeypatch.context() as mp:
        mp.setattr(PipeConversion, "_try_inline", _disabled_inline)
        mp.setattr(BaseConversion, "as_function_ctx", _no_pipe_warming)
        return conv.gen_converter(**kwargs)


def test_pipe_inlining_rule1_equivalence_and_elision(monkeypatch):
    class Obj:
        def __init__(self, x):
            self.x = x

    cases = [
        (c.item("a").pipe(c.this), {"a": 1}, {}, 1),
        (c.item("a").pipe(c.item("b")), {"a": {"b": 7}}, {}, 7),
        (c.item("a").pipe(c.item(slice(0, 2))), {"a": [1, 2, 3]}, {}, [1, 2]),
        (
            c.item("a").pipe(c.item(c.input_arg("k"))),
            {"a": {"z": 9}},
            {"k": "z"},
            9,
        ),
        (c.item("a").pipe(c.attr("x")), {"a": Obj(5)}, {}, 5),
        (c.item("a").pipe(-c.this), {"a": 4}, {}, -4),
        (c.item("a").pipe(c.this + 1), {"a": 4}, {}, 5),
        (c.item("a").pipe(c.naive(1) + c.this), {"a": 4}, {}, 5),
        (
            c.item("a").pipe(c.this + c.input_arg("k")),
            {"a": 4},
            {"k": 3},
            7,
        ),
        (c.item("a").pipe(c.this > 0), {"a": 4}, {}, True),
        (c.item("a").pipe(c.this.is_(None)), {"a": None}, {}, True),
        (
            c.item("a").pipe(str.strip).pipe(int),
            {"a": " 42 "},
            {},
            42,
        ),
        (
            c.item("a").pipe(c.this.call_method("strip")),
            {"a": " hi "},
            {},
            "hi",
        ),
        (
            c.item("a").pipe(c.this.call_method("split", ",")),
            {"a": "a,b"},
            {},
            ["a", "b"],
        ),
        (
            c.item("a").pipe(c.item("b", default=0)),
            {"a": {}},
            {},
            0,
        ),
        (
            c.item("a").pipe(c.try_(c.item("b")).except_(KeyError, -1)),
            {"a": {}},
            {},
            -1,
        ),
        (
            c.item("a").pipe(c.list_comp(c.this + 1)),
            {"a": [1, 2]},
            {},
            [2, 3],
        ),
        (
            c.item("a").pipe(c.iter(c.this + c.input_arg("k"))).as_type(list),
            {"a": [1, 2]},
            {"k": 10},
            [11, 12],
        ),
        (
            c.item("a").pipe(c.dict_comp(c.item(0), c.item(1))),
            {"a": [("k", 1)]},
            {},
            {"k": 1},
        ),
        (
            c.list_comp(
                {
                    "id": c.item(0).pipe(str),
                    "val": c.item(1).pipe(str.strip).pipe(int),
                }
            ),
            [(1, " 10 "), (2, " 20 ")],
            {},
            [{"id": "1", "val": 10}, {"id": "2", "val": 20}],
        ),
    ]

    for conv, data, kwargs, expected in cases:
        inlined_fn = conv.gen_converter()
        ref_fn = _gen_reference_converter(conv, monkeypatch)
        assert inlined_fn(data, **kwargs) == expected
        assert ref_fn(data, **kwargs) == expected
        sources = _get_generated_sources(inlined_fn)
        assert not any(name.startswith("pipe") for name in sources), sources

    # Producer exception must stay outside Try / GetItem default handler.
    for conv in (
        c.item("a").pipe(c.item("b", default=0)),
        c.item("a").pipe(c.try_(c.item("b")).except_(KeyError, -1)),
    ):
        with pytest.raises(KeyError):
            conv.execute({})

    # Outer pipe around labeled inner pipe collapses from 2 pipe helpers to 1.
    labeled_fn = c.item("a").pipe(c.this.add_label("x")).gen_converter()
    assert labeled_fn({"a": 5}) == 5
    labeled_pipes = [
        n for n in _get_generated_sources(labeled_fn) if n.startswith("pipe")
    ]
    assert len(labeled_pipes) == 1


def test_pipe_inlining_rule2_and_naive_warming(monkeypatch):
    cases = [
        (c.this.and_then(c.this + 1), 0, {}, 0),
        (c.this.and_then(c.this + 1), 5, {}, 6),
        (
            c.list_comp(c.this.and_then(c.this + 1)),
            [0, 1, 2],
            {},
            [0, 2, 3],
        ),
        (c.this.pipe(c.this + c.this), 7, {}, 14),
        (
            c.this.pipe((c.item("a"), c.item("b"))),
            {"a": 1, "b": 2},
            {},
            (1, 2),
        ),
        (
            c.input_arg("x").pipe(c.this + c.this),
            None,
            {"x": 6},
            12,
        ),
        (
            c.this.pipe(c.this + c.input_arg("k")),
            3,
            {"k": 4},
            7,
        ),
        (
            c.this.pipe(c.list_comp(c.this + 1)),
            [1, 2],
            {},
            [2, 3],
        ),
        (
            c.this.pipe(c.generator_comp(c.this + 1)).as_type(list),
            [1, 2],
            {},
            [2, 3],
        ),
        (
            c.this.pipe(
                c.inline_expr("[i + {} for i in {}]").pass_args(
                    c.this.item(0), c.this
                )
            ),
            [10, 20],
            {},
            [20, 30],
        ),
    ]
    for conv, data, kwargs, expected in cases:
        inlined_fn = conv.gen_converter()
        ref_fn = _gen_reference_converter(conv, monkeypatch)
        assert inlined_fn(data, **kwargs) == expected
        assert ref_fn(data, **kwargs) == expected
        sources = _get_generated_sources(inlined_fn)
        assert not any(name.startswith("pipe") for name in sources), sources

    # Table.update_all(str.strip) eliminates all pipe helpers and warms strip.
    from convtools._base import BaseConversion
    from convtools.contrib.tables import Table

    compiled_table_fns = []
    orig_gen = BaseConversion.gen_converter

    def _capture_gen(self, *args, **kwargs):
        fn = orig_gen(self, *args, **kwargs)
        compiled_table_fns.append(fn)
        return fn

    with monkeypatch.context() as mp:
        mp.setattr(BaseConversion, "gen_converter", _capture_gen)
        table = Table.from_rows([(" a ", " b ")]).update_all(str.strip)
        assert list(table.into_iter_rows(tuple)) == [("a", "b")]

    assert len(compiled_table_fns) == 1
    table_sources = _get_generated_sources(compiled_table_fns[0])
    assert not any(
        name.startswith("pipe") for name in table_sources
    ), table_sources
    table_main = next(iter(table_sources.values()))
    assert "__naive_values__" in table_main.splitlines()[0]

    strip_fn = (
        c.iter(c.item("name").pipe(str.strip)).as_type(list).gen_converter()
    )
    assert strip_fn([{"name": " hi "}]) == ["hi"]
    sources = _get_generated_sources(strip_fn)
    assert not any(name.startswith("pipe") for name in sources), sources
    main_src = next(iter(sources.values()))
    assert "__naive_values__" in main_src.splitlines()[0]

    # Custom signature must not gain warmed default kwargs.
    import inspect

    sig_fn = c.item("name").pipe(str.strip).gen_converter(signature="data_")
    assert list(inspect.signature(sig_fn).parameters) == ["data_"]
    assert sig_fn({"name": " hi "}) == "hi"


def test_pipe_inlining_soundness_fallbacks():
    import sys
    import warnings
    import weakref

    from convtools._base import LazyEscapedString

    # 1. Deferred closure & generator capture must keep per-iteration binding.
    fns = c.list_comp(
        c.this.pipe(c.inline_expr("lambda: {}").pass_args(c.this))
    ).execute([1, 2, 3])
    assert [f() for f in fns] == [1, 2, 3]

    gens = c.list_comp(
        c.this.pipe(c.inline_expr("({} for _ in range(1))").pass_args(c.this))
    ).execute([1, 2, 3])
    assert [next(g) for g in gens] == [1, 2, 3]

    # 2. Large Set / Dict displays must keep producer before element hashing.
    events = []

    class HashTracker:
        def __hash__(self):
            events.append("hash")
            return 42

    def producer():
        events.append("producer")
        return 100

    for where in (
        c.set(c.input_arg("s"), *range(40), c.this),
        c.dict(
            (c.input_arg("s"), 0),
            *((i, 0) for i in range(40)),
            (c.this, 1),
        ),
    ):
        events.clear()
        c.call_func(producer).pipe(where).execute(None, s=HashTracker())
        assert events == ["producer", "hash"]

    # 3. Non-terminal consumer preserves intermediate object lifetime.
    ref_holder = []

    class Box:
        x = 42

    def make():
        obj = Box()
        ref_holder.append(weakref.ref(obj))
        return obj

    def alive():
        return ref_holder[-1]() is not None

    assert c.call_func(make).pipe((c.attr("x"), c.call_func(alive))).execute(
        None
    ) == (42, True)

    # 4. Call with *args unpacking preserves producer-before-iter order.
    events.clear()

    def iter_source():
        events.append("iter")
        return iter([1, 2])

    def receiver(*args, k=None):
        return (args, k)

    c.call_func(producer).pipe(
        c.inline_expr("{f}(0, *{s}, k={x})").pass_args(
            f=c.naive(receiver), s=c.call_func(iter_source), x=c.this
        )
    ).execute(None)
    assert events == ["producer", "iter"]

    # 5. Namespace with effectful capture keeps capture-before-producer order.
    events.clear()

    def mark(tag):
        events.append(tag)
        return tag

    res = Namespace(
        c.call_func(mark, "what").pipe((c.this, LazyEscapedString("q"))),
        {"q": c.call_func(mark, "capture")},
    ).execute(None)
    assert res == ("what", "capture")
    assert events == ["capture", "what"]

    # 6. InputArg("input_") collision.
    assert c.list_comp(
        c.item(0).pipe((c.this, c.input_arg("input_")))
    ).execute([(1,), (2,)], input_=9) == [(1, 9), (2, 9)]
    assert (
        c.item(0).pipe(c.this + c.input_arg("input_")).execute([1], input_=9)
        == 10
    )

    # 7. NFKC parameter shadowing & normalization hygiene.
    assert c.tuple(c.input_arg("ｉｎｔ"), c.item(0).pipe(int)).execute(
        ["03"], **{"int": str}
    ) == (str, 3)
    assert (
        c.this.pipe(c.this + c.input_arg("ｘ")).execute(5, **{"x": 10}) == 15
    )
    assert c.input_arg("ｘ").pipe(
        c.inline_expr("[{} for x in [1]]").pass_args(c.this)
    ).execute(None, **{"x": 5}) == [5]
    assert c.tuple(
        c.input_arg("__ｓtrip"),
        c.this.pipe((c.this, c.call_func(str.strip, c.this))),
    ).execute(" a ", **{"__strip": 1}) == (1, (" a ", "a"))

    # 8. Enclosing user c.inline_expr templates disable inner pipe inlining.
    assert (
        c.inline_expr("f'{{{}}}'")
        .pass_args(c.this.pipe(c.item("x")))
        .execute({"x": 42})
        == "42"
    )
    assert c.inline_expr("[{} for int in [str]]").pass_args(
        c.item(0).pipe(int)
    ).execute(["03"]) == [3]

    # 9. Producer with walrus into comprehension iterable (Python 3.8+).
    if sys.version_info >= (3, 8):
        assert c.inline_expr("(tmp := {})").pass_args(c.this).pipe(
            c.list_comp(c.this)
        ).execute([1, 2]) == [1, 2]

    # 10. Active ReduceManager preserves group_by key matching & demand check.
    key = c.item(0).pipe(str)
    assert c.group_by(key).aggregate(key).execute([(1,), (2,)]) == ["1", "2"]

    events.clear()
    assert (
        c.aggregate(
            c.call_func(mark, c.this).pipe(
                c.ReduceFuncs.Sum(c.this.pipe(c.naive(1)))
            )
        ).execute([12, 32])
        == 2
    )
    assert events == [12, 32]

    # 11. Custom signature="" without data_ still raises NameError.
    no_data_fn = c.this.pipe(c.if_(False, c.this, 42)).gen_converter(
        signature=""
    )
    with pytest.raises(NameError):
        no_data_fn()

    # 12. Labeled fallback warms naives used inside label_input / label_output.
    assert c.this.pipe(
        c.this,
        label_input={"x": c.call_func(str.strip, c.this)},
        label_output={"y": c.call_func(str.upper, c.this)},
    ).pipe((c.label("x"), c.label("y"))).execute(" ab ") == ("ab", " AB ")

    # 13. Outer parenthesization of raw EscapedString consumers.
    assert (c.this.pipe(c.escaped_string("input_ + 1")) * 2).execute(3) == 8
    assert c.call_func(
        lambda x: x, c.this.pipe(c.escaped_string("1, input_"))
    ).execute(2) == (1, 2)

    # 14. Constant-foldable producers must not trigger SyntaxWarning.
    with warnings.catch_warnings():
        warnings.simplefilter("error", SyntaxWarning)
        assert c.naive(1).pipe(c.this.is_(None)).execute(None) is False
        assert (c.naive(1) + 2).pipe(c.this.is_(None)).execute(None) is False
        assert c.naive(1).pipe(c.this).is_(None).execute(None) is False
        assert c.naive(1).pipe(c.this + 2).is_(None).execute(None) is False
        assert c.naive(1).pipe(-c.this).is_(None).execute(None) is False
        for failing_conv in (
            c.naive(1).pipe(c.item(0)),
            c.naive(1).pipe(c.this + 2).item(0),
            c.naive(1).pipe(-c.this).item(0),
            c.naive(1).pipe(c.this.not_()).item(0),
            c.naive("a").pipe(c.this + "b").call(),
        ):
            with pytest.raises(TypeError):
                failing_conv.execute(None)

    # 15. Deep paren nesting declines inlining cleanly (compatible with 3.8+).
    deep = c.inline_expr("(" * 40 + "{}" + ")" * 40).pass_args(c.this)
    deep_fn = deep.pipe(deep).gen_converter()
    assert deep_fn(7) == 7
    assert any(n.startswith("pipe") for n in _get_generated_sources(deep_fn))

    # 16. Join probe with empty INPUT_ARG_RENAMED_STACK works cleanly.
    assert c.join(
        c.item(0),
        c.item(1),
        c.LEFT.pipe(int) == c.inline_expr("1").pass_args(c.this),
    ).as_type(list).execute((["1", "2"], [10])) == [("1", 10)]

    # 17. Custom InputArg subclass is not treated as a pure local capture.
    from convtools._base import InputArg

    class ReadOnce(InputArg):
        def gen_code_and_update_ctx(self, code_input, ctx):
            name = super().gen_code_and_update_ctx(code_input, ctx)
            return f"next({name})"

    read_x = ReadOnce("x")
    assert c.this.pipe((c.this, read_x, read_x)).execute(
        1, x=iter([iter([1, 2]), iter([3, 4])])
    ) == (1, 1, 2)

    # 18. Warmed naive parameter names avoid __debug__ and NFKC collisions.
    def debug__(x):
        return x * 2

    assert c.this.pipe(debug__).execute(3) == 6
    assert c.this.pipe(
        (
            c.this,
            c.naive(1.5, name_prefix="K"),
            c.naive(2.5, name_prefix="\u212a"),
        )
    ).execute(1) == (1, 1.5, 2.5)


def test_ast_try_inline_pipe_edge_cases():
    from convtools._ast import MAX_INLINE_LEN, try_inline_pipe

    base_kwargs = dict(
        var_input="input_",
        is_bound_local=False,
        subst_map={},
        pure_local_names=frozenset(),
        naive_keys=(),
        helper_names=(),
        builtin_names=frozenset({"int", "slice"}),
        shadowed_outer_names=frozenset(),
    )

    # UTF-8 multi-byte prefix offset accuracy.
    assert (
        try_inline_pipe(
            what_code="data_['a']",
            where_code="'héllo' + input_",
            **base_kwargs,
        )
        == "('héllo' + data_['a'])"
    )

    # Direct ast.Slice syntax (not just slice() call).
    assert (
        try_inline_pipe(
            what_code="data_['a']",
            where_code="input_[0:2]",
            **base_kwargs,
        )
        == "data_['a'][0:2]"
    )

    # Unary +/- on numeric literal in operand.
    assert (
        try_inline_pipe(
            what_code="data_['a']",
            where_code="(input_ + -1)",
            **base_kwargs,
        )
        == "(data_['a'] + -1)"
    )

    # Comment handling: valid inline with # inside string literal vs comment.
    assert (
        try_inline_pipe(
            what_code="data_['#']",
            where_code="input_['b']",
            **base_kwargs,
        )
        == "((data_['#'])['b'])"
    )
    assert (
        try_inline_pipe(
            what_code="data_ # comment",
            where_code="(input_ + 1)",
            **base_kwargs,
        )
        is None
    )

    # Length cap & invalid syntax fail safe to None.
    assert (
        try_inline_pipe(
            what_code="a" * (MAX_INLINE_LEN + 1),
            where_code="input_",
            **base_kwargs,
        )
        is None
    )
    assert (
        try_inline_pipe(
            what_code="not valid python (",
            where_code="input_",
            **base_kwargs,
        )
        is None
    )

    # Forbidden expr in producer (yield) fails safe to None.
    assert (
        try_inline_pipe(
            what_code="(yield data_)",
            where_code="int(input_)",
            **base_kwargs,
        )
        is None
    )

    # f-string with subst_map fails safe to None.
    assert (
        try_inline_pipe(
            what_code="data_",
            where_code="f'{_arg}' + input_",
            var_input="input_",
            is_bound_local=True,
            subst_map={"_arg": "arg"},
            pure_local_names=frozenset({"_arg"}),
            naive_keys=(),
            helper_names=(),
            builtin_names=frozenset(),
            shadowed_outer_names=frozenset(),
        )
        is None
    )

    # Expanded byte length exceeding MAX_INLINE_LEN fails safe to None.
    assert (
        try_inline_pipe(
            what_code="long_bound_var_name",
            where_code=" + ".join(["input_"] * 30),
            var_input="input_",
            is_bound_local=True,
            subst_map={},
            pure_local_names=frozenset(),
            naive_keys=(),
            helper_names=(),
            builtin_names=frozenset(),
            shadowed_outer_names=frozenset(),
        )
        is None
    )

    # Non-NFKC identifier in raw source fails byte-span check safely.
    assert (
        try_inline_pipe(
            what_code="data_",
            where_code="ｉｎｐｕｔ_ + 1",
            var_input="input_",
            is_bound_local=True,
            subst_map={},
            pure_local_names=frozenset(),
            naive_keys=(),
            helper_names=(),
            builtin_names=frozenset(),
            shadowed_outer_names=frozenset(),
        )
        is None
    )

    # Forbidden expression in where_code fails safe in walk.
    assert (
        try_inline_pipe(
            what_code="data_",
            where_code="(yield input_)",
            var_input="input_",
            is_bound_local=True,
            subst_map={},
            pure_local_names=frozenset(),
            naive_keys=(),
            helper_names=(),
            builtin_names=frozenset(),
            shadowed_outer_names=frozenset(),
        )
        is None
    )


def test_pipe_inlining_debug_and_nfkc_boundaries():
    # __debug__ is constant-folded by CPython; never inline into literal
    # operations that would introduce a SyntaxWarning on Python 3.8+.
    with warnings.catch_warnings():
        warnings.simplefilter("error", SyntaxWarning)
        fn = c.inline_expr("__debug__").pipe(c.item(0)).gen_converter()
    with pytest.raises(TypeError):
        fn(None)

    # NFKC normalization at InputArg boundary & suffix/delegate collision checks.
    for bad in ("_ｎｏｎｅ", "ｄａｔａ_", "ｄｅｆ", "__ｄｅｂｕｇ__"):
        with pytest.raises(ValueError):
            c.input_arg(bad)

    assert c.tuple(
        c.input_arg("ｉｎｔ"),
        c.call_func(int, c.item(0)),
    ).execute(["03"], **{"int": str}) == (str, 3)

    fn_sig = c.tuple(c.this, c.input_arg("ｉｎｔ")).gen_converter(
        signature="data_, ｉｎｔ"
    )
    assert fn_sig(1, 2) == (1, 2)

    bold_pipe = "\U0001d429\U0001d422\U0001d429\U0001d41e_"  # NFKC -> "pipe_"
    fn_pipe = c.this.pipe(
        c.this + c.input_arg(bold_pipe), label_output="lbl"
    ).gen_converter()
    assert fn_pipe(10, pipe_=5) == 15

    # Rule-1 and walk edge cases: non-string __naive_values__ key, chained
    # comparisons, shadowed subst_map replacement, and shadowed outer name.
    assert (
        c.item("a")
        .pipe(c.inline_expr("0 < {} < 10").pass_args(c.this))
        .execute({"a": 5})
        is True
    )
    assert (
        c.item("a")
        .pipe(c.inline_expr("__naive_values__[0] + {}").pass_args(c.this))
        .gen_converter()
        is not None
    )
    fn_shadow_subst = c.this.pipe(
        c.inline_expr("[{} + {} for x in [1]]").pass_args(
            c.this, c.input_arg("x")
        )
    ).gen_converter(signature="data_, x")
    assert fn_shadow_subst(10, 5) == [15]
    fn_shadow_outer = c.this.pipe(
        c.inline_expr("x + {}").pass_args(c.this)
    ).gen_converter(signature="data_, x")
    with pytest.raises(NameError):
        fn_shadow_outer(10, 5)


def test_piped_dict_and_tuple_comp_sort_and_ast_hygiene():
    from convtools._ast import code_reads_name

    # DictComp / TupleComp sort semantics preserved through pipes & labels.
    assert c.this.pipe(c.dict_comp(c.item(0), c.item(1))).sort().execute(
        [("b", 2), ("a", 1)]
    ) == {"a": 1, "b": 2}
    assert c.item("d").pipe(c.dict_comp(c.item(0), c.item(1))).sort().execute(
        {"d": [("b", 2), ("a", 1)]}
    ) == {"a": 1, "b": 2}
    assert c.dict_comp(c.item(0), c.item(1)).add_label("d").sort().execute(
        [("b", 2), ("a", 1)]
    ) == {"a": 1, "b": 2}
    assert c.this.pipe(c.tuple_comp(c.this)).sort().execute([3, 1, 2]) == (
        1,
        2,
        3,
    )
    assert c.item("t").pipe(c.tuple_comp(c.this)).sort().execute(
        {"t": [3, 1, 2]}
    ) == (1, 2, 3)

    # NFKC non-ASCII identifiers and AugAssign targets must not bypass
    # code_reads_name.
    assert code_reads_name("bool(\uff44\uff41\uff54\uff41_)", "data_", "eval")
    assert code_reads_name("x += 1", "x", "exec")
    assert not code_reads_name("x = 1", "x", "exec")

    # convtools_getattr is only trusted as pure when bound in ctx.
    events = []

    def track(x):
        events.append(x)
        return x

    with pytest.raises(NameError, match="convtools_getattr"):
        c.call_func(track, c.this).pipe(
            c.inline_expr("convtools_getattr({}, 'x', 0)").pass_args(c.this)
        ).execute(1)
    assert events == [1]


def test_group_by_pipe_inlining_and_soundness(monkeypatch):
    from convtools._base import BaseConversion

    R = c.ReduceFuncs
    rows = [{"g": 4, "a": {"b": 10}, "v": 1}, {"g": 4, "a": {"b": 10}, "v": 2}]
    key = c.item("g")
    left = c.this.pipe(key)
    right = key.pipe(c.this)

    # Full identity-pipe matrix in both group_by and aggregate directions.
    for by_expr in (key, left, right):
        for out_expr in (key, left, right):
            assert c.group_by(by_expr).aggregate(
                (out_expr, R.Count())
            ).execute(rows) == [(4, 2)]

    # Compound, chained, default=, non-identity, and nested group_by cases.
    assert c.group_by(key).aggregate(
        (c.this.pipe(key + 1), c.this.pipe((key, key)), R.Count())
    ).execute(rows) == [(5, (4, 4), 2)]
    assert c.group_by(key).aggregate(
        (
            c.this.pipe(c.this.pipe(key + 1)),
            c.this.pipe(c.this.pipe((key, key))),
            R.Count(),
        )
    ).execute(rows) == [(5, (4, 4), 2)]
    assert c.group_by(key).aggregate(
        R.Sum(c.item("v"), where=False, default=left)
    ).execute(rows) == [4]
    assert c.group_by(c.call_func(str, key)).aggregate(
        (key.pipe(str), R.Count())
    ).execute(rows) == [("4", 2)]
    assert c.group_by(c.item("a", "b")).aggregate(
        (c.item("a").pipe(c.item("b")), R.Count())
    ).execute(rows) == [(10, 2)]
    assert c.group_by(key).aggregate(
        (
            left,
            R.Array(c.this).pipe(
                c.group_by(c.item("v")).aggregate((c.this.pipe(c.item("v")),))
            ),
        )
    ).execute(rows) == [(4, [(1,), (2,)])]

    # Per-row pipe helper is eliminated inside aggregate reducers.
    agg_fn = c.aggregate(R.Sum(c.item("v").pipe(int))).gen_converter()
    assert agg_fn(rows) == 3
    assert not any(
        n.startswith("pipe") for n in _get_generated_sources(agg_fn)
    )

    # Two-channel reducer pipes passing non-local what_code must not reorder
    # global reads or NameErrors via Rule 2 (direct or nested).
    monkeypatch.setattr(BaseConversion, "ctx_factory", dict)

    def make_mutator(globals_dict):
        def mutate_g():
            globals_dict["g"] = 123
            return "done"

        return mutate_g

    for nested in (False, True):
        inner = (c.call_func(lambda fn: fn(), c.input_arg("mut")), c.this)
        body = (
            c.this.pipe(c.this.pipe(inner)) if nested else c.this.pipe(inner)
        )
        fn = c.aggregate(
            c.escaped_string("g").pipe((body, R.Count()))
        ).gen_converter()
        mut = make_mutator(fn.__globals__)
        fn.__globals__["g"] = 42
        assert fn([1], mut=mut) == (("done", 42), 1)
        del fn.__globals__["g"]
        with pytest.raises(NameError):
            fn([1], mut=mut)
        assert "g" not in fn.__globals__

    # Pipe helpers inside Grouper must not capture Grouper locals or _none.
    for leaked in ("data_", "agg_data_0_", "_none"):
        fn_leak = c.aggregate(
            (
                R.Count(),
                R.Array(c.this.pipe(c.escaped_string(f"(input_, {leaked})"))),
            )
        ).gen_converter()
        with pytest.raises(NameError):
            fn_leak([1, 2])

    # Mixing an inlinable PipeConversion key across a raw c.inline_expr
    # boundary fails loud with ConversionException.
    for piped_key in (c.this.pipe(c.item("g")), c.item("g").pipe(str)):
        with pytest.raises(c.ConversionException):
            c.group_by(piped_key).aggregate(
                c.inline_expr("{}").pass_args(piped_key)
            ).gen_converter()
