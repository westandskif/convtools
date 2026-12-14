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


def test_sort_input_dependent_reverse_with_labels_and_input_args():
    short_rows = [{"a": 1, "b": 2}, {"a": 2, "b": 1}]
    long_rows = [{"a": 1, "b": 2}, {"a": 2, "b": 1}, {"a": 1, "b": 0}]
    mixed_key = (c.item("a").desc(), c.item("b"))
    expected = {
        (False, False): c.this.sort(key=mixed_key, reverse=False).execute(
            short_rows
        ),
        (True, False): c.this.sort(key=mixed_key, reverse=False).execute(
            long_rows
        ),
        (True, True): c.this.sort(key=mixed_key, reverse=True).execute(
            long_rows
        ),
    }
    conv = (
        c.this.add_label("cfg")
        .item("rows")
        .sort(
            key=mixed_key,
            reverse=(c.this.len() > c.input_arg("n"))
            & c.label("cfg").item("enabled"),
        )
        .gen_converter()
    )
    assert (
        conv({"rows": long_rows, "enabled": True}, n=2)
        == expected[(True, True)]
    )
    assert (
        conv({"rows": long_rows, "enabled": False}, n=2)
        == expected[(True, False)]
    )
    assert (
        conv({"rows": short_rows, "enabled": True}, n=2)
        == expected[(False, False)]
    )


def test_sort_input_dependent_reverse_evaluates_upstream_once():
    class BatchBox:
        def __init__(self, batches):
            self._batches = iter(batches)
            self.reads = 0

        @property
        def rows(self):
            self.reads += 1
            return next(self._batches)

    first_batch = [(1, 2), (2, 1), (1, 0)]
    rev_ifm = c.if_multiple((c.input_arg("r"), True), else_=False)
    for key in (
        None,
        lambda x: x[0],
        c.item(0),
        (c.item(0).desc(), c.item(1)),
    ):
        expected = c.this.sort(key=key, reverse=True).execute(first_batch)
        for rev_expr, kwargs in (
            (c.this.len() > 2, {}),
            (rev_ifm, {"r": True}),
        ):
            box = BatchBox([first_batch, [(9, 9)]])
            conv = (
                c.attr("rows").sort(key=key, reverse=rev_expr).gen_converter()
            )
            assert conv(box, **kwargs) == expected
            assert box.reads == 1

    # Comprehension elements and aggregate stateful upstream each evaluate once
    elem_calls = 0

    def count_elem(x):
        nonlocal elem_calls
        elem_calls += 1
        return x

    assert c.list_comp(c.call_func(count_elem, c.this)).sort(
        reverse=rev_ifm
    ).execute([2, 1, 3], r=True) == [3, 2, 1]
    assert elem_calls == 3

    agg_box = BatchBox([[1, 3, 2], [9]])
    conv_agg_box = c.aggregate(
        c.input_arg("box")
        .attr("rows")
        .sort(reverse=c.ReduceFuncs.Count() > c.call_func(max, c.this))
    ).gen_converter()
    assert conv_agg_box([0, 0, 0, 0], box=agg_box) == [3, 2, 1]
    assert agg_box.reads == 1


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
    for inp, expected in (([2, 1], [1, 2]), ([2, 1, 3], [3, 2, 1])):
        res = conv(inp)
        assert res == expected_type(expected) and isinstance(
            res, expected_type
        )

    rows = [{"a": 1, "b": 2}, {"a": 2, "b": 1}, {"a": 1, "b": 0}]
    res_multi = (
        comp_fn(c.this).sort(key=mixed_key, reverse=rev_len).execute(rows)
    )
    assert res_multi == expected_type(
        c.this.sort(key=mixed_key, reverse=True).execute(rows)
    )
    assert isinstance(res_multi, expected_type)

    for rev, kwargs in ((True, {}), (c.input_arg("r"), {"r": True})):
        res = comp_fn(c.this).sort(reverse=rev).execute([2, 1, 3], **kwargs)
        assert res == expected_type([3, 2, 1]) and isinstance(
            res, expected_type
        )


