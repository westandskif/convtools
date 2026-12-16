import functools
import sys

import pytest

from convtools import conversion as c
from convtools._base import BaseConversion, ConversionException, Namespace
from convtools._columns import ColumnScope
from convtools._reducer_sharing import (
    SharingPlan,
    is_pure_projection,
)
from convtools._reducers import SingleExpressionReducer, SumReducer

from .utils import get_code_str


class _CountingDict(dict):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.n = 0

    def __getitem__(self, key):
        self.n += 1
        return super().__getitem__(key)


def test_pure_projection_sharing_aggregate_and_group_by():
    R = c.ReduceFuncs
    data = [_CountingDict({"x": i, "g": i % 2}) for i in range(6)]
    spec = c.aggregate({"s": R.Sum(c.item("x")), "m": R.Max(c.item("x"))})
    assert spec.execute(data) == {"s": 15, "m": 5}
    assert all(row.n == 1 for row in data)

    data = [_CountingDict({"x": i, "g": i % 2}) for i in range(6)]
    spec = c.group_by(c.item("g")).aggregate(
        {
            "g": c.item("g"),
            "s": R.Sum(c.item("x")),
            "m": R.Max(c.item("x")),
        }
    )
    assert spec.execute(data) == [
        {"g": 0, "s": 6, "m": 4},
        {"g": 1, "s": 9, "m": 5},
    ]
    assert all(row.n == 2 for row in data)

    # Arbitrary calls are not shared across distinct sibling reducers; use
    # explicit c.iter(...).pipe(c.aggregate(...)) to pre-project.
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


def test_pure_projection_allowlist_and_exclusions():
    R = c.ReduceFuncs

    class _CountingObj:
        def __init__(self, x, nested=None):
            self._x = x
            self._nested = nested
            self.n = 0

        @property
        def x(self):
            self.n += 1
            return self._x

        @property
        def nested(self):
            self.n += 1
            return self._nested

    # GetAttr chain and mixed GetAttr/GetItem share lookups across reducers.
    objs = [_CountingObj(i, {"v": i * 10}) for i in range(3)]
    res = c.aggregate(
        {
            "sx": R.Sum(c.attr("x")),
            "mx": R.Max(c.attr("x")),
            "sv": R.Sum(c.attr("nested").item("v")),
            "mv": R.Max(c.attr("nested").item("v")),
        }
    ).execute(objs)
    assert res == {"sx": 3, "mx": 2, "sv": 30, "mv": 20}
    assert all(obj.n == 2 for obj in objs)

    # Pure projections with NaiveConversion and InputArg defaults share.
    assert is_pure_projection(c.this)
    assert is_pure_projection(c.item())
    assert is_pure_projection(Namespace(c.item("a"), {}))
    assert is_pure_projection(c.item("a", default=0))
    assert is_pure_projection(c.item("a", default=c.input_arg("d")))
    assert is_pure_projection(c.attr("a", default=c.input_arg("d")))
    assert is_pure_projection(c.item("a").attr("b").item(0))

    # Exclusions: dynamic InputArg index, slice index, computed default, calls.
    assert not is_pure_projection(c.item(c.input_arg("k")))
    assert not is_pure_projection(c.item(slice(1)))
    assert not is_pure_projection(c.item("a", default=c.call_func(list)))
    assert not is_pure_projection(c.call_func(list, c.this))
    assert not is_pure_projection(ColumnScope(c.item("a"), {}))

    rows = [_CountingDict({"a": 1}), _CountingDict({})]
    res = c.aggregate(
        {
            "s": R.Sum(c.item("a", default=c.input_arg("d"))),
            "m": R.Max(c.item("a", default=c.input_arg("d"))),
        }
    ).execute(rows, d=5)
    assert res == {"s": 6, "m": 5}
    assert [row.n for row in rows] == [1, 1]


