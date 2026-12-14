from types import SimpleNamespace

import pytest

from convtools import conversion as c
from convtools._ordering import SortingKeyConversion
from convtools.contrib.tables import Table

from .utils import get_code_str


def test_ordering():
    data = [
        {"a": None, "b": 1},
        {"a": 2, "b": 2},
        {"a": 2, "b": 3},
        {"a": 2, "b": 4},
        {"a": 1, "b": 4},
        {"a": None, "b": 2},
    ]
    converter = c.this.sort(
        key=(
            c.item("a").asc(none_last=True),
            (c.item("b") % c.input_arg("x")).desc(),
        )
    ).gen_converter()
    result = converter(data, x=3)
    assert result == [
        {"a": 1, "b": 4},
        {"a": 2, "b": 2},
        {"a": 2, "b": 4},
        {"a": 2, "b": 3},
        {"a": None, "b": 2},
        {"a": None, "b": 1},
    ]

    converter = c.this.sort(
        key=(
            c.item("a").desc(none_first=True),
            (c.item("b") % c.input_arg("x")).desc(),
        )
    ).gen_converter()
    result = converter(data, x=10)
    assert result == [
        {"a": None, "b": 2},
        {"a": None, "b": 1},
        {"a": 2, "b": 4},
        {"a": 2, "b": 3},
        {"a": 2, "b": 2},
        {"a": 1, "b": 4},
    ]

    converter = c.this.sort(
        key=(
            c.item("a").asc(none_first=True),
            c.item("b").desc(),
        ),
        reverse=True,
    ).gen_converter()
    result = converter(data)
    assert result == [
        {"a": 2, "b": 2},
        {"a": 2, "b": 3},
        {"a": 2, "b": 4},
        {"a": 1, "b": 4},
        {"a": None, "b": 1},
        {"a": None, "b": 2},
    ]

    converter = c.this.sort(key=c.item("b")).gen_converter()
    result = converter(data)
    assert result == [
        {"a": None, "b": 1},
        {"a": 2, "b": 2},
        {"a": None, "b": 2},
        {"a": 2, "b": 3},
        {"a": 2, "b": 4},
        {"a": 1, "b": 4},
    ] and "]," not in get_code_str(converter)

    converter = c.this.sort(
        key=(c.item("b"), c.item(c.input_arg("field")))
    ).gen_converter()
    result = converter(data, field="b")
    assert result == [
        {"a": None, "b": 1},
        {"a": 2, "b": 2},
        {"a": None, "b": 2},
        {"a": 2, "b": 3},
        {"a": 2, "b": 4},
        {"a": 1, "b": 4},
    ]

    class A:
        def __init__(self, v):
            self.a = v

        __hash__ = None

        def __eq__(self, v):
            return self.a == v

    attr_data = [A(2), A(1), A(3)]

    converter = c.this.sort(key=c.attr("a")).gen_converter()
    result = converter(attr_data)
    assert result == [A(1), A(2), A(3)]

    converter = c.this.sort(key=c.attr("a").desc()).gen_converter()
    result = converter(attr_data)
    assert result == [A(3), A(2), A(1)]

    result = sorted(
        data,
        key=c.sorting_key(c.item("a").desc(none_last=True), c.item("b")),
    )
    assert result == [
        {"a": 2, "b": 2},
        {"a": 2, "b": 3},
        {"a": 2, "b": 4},
        {"a": 1, "b": 4},
        {"a": None, "b": 1},
        {"a": None, "b": 2},
    ]
    result = sorted(
        data,
        key=c.sorting_key(c.item(c.escaped_string("'b'"))),
    )
    assert result == [
        {"a": None, "b": 1},
        {"a": 2, "b": 2},
        {"a": None, "b": 2},
        {"a": 2, "b": 3},
        {"a": 2, "b": 4},
        {"a": 1, "b": 4},
    ]

    class A:
        def __init__(self, v):
            self.a = v

        __hash__ = None
        __iter__ = None

        def __eq__(self, v):
            return self.a == v

        def __getitem__(self, k):
            return getattr(self, k)

    data = [A(2), A(1), A(3)]
    result = c.this.sort(key=(c.item("a"), c.attr("a"))).execute(
        data, debug=True
    )
    assert result == [A(1), A(2), A(3)]


def test_asc_desc_do_not_mutate():
    k = c.item("a")
    k2 = k.desc()
    assert k2 is not k
    assert k.output_hints == 0
    data = [{"a": 1}, {"a": 2}]
    assert c.this.sort(key=k).execute(data) == [{"a": 1}, {"a": 2}]
    assert c.this.sort(key=k2).execute(data) == [{"a": 2}, {"a": 1}]

    k3 = k.asc(none_last=True)
    assert k3 is not k
    assert k.output_hints == 0
    assert c.this.sort(key=k).execute(data) == [{"a": 1}, {"a": 2}]

    this_desc = c.this.desc()
    assert this_desc is not c.this
    assert c.this.output_hints == 0

    sk = SortingKeyConversion((k,))
    assert sk.try_get_key_or_index(k) is not None