def test_sort_iterators_and_iterables_with_input_dependent_reverse():
    assert c.iter(c.this).sort(reverse=c.call_func(max, c.this) > 2).execute(
        [2, 1, 3]
    ) == [3, 2, 1]
    assert c.filter(c.this > 0).sort(
        reverse=c.call_func(max, c.this) > 2
    ).execute([-1, 2, 1, 3]) == [3, 2, 1]

    rows = [(1, 2), (2, 1), (1, 0)]
    for key in (
        None,
        lambda x: x[0],
        c.item(0),
        c.item(0).desc(),
        (c.item(0).desc(), c.item(1)),
    ):
        exp_rev = c.this.sort(key=key, reverse=True).execute(rows)
        exp_fwd = c.this.sort(key=key, reverse=False).execute(rows)
        conv_max = c.this.sort(
            key=key,
            reverse=c.call_func(max, c.this) > c.input_arg("threshold"),
        ).gen_converter()
        assert conv_max(iter(rows), threshold=(1, 9)) == exp_rev
        assert conv_max(iter(rows), threshold=(9, 9)) == exp_fwd

        # Caller list is never mutated in place
        original = list(rows)
        assert (
            c.this.sort(key=key, reverse=c.this.len() > 2).execute(original)
            == exp_rev
        )
        assert original == rows

    # dict preserves mapping access; tuple, set, and custom iterator subclass
    for key in (None, c.this, (c.this.desc(), c.this)):
        conv_dict = c.this.sort(
            key=key, reverse=c.item("a") > 0
        ).gen_converter()
        assert conv_dict({"a": 1, "b": 2}) == c.this.sort(
            key=key, reverse=True
        ).execute(["a", "b"])
        assert conv_dict({"a": 0, "b": 2}) == c.this.sort(
            key=key, reverse=False
        ).execute(["a", "b"])

    conv_len = c.this.sort(reverse=c.this.len() > 2).gen_converter()
    assert conv_len((2, 1, 3)) == [3, 2, 1]
    assert conv_len((2, 1)) == [1, 2]
    assert conv_len({2, 1, 3}) == [3, 2, 1]

    # Custom list subclass implementing Iterator must still materialize
    class IterList(list):
        def __init__(self, items):
            super().__init__(items)
            self._it = iter(list(items))

        def __iter__(self):
            return self

        def __next__(self):
            return next(self._it)

    conv_iter_sub = c.this.sort(
        reverse=c.call_func(max, c.this) > 2
    ).gen_converter()
    assert conv_iter_sub(IterList([2, 1, 3])) == [3, 2, 1]

    # Custom iterator whose metaclass defines __eq__ matching list must still
    # materialize (exact identity check, not equality membership)
    class ListEqMeta(type):
        def __eq__(cls, other):
            return other is list or super().__eq__(other)

        __hash__ = type.__hash__

    class ListEqIter(metaclass=ListEqMeta):
        def __init__(self, items):
            self._it = iter(items)

        def __iter__(self):
            return self

        def __next__(self):
            return next(self._it)

    assert conv_iter_sub(ListEqIter([1, 3, 2])) == [3, 2, 1]


def test_sort_group_by_and_aggregate_with_input_dependent_reverse():
    gb = c.group_by(c.this).aggregate(c.ReduceFuncs.Count())
    conv_max = gb.sort(
        reverse=c.call_func(max, c.this) > c.input_arg("n")
    ).gen_converter()
    assert conv_max([1, 1, 2], n=1) == [2, 1]
    assert conv_max([1, 1, 2], n=5) == [1, 2]
    assert gb.sort(reverse=c.this.len() > 1).execute([1, 1, 2]) == [2, 1]
    assert (
        c.aggregate([c.ReduceFuncs.Sum(c.this), c.ReduceFuncs.Count()])
        .sort(reverse=c.this.len() > 1)
        .execute([1, 1, 2])
    ) == [4, 3]

    gb_tuple = gb.as_type(tuple)
    for rev, kwargs, expected in (
        (False, {}, [1, 2]),
        (True, {}, [2, 1]),
        (c.input_arg("r"), {"r": True}, [2, 1]),
        (c.this.len() > 1, {}, [2, 1]),
    ):
        res = gb_tuple.sort(reverse=rev).execute([1, 1, 2], **kwargs)
        assert res == expected and isinstance(res, list)

    agg_calls = 0

    def wrap_once(items):
        nonlocal agg_calls
        agg_calls += 1
        return list(items)

    conv = (
        c.aggregate(c.call_func(wrap_once, c.ReduceFuncs.Array(c.this)))
        .sort(reverse=c.this.len() > 1)
        .gen_converter()
    )
    assert conv([1, 3, 2]) == [3, 2, 1]
    assert agg_calls == 1