def test_guard_laziness_and_shared_unguarded():
    R = c.ReduceFuncs

    def boom(x):
        if x is None:
            raise ValueError("excluded row")
        return x

    data = [None, 1, 2, None, 3]
    assert (
        c.aggregate(
            R.Sum(c.call_func(boom, c.this), where=c.this.is_not(None))
        ).execute(data)
        == 6
    )

    # Pure projection bound at root is reused inside guarded sibling reducer.
    rows = [
        _CountingDict({"ok": True, "x": 1}),
        _CountingDict({"ok": False, "x": 2}),
        _CountingDict({"ok": True, "x": 3}),
    ]
    result = c.aggregate(
        {
            "all_": R.Sum(c.item("x")),
            "ok": R.Sum(c.item("x"), where=c.item("ok")),
        }
    ).execute(rows)
    assert result == {"all_": 6, "ok": 4}
    assert [row.n for row in rows] == [2, 2, 2]  # once for "x", once for "ok"

    # Non-projection where= guards are scoped per reducer (not shared across
    # distinct sibling reducers), while pure-projection where= merges and
    # single Average shares its non-projection where= across Sum + Count.
    where_calls = []

    def check(x):
        where_calls.append(x)
        return x > 0

    pred = c.call_func(check, c.item("x"))
    assert c.aggregate(
        {"s": R.Sum(c.item("x"), where=pred), "c": R.Count(where=pred)}
    ).execute([{"x": -1}, {"x": 2}, {"x": 3}]) == {"s": 5, "c": 2}
    assert where_calls == [-1, -1, 2, 2, 3, 3]

    where_calls.clear()
    sep_sum_spec = c.aggregate(
        (R.Sum(c.item("x"), where=pred), R.Sum(c.item("x"), where=pred))
    )
    assert "agg_data__v1" in get_code_str(sep_sum_spec.gen_converter())
    assert sep_sum_spec.execute([{"x": -1}, {"x": 2}, {"x": 3}]) == (5, 5)
    assert where_calls == [-1, -1, 2, 2, 3, 3]

    where_calls.clear()
    assert (
        c.aggregate(R.Average(c.item("x"), where=pred)).execute(
            [{"x": -1}, {"x": 2}, {"x": 4}]
        )
        == 3.0
    )
    assert where_calls == [-1, 2, 4]


def test_init_only_laziness():
    R = c.ReduceFuncs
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
                "first": R.First(c.call_func(f, c.item("x"))),
                "first_n": R.FirstN(1, c.call_func(f, c.item("x"))),
                "sum": R.Sum(c.item("x")),
            }
        )
        .execute(data)
    )
    assert result == [
        {"g": 1, "first": 10, "first_n": [10], "sum": 33},
        {"g": 2, "first": 20, "first_n": [20], "sum": 41},
    ]
    assert calls == [10, 10, 20, 20]

    calls.clear()
    result = (
        c.group_by(c.item("g"))
        .aggregate(
            {
                "g": c.item("g"),
                "d": R.DictFirst(c.item("k"), c.call_func(f, c.item("x"))),
                "dn": R.DictFirstN(
                    1, c.item("k"), c.call_func(f, c.item("x"))
                ),
            }
        )
        .execute(data)
    )
    assert result == [
        {"g": 1, "d": {"a": 10, "b": 12}, "dn": {"a": [10], "b": [12]}},
        {"g": 2, "d": {"a": 20}, "dn": {"a": [20]}},
    ]
    assert calls == [10, 10, 12, 12, 20, 20]