def test_pipe_ordering_hints():
    assert c.this.sort(key=c.this.pipe(int).desc()).execute(
        ["1", "3", "2"]
    ) == [
        "3",
        "2",
        "1",
    ]
    assert c.this.sort(
        key=c.item("a").pipe(c.this).asc(none_last=True)
    ).execute([{"a": None}, {"a": 2}]) == [{"a": 2}, {"a": None}]
    data = [{"a": 1}, {"a": 2}]
    assert c.this.sort(key=c.item("a").pipe(c.this.desc()).asc()).execute(
        data
    ) == [{"a": 1}, {"a": 2}]
    assert c.this.sort(key=c.item("a").desc().pipe(c.this).asc()).execute(
        data
    ) == [{"a": 1}, {"a": 2}]


def test_last_ordering_hint_wins():
    assert c.this.sort(key=c.this.desc().asc()).execute([1, 3, 2]) == [1, 2, 3]
    assert c.this.sort(key=c.this.asc().desc()).execute([1, 3, 2]) == [3, 2, 1]
    assert c.this.sort(key=c.this.pipe(int).desc().asc()).execute(
        ["1", "3", "2"]
    ) == ["1", "2", "3"]
    assert c.this.sort(key=c.this.pipe(int).asc().desc()).execute(
        ["1", "3", "2"]
    ) == ["3", "2", "1"]

    assert c.this.sort(
        key=c.this.pipe(c.this.desc(none_last=True)).asc()
    ).execute([1, 3, 2]) == [1, 2, 3]
    with pytest.raises(TypeError):
        c.this.sort(
            key=c.this.pipe(c.this.desc(none_last=True)).asc()
        ).execute([1, None, 2])
    assert c.this.sort(key=c.this.desc().asc(none_last=True)).execute(
        [1, None, 2]
    ) == [1, 2, None]
    assert c.this.sort(
        key=c.this.pipe(c.this.desc()).asc(none_last=True)
    ).execute([1, None, 2]) == [1, 2, None]
    with pytest.raises(TypeError):
        c.this.sort(key=c.this.desc(none_last=True).asc()).execute(
            [1, None, 2]
        )
    assert c.this.output_hints == 0


def test_ordering_exceptions():
    with pytest.raises(ValueError):
        c.this.asc(none_first=True, none_last=True)
    with pytest.raises(ValueError):
        c.this.desc(none_first=True, none_last=True)


def test_ordering_callable_key():
    """Test sort with callable conversion keys like c.this."""
    # c.this as key (was broken before fix - ThisConversion is callable)
    converter = c.this.sort(key=c.this).gen_converter()
    assert converter([3, 1, 2]) == [1, 2, 3]

    # Lambda function as key (should still work)
    converter = c.this.sort(key=lambda x: -x).gen_converter()
    assert converter([3, 1, 2]) == [3, 2, 1]


def test_sort_runtime_callable_via_input_arg_call():
    result = c.this.sort(key=c.input_arg("f").call(c.this)).execute(
        [3, 1, 2], f=lambda x: -x
    )
    assert result == [3, 2, 1]


def test_sort_chained_lookup_key():
    data = [{"a": {"b": 2}, "b": 0}, {"a": {"b": 1}, "b": 9}]
    result = c.this.sort(key=c.item("a").item("b")).execute(data)
    assert result == [{"a": {"b": 1}, "b": 9}, {"a": {"b": 2}, "b": 0}]

    attr_data = [
        SimpleNamespace(a=SimpleNamespace(b=2), b=0),
        SimpleNamespace(a=SimpleNamespace(b=1), b=9),
    ]
    result = c.this.sort(key=c.attr("a").attr("b")).execute(attr_data)
    assert [row.a.b for row in result] == [1, 2]

    mixed = [
        SimpleNamespace(a={"b": 2}),
        SimpleNamespace(a={"b": 1}),
    ]
    result = c.this.sort(key=c.attr("a").item("b")).execute(mixed)
    assert [row.a["b"] for row in result] == [1, 2]

    direct_key = c.item("a")
    sk_direct = SortingKeyConversion((direct_key,))
    assert sk_direct.try_get_key_or_index(sk_direct.keys[0]) is not None
    assert "operator_itemgetter" in get_code_str(
        c.this.sort(key=direct_key).gen_converter()
    )

    this_item = c.this.item("a")
    sk_this = SortingKeyConversion((this_item,))
    assert sk_this.try_get_key_or_index(sk_this.keys[0]) is not None

    chained_key = c.item("a").item("b")
    sk_chained = SortingKeyConversion((chained_key,))
    assert sk_chained.try_get_key_or_index(sk_chained.keys[0]) is None
    chained_code = get_code_str(c.this.sort(key=chained_key).gen_converter())
    assert "operator_itemgetter" not in chained_code
    assert "sorting_key" in chained_code