def test_sort_reducer_backed_reverse_paths():
    # Reducer + input-dependent reverse materializes iterators across all paths
    rows = [(1, 2), (3, 1), (1, 0)]
    for key, max_expr, data in (
        (None, c.call_func(max, c.this), [1, 3, 2]),
        (c.item(0), c.call_func(max, c.this.iter(c.item(0))), rows),
        (
            (c.item(0), c.item(1).desc()),
            c.call_func(max, c.this.iter(c.item(0))),
            rows,
        ),
    ):
        conv_agg = c.aggregate(
            c.input_arg("rows").sort(
                key=key, reverse=c.ReduceFuncs.Count() > max_expr
            )
        ).gen_converter()
        expected_rev = c.this.sort(key=key, reverse=True).execute(data)
        expected_fwd = c.this.sort(key=key, reverse=False).execute(data)
        assert conv_agg([0, 0, 0, 0], rows=list(data)) == expected_rev
        assert conv_agg([0, 0, 0, 0], rows=iter(data)) == expected_rev
        assert conv_agg([0, 0], rows=iter(data)) == expected_fwd

    # Mixed-direction sort with reducer-only reverse (aggregate, group_by, nested)
    mixed = (c.item(0), c.item(1).desc())
    conv_mixed_agg = c.aggregate(
        c.input_arg("rows").sort(key=mixed, reverse=c.ReduceFuncs.Count() > 2)
    ).gen_converter()
    assert conv_mixed_agg([0, 0, 0], rows=[(1, 2), (1, 1)]) == [(1, 1), (1, 2)]
    assert conv_mixed_agg([0, 0], rows=[(1, 2), (1, 1)]) == [(1, 2), (1, 1)]

    conv_mixed_gb = (
        c.group_by(c.this)
        .aggregate(
            c.this.sort(
                key=(c.this, c.this.desc()),
                reverse=c.ReduceFuncs.Count() > 1,
            )
        )
        .gen_converter()
    )
    assert conv_mixed_gb([(2, 1), (2, 1), (3, 1)]) == [[2, 1], [1, 3]]

    histogram = c.group_by(c.this).aggregate((c.this, c.ReduceFuncs.Count()))
    conv_nested_gb_sort = (
        c.group_by(c.this)
        .aggregate(
            histogram.sort(
                key=(c.item(1).desc(), c.item(0)),
                reverse=c.ReduceFuncs.Count() > 1,
            )
        )
        .gen_converter()
    )
    assert conv_nested_gb_sort([(1, 2, 1), (1, 2, 1), (3, 1)]) == [
        [(2, 1), (1, 2)],
        [(1, 1), (3, 1)],
    ]

    # Reducer-only reverse with substring-colliding input_arg and nested
    # independently bound sort avoid spurious iterator materialization
    events = []

    class RecordingIter:
        def __init__(self, items):
            self._it = iter(items)
            self._started = False

        def __iter__(self):
            return self

        def __next__(self):
            if not self._started:
                self._started = True
                events.append("items")
            return next(self._it)

    def record_rev(val):
        events.append("reverse")
        return val

    conv_substr = c.aggregate(
        c.input_arg("items").sort(
            reverse=c.call_func(
                record_rev,
                c.ReduceFuncs.Count(where=c.this.is_not(None))
                > c.input_arg("_sort_data_threshold"),
            )
        )
    ).gen_converter()
    assert conv_substr(
        [0, 0], items=RecordingIter([1, 3, 2]), _sort_data_threshold=1
    ) == [3, 2, 1]
    assert events == ["reverse", "items"]

    events.clear()
    conv_indep = c.aggregate(
        c.input_arg("items").sort(
            reverse=c.call_func(
                record_rev,
                c.input_arg("other").sort(reverse=c.this.len() > 2).item(0)
                > c.ReduceFuncs.Count(where=c.this.is_not(None)),
            )
        )
    ).gen_converter()
    assert conv_indep(
        [0, 0], items=RecordingIter([1, 3, 2]), other=[3, 1, 2]
    ) == [3, 2, 1]
    assert events == ["reverse", "items"]