def test_where_value_and_signature_sharing():
    R = c.ReduceFuncs
    data = [
        _CountingDict({"a": 1, "x": 10}),
        _CountingDict({"a": 1, "x": 20}),
    ]
    result = (
        c.group_by(c.item("a"))
        .aggregate({"a": c.item("a"), "s": R.Sum(c.item("a"))})
        .execute(data)
    )
    assert result == [{"a": 1, "s": 2}]
    assert [row.n for row in data] == [1, 1]

    multi = [
        _CountingDict({"a": 1, "b": "x"}),
        _CountingDict({"a": 1, "b": "x"}),
    ]
    result = (
        c.group_by(c.item("a"), c.item("b"))
        .aggregate(
            {"a": c.item("a"), "b": c.item("b"), "s": R.Sum(c.item("a"))}
        )
        .execute(multi)
    )
    assert result == [{"a": 1, "b": "x", "s": 2}]
    assert [row.n for row in multi] == [2, 2]

    # Single-reducer where == value binds privately even for non-projections.
    counts = []

    def counted(x):
        counts.append(x)
        return x > 0

    result = c.aggregate(
        {
            "n": R.Count(),
            "s": R.Sum(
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

    # Pure projection Average + Sum + Count share accumulators and lookups.
    rows = [
        _CountingDict({"x": 1}),
        _CountingDict({"x": None}),
        _CountingDict({"x": 3}),
    ]
    conv = c.aggregate(
        {
            "avg": R.Average(c.item("x")),
            "s": R.Sum(c.item("x")),
            "n": R.Count(c.item("x")),
        }
    )
    assert conv.execute(rows) == {"avg": 2.0, "s": 4, "n": 2}
    assert [row.n for row in rows] == [1, 1, 1]
    assert "agg_data__v2" not in get_code_str(conv.gen_converter())

    # Unweighted Average(f(x)) evaluates f once per row (including None rows).
    calls.clear()
    assert (
        c.aggregate(R.Average(c.call_func(f, c.item("x")))).execute(
            [{"x": 1}, {"x": None}, {"x": 3}]
        )
        == 2.0
    )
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

    # Tuple composite key in DictSum binds once per row.
    code_str = get_code_str(
        c.aggregate(
            R.DictSum((c.item("a"), c.item("b")), c.item("v"))
        ).gen_converter()
    )
    assert "_tmp" in code_str


def test_custom_reduce_and_inline_expr_semantics():
    R = c.ReduceFuncs

    # Pure projection shares between Sum and custom Reduce(callable).
    rows = [_CountingDict({"x": i}) for i in (1, 2, 3)]
    result = c.aggregate(
        {
            "s": R.Sum(c.item("x")),
            "r": c.reduce(lambda acc, v: acc + v, c.item("x"), initial=0),
        }
    ).execute(rows)
    assert result == {"s": 6, "r": 6}
    assert [row.n for row in rows] == [1, 1, 1]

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

    # When an eager sibling hoists a pure projection, InlineExpr reuses it.
    rows = [_CountingDict({"x": i}) for i in (1, 2, 3)]
    spec = c.aggregate(
        {
            "s": R.Sum(c.item("x")),
            "r": c.reduce(
                c.inline_expr("{0} + {1}"),
                c.item("x"),
                initial=0,
            ),
        }
    )
    assert spec.execute(rows) == {"s": 6, "r": 6}
    assert [row.n for row in rows] == [1, 1, 1]

    # Macro-like custom inline_expr without eager sibling stays conservative.
    calls = []

    def track(x):
        calls.append(x)
        return x

    spec = c.aggregate(
        c.reduce(
            c.inline_expr("{0} + {1} + {1}"),
            c.call_func(track, c.this),
            initial=0,
        )
    )
    assert spec.execute([1, 2]) == 6
    assert calls == [1, 1, 2, 2]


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
    R = c.ReduceFuncs
    for spec in [
        c.aggregate(R.Sum(c.item("a"))),
        c.aggregate(R.Count(c.item("a"))),
        c.aggregate(
            {
                "s": R.Sum(c.this),
                "m": R.Max(c.this),
                "c": R.Sum(c.naive(1)),
                "d": R.Max(c.naive(1)),
            }
        ),
        c.aggregate(
            R.DictCountDistinct(
                c.this,
                c.item("v").add_hint(BaseConversion.OutputHints.NOT_NONE),
            )
        ),
        c.aggregate((R.Sum(c.input_arg("k")), R.Max(c.input_arg("k")))),
        c.aggregate(
            (R.Array(c.and_(default=True)), R.Last(c.and_(default=True)))
        ),
        c.group_by(c.naive(1)).aggregate((c.naive(1), R.Sum(c.this))),
    ]:
        assert "_tmp" not in get_code_str(spec.gen_converter())

    for spec in [
        c.aggregate(R.DictCountDistinct(c.this, c.item("v"))),
        c.aggregate(R.DictCountDistinct(c.item("k"), c.item("v"))),
    ]:
        assert "_tmp" in get_code_str(spec.gen_converter())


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
    assert "agg_data__v1" not in get_code_str(same.gen_converter())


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


def test_custom_reducer_subclasses_are_conservative_and_not_structurally_deduped():
    R = c.ReduceFuncs

    # Subclass overriding reduce_lines does not hoist or inherit eagerness.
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

    # Instance-level reduce_lines override also falls back conservatively.
    inst = SumReducer(c.item("x"))
    inst.reduce_lines = _OneBranchValue.reduce_lines
    spec = c.group_by(c.item("g")).aggregate(
        {"g": c.item("g"), "v": inst, "f": R.First(c.item("x"))}
    )
    assert spec.execute([{"g": 1, "x": 1}, {"g": 1}]) == [
        {"g": 1, "v": 0, "f": 1}
    ]

    # Unrecognized template stmt contributes zero.
    assert c.group_by(c.item("g")).aggregate(
        {"g": c.item("g"), "v": _Idle(c.item("x"))}
    ).execute([{"g": 1, "x": 1}, {"g": 1, "x": 99}]) == [{"g": 1, "v": 1}]

    # Mutable SumReducer subclass never structurally deduplicates across
    # distinct instances.
    a, b = c.aggregate(
        (_MutableSumSubclass(c.item("x")), _MutableSumSubclass(c.item("x")))
    ).execute([{"x": 1}, {"x": 2}])
    assert a == [1, 2] and b == [1, 2] and a is not b


def test_unguarded_reducers_evaluated_before_guarded():
    R = c.ReduceFuncs
    with pytest.raises(KeyError, match="missing_a"):
        c.aggregate(
            {
                "a": R.Sum(c.item("missing_a")),
                "b": R.Sum(c.item("missing_b"), where=c.item("x") > 0),
            }
        ).execute([{"x": 1}])

    # Unguarded piped DictSum still runs before guarded sibling reducers.
    with pytest.raises(KeyError, match="missing_a"):
        c.aggregate(
            {
                "a": c.item("missing_a")
                .pipe(c.list_comp(c.this))
                .pipe(R.DictSum(c.item(0), c.item(1))),
                "b": R.Sum(c.item("missing_b"), where=c.item("x") > 0),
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


def test_opt_out_leaks_closed_no_exhaustion_or_aliasing():
    R = c.ReduceFuncs
    it = c.call_func(iter, c.this)

    # 1. Non-projection iterator expressions (including previously leaking
    # wrappers) stay independent across sibling reducers.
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

    # Piped iterators stay independent across sibling reducers.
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
    ]:
        arr, last = spec.execute(data)
        assert [list(x) for x in arr] == [expected]
        assert list(last) == expected

    # 2. Mutable containers (including c.call_func(list, ...) and dynamic
    # slice InputArg indexing) never alias across sibling reducers.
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

    # 3. Non-projection next() calls are not shared across distinct siblings.
    next_it = c.call_func(next, c.input_arg("it"))
    res = c.aggregate({"a": R.Array(next_it), "b": R.Sum(next_it)}).execute(
        [None, None, None], it=iter(range(6))
    )
    assert sorted(res["a"]) != [0, 1, 2] or res["b"] != 3
    assert sum(res["a"]) + res["b"] == sum(range(6))

    # 4. Interior map() in sum/any is never hoisted or exhausted.
    rows = [["1", "2"], ["0"], ["3"]]
    assert c.aggregate(
        (
            R.Sum(c.call_func(sum, c.call_func(map, int, c.this))),
            R.Sum(c.call_func(any, c.call_func(map, int, c.this))),
        )
    ).execute(rows) == (6, 2)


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
    sorted_pct = c.aggregate((R.ArraySorted(x_nn), R.Percentile(50, x_nn)))
    assert "agg_data__v1" in get_code_str(sorted_pct.gen_converter())
    arr_sorted, p50 = sorted_pct.execute([{"x": 3}, {"x": 1}, {"x": 2}])
    assert arr_sorted == [1, 2, 3] and p50 == 2

    # DictCount(x) never shares a slot with Mode(x) or TopK(2, x).
    dc_mode = c.aggregate((R.DictCount(x_nn), R.Mode(x_nn), R.TopK(2, x_nn)))
    code_str = get_code_str(dc_mode.gen_converter())
    assert "agg_data__v1" in code_str
    assert "agg_data__v2" not in code_str  # Mode & TopK still share!
    dc, mode, topk = dc_mode.execute([{"x": "a"}, {"x": "b"}, {"x": "a"}])
    assert dc == {"a": 2, "b": 1} and mode == "a" and topk == ["a", "b"]

    # 2. Safe built-ins deduplicate on pure projections.
    for spec, data, expected in [
        (
            c.aggregate((R.Sum(c.item("x")), R.Average(c.item("x")))),
            [{"x": 2}, {"x": 4}],
            (6, 3.0),
        ),
        (
            c.aggregate(
                (
                    R.Sum(c.item("x"), where=c.item("ok")),
                    R.Average(c.item("x"), where=c.item("ok")),
                )
            ),
            [
                {"x": 2, "ok": True},
                {"x": 9, "ok": False},
                {"x": 4, "ok": True},
            ],
            (6, 3.0),
        ),
        (
            c.aggregate(
                tuple(
                    R.Percentile(p, c.item("x")) for p in (10, 25, 50, 75, 90)
                )
            ),
            [{"x": i} for i in range(5)],
            (0.4, 1.0, 2.0, 3.0, 3.6),
        ),
        (
            c.aggregate((R.Mode(c.item("x")), R.TopK(2, c.item("x")))),
            [{"x": "a"}, {"x": "b"}, {"x": "a"}],
            ("a", ["a", "b"]),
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
        ),
        (
            c.aggregate(
                (R.ArrayDistinct(c.item("x")), R.ArrayDistinct(c.item("x")))
            ),
            [{"x": 1}, {"x": 1}, {"x": 2}],
            ([1, 2], [1, 2]),
        ),
        (
            c.aggregate((R.LastN(2, c.item("x")), R.LastN(2, c.item("x")))),
            [{"x": 1}, {"x": 2}, {"x": 3}],
            ([2, 3], [2, 3]),
        ),
    ]:
        conv = spec.gen_converter()
        code = get_code_str(conv)
        if expected == (6, 3.0):
            # Sum + Average => 2 slots (sum + count), not 3
            assert "agg_data__v2" not in code
        else:
            assert "agg_data__v1" not in code
        res = conv(data)
        assert res == expected
        if isinstance(res[0], list):
            # Post-conversion produces fresh lists even when sharing accumulator
            assert res[0] is not res[1]

    # Dict post-converting reducers share accumulators yet return fresh dicts.
    for make_r in (
        lambda: R.DictCountDistinct(c.item("k"), c.item("v")),
        lambda: R.DictArrayDistinct(c.item("k"), c.item("v")),
        lambda: R.DictLastN(2, c.item("k"), c.item("v")),
    ):
        spec = c.aggregate((make_r(), make_r()))
        assert "agg_data__v1" not in get_code_str(spec.gen_converter())
        d1, d2 = spec.execute([{"k": "a", "v": 1}, {"k": "a", "v": 2}])
        assert d1 == d2 and d1 is not d2

    # 3. Same reducer instance reused under the same recipe always deduplicates.
    shared_arr = R.Array(c.item("x"))
    spec = c.aggregate((shared_arr, shared_arr))
    assert "agg_data__v1" not in get_code_str(spec.gen_converter())
    a, b = spec.execute([{"x": 1}, {"x": 2}])
    assert a == [1, 2] and a is b


def test_single_reducer_average_mode_and_arraysorted_invariants():
    R = c.ReduceFuncs
    not_none = BaseConversion.OutputHints.NOT_NONE

    # _AverageReducer outside aggregate raises ConversionException.
    with pytest.raises(ConversionException):
        R.Average(c.this).gen_converter()

    # Mode / TopK on one-shot iterators and 2-tuple keys (no unpacking).
    calls = []

    def track_sum(x):
        calls.append(x)
        return sum(x)

    v_mode = c.call_func(iter, c.list(c.call_func(track_sum, c.this)))
    res_mode = c.aggregate(R.Mode(v_mode)).execute([iter([1]), iter([2])])
    assert list(res_mode) == [1]
    assert len(calls) == 2

    calls.clear()
    res_topk = c.aggregate(R.TopK(1, v_mode)).execute([iter([1]), iter([2])])
    assert [list(x) for x in res_topk] == [[1]]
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

    # Count(v, where=v) evaluates non-projection v once per row.
    calls.clear()
    v_cnt = c.list(c.call_func(track_sum, c.this))
    assert (
        c.aggregate(R.Count(v_cnt, where=v_cnt)).execute(
            [iter([1]), iter([2])]
        )
        == 2
    )
    assert len(calls) == 2

    # Unweighted Average with comprehensions in value & where, and NOT_NONE.
    avg_comp = c.aggregate(
        R.Average(
            c.item("xs").pipe(c.call_func(sum, c.list_comp(c.this))),
            where=c.item("ys").pipe(c.list_comp(c.this)),
        )
    )
    assert (
        avg_comp.execute(
            [
                {"xs": iter([1, 3]), "ys": iter([1])},
                {"xs": iter([99]), "ys": iter([])},
                {"xs": iter([2, 4]), "ys": iter([1])},
            ]
        )
        == 5.0
    )

    # NOT_NONE-hinted non-projection Average evaluates value once per row.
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
        (
            c.item("a").pipe(reused_avg),
            c.item("b").pipe(reused_avg),
        )
    ).execute([{"a": [2], "b": [10]}, {"a": [4], "b": [20]}]) == (3.0, 15.0)

    scoped_avg = R.Average(c.col("v"))
    assert c.aggregate(
        (
            ColumnScope(scoped_avg, {(None, "v"): "a"}),
            ColumnScope(scoped_avg, {(None, "v"): "b"}),
        )
    ).execute([{"a": 2, "b": 10}, {"a": 4, "b": 20}]) == (3.0, 15.0)

    # WeightedAverage: single render on one-shot iterators + non-None defaults
    # when group is empty OR total weight is 0 (including default=c.item("g")
    # and default=list).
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

    wavg_gb = c.group_by(c.item("g")).aggregate(
        {
            "g": c.item("g"),
            "avg_g": R.Average(c.item("v"), c.item("w"), default=c.item("g")),
            "avg_list": R.Average(c.item("v"), c.item("w"), default=list),
        }
    )
    res_gb = wavg_gb.execute(
        [
            {"g": "zero", "v": 10, "w": 0},
            {"g": "none", "v": None, "w": 1},
            {"g": "ok", "v": 10, "w": 2},
        ]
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


def test_single_reducer_piped_producer_binding():
    R = c.ReduceFuncs

    # 1. Core piped-producer cases on single-use iterator rows.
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

    # 2. Chained 2-stage and 3-stage intermediate pipes evaluate producer once.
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

    # 3. ColumnScope reuse of the same piped Average with two mappings.
    piped_avg = R.Average(c.col("x") + c.col("y"))
    res_scoped = c.aggregate(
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
    ).execute([[1, 2, 3], [4, 5, 6]])
    assert res_scoped == (6.0, 8.0)

    # 4. Unconditional per-row pipe binding fixes conditional keys, IfMultiple,
    # Reduce %(row)s, string-literal dict keys, and InlineExpr lambda params.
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
                R.Last(c.item(0, "__cv_pipe_0__"), where=c.this)
            )
        ).execute([[{"__cv_pipe_0__": 77, "_tmp0_": 98}]])
        == 77
    )
    assert (
        c.aggregate(
            c.list_comp(c.this).pipe(
                R.Last(c.item(0, "_pipe_row"), where=c.this)
            )
        ).execute([[{"_pipe_row": 55}]])
        == 55
    )

    assert (
        c.aggregate(
            c.list_comp(c.this).pipe(
                R.Last(
                    c.inline_expr(
                        "(lambda _pipe_row: _pipe_row[0] + {0})([10])"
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

    # Sibling reading label written in reducer-containing default is rejected.
    with pytest.raises(ConversionException):
        c.aggregate(
            (
                R.Average(c.this, default=R.Count().add_label("fb")),
                c.label("fb"),
            )
        ).gen_converter()

    # Inner reducer argument reading label written in enclosing default is rejected.
    with pytest.raises(ConversionException):
        c.aggregate(
            R.Average(
                c.this,
                where=c.this > 10,
                default=c.naive(5).add_label("outer")
                + R.Sum(c.this + c.label("outer")),
            )
        ).gen_converter()

    # Default reading label written inside inner reducer's argument is rejected.
    with pytest.raises(ConversionException):
        c.aggregate(
            R.Average(
                c.this,
                where=c.this > 10,
                default=R.Sum(c.this.add_label("inner")) + c.label("inner"),
            )
        ).gen_converter()

    # Piped inner reducer inside default reading default's own label is rejected.
    with pytest.raises(ConversionException):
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
        ).gen_converter()


def test_builtin_reducer_subclass_does_not_inherit_sharing_metadata():
    class CustomSum(SumReducer):
        pass

    spec = c.aggregate((CustomSum(c.item("x")), CustomSum(c.item("x"))))
    assert "agg_data__v1" in get_code_str(spec.gen_converter())
    assert spec.execute([{"x": 1}, {"x": 2}]) == (3, 3)


def test_diff_review_d1_regressions():
    R = c.ReduceFuncs

    # 1. DictCount(v, v) shares active key with guard-only value (including
    # comprehensions), while distinct active operands remain independent.
    next_v = c.call_func(next, c.input_arg("it"))
    assert c.aggregate(R.DictCount(next_v, next_v)).execute(
        [None, None], it=iter([7, None])
    ) == {7: 1}

    comp_v = c.tuple_comp(c.this)
    assert c.aggregate(R.DictCount(comp_v, comp_v)).execute(
        [iter([1, 2]), iter([1, 2])]
    ) == {(1, 2): 2}

    it_v = c.call_func(iter, c.this)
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

    # 2. Reducer-based default in Average and WeightedAverage (including 0.0
    # result preservation and single-render weighted average on one-shot rows).
    avg_fallback = c.aggregate(
        R.Average(c.this, where=c.this > 10, default=R.Average(c.this))
    )
    assert avg_fallback.execute([1, 2, 3]) == 2.0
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

    # 3. Unguarded piped DictSum runs before a guarded-first piped reducer.
    with pytest.raises(KeyError, match="unguarded"):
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

    # 4. where == value reuses compiled comprehension object once per row.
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


def test_diamond_and_wide_nested_aggregates_compile_cleanly():
    R = c.ReduceFuncs
    v = c.item("x")
    for _ in range(10):
        v = c.aggregate((R.First(v), R.Last(v)))
    spec_diamond = c.aggregate((R.First(v), R.Last(v)))
    conv = spec_diamond.gen_converter()
    assert "_sharing_output_memo" not in conv.__globals__

    n = 15
    wide = c.aggregate(tuple(R.Sum(c.item(i)) for i in range(n)))
    spec_wide = c.aggregate(
        tuple(R.Max(wide) if i % 2 else R.Min(wide) for i in range(n))
    )
    assert spec_wide.execute([[list(range(n))]]) == (tuple(range(n)),) * n


def test_unhashable_callable_in_call_func():
    class UnhashableCallable:
        __hash__ = None

        def __call__(self, x):
            return x + 1

    fn = UnhashableCallable()
    assert c.aggregate(
        {
            "s": c.ReduceFuncs.Sum(c.call_func(fn, c.this)),
            "m": c.ReduceFuncs.Max(c.call_func(fn, c.this)),
        }
    ).execute([1, 2, 3]) == {"s": 9, "m": 4}

    partial_fn = functools.partial(
        lambda cfg, x: x + cfg.get("delta", 1), {"delta": 2}
    )
    assert c.aggregate(
        {
            "s": c.ReduceFuncs.Sum(c.call_func(partial_fn, c.this)),
            "m": c.ReduceFuncs.Max(c.call_func(partial_fn, c.this)),
        }
    ).execute([1, 2, 3]) == {"s": 12, "m": 5}


@pytest.mark.skipif(sys.version_info < (3, 8), reason="walrus requires 3.8+")
def test_tmp_name_collision_safety():
    R = c.ReduceFuncs
    data = [{"x": 100, "y": 1}, {"x": 200, "y": 2}]

    # _tmp0_ in value walrus, initial=, Reduce(InlineExpr), default=,
    # init-only First, group_by key, and piped producer binding.
    assert c.aggregate(
        {
            "a": R.Sum(
                c.inline_expr("(_tmp0_ := {0}) + 1").pass_args(c.item("x"))
            ),
            "b": R.Max(c.item("y")),
            "c": R.Sum(c.item("y")),
        }
    ).execute(data) == {"a": 302, "b": 2, "c": 3}

    assert c.aggregate(
        {
            "a": R.Sum(
                c.item("y"),
                initial=c.inline_expr("(_tmp0_ := {0})").pass_args(
                    c.item("x")
                ),
            ),
            "b": R.Max(c.item("y")),
        }
    ).execute(data) == {"a": 103, "b": 2}

    assert c.aggregate(
        {
            "a": c.reduce(
                c.inline_expr("{0} + (_tmp0_ := {1})"),
                c.item("x"),
                initial=0,
            ),
            "b": R.Max(c.item("y")),
            "c": R.Sum(c.item("y")),
        }
    ).execute(data) == {"a": 300, "b": 2, "c": 3}

    spec_def = c.aggregate(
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
    assert "_tmp0_ = " not in get_code_str(spec_def.gen_converter())
    assert spec_def.execute(data) == {"a": 99, "b": 2, "c": 3}

    first_gen_expr = c.inline_expr(
        "((_tmp0_ := {}), (_tmp0_ + i for i in range(2)))[1]"
    ).pass_args(c.item("x"))
    spec_first = c.aggregate(
        {"first": R.First(first_gen_expr), "max_y": R.Max(c.item("y"))}
    )
    assert "_tmp0_ = " not in get_code_str(spec_first.gen_converter())
    res = spec_first.execute(data)
    assert list(res["first"]) == [100, 101] and res["max_y"] == 2

    assert c.group_by(
        c.inline_expr("(_tmp0_ := {0})").pass_args(c.item("y"))
    ).aggregate(
        {
            "k": c.inline_expr("(_tmp0_ := {0})").pass_args(c.item("y")),
            "s": R.Sum(c.item("x")),
            "m": R.Max(c.item("x")),
        }
    ).execute(
        data
    ) == [
        {"k": 1, "s": 100, "m": 100},
        {"k": 2, "s": 200, "m": 200},
    ]

    # Piped producer binding avoids user _tmp0_ / _pipe names in walrus,
    # lambdas, and comprehensions.
    spec_pipe_tmp = c.aggregate(
        {
            "pipe_max": c.list_comp(c.this).pipe(
                R.MaxRow(
                    c.inline_expr(
                        "(lambda _pipe, _tmp0_: _pipe + _tmp0_)({0}, {1})"
                    ).pass_args(c.item(0), c.item(1))
                )
            ),
            "walrus": R.Last(
                c.inline_expr("[_tmp0_ for _tmp0_ in {0}]").pass_args(
                    c.list_comp(c.this)
                )
            ),
        }
    )
    assert "_tmp0_ = " not in get_code_str(spec_pipe_tmp.gen_converter())
    assert spec_pipe_tmp.execute([[2, 3], [1, 1]]) == {
        "pipe_max": [2, 3],
        "walrus": [1, 1],
    }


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


def _spec_piped_binding():
    R = c.ReduceFuncs
    return c.aggregate(
        {
            "maxrow": c.list_comp(c.this).pipe(R.MaxRow(c.item(0))),
            "last": c.list_comp(c.this).pipe(R.Last(c.item(0), where=c.this)),
            "avg": c.list_comp(c.this).pipe(R.Average(c.item(0) + c.item(1))),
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
        (_spec_lambda_bind, [{"x": 1, "y": 6}, {"x": 2, "y": 7}]),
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
        (_spec_piped_binding, [[2, 3], [1, 4]]),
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
        (_spec_mutable_siblings, [{"x": 1}]),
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
    path = c.item(*range(depth))
    spec = c.aggregate(
        {
            "a": c.ReduceFuncs.Sum(path),
            "b": c.ReduceFuncs.Max(path),
        }
    )
    converter = spec.gen_converter()
    data = [_deep_getitem_row(1, depth), _deep_getitem_row(2, depth)]
    assert converter(data) == {"a": 3, "b": 2}