def test_sort_dotted_attr_name():
    a = SimpleNamespace(x=SimpleNamespace(y=20))
    b = SimpleNamespace(x=SimpleNamespace(y=10))
    setattr(a, "x.y", 1)
    setattr(b, "x.y", 2)
    data = [a, b]
    assert [c.attr("x.y").execute(r) for r in data] == [1, 2]

    result = c.sort(c.attr("x.y")).execute(data)
    assert [getattr(r, "x.y") for r in result] == [1, 2]

    result = c.sort(c.attr(c.input_arg("n"))).execute(data, n="x.y")
    assert [getattr(r, "x.y") for r in result] == [1, 2]

    dotted_code = get_code_str(c.this.sort(key=c.attr("x.y")).gen_converter())
    assert "operator_attrgetter" not in dotted_code
    input_arg_code = get_code_str(
        c.this.sort(key=c.attr(c.input_arg("n"))).gen_converter()
    )
    assert "operator_attrgetter" not in input_arg_code

    converter = c.this.sort(key=c.attr("a")).gen_converter()
    assert "operator_attrgetter" in get_code_str(converter)
    sk = SortingKeyConversion((c.attr("a"),))
    assert sk.try_get_key_or_index(sk.keys[0]) is not None
    sk_dotted = SortingKeyConversion((c.attr("x.y"),))
    assert sk_dotted.try_get_key_or_index(sk_dotted.keys[0]) is None
    sk_input = SortingKeyConversion((c.attr(c.input_arg("n")),))
    assert sk_input.try_get_key_or_index(sk_input.keys[0]) is None


def test_sort_key_list_equals_tuple():
    data = [
        {"a": 1, "b": 2},
        {"a": 1, "b": 1},
        {"a": 0, "b": 9},
    ]
    expected = c.this.sort(key=(c.item("a"), c.item("b").desc())).execute(data)
    result = c.this.sort(key=[c.item("a"), c.item("b").desc()]).execute(data)
    assert result == expected
    assert expected == [
        {"a": 0, "b": 9},
        {"a": 1, "b": 2},
        {"a": 1, "b": 1},
    ]

    none_data = [{"a": None}, {"a": 1}, {"a": 2}]
    none_expected = c.this.sort(
        key=(c.item("a").desc(none_last=True),)
    ).execute(none_data)
    none_list = c.this.sort(key=[c.item("a").desc(none_last=True)]).execute(
        none_data
    )
    assert none_list == none_expected


def test_sort_without_key():
    assert c.this.sort().execute([3, 1, 2]) == [1, 2, 3]
    assert c.this.sort(reverse=True).execute([3, 1, 2]) == [3, 2, 1]


def test_sort_unsupported_key_type():
    with pytest.raises(TypeError, match="callable"):
        c.this.sort(key=123)


def test_sort_empty_key_sequence():
    with pytest.raises(ValueError, match="key sequence is empty"):
        c.this.sort(key=[])
    with pytest.raises(ValueError, match="key sequence is empty"):
        c.this.sort(key=())


def test_sort_rejects_callable_in_key_sequence():
    with pytest.raises(TypeError, match="key sequence elements"):
        c.this.sort(key=(c.item("a"), lambda x: -x["b"]))
    with pytest.raises(TypeError, match="key sequence elements"):
        c.this.sort(key=[c.item("a"), str])
    with pytest.raises(TypeError, match="key sequence elements"):
        c.sorting_key(c.item("a"), lambda x: 1)

    assert c.this.sort(key=(c.item(0), c.this)).execute(
        [(1, "b"), (1, "a"), (0, "c")]
    ) == [(0, "c"), (1, "a"), (1, "b")]
    assert c.this.sort(key=(c.item("a").desc(), 5)).execute(
        [{"a": 1}, {"a": 3}, {"a": 2}]
    ) == [{"a": 3}, {"a": 2}, {"a": 1}]


def test_none_hint_key_evaluated_once():
    data = [{"a": 2}, {"a": 1}, {"a": None}]
    n = {"n": 0}

    def counter(row):
        n["n"] += 1
        return row["a"]

    result = c.this.sort(
        key=c.call_func(counter, c.this).asc(none_last=True)
    ).execute(data)
    assert n["n"] == len(data)
    assert result == [{"a": 1}, {"a": 2}, {"a": None}]

    n["n"] = 0
    result = sorted(
        data,
        key=c.sorting_key(c.call_func(counter, c.this).asc(none_last=True)),
    )
    assert n["n"] == len(data)
    assert result == [{"a": 1}, {"a": 2}, {"a": None}]

    data = [
        {"id": "a", "it": iter([2, None])},
        {"id": "b", "it": iter([1, 1])},
    ]
    result = c.this.sort(
        key=c.call_func(next, c.item("it")).asc(none_last=True)
    ).execute(data)
    assert [row["id"] for row in result] == ["b", "a"]