def test_sort_reducer_loop_input_remapping_invariants():
    # Shared compound piped reducer deduplicates across sort(reverse=...)
    # for arithmetic, ordinary f-string, and escaped f-string expressions
    for value_expr, expected_val in (
        (c.item(0) + 1, 2),
        (c.inline_expr('len(f"ID-{{{}}}")').pass_args(c.item(0)), 4),
        (c.inline_expr('len(f"\\t{{{}}}")').pass_args(c.item(0)), 2),
    ):
        seeds = iter([0, 100])
        calls = 0

        def add_counted(a, b):
            nonlocal calls
            calls += 1
            return a + b

        total = value_expr.pipe(
            c.reduce(add_counted, c.this, initial=lambda: next(seeds))
        )
        res = (
            c.group_by(c.this)
            .aggregate((total, c.this.sort(reverse=total > c.this.len())))
            .execute([(1, 3, 2), (1, 3, 2)])
        )
        expected_total = expected_val * 2
        assert res == [(expected_total, [3, 2, 1])]
        assert calls == 2
        assert next(seeds) == 100

    # Deep 600-term piped reducer, standalone reverse, and escaped f-string
    # compile without RecursionError
    deep_piped = c.inline_expr("{}" + "+0" * 600).pass_args(c.item(0))
    assert (
        c.group_by(c.this)
        .aggregate(
            c.this.sort(
                reverse=deep_piped.pipe(c.ReduceFuncs.Sum(c.this))
                > c.this.len()
            )
        )
        .execute([(1, 3, 2)])
    ) == [[1, 2, 3]]

    deep_rev = c.inline_expr("{}" + "+0" * 600).pass_args(c.this.len()) > 2
    assert c.this.sort(reverse=deep_rev).execute([2, 1, 3]) == [3, 2, 1]

    deep_esc_fstr = c.inline_expr(
        'len(f"\\t{{{}' + "+0" * 600 + '}}")'
    ).pass_args(c.item(0))
    assert (
        c.group_by(c.this)
        .aggregate(
            c.this.sort(
                reverse=deep_esc_fstr.pipe(c.ReduceFuncs.Sum(c.this))
                >= c.this.len()
            )
        )
        .execute([(10, 1, 2)])
    ) == [[10, 2, 1]]

    # Parameterized grouped-sort remapping invariants (where, initial, MaxRow,
    # precedence, nested wrapped sort, lambda/kwarg/dict/comp scopes, f-strings)
    def kw_identity(*, _sort_data):
        return _sort_data

    for key, rev_expr, data, expected in (
        (
            None,
            c.ReduceFuncs.Count(where=c.item(0) > 0) >= c.this.len(),
            [(1, 2), (1, 2), (0, 3)],
            [[2, 1], [0, 3]],
        ),
        (
            (c.this, c.this.desc()),
            c.ReduceFuncs.Count(where=c.item(0) > 0) >= c.this.len(),
            [(1, 2), (1, 2), (0, 3)],
            [[2, 1], [0, 3]],
        ),
        (
            None,
            c.ReduceFuncs.Sum(c.item(0), initial=c.item(1), default=0)
            > c.this.len(),
            [(1, 2), (0, 1)],
            [[2, 1], [0, 1]],
        ),
        (
            None,
            c.ReduceFuncs.MaxRow(c.item(0)).item(1) > c.this.len(),
            [(1, 3), (1, 2)],
            [[3, 1], [1, 2]],
        ),
        (
            None,
            (c.item(0) + 1).pipe(c.ReduceFuncs.Sum(c.this * 2)) > c.this.len(),
            [(1, 3, 2)],
            [[3, 2, 1]],
        ),
        (
            None,
            c.this.sort(
                reverse=c.ReduceFuncs.Count(where=c.item(0) > 0) > 1
            ).item(0)
            > 1,
            [(1, 2), (1, 2), (1, 3)],
            [[2, 1], [1, 3]],
        ),
        (
            None,
            c.call_func(kw_identity, _sort_data=c.item(0)).pipe(
                c.ReduceFuncs.Sum(c.this)
            )
            > c.this.len(),
            [(4, 1, 2), (0, 2, 1)],
            [[4, 2, 1], [0, 1, 2]],
        ),
        (
            None,
            c.inline_expr("(lambda _sort_data, x={v}: _sort_data + x)(0)")
            .pass_args(v=c.item(0))
            .pipe(c.ReduceFuncs.Sum(c.this))
            > c.this.len(),
            [(4, 1, 2), (0, 2, 1)],
            [[4, 2, 1], [0, 1, 2]],
        ),
        (
            None,
            c.inline_expr(
                "next(iter({{lambda _sort_data: _sort_data: {v}}}.values()))"
            )
            .pass_args(v=c.item(0))
            .pipe(c.ReduceFuncs.Sum(c.this))
            > c.this.len(),
            [(4, 1, 2), (0, 2, 1)],
            [[4, 2, 1], [0, 1, 2]],
        ),
        (
            None,
            c.inline_expr('f"a\\nb{{{v}}}\\t\\"{{{v}}}"')
            .pass_args(v=c.item(0))
            .pipe(c.ReduceFuncs.First(c.this))
            .len()
            > c.this.len(),
            [(10, 1, 2)],
            [[10, 2, 1]],
        ),
        (
            None,
            c.inline_expr('f"_sort_data={{{v}}}"')
            .pass_args(v=c.item(0))
            .pipe(c.ReduceFuncs.First(c.this))
            == c.naive("_sort_data=5"),
            [(5, 1, 2), (1, 3, 2)],
            [[5, 2, 1], [1, 2, 3]],
        ),
    ):
        assert (
            c.group_by(c.this)
            .aggregate(c.this.sort(key=key, reverse=rev_expr))
            .execute(data)
        ) == expected

    # Compound pipe combining reducer and post-loop c.this, chained pipes into
    # reducers, and unremapped input_arg
    conv_mixed_pipe = (
        c.group_by(c.this)
        .aggregate(
            c.this.sort(
                reverse=c.item(0).pipe(
                    c.ReduceFuncs.Sum(c.this.len()) > c.this.len()
                )
            )
        )
        .gen_converter()
    )
    assert conv_mixed_pipe([((1, 2), (0, 9)), ((1, 2), (0, 9))]) == [
        [(1, 2), (0, 9)]
    ]
    assert conv_mixed_pipe([((1, 2), (0, 9))]) == [[(0, 9), (1, 2)]]

    conv_chained = (
        c.group_by(c.this)
        .aggregate(
            c.this.sort(
                reverse=c.item(0)
                .pipe(c.this + 1)
                .pipe(c.ReduceFuncs.Sum(c.this) > c.this)
            )
        )
        .gen_converter()
    )
    assert conv_chained([(2, 1), (2, 1)]) == [[2, 1]]
    assert conv_chained([(2, 1)]) == [[1, 2]]

    conv_unremapped = c.aggregate(
        c.input_arg("rows").sort(
            reverse=c.input_arg("x").pipe(c.ReduceFuncs.Sum(c.this))
            > c.this.len()
        )
    ).gen_converter()
    assert conv_unremapped([0, 0], rows=iter([1, 3, 2]), x=2) == [3, 2, 1]
    assert conv_unremapped([0, 0], rows=iter([1, 3, 2]), x=1) == [1, 2, 3]


def test_sort_lexical_scopes_and_grouper_keys():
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

    # Grouper key AST substitution (shared, distinct, and with c.PREV)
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

    prev_key = c.this.sort(reverse=c.this.len() > c.PREV.len()).as_type(tuple)
    grouped = c.group_by(prev_key).aggregate((prev_key, c.ReduceFuncs.Count()))
    assert c.iter(c.cumulative(c.naive([0, 0]), grouped)).as_type(
        list
    ).execute(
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

    # Nested input-dependent sort outside aggregation
    nested_conv = c.this.sort(
        reverse=c.this.sort(reverse=c.this.len() > 2).item(0) > 1
    ).gen_converter()
    assert nested_conv([2, 1, 3]) == [3, 2, 1]
    assert nested_conv([2, 1]) == [1, 2]