def test_none_hint_key_sees_preceding_label():
    key = c.sorting_key(
        c.this.pipe(c.this, label_output="x"),
        c.label("x").asc(none_last=True),
    )
    assert key(1) == (1, False, 1)
    assert key(None) == (None, True, None)

    result = c.this.sort(
        key=(
            c.item("a").pipe(c.naive(0), label_input="a"),
            c.label("a").asc(none_last=True),
        )
    ).execute([{"a": 2}, {"a": None}, {"a": 1}])
    assert result == [{"a": 1}, {"a": 2}, {"a": None}]


def test_sort_desc_uses_reverse_fast_path():
    converter = c.this.sort(key=c.item("a").desc()).gen_converter()
    code = get_code_str(converter)
    assert "operator_itemgetter" in code
    assert "reverse=True" in code
    assert "ReversedOrdering" not in code
    assert converter([{"a": 1}, {"a": 3}, {"a": 2}]) == [
        {"a": 3},
        {"a": 2},
        {"a": 1},
    ]

    attr_code = get_code_str(
        c.this.sort(key=c.attr("a").desc()).gen_converter()
    )
    assert "operator_attrgetter" in attr_code
    assert "reverse=True" in attr_code
    assert "ReversedOrdering" not in attr_code


def test_sort_mixed_direction_multi_pass_code():
    mixed = c.this.sort(key=(c.item("a").desc(), c.item("b"))).gen_converter()
    mixed_code = get_code_str(mixed)
    assert mixed_code.count("data_.sort(") == 2
    assert mixed_code.index("itemgetter('b')") < mixed_code.index(
        "itemgetter('a')"
    )
    assert "ReversedOrdering" not in mixed_code
    assert mixed([{"a": 1, "b": 2}, {"a": 2, "b": 1}, {"a": 1, "b": 1}]) == [
        {"a": 2, "b": 1},
        {"a": 1, "b": 1},
        {"a": 1, "b": 2},
    ]

    both_desc = c.this.sort(
        key=(c.item("a").desc(), c.item("b").desc())
    ).gen_converter()
    both_code = get_code_str(both_desc)
    assert "sorted(" in both_code
    assert "reverse=True" in both_code
    assert "data_.sort(" not in both_code
    assert "ReversedOrdering" not in both_code

    three = c.this.sort(
        key=(c.item("a").desc(), c.item("b"), c.item("c").desc()),
        reverse=True,
    ).gen_converter()
    three_code = get_code_str(three)
    assert three_code.count("data_.sort(") == 3
    # last-to-first: c ascending, b reversed, a ascending
    c_pos = three_code.index("itemgetter('c')")
    b_pos = three_code.index("itemgetter('b')")
    a_pos = three_code.index("itemgetter('a')")
    assert c_pos < b_pos < a_pos
    assert "reverse=True" in three_code[b_pos:a_pos]
    assert "ReversedOrdering" not in three_code

    gen_result = c.this.sort(key=(c.item("a").desc(), c.item("b"))).execute(
        {"a": i, "b": -i} for i in range(3)
    )
    assert gen_result == [
        {"a": 2, "b": -2},
        {"a": 1, "b": -1},
        {"a": 0, "b": 0},
    ]


def test_sort_runtime_and_static_reverse():
    data = [{"a": 1, "b": 2}, {"a": 2, "b": 1}, {"a": 1, "b": 0}]
    desc_key = c.item("a").desc()
    mixed_key = (c.item("a").desc(), c.item("b"))
    static_desc_true = c.this.sort(key=desc_key, reverse=True).execute(data)
    static_desc_false = c.this.sort(key=desc_key, reverse=False).execute(data)
    static_mixed_true = c.this.sort(key=mixed_key, reverse=True).execute(data)
    static_mixed_false = c.this.sort(key=mixed_key, reverse=False).execute(
        data
    )

    runtime = c.this.sort(key=desc_key, reverse=c.input_arg("r"))
    runtime_mixed = c.this.sort(key=mixed_key, reverse=c.input_arg("r"))
    assert runtime.execute(data, r=True) == static_desc_true
    assert runtime.execute(data, r=False) == static_desc_false
    assert runtime_mixed.execute(data, r=True) == static_mixed_true
    assert runtime_mixed.execute(data, r=False) == static_mixed_false
    assert "ReversedOrdering" not in get_code_str(runtime.gen_converter())
    assert "ReversedOrdering" not in get_code_str(
        runtime_mixed.gen_converter()
    )

    assert c.this.sort(key=c.item("a"), reverse=1).execute(
        [{"a": 1}, {"a": 2}]
    ) == [{"a": 2}, {"a": 1}]
    assert c.this.sort(key=c.item("a"), reverse=2).execute(
        [{"a": 1}, {"a": 2}]
    ) == [{"a": 2}, {"a": 1}]
    assert c.this.sort(key=c.item("a"), reverse=None).execute(
        [{"a": 2}, {"a": 1}]
    ) == [{"a": 1}, {"a": 2}]
    with pytest.raises(TypeError):
        c.this.sort(key=c.item("a"), reverse=1.5)

    class IndexZero:
        def __bool__(self):
            return True

        def __index__(self):
            return 0

    assert c.this.sort(key=c.this, reverse=c.input_arg("r")).execute(
        [2, 1, 3], r=IndexZero()
    ) == [1, 2, 3]


def test_sorting_key_still_uses_reversed_ordering():
    sk = SortingKeyConversion((c.item("a").desc(),))
    assert "ReversedOrdering" in get_code_str(sk.gen_converter())
    result = sorted(
        [{"a": 1}, {"a": 3}, {"a": 2}],
        key=c.sorting_key(c.item("a").desc()),
    )
    assert result == [{"a": 3}, {"a": 2}, {"a": 1}]


@pytest.mark.parametrize(
    "key,short_data,long_data",
    [
        (None, [2, 1], [2, 1, 3]),
        (
            lambda x: x["a"],
            [{"a": 2}, {"a": 1}],
            [{"a": 2}, {"a": 1}, {"a": 3}],
        ),
        (
            c.item("a"),
            [{"a": 2}, {"a": 1}],
            [{"a": 2}, {"a": 1}, {"a": 3}],
        ),
        (
            c.item("a").desc(),
            [{"a": 2}, {"a": 1}],
            [{"a": 2}, {"a": 1}, {"a": 3}],
        ),
        (
            (c.item("a").desc(), c.item("b")),
            [{"a": 1, "b": 2}, {"a": 2, "b": 1}],
            [{"a": 1, "b": 2}, {"a": 2, "b": 1}, {"a": 1, "b": 0}],
        ),
    ],
    ids=["no-key", "callable-key", "single-asc", "single-desc", "multi-pass"],
)
@pytest.mark.parametrize(
    "rev_expr,is_if_multiple",
    [
        (c.this.len() > 2, False),
        (c.naive({}).item("k", default=c.this.len() > 2), False),
        (c.if_multiple((c.input_arg("r"), True), else_=False), True),
    ],
    ids=["len", "hidden-getitem", "if-multiple"],
)
def test_sort_input_dependent_reverse_all_paths(
    key, short_data, long_data, rev_expr, is_if_multiple
):
    conv = c.sort(key=key, reverse=rev_expr).gen_converter()
    exp_short_false = c.this.sort(key=key, reverse=False).execute(short_data)
    exp_long_false = c.this.sort(key=key, reverse=False).execute(long_data)
    exp_long_true = c.this.sort(key=key, reverse=True).execute(long_data)
    if is_if_multiple:
        assert conv(long_data, r=False) == exp_long_false
        assert conv(long_data, r=True) == exp_long_true
    else:
        assert conv(short_data) == exp_short_false
        assert conv(long_data) == exp_long_true


def test_sort_input_dependent_reverse_special_forms():
    conv_this_sort = c.this.sort(reverse=c.this.len() > 2).gen_converter()
    assert conv_this_sort([2, 1]) == [1, 2]
    assert conv_this_sort([2, 1, 3]) == [3, 2, 1]

    conv_item0 = c.sort(reverse=c.this.item(0) > 0).gen_converter()
    assert conv_item0([-1, 3, 2]) == [-1, 2, 3]
    assert conv_item0([1, 3, 2]) == [3, 2, 1]

    short_rows = [{"a": 1, "b": 2}, {"a": 2, "b": 1}]
    long_rows = [{"a": 1, "b": 2}, {"a": 2, "b": 1}, {"a": 1, "b": 0}]
    mixed_key = (c.item("a").desc(), c.item("b"))
    conv_multi_arg_label = (
        c.this.add_label("cfg")
        .item("rows")
        .sort(
            key=mixed_key,
            reverse=(c.this.len() > c.input_arg("n"))
            & c.label("cfg").item("enabled"),
        )
        .gen_converter()
    )
    assert conv_multi_arg_label(
        {"rows": long_rows, "enabled": True}, n=2
    ) == c.this.sort(key=mixed_key, reverse=True).execute(long_rows)
    assert conv_multi_arg_label(
        {"rows": long_rows, "enabled": False}, n=2
    ) == c.this.sort(key=mixed_key, reverse=False).execute(long_rows)
    assert conv_multi_arg_label(
        {"rows": short_rows, "enabled": True}, n=2
    ) == c.this.sort(key=mixed_key, reverse=False).execute(short_rows)


def test_sort_input_dependent_reverse_evaluates_upstream_once():
    calls = 0

    def counter(items):
        nonlocal calls
        calls += 1
        return list(items)

    conv = (
        c.call_func(counter, c.this)
        .sort(reverse=c.this.len() > 2)
        .gen_converter()
    )
    assert conv([2, 1, 3]) == [3, 2, 1]
    assert calls == 1

    # Hidden input usage with 0 reported uses (IfMultiple) must not inline
    # upstream call_func(next, ...) or double-consume batches
    rev_ifm = c.if_multiple((c.input_arg("r"), True), else_=False)
    conv_next = c.call_func(next, c.this).sort(reverse=rev_ifm).gen_converter()
    batches = iter([[2, 1, 3], [9, 8]])
    assert conv_next(batches, r=True) == [3, 2, 1]
    assert next(batches) == [9, 8]

    # ListComp with IfMultiple reverse evaluates comprehension once
    elem_calls = 0

    def count_elem(x):
        nonlocal elem_calls
        elem_calls += 1
        return x

    conv_comp_ifm = (
        c.list_comp(c.call_func(count_elem, c.this))
        .sort(reverse=rev_ifm)
        .gen_converter()
    )
    assert conv_comp_ifm([2, 1, 3], r=True) == [3, 2, 1]
    assert elem_calls == 3


@pytest.mark.parametrize(
    "comp_fn,expected_type",
    [(c.list_comp, list), (c.tuple_comp, tuple)],
    ids=["list_comp", "tuple_comp"],
)
def test_sort_comprehensions_with_input_dependent_reverse(
    comp_fn, expected_type
):
    rev_len = c.this.len() > 2
    mixed_key = (c.item("a").desc(), c.item("b"))

    conv = comp_fn(c.this).sort(reverse=rev_len).gen_converter()
    res_short = conv([2, 1])
    res_long = conv([2, 1, 3])
    assert res_short == expected_type([1, 2])
    assert isinstance(res_short, expected_type)
    assert res_long == expected_type([3, 2, 1])
    assert isinstance(res_long, expected_type)

    rows = [{"a": 1, "b": 2}, {"a": 2, "b": 1}, {"a": 1, "b": 0}]
    multi_conv = (
        comp_fn(c.this).sort(key=mixed_key, reverse=rev_len).gen_converter()
    )
    res_multi = multi_conv(rows)
    assert res_multi == expected_type(
        c.this.sort(key=mixed_key, reverse=True).execute(rows)
    )
    assert isinstance(res_multi, expected_type)

    # Static and InputArg reverse keep generator optimization
    for rev in (True, c.input_arg("r")):
        code = get_code_str(comp_fn(c.this).sort(reverse=rev).gen_converter())
        assert "[" not in code
        assert "tuple((" not in code and "tuple(_" not in code


def test_sort_group_by_and_aggregate_with_input_dependent_reverse():
    assert (
        c.group_by(c.this)
        .aggregate(c.ReduceFuncs.Count())
        .sort(reverse=c.call_func(max, c.this) > 1)
        .execute([1, 1, 2])
    ) == [2, 1]
    assert (
        c.group_by(c.this)
        .aggregate(c.ReduceFuncs.Count())
        .sort(reverse=c.call_func(max, c.this) > 5)
        .execute([1, 1, 2])
    ) == [1, 2]
    assert (
        c.group_by(c.this)
        .aggregate(c.ReduceFuncs.Count())
        .sort(reverse=c.this.len() > 1)
        .execute([1, 1, 2])
    ) == [2, 1]
    assert (
        c.aggregate([c.ReduceFuncs.Sum(c.this), c.ReduceFuncs.Count()])
        .sort(reverse=c.this.len() > 1)
        .execute([1, 1, 2])
    ) == [4, 3]

    # Static reverse on group_by keeps generator fast path
    static_gb_code = get_code_str(
        c.group_by(c.this)
        .aggregate(c.ReduceFuncs.Count())
        .sort(reverse=True)
        .gen_converter()
    )
    assert "for signature_" in static_gb_code
    assert "[(" not in static_gb_code and "[{" not in static_gb_code
    assert "sorted((" in static_gb_code

    # group_by(...).as_type(tuple).sort(...) preserves list return type
    gb_tuple = (
        c.group_by(c.this).aggregate(c.ReduceFuncs.Count()).as_type(tuple)
    )
    for rev, kwargs, expected in (
        (False, {}, [1, 2]),
        (True, {}, [2, 1]),
        (c.input_arg("r"), {"r": True}, [2, 1]),
        (c.this.len() > 1, {}, [2, 1]),
    ):
        res = gb_tuple.sort(reverse=rev).execute([1, 1, 2], **kwargs)
        assert res == expected and isinstance(res, list)

    # Post-aggregation expression is evaluated once for input-dependent reverse
    agg_calls = 0

    def wrap_once(items):
        nonlocal agg_calls
        agg_calls += 1
        return list(items)

    for rev, kwargs in (
        (c.this.len() > 1, {}),
        (c.if_multiple((c.input_arg("r"), True), else_=False), {"r": True}),
    ):
        agg_calls = 0
        conv = (
            c.aggregate(c.call_func(wrap_once, c.ReduceFuncs.Array(c.this)))
            .sort(reverse=rev)
            .gen_converter()
        )
        assert conv([1, 3, 2], **kwargs) == [3, 2, 1]
        assert agg_calls == 1


def test_sort_iterator_and_generator_with_input_dependent_reverse():
    assert (
        c.iter(c.this)
        .sort(reverse=c.call_func(max, c.this) > 2)
        .execute([2, 1, 3])
    ) == [3, 2, 1]
    assert (
        c.iter(c.this)
        .sort(reverse=c.call_func(max, c.this) > 5)
        .execute([2, 1, 3])
    ) == [1, 2, 3]
    assert (
        c.filter(c.this > 0)
        .sort(reverse=c.call_func(max, c.this) > 2)
        .execute([-1, 2, 1, 3])
    ) == [3, 2, 1]

    rows = [(1, 2), (2, 1), (1, 0)]
    sort_specs = [
        (None, rows),
        (lambda x: x[0], rows),
        (c.item(0), rows),
        (c.item(0).desc(), rows),
        ((c.item(0).desc(), c.item(1)), rows),
    ]
    for key, data in sort_specs:
        conv_max = c.this.sort(
            key=key,
            reverse=c.call_func(max, c.this) > c.input_arg("threshold"),
        ).gen_converter()
        assert conv_max(iter(data), threshold=(1, 9)) == c.this.sort(
            key=key, reverse=True
        ).execute(data)
        assert conv_max(iter(data), threshold=(9, 9)) == c.this.sort(
            key=key, reverse=False
        ).execute(data)

        conv_len = c.this.sort(
            key=key, reverse=c.this.len() > 2
        ).gen_converter()
        assert conv_len(iter(data)) == c.this.sort(
            key=key, reverse=True
        ).execute(data)


def test_sort_non_iterator_iterables_with_input_dependent_reverse():
    # dict preserves mapping access while evaluating reverse across all paths
    for key in (None, c.this, (c.this.desc(), c.this)):
        conv = c.this.sort(key=key, reverse=c.item("a") > 0).gen_converter()
        assert conv({"a": 1, "b": 2}) == c.this.sort(
            key=key, reverse=True
        ).execute(["a", "b"])
        assert conv({"a": 0, "b": 2}) == c.this.sort(
            key=key, reverse=False
        ).execute(["a", "b"])

    # tuple and set preserve behavior
    conv_len = c.this.sort(reverse=c.this.len() > 2).gen_converter()
    assert conv_len((2, 1, 3)) == [3, 2, 1]
    assert conv_len((2, 1)) == [1, 2]
    assert conv_len({2, 1, 3}) == [3, 2, 1]

    # caller list is never mutated in place across all sort paths
    for key in (
        None,
        lambda x: x[0],
        c.item(0),
        (c.item(0).desc(), c.item(1)),
    ):
        original = [(1, 2), (2, 1), (1, 0)]
        snapshot = list(original)
        conv = c.this.sort(key=key, reverse=c.this.len() > 2).gen_converter()
        assert conv(original) == c.this.sort(key=key, reverse=True).execute(
            snapshot
        )
        assert original == snapshot


@pytest.mark.parametrize(
    "key",
    [
        None,
        lambda x: x[0],
        c.item(0),
        (c.item(0).desc(), c.item(1)),
    ],
    ids=["no-key", "callable-key", "single-run", "multi-pass"],
)
@pytest.mark.parametrize(
    "reverse_expr,extra_kwargs",
    [
        (c.this.len() > 2, {}),
        (c.if_multiple((c.input_arg("r"), True), else_=False), {"r": True}),
    ],
    ids=["len", "if_multiple"],
)
def test_sort_low_weight_attr_evaluated_once(key, reverse_expr, extra_kwargs):
    class BatchBox:
        def __init__(self, batches):
            self._batches = iter(batches)
            self.reads = 0

        @property
        def rows(self):
            self.reads += 1
            return next(self._batches)

    first_batch = [(1, 2), (2, 1), (1, 0)]
    second_batch = [(9, 9)]
    box = BatchBox([first_batch, second_batch])
    conv = c.attr("rows").sort(key=key, reverse=reverse_expr).gen_converter()
    assert conv(box, **extra_kwargs) == c.this.sort(
        key=key, reverse=True
    ).execute(first_batch)
    assert box.reads == 1


def test_sort_input_dependent_reverse_lexical_scopes_and_grouper():
    # Reducer in reverse stays inline and accesses enclosing accumulator
    for key in (None, c.this):
        conv_agg = c.aggregate(
            c.input_arg("rows").sort(
                key=key, reverse=c.ReduceFuncs.Count() > c.this.len()
            )
        ).gen_converter()
        assert conv_agg([1, 2, 3, 4], rows=[2, 1, 3]) == [3, 2, 1]
        assert conv_agg([1, 2], rows=[2, 1, 3]) == [1, 2, 3]

    # Reducer with input-dependent where expression stays bound to row_
    assert (
        c.group_by(c.this)
        .aggregate(
            c.this.sort(reverse=c.ReduceFuncs.Count(where=c.item(0) > 0) > 1)
        )
        .execute([(1, 2), (1, 2)])
    ) == [[2, 1]]

    # Table / ColumnScope enclosing row bindings preserved across all paths
    for key, row_a, row_b, exp_a, exp_b in (
        (None, [2, 1, 3], [2, 1], [3, 2, 1], [1, 2]),
        (
            c.item(0),
            [(2, 1), (1, 2), (3, 0)],
            [(2, 1), (1, 2)],
            [(3, 0), (2, 1), (1, 2)],
            [(1, 2), (2, 1)],
        ),
        (
            (c.item(0).desc(), c.item(1)),
            [(1, 2), (2, 1), (1, 0)],
            [(2, 1), (1, 2)],
            [(1, 2), (1, 0), (2, 1)],
            [(2, 1), (1, 2)],
        ),
    ):
        res = list(
            Table.from_rows([("a", "b"), (row_a, row_b)], header=True)
            .update_all(
                c.this.sort(key=key, reverse=c.this.len() > c.col("b").len())
            )
            .into_iter_rows(dict)
        )
        assert res == [{"a": exp_a, "b": exp_b}]

    # Grouper key AST substitution works for shared and distinct equivalent keys
    key = c.this.sort(reverse=c.this.len() > 2).as_type(tuple)
    assert (
        c.group_by(key)
        .aggregate((key, c.ReduceFuncs.Count()))
        .execute([[2, 1], [1, 2]])
    ) == [((1, 2), 2)]
    assert (
        c.group_by(c.this.sort(reverse=c.this.len() > 2).as_type(tuple))
        .aggregate(
            (
                c.this.sort(reverse=c.this.len() > 2).as_type(tuple),
                c.ReduceFuncs.Count(),
            )
        )
        .execute([[2, 1], [1, 2]])
    ) == [((1, 2), 2)]

    # Grouper key AST substitution with enclosing LazyEscapedString (c.PREV)
    prev_key = c.this.sort(reverse=c.this.len() > c.PREV.len()).as_type(tuple)
    grouped = c.group_by(prev_key).aggregate((prev_key, c.ReduceFuncs.Count()))
    cum_spec = c.iter(c.cumulative(c.naive([0, 0]), grouped)).as_type(list)
    assert cum_spec.execute(
        [
            [],
            [[3, 1, 2], [2, 3, 1]],
            [[2, 1], [1, 2], [5, 4]],
            [[2, 1], [1, 2]],
        ]
    ) == [
        [0, 0],
        [((3, 2, 1), 2)],
        [((2, 1), 2), ((5, 4), 1)],
        [((1, 2), 2)],
    ]

    # Nested input-dependent sort rebinds cleanly
    nested_conv = c.this.sort(
        reverse=c.this.sort(reverse=c.this.len() > 2).item(0) > 1
    ).gen_converter()
    assert nested_conv([2, 1, 3]) == [3, 2, 1]
    assert nested_conv([2, 1]) == [1, 2]


def test_sort_static_input_arg_and_label_fast_paths_unchanged():
    mixed_key = (c.item("a").desc(), c.item("b"))

    # No-key sorts inline c.attr("rows") on all Python versions
    for spec, expected_snippet in (
        (c.attr("rows").sort(reverse=True), "sorted(data_.rows,"),
        (c.attr("rows").sort(reverse=c.input_arg("r")), "sorted(data_.rows,"),
        (
            c.this.pipe(
                c.attr("rows").sort(reverse=c.label("r")),
                label_input={"r": c.naive(True)},
            ),
            "sorted(input_.rows,",
        ),
    ):
        code = get_code_str(spec.gen_converter())
        assert expected_snippet in code
        assert "_materialize_if_iterator" not in code
        assert "lambda " not in code

    # Single-run keyed and multi-pass fast paths avoid wrapper/materializer
    for rev, wrap_label in (
        (True, False),
        (c.input_arg("r"), False),
        (c.label("r"), True),
    ):
        single_spec = c.this.sort(key=c.item("a"), reverse=rev)
        multi_spec = c.this.sort(key=mixed_key, reverse=rev)
        if wrap_label:
            single_spec = c.this.pipe(
                single_spec, label_input={"r": c.naive(True)}
            )
            multi_spec = c.this.pipe(
                multi_spec, label_input={"r": c.naive(True)}
            )

        single_code = get_code_str(single_spec.gen_converter())
        assert "sorted(" in single_code
        assert "_materialize_if_iterator" not in single_code
        assert "lambda " not in single_code

        multi_code = get_code_str(multi_spec.gen_converter())
        assert "data_.sort(" in multi_code
        assert "_materialize_if_iterator" not in multi_code
        assert "lambda " not in multi_code
