import pytest

from convtools import conversion as c
from convtools._base import Eq, NaiveConversion
from convtools._conversion import _JoinConditions

from .utils import get_code_str


def test_join_conditions():
    join_conditions = _JoinConditions.from_condition(c.LEFT == c.RIGHT)
    assert (
        True
        and join_conditions.inner_loop_conditions == []
        and join_conditions.left_collection_filters == []
        and join_conditions.left_row_hashers == [c.LEFT]
        and join_conditions.pre_filter == []
        and join_conditions.right_collection_filters == []
        and join_conditions.right_row_hashers == [c.RIGHT]
    )

    join_conditions = _JoinConditions.from_condition(
        c.or_(c.LEFT == c.RIGHT, c.LEFT == c.RIGHT)
    )

    c11 = c.LEFT.item(0)
    c12 = c.RIGHT.item(1)
    c21 = c.LEFT.item(1)
    c22 = c.RIGHT.item(0)
    c13 = c.LEFT.item(2) > 10
    c23 = c.RIGHT.item(2) < 10
    c01 = c.input_arg("x") > 100
    join_conditions = _JoinConditions.from_condition(
        c.and_(c11 == c12, c22 == c21, c13).and_(c23, c01)
    )
    assert (
        True
        and join_conditions.inner_loop_conditions == []
        and join_conditions.left_collection_filters == [c13]
        and join_conditions.left_row_hashers == [c11, c21]
        and join_conditions.pre_filter == [c01]
        and join_conditions.right_collection_filters == [c23]
        and join_conditions.right_row_hashers == [c12, c22]
    )
    join_conditions = _JoinConditions.from_condition(
        c.and_(c11 == c12, c22 == c21, c13).and_(c23, c01), how="left"
    )
    assert (
        True
        and join_conditions.inner_loop_conditions == []
        and join_conditions.left_collection_filters == [c13]
        and join_conditions.left_row_hashers == [c11, c21]
        and join_conditions.pre_filter == [c01]
        and join_conditions.right_collection_filters == [c23]
        and join_conditions.right_row_hashers == [c12, c22]
    )
    join_conditions = _JoinConditions.from_condition(
        c.and_(c11 == c12, c22 == c21, c13).and_(c23, c01), how="right"
    )
    assert (
        True
        and join_conditions.swapped
        and join_conditions.how == "left"
        and join_conditions.inner_loop_conditions == []
        and join_conditions.right_collection_filters == [c13]
        and join_conditions.right_row_hashers == [c11, c21]
        and join_conditions.pre_filter == [c01]
        and join_conditions.left_collection_filters == [c23]
        and join_conditions.left_row_hashers == [c12, c22]
    )
    join_conditions = _JoinConditions.from_condition(
        c.and_(c11 == c12, c22 == c21, c13).and_(c23, c01), how="full"
    )
    assert (
        True
        and join_conditions.inner_loop_conditions == []
        and join_conditions.left_collection_filters == [c13]
        and join_conditions.left_row_hashers == [c11, c21]
        and join_conditions.pre_filter == [c01]
        and join_conditions.right_collection_filters == [c23]
        and join_conditions.right_row_hashers == [c12, c22]
    )
    with pytest.raises(AssertionError):
        _JoinConditions.from_condition(c.and_(True, False), how="abc")

    c1 = c.LEFT != c.RIGHT
    join_conditions = _JoinConditions.from_condition(c1)
    assert (
        True
        and join_conditions.inner_loop_conditions == [c1]
        and join_conditions.left_collection_filters == []
        and join_conditions.left_row_hashers == []
        and join_conditions.pre_filter == []
        and join_conditions.right_collection_filters == []
        and join_conditions.right_row_hashers == []
    )

    cond = c.LEFT > c.RIGHT
    join_conditions = _JoinConditions.from_condition(cond)
    assert (
        True
        and join_conditions.inner_loop_conditions == [cond]
        and join_conditions.left_collection_filters == []
        and join_conditions.left_row_hashers == []
        and join_conditions.pre_filter == []
        and join_conditions.right_collection_filters == []
        and join_conditions.right_row_hashers == []
    )

    c1 = c.LEFT == 1
    c2 = c.RIGHT == 1
    c3 = c.input_arg("x") == 1
    join_conditions = _JoinConditions.from_condition(
        c1.and_(c2, c3), how="full"
    )
    assert (
        True
        and join_conditions.inner_loop_conditions == []
        and join_conditions.left_collection_filters == [c1]
        and join_conditions.left_row_hashers == []
        and join_conditions.pre_filter == [c3]
        and join_conditions.right_collection_filters == [c2]
        and join_conditions.right_row_hashers == []
    )

    c1 = c.LEFT + c.RIGHT + 10
    c2 = c.LEFT + 1
    c3 = c.RIGHT + 1
    join_conditions = _JoinConditions.from_condition(c.and_(c1, c2, c3))
    assert (
        True
        and join_conditions.inner_loop_conditions == [c1]
        and join_conditions.left_collection_filters == [c2]
        and join_conditions.left_row_hashers == []
        and join_conditions.pre_filter == []
        and join_conditions.right_collection_filters == [c3]
        and join_conditions.right_row_hashers == []
    )


def test_hash_joins():
    join1 = (
        c.join(c.item(0), c.item(1), c.LEFT.item("id") == c.RIGHT.item("id"))
        .as_type(list)
        .gen_converter(debug=False)
    )
    join1(
        [
            [{"id": i, "value": i + 100} for i in range(3)],
            [{"id": i, "value": i + 200} for i in range(3)],
        ]
    ) == [
        ({"id": 0, "value": 100}, {"id": 0, "value": 200}),
        ({"id": 1, "value": 101}, {"id": 1, "value": 201}),
        ({"id": 2, "value": 102}, {"id": 2, "value": 202}),
    ]

    join2 = (
        c.join(
            c.item(0),
            c.item(1),
            c.and_(
                c.LEFT.item("id") == c.RIGHT.item("ID"),
                c.LEFT.item("value") > 105,
                c.RIGHT.item("value") < 209,
                c.input_arg("flag"),
            ),
        )
        .as_type(list)
        .gen_converter()
    )
    assert join2(
        [
            [{"id": i, "value": i + 100} for i in range(10)],
            [{"ID": i, "value": i + 200} for i in range(10)],
        ],
        flag=True,
    ) == [
        ({"id": 6, "value": 106}, {"ID": 6, "value": 206}),
        ({"id": 7, "value": 107}, {"ID": 7, "value": 207}),
        ({"id": 8, "value": 108}, {"ID": 8, "value": 208}),
    ]
    assert (
        join2(
            [
                [{"id": i, "value": i + 100} for i in range(10)],
                [{"ID": i, "value": i + 200} for i in range(10)],
            ],
            flag=False,
        )
        == []
    )

    join2 = (
        c.join(
            c.item(0),
            c.item(1),
            c.and_(
                c.and_(c.LEFT.item("id") == c.RIGHT.item("ID"), True),
                c.LEFT.item("value") > 105,
                c.RIGHT.item("value") < 209,
                c.input_arg("flag"),
            ),
        )
        .as_type(list)
        .gen_converter(debug=False)
    )
    assert join2(
        [
            [{"id": i, "value": i + 100} for i in range(10)],
            [{"ID": i, "value": i + 200} for i in range(10)],
        ],
        flag=True,
    ) == [
        ({"id": 6, "value": 106}, {"ID": 6, "value": 206}),
        ({"id": 7, "value": 107}, {"ID": 7, "value": 207}),
        ({"id": 8, "value": 108}, {"ID": 8, "value": 208}),
    ]


def test_nested_loop_joins():
    join1 = (
        c.join(
            c.item(0),
            c.item(1),
            c.and_(
                c.LEFT.item("id") - 1 == c.RIGHT.item("ID"),
                c.LEFT.item("value") + 100 < c.RIGHT.item("value"),
                c.LEFT.item("value") > 101,
                c.RIGHT.item("value") < 209,
                c.input_arg("flag"),
            ),
        )
        .as_type(list)
        .gen_converter()
    )
    assert join1(
        [
            [{"id": i, "value": i + 100} for i in range(10)],
            [{"ID": i, "value": 210 - i} for i in range(10)],
        ],
        flag=True,
    ) == [
        ({"id": 3, "value": 103}, {"ID": 2, "value": 208}),
        ({"id": 4, "value": 104}, {"ID": 3, "value": 207}),
        ({"id": 5, "value": 105}, {"ID": 4, "value": 206}),
    ]

    join2 = (
        c.join(
            c.item(0),
            c.item(1),
            c.and_(c.LEFT * c.RIGHT < 30, c.LEFT + c.RIGHT > 8),
        )
        .as_type(list)
        .gen_converter(debug=False)
    )
    assert join2([range(4, 10), range(4, 10)]) == [
        (4, 5),
        (4, 6),
        (4, 7),
        (5, 4),
        (5, 5),
        (6, 4),
        (7, 4),
    ]
    join3 = (
        c.join(c.item(0), c.item(1), Eq(c.LEFT + c.RIGHT, 1))
        .as_type(list)
        .gen_converter(debug=False)
    )
    assert join3(([-1, 0, 1], [2, 1, 1])) == [(-1, 2), (0, 1), (0, 1)]

    join = (
        c.join(
            c.item(0),
            c.item(1),
            c.and_(
                c.LEFT.item("id") <= c.RIGHT.item("ID"),
                c.RIGHT.item("ID") < 3,
            ),
        )
        .as_type(list)
        .gen_converter()
    )
    assert join(
        [
            [{"id": i} for i in range(1)],
            [{"ID": i} for i in range(4)],
        ]
    ) == [
        ({"id": 0}, {"ID": 0}),
        ({"id": 0}, {"ID": 1}),
        ({"id": 0}, {"ID": 2}),
    ]

    join = (
        c.join(
            c.item(0),
            c.item(1),
            c.LEFT.item(0) < c.RIGHT.item(0),
        )
        .as_type(list)
        .gen_converter()
    )
    assert join(
        [
            ((1, 2), (2, 3)),
            ((0, -1), (3, 4)),
        ]
    ) == [((1, 2), (3, 4)), ((2, 3), (3, 4))]


def test_left_join():
    join1 = (
        c.join(
            c.item(0),
            c.item(c.call_func(lambda: 1)),
            c.and_(
                c.LEFT == c.RIGHT,
                c.LEFT + c.RIGHT < c.call_func(lambda: 10),
                c.LEFT > 0,
            ),
            how="left",
        )
        .as_type(list)
        .gen_converter()
    )
    assert join1([(0, 1, 2, 3, 3), (3, 3, 4, 5)]) == [
        (0, None),
        (1, None),
        (2, None),
        (3, 3),
        (3, 3),
        (3, 3),
        (3, 3),
    ]

    conv = (
        c.join(
            c.item("first"),
            c.item("second"),
            (
                c.LEFT.item("name").call_method("lower")
                == c.RIGHT.item("full_name").call_method("lower")
            ),
            how="left",
        )
        .as_type(list)
        .gen_converter(debug=False)
    )
    # fmt: off
    assert conv(
        {
            "first": [
                {"name": "JOHN"},
                {"name": "JOHN"},
                {"name": "bob"},
                {"name": "bob"},
                {"name": "ron"},
                {"name": "ron"},
            ],
            "second": [
                {"full_name": "BOB"},
                {"full_name": "John"},
                {"full_name": "Nick"},
            ],
        }
    ) == [
        ({"name": "JOHN"}, {"full_name": "John"},),
        ({"name": "JOHN"}, {"full_name": "John"},),
        ({"name": "bob"}, {"full_name": "BOB"},),
        ({"name": "bob"}, {"full_name": "BOB"},),
        ({"name": "ron"}, None),
        ({"name": "ron"}, None),
    ]
    # fmt: on

    join = (
        c.join(
            c.item(0),
            c.item(1),
            c.and_(
                c.LEFT.item("id") == c.RIGHT.item("ID"),
                c.input_arg("flag"),
            ),
            how="left",
        )
        .as_type(list)
        .gen_converter(debug=False)
    )
    assert join(
        [
            [{"id": i} for i in range(1)],
            [{"ID": i} for i in range(1)],
        ],
        flag=True,
    ) == [({"id": 0}, {"ID": 0})]
    assert join(
        [
            [{"id": i} for i in range(1)],
            [{"ID": i} for i in range(1)],
        ],
        flag=False,
    ) == [({"id": 0}, None)]


def test_right_join():
    join1 = (
        c.join(
            c.item(0),
            c.item(1),
            c.and_(
                c.LEFT == c.RIGHT,
                c.LEFT + c.RIGHT < 10,
                c.LEFT > 0,
            ),
            how="right",
        )
        .as_type(list)
        .gen_converter(debug=False)
    )
    assert join1([(0, 1, 2, 3, 3), (3, 3, 4, 5)]) == [
        (3, 3),
        (3, 3),
        (3, 3),
        (3, 3),
        (None, 4),
        (None, 5),
    ]

    conv = (
        c.join(
            c.item("first"),
            c.item("second"),
            (
                c.LEFT.item("name").call_method("lower")
                == c.RIGHT.item("full_name").call_method("lower")
            ),
            how="right",
        )
        .as_type(list)
        .gen_converter(debug=False)
    )
    # fmt: off
    assert conv(
        {
            "first": [
                {"name": "JOHN"},
                {"name": "bob"},
                {"name": "ron"},
            ],
            "second": [
                {"full_name": "BOB"},
                {"full_name": "BOB"},
                {"full_name": "John"},
                {"full_name": "Nick"},
                {"full_name": "Nick"},
            ],
        }
    ) == [
        ({"name": "bob"}, {"full_name": "BOB"},),
        ({"name": "bob"}, {"full_name": "BOB"},),
        ({"name": "JOHN"}, {"full_name": "John"},),
        (None, {"full_name": "Nick"}),
        (None, {"full_name": "Nick"}),
    ]
    # fmt: on

    join = (
        c.join(
            c.item(0),
            c.item(1),
            c.and_(
                c.LEFT.item("id") == c.RIGHT.item("ID"),
                c.input_arg("flag"),
            ),
            how="right",
        )
        .as_type(list)
        .gen_converter()
    )
    assert join(
        [
            [{"id": i} for i in range(1)],
            [{"ID": i} for i in range(1)],
        ],
        flag=True,
    ) == [({"id": 0}, {"ID": 0})]
    assert join(
        [
            [{"id": i} for i in range(1)],
            [{"ID": i} for i in range(1)],
        ],
        flag=False,
    ) == [(None, {"ID": 0})]


def test_outer_join():
    join1 = (
        c.join(
            c.item(0),
            c.item(1),
            Eq(c.LEFT, c.RIGHT, 2),
            how="full",
        )
        .as_type(list)
        .gen_converter(debug=False)
    )
    assert join1(([0, 1, 2, 5], [2, 3, 4, 5])) == [
        (0, None),
        (1, None),
        (2, 2),
        (5, None),
        (None, 3),
        (None, 4),
        (None, 5),
    ]
    join2 = (
        c.join(
            c.item(0),
            c.item(1),
            c.and_(
                c.LEFT == c.RIGHT,
                c.LEFT + c.RIGHT < 10,
                c.LEFT > 0,
            ),
            how="full",
        )
        .as_type(list)
        .gen_converter(debug=False)
    )
    assert join2([(10, 7, 8, 0, 1, 2, 3, 3), (3, 3, 4, 5, 8)]) == [
        (10, None),
        (7, None),
        (8, None),
        (0, None),
        (1, None),
        (2, None),
        (3, 3),
        (3, 3),
        (3, 3),
        (3, 3),
        (None, 4),
        (None, 5),
        (None, 8),
    ]
    join = (
        c.join(
            c.item(0),
            c.item(1),
            c.and_(
                c.LEFT.item("id") == c.RIGHT.item("ID"),
                c.input_arg("flag"),
            ),
            how="outer",
        )
        .as_type(list)
        .gen_converter()
    )
    assert join(
        [
            [{"id": i} for i in range(1)],
            [{"ID": i} for i in range(1)],
        ],
        flag=True,
    ) == [({"id": 0}, {"ID": 0})]
    assert join(
        [
            [{"id": i} for i in range(1)],
            [{"ID": i} for i in range(1)],
        ],
        flag=False,
    ) == [
        ({"id": 0}, None),
        (None, {"ID": 0}),
    ]
    assert ")[1]" not in get_code_str(join1)
    assert ")[1]" not in get_code_str(join2)
    assert ")[1]" not in get_code_str(join)


def test_cross_join():
    join1 = (
        c.join(c.item(0), c.item(1), True)
        .as_type(list)
        .gen_converter(debug=False)
    )
    assert join1(([1, 2, 3], [5, 6])) == [
        (1, 5),
        (1, 6),
        (2, 5),
        (2, 6),
        (3, 5),
        (3, 6),
    ]


def test_join_bad_inputs():
    with pytest.raises(ValueError):
        c.join(c.item(0), c.item(1), True, "hz")


def test_join_with_input_args():
    assert (
        c.join(
            c.input_arg("custom_left"),
            c.input_arg("custom_right"),
            c.LEFT == c.RIGHT,
        )
        .as_type(list)
        .execute(None, custom_left=range(3), custom_right=range(3))
    ) == [(0, 0), (1, 1), (2, 2)]


def test_join_with_complex_pipe():
    def f(l):
        return l + [1, 3]

    pipeline = (
        c.aggregate(c.ReduceFuncs.Array(c.item("a")))
        .pipe(c.join(c.this, c.call_func(f, c.this), c.LEFT == c.RIGHT))
        .iter(c.item(1))
        .as_type(list)
    )

    assert pipeline.execute(
        [
            {"a": 1},
            {"a": 2},
            {"a": 3},
        ]
    ) == [1, 1, 2, 3, 3]


def test_full_join_duplicate_object_references():
    """Full join should handle same object appearing multiple times in right input."""
    obj = {"id": 1}
    right_data = [obj, obj, obj]  # Same object 3 times
    left_data = [{"id": 2}]  # No matches

    result = (
        c.join(
            c.item(0),
            c.item(1),
            c.LEFT.item("id") == c.RIGHT.item("id"),
            how="full",
        )
        .as_type(list)
        .gen_converter()
    )([left_data, right_data])

    # All 3 right items should appear as unmatched
    assert result == [
        ({"id": 2}, None),
        (None, {"id": 1}),
        (None, {"id": 1}),
        (None, {"id": 1}),
    ]


def test_full_join_duplicate_object_references_with_matches():
    """Full join with duplicate objects where some match."""
    obj = {"id": 1}
    right_data = [obj, obj, obj]  # Same object 3 times
    left_data = [{"id": 1}]  # Matches all 3

    result = (
        c.join(
            c.item(0),
            c.item(1),
            c.LEFT.item("id") == c.RIGHT.item("id"),
            how="full",
        )
        .as_type(list)
        .gen_converter()
    )([left_data, right_data])

    # All 3 should match - cartesian product
    assert result == [
        ({"id": 1}, {"id": 1}),
        ({"id": 1}, {"id": 1}),
        ({"id": 1}, {"id": 1}),
    ]


def test_full_join_duplicate_object_references_nested_loop():
    """Full join with duplicate objects using nested loop (non-hash) join."""
    obj = {"id": 1}
    right_data = [obj, obj, obj]  # Same object 3 times
    left_data = [{"id": 2}]  # No matches

    # Using a condition that doesn't use equality hashers (nested loop join)
    result = (
        c.join(
            c.item(0),
            c.item(1),
            c.LEFT.item("id") > c.RIGHT.item("id"),
            how="full",
        )
        .as_type(list)
        .gen_converter()
    )([left_data, right_data])

    # id=2 > id=1, so we get 3 matches plus no unmatched
    assert result == [
        ({"id": 2}, {"id": 1}),
        ({"id": 2}, {"id": 1}),
        ({"id": 2}, {"id": 1}),
    ]


def test_full_join_duplicate_object_references_nested_loop_unmatched():
    """Full join with duplicate objects using nested loop where some unmatched."""
    obj = {"id": 1}
    right_data = [obj, obj, obj]  # Same object 3 times
    left_data = [{"id": 0}]  # No matches (0 is not > 1)

    # Using a condition that doesn't use equality hashers (nested loop join)
    result = (
        c.join(
            c.item(0),
            c.item(1),
            c.LEFT.item("id") > c.RIGHT.item("id"),
            how="full",
        )
        .as_type(list)
        .gen_converter()
    )([left_data, right_data])

    # All 3 right items should appear as unmatched
    assert result == [
        ({"id": 0}, None),
        (None, {"id": 1}),
        (None, {"id": 1}),
        (None, {"id": 1}),
    ]


def test_nested_loop_join_with_sized_one_shot_iterator():
    class SizedIterator:
        """Iterator that also implements __len__ (one-shot despite being Sized)."""

        def __init__(self, data):
            self._it = iter(data)
            self._length = len(data)

        def __iter__(self):
            return self

        def __next__(self):
            return next(self._it)

        def __len__(self):
            return self._length

    expected = [(0, 2), (0, 3), (1, 2), (1, 3)]

    inner = c.join(
        c.item(0), c.item(1), c.LEFT < c.RIGHT, how="inner"
    ).gen_converter()
    assert list(inner(([0, 1], SizedIterator([2, 3])))) == expected

    left = c.join(
        c.item(0), c.item(1), c.LEFT < c.RIGHT, how="left"
    ).gen_converter()
    assert list(left(([0, 1], SizedIterator([2, 3])))) == expected

    # containers must still not be copied unnecessarily / must keep working
    assert list(inner(([0, 1], [2, 3]))) == expected


def test_join_pipe_operator_lazy_right():
    assert c.join(
        c.item(0),
        c.item(1),
        c.LEFT.item("b").pipe(c.this - 9).gt(c.RIGHT.item("a") - 1),
        how="inner",
    ).as_type(list).execute([[{"a": 1, "b": 10}], [{"a": 1, "b": 20}]]) == [
        ({"a": 1, "b": 10}, {"a": 1, "b": 20})
    ]
    assert c.join(
        c.item(0),
        c.item(1),
        c.LEFT.item("b").pipe(c.this - 9).lt(c.RIGHT),
        how="inner",
    ).as_type(list).execute([[{"b": 10}], [5, 0, 2]]) == [
        ({"b": 10}, 5),
        ({"b": 10}, 2),
    ]


def test_outer_join_guards_before_hashers():
    L, R = c.LEFT, c.RIGHT
    cond = c.and_(L.is_not(None), R.is_not(None), L.item("id") == R.item("id"))
    data = [None, {"id": 1}]
    pair = [data, data]
    expected_left_right = [(None, None), ({"id": 1}, {"id": 1})]
    expected_full = [
        (None, None),
        ({"id": 1}, {"id": 1}),
        (None, None),
    ]
    assert c.join(c.item(0), c.item(1), cond, how="inner").as_type(
        list
    ).execute(pair) == [({"id": 1}, {"id": 1})]
    assert (
        c.join(c.item(0), c.item(1), cond, how="left")
        .as_type(list)
        .execute(pair)
        == expected_left_right
    )
    assert (
        c.join(c.item(0), c.item(1), cond, how="right")
        .as_type(list)
        .execute(pair)
        == expected_left_right
    )
    assert (
        c.join(c.item(0), c.item(1), cond, how="full")
        .as_type(list)
        .execute(pair)
        == expected_full
    )


def test_outer_join_guards_nested_loop():
    L, R = c.LEFT, c.RIGHT
    cond = c.and_(L.is_not(None), R.is_not(None), L.item("id") < R.item("id"))
    data = [None, {"id": 1}, {"id": 2}]
    pair = [data, data]
    assert c.join(c.item(0), c.item(1), cond, how="left").as_type(
        list
    ).execute(pair) == [
        (None, None),
        ({"id": 1}, {"id": 2}),
        ({"id": 2}, None),
    ]
    assert c.join(c.item(0), c.item(1), cond, how="right").as_type(
        list
    ).execute(pair) == [
        (None, None),
        (None, {"id": 1}),
        ({"id": 1}, {"id": 2}),
    ]
    assert c.join(c.item(0), c.item(1), cond, how="full").as_type(
        list
    ).execute(pair) == [
        (None, None),
        ({"id": 1}, {"id": 2}),
        ({"id": 2}, None),
        (None, None),
        (None, {"id": 1}),
    ]


def test_full_nested_loop_join_guard_only():
    L, R = c.LEFT, c.RIGHT
    result = (
        c.join(
            c.item(0),
            c.item(1),
            c.and_(L.is_not(None), R.is_not(None)),
            how="full",
        )
        .as_type(list)
        .execute([[None, 1], [None, 2]])
    )
    assert result == [(None, None), (1, 2), (None, None)]


def test_full_hash_join_right_guard_rejects_row():
    L, R = c.LEFT, c.RIGHT
    result = (
        c.join(
            c.item(0),
            c.item(1),
            c.and_(R.item("id") != 2, L.item("id") == R.item("id")),
            how="full",
        )
        .as_type(list)
        .execute([[{"id": 1}], [{"id": 1}, {"id": 2}]])
    )
    assert result == [({"id": 1}, {"id": 1}), (None, {"id": 2})]


@pytest.mark.parametrize("how", ["inner", "left", "right", "full"])
@pytest.mark.parametrize(
    "condition",
    [
        c.LEFT.item("id") == c.this.item(2).item("k"),
        c.RIGHT.item("id") == c.this.item(2).item("k"),
        (c.LEFT.item("id") + c.this) == c.RIGHT.item("id"),
        c.LEFT.item("id") == (c.RIGHT.item("id") + c.this),
        c.LEFT.item("id") < c.RIGHT.item("id") + c.this,
    ],
)
def test_join_this_in_row_bound_term_raises(how, condition):
    with pytest.raises(c.ConversionException):
        c.join(c.item(0), c.item(1), condition, how=how).gen_converter()


def test_join_try_except_next_to_left_raises_pipe_works():
    with pytest.raises(c.ConversionException):
        c.join(
            c.item(0),
            c.item(1),
            c.LEFT.item("id")
            == c.try_(c.input_arg("f").item(0)).except_(Exception, value=0),
        ).gen_converter()
    assert c.join(
        c.item(0),
        c.item(1),
        c.LEFT.item("b").pipe(
            c.try_(c.this.item(0)).except_(Exception, value=0)
        )
        == c.RIGHT.item("a"),
    ).as_type(list).execute([[{"b": [1]}], [{"a": 1}]]) == [
        ({"b": [1]}, {"a": 1})
    ]


def test_join_if_multiple_input_arg_still_works():
    result = (
        c.join(
            c.item(0),
            c.item(1),
            c.LEFT.item("x") == c.if_multiple((c.input_arg("f"), 1), else_=2),
        )
        .as_type(list)
        .execute(([{"x": 1}, {"x": 2}], [{"x": 9}]), f=True)
    )
    assert result == [({"x": 1}, {"x": 9})]


def test_join_sentinel_literal_in_bit_carrying_term_compiles():
    c.join(
        c.item(0),
        c.item(1),
        c.LEFT.item("b").pipe(c.this - 9)
        < c.RIGHT.item("__join_input_sentinel_a__"),
    ).gen_converter()


def test_join_comprehension_in_row_bound_term_passes_probe():
    # the element carries FUNCTION_OF_INPUT but renders against the loop
    # variable, so the sentinel probe must let the term through
    result = (
        c.join(
            c.item(0),
            c.item(1),
            c.and_(
                c.LEFT.item("id") == c.RIGHT.item("id"),
                c.LEFT.item("xs").iter(c.this * 2).as_type(list).len() > 1,
            ),
        )
        .as_type(list)
        .execute(
            (
                [{"id": 1, "xs": [1, 2]}, {"id": 2, "xs": [1]}],
                [{"id": 1}, {"id": 2}],
            )
        )
    )
    assert result == [({"id": 1, "xs": [1, 2]}, {"id": 1})]


def test_join_inside_cumulative_reduce_with_prev_compiles():
    c.cumulative(
        c.this,
        c.join(
            c.item(0),
            c.item(1),
            c.LEFT.pipe(c.this + c.PREV) == c.RIGHT,
        ),
    ).gen_converter()


@pytest.mark.parametrize("how", ["inner", "left", "full"])
def test_join_lazy_refs_inside_pipes(how):
    L, R = c.LEFT, c.RIGHT
    data = (
        [{"x": 1, "y": 5}, {"x": 2, "y": 1}],
        [{"y": 1}, {"y": 3}],
    )
    a, b = data[0]
    p, q = data[1]

    def run(cond, expected):
        result = (
            c.join(c.item(0), c.item(1), cond, how=how)
            .as_type(list)
            .execute(data)
        )
        assert result == expected[how]

    run(
        L.item("x").pipe(c.this + L.item("y")) > 5,
        {
            "inner": [(a, p), (a, q)],
            "left": [(a, p), (a, q), (b, None)],
            "full": [(a, p), (a, q), (b, None)],
        },
    )
    run(
        R.item("y").pipe(c.this + R.item("y")) > 5,
        {
            "inner": [(a, q), (b, q)],
            "left": [(a, q), (b, q)],
            "full": [(a, q), (b, q), (None, p)],
        },
    )
    run(
        L.item("x").pipe(c.this * L.item("y")) == R.item("y"),
        {
            "inner": [],
            "left": [(a, None), (b, None)],
            "full": [(a, None), (b, None), (None, p), (None, q)],
        },
    )
    run(
        R.item("y").pipe(c.this * R.item("y")) == L.item("x"),
        {
            "inner": [(a, p)],
            "left": [(a, p), (b, None)],
            "full": [(a, p), (b, None), (None, q)],
        },
    )
    inner_loop_expected = {
        "inner": [(b, p)],
        "left": [(a, None), (b, p)],
        "full": [(a, None), (b, p), (None, q)],
    }
    run(L.item("x").pipe(c.this - R.item("y")) > 0, inner_loop_expected)
    run(
        L.item("x").pipe(c.this - R.item("y"), label_output="z") > 0,
        inner_loop_expected,
    )
    run(
        L.item("x").pipe(c.this).pipe(c.this - R.item("y")) > 0,
        inner_loop_expected,
    )
    run(
        R.item("y").pipe(c.this - L.item("x")) > 0,
        {
            "inner": [(a, q), (b, q)],
            "left": [(a, q), (b, q)],
            "full": [(a, q), (b, q), (None, p)],
        },
    )

    comp_data = ([{"xs": [1, 5]}, {"xs": [2]}], [{"y": 1}, {"y": 3}])
    left1, left2 = comp_data[0]
    right1, right2 = comp_data[1]
    result = (
        c.join(
            c.item(0),
            c.item(1),
            L.item("xs")
            .pipe(c.list_comp(c.this - R.item("y")))
            .pipe(c.call_func(max, c.this))
            > 0,
            how=how,
        )
        .as_type(list)
        .execute(comp_data)
    )
    expected = {
        "inner": [
            (left1, right1),
            (left1, right2),
            (left2, right1),
        ],
        "left": [
            (left1, right1),
            (left1, right2),
            (left2, right1),
        ],
        "full": [
            (left1, right1),
            (left1, right2),
            (left2, right1),
        ],
    }
    assert result == expected[how]


def test_join_full_inner_loop_filter_function_wrap_keeps_left_item():
    """Full-join inner-loop filters that wrap into functions must keep left_item.

    Two labeled pipes AND-ed force the full-join filter pipe into a function
    on every supported Python (uses=6 vs the 3.10 inlining threshold).
    """
    L, R = c.LEFT, c.RIGHT
    data = (
        [{"x": 1, "y": 5}, {"x": 2, "y": 1}],
        [{"y": 1}, {"y": 3}],
    )
    a, b = data[0]
    p, q = data[1]
    cond = (L.item("x").pipe(c.this - R.item("y"), label_output="z1") > 0) & (
        L.item("x").pipe(c.this - R.item("y"), label_output="z2") > 0
    )
    result = (
        c.join(c.item(0), c.item(1), cond, how="full")
        .as_type(list)
        .execute(data)
    )
    assert result == [(a, None), (b, p), (None, q)]

    left = [{"k": 2, "x": 1}, {"k": 1, "x": 2}]
    right = [{"k": 1, "y": 1}, {"k": 2, "y": 3}]
    hash_cond = (
        (L.item("k") == R.item("k"))
        & (L.item("x").pipe(c.this - R.item("y"), label_output="z1") > 0)
        & (L.item("x").pipe(c.this - R.item("y"), label_output="z2") > 0)
    )
    result = (
        c.join(c.item(0), c.item(1), hash_cond, how="full")
        .as_type(list)
        .execute((left, right))
    )
    assert result == [(left[0], None), (left[1], right[0]), (None, right[1])]


def test_join_pipe_hasher_classification():
    L, R = c.LEFT, c.RIGHT
    conditions = (
        L.item("x").pipe(c.this * L.item("y")) == R.item("y"),
        L.item("b").pipe(c.this - 9) == R.item("a"),
        L.item("b").pipe(c.try_(c.this.item(0)).except_(Exception, value=0))
        == R.item("a"),
    )
    for cond in conditions:
        join_conditions = _JoinConditions.from_condition(cond)
        assert len(join_conditions.left_row_hashers) == 1
        assert join_conditions.inner_loop_conditions == []


def test_join_pre_filter_this_binds_to_join_input():
    left = [{"id": 1}, {"id": 2}]
    right = [{"id": 2}, {"id": 3}]
    cond = (c.LEFT.item("id") == c.RIGHT.item("id")) & (
        c.this.item(2) == True  # noqa: E712
    )
    inner_true = [({"id": 2}, {"id": 2})]
    left_true = [({"id": 1}, None), ({"id": 2}, {"id": 2})]
    left_false = [({"id": 1}, None), ({"id": 2}, None)]
    assert (
        c.join(c.item(0), c.item(1), cond, how="inner")
        .as_type(list)
        .execute((left, right, True))
        == inner_true
    )
    assert (
        c.join(c.item(0), c.item(1), cond, how="inner")
        .as_type(list)
        .execute((left, right, False))
        == []
    )
    assert (
        c.join(c.item(0), c.item(1), cond, how="left")
        .as_type(list)
        .execute((left, right, True))
        == left_true
    )
    assert (
        c.join(c.item(0), c.item(1), cond, how="left")
        .as_type(list)
        .execute((left, right, False))
        == left_false
    )


def test_join_condition_with_aggregate_adds_none_arg_once():
    # the condition already carries NONE_USAGE via the nested aggregate, so
    # the join must not append a second `_none` parameter
    result = (
        c.join(
            c.item(0),
            c.item(1),
            c.LEFT.item("xs").pipe(c.aggregate(c.ReduceFuncs.Sum(c.this)))
            == c.RIGHT,
        )
        .as_type(list)
        .execute(([{"xs": [1, 2]}], [3]))
    )
    assert result == [({"xs": [1, 2]}, 3)]


@pytest.mark.parametrize("op", [c.and_, c.eq], ids=["and", "eq"])
def test_join_conditions_empty_op_classification(op):
    for falsy_default in (False, 0, "", []):
        cond = op(default=falsy_default)
        jc = _JoinConditions.from_condition(cond)
        assert len(jc.pre_filter) == 1
        assert jc.pre_filter[0] is cond

        nested = c.and_(op(default=falsy_default))
        jc_nested = _JoinConditions.from_condition(nested)
        assert len(jc_nested.pre_filter) == 1
        assert jc_nested.pre_filter[0] is nested.args[0]

        mixed = c.and_(c.LEFT == c.RIGHT, op(default=falsy_default))
        jc_mixed = _JoinConditions.from_condition(mixed)
        assert len(jc_mixed.pre_filter) == 1
        assert jc_mixed.pre_filter[0] is mixed.args[1]
        assert len(jc_mixed.left_row_hashers) == 1

        for chained in (
            (c.LEFT == c.RIGHT) & op(default=falsy_default),
            (c.LEFT == c.RIGHT).and_(op(default=falsy_default)),
        ):
            jc_chained = _JoinConditions.from_condition(chained)
            assert len(jc_chained.pre_filter) == 1
            if op is c.and_:
                assert isinstance(jc_chained.pre_filter[0], NaiveConversion)
                assert jc_chained.pre_filter[0].value is False
            else:
                assert jc_chained.pre_filter[0] is chained.args[1]
            assert len(jc_chained.left_row_hashers) == 1

    for truthy_default in (True, 1, "x"):
        for cond in (
            op(default=truthy_default),
            c.and_(op(default=truthy_default)),
            op(default=truthy_default) & op(default=truthy_default),
        ):
            jc = _JoinConditions.from_condition(cond)
            assert jc.pre_filter == []

        for cond in (
            c.and_(c.LEFT == c.RIGHT, op(default=truthy_default)),
            (c.LEFT == c.RIGHT) & op(default=truthy_default),
            op(default=truthy_default).and_(c.LEFT == c.RIGHT),
        ):
            jc = _JoinConditions.from_condition(cond)
            assert jc.pre_filter == []
            assert len(jc.left_row_hashers) == 1


def test_join_conditions_single_arg_eq_classification():
    jc_left = _JoinConditions.from_condition(c.eq(c.LEFT.item("ok")))
    assert len(jc_left.left_collection_filters) == 1
    assert not (
        jc_left.right_collection_filters
        or jc_left.inner_loop_conditions
        or jc_left.pre_filter
    )

    jc_right = _JoinConditions.from_condition(c.eq(c.RIGHT.item("ok")))
    assert len(jc_right.right_collection_filters) == 1
    assert not (
        jc_right.left_collection_filters
        or jc_right.inner_loop_conditions
        or jc_right.pre_filter
    )

    jc_both = _JoinConditions.from_condition(c.eq(c.LEFT < c.RIGHT))
    assert len(jc_both.inner_loop_conditions) == 1
    assert jc_both.pre_filter == []

    assert (
        len(_JoinConditions.from_condition(c.eq(c.input_arg("f"))).pre_filter)
        == 1
    )
    assert _JoinConditions.from_condition(c.eq(True)).pre_filter == []
    assert len(_JoinConditions.from_condition(c.eq(False)).pre_filter) == 1

    jc_nested_eq = _JoinConditions.from_condition(c.eq(c.LEFT == c.RIGHT))
    assert len(jc_nested_eq.left_row_hashers) == 1
    assert len(jc_nested_eq.right_row_hashers) == 1
    assert jc_nested_eq.inner_loop_conditions == []

    jc_nested_and = _JoinConditions.from_condition(
        c.eq(c.and_(c.LEFT == c.RIGHT, c.LEFT > 0))
    )
    assert len(jc_nested_and.left_row_hashers) == 1
    assert len(jc_nested_and.right_row_hashers) == 1
    assert len(jc_nested_and.left_collection_filters) == 1


@pytest.mark.parametrize("how", ["inner", "left", "right", "full", "outer"])
@pytest.mark.parametrize("op", [c.and_, c.eq], ids=["and", "eq"])
@pytest.mark.parametrize(
    "make_condition",
    [
        lambda op: op(default=False),
        lambda op: op(default=0),
        lambda op: op(default=""),
        lambda op: op(default=[]),
        lambda op: c.and_(op(default=False)),
        lambda op: c.and_(op(default=True), op(default=False)),
        lambda op: c.and_(c.LEFT == c.RIGHT, op(default=False)),
        lambda op: (c.LEFT == c.RIGHT) & op(default=False),
        lambda op: (c.LEFT == c.RIGHT).and_(op(default=[])),
        lambda op: c.and_(c.LEFT > 0, c.RIGHT < 10, op(default=False)),
    ],
)
def test_join_empty_op_falsy_default(how, op, make_condition):
    expected_by_how = {
        "inner": [],
        "left": [(1, None), (2, None)],
        "right": [(None, 2), (None, 3)],
        "full": [(1, None), (2, None), (None, 2), (None, 3)],
        "outer": [(1, None), (2, None), (None, 2), (None, 3)],
    }
    result = (
        c.join(c.item(0), c.item(1), make_condition(op), how=how)
        .as_type(list)
        .execute(([1, 2], [2, 3]))
    )
    assert result == expected_by_how[how]


@pytest.mark.parametrize("how", ["inner", "left", "right", "full", "outer"])
@pytest.mark.parametrize("op", [c.and_, c.eq], ids=["and", "eq"])
@pytest.mark.parametrize(
    "make_condition",
    [
        lambda op: c.and_(c.input_arg("flag"), op(default=False)),
        lambda op: c.and_(op(default=False), c.input_arg("flag")),
        lambda op: c.and_(
            c.LEFT == c.RIGHT, c.input_arg("flag"), op(default=False)
        ),
    ],
)
def test_join_empty_op_falsy_default_with_dynamic_pre_filter(
    how, op, make_condition
):
    expected_by_how = {
        "inner": [],
        "left": [(1, None), (2, None)],
        "right": [(None, 2), (None, 3)],
        "full": [(1, None), (2, None), (None, 2), (None, 3)],
        "outer": [(1, None), (2, None), (None, 2), (None, 3)],
    }
    conv = (
        c.join(c.item(0), c.item(1), make_condition(op), how=how)
        .as_type(list)
        .gen_converter()
    )
    for flag in (True, False):
        assert conv(([1, 2], [2, 3]), flag=flag) == expected_by_how[how]


@pytest.mark.parametrize("how", ["inner", "left", "right", "full", "outer"])
@pytest.mark.parametrize("op", [c.and_, c.eq], ids=["and", "eq"])
@pytest.mark.parametrize("default", [True, 1, "x"])
def test_join_empty_op_truthy_default(how, op, default):
    data = ([1, 2], [2, 3])
    expected_cross = (
        c.join(c.item(0), c.item(1), True, how=how).as_type(list).execute(data)
    )
    for cond in (
        op(default=default),
        c.and_(op(default=default)),
        op(default=default) & op(default=default),
    ):
        conv = (
            c.join(c.item(0), c.item(1), cond, how=how)
            .as_type(list)
            .gen_converter()
        )
        assert conv(data) == expected_cross
        assert "if (True)" not in get_code_str(conv)

    expected_eq = (
        c.join(c.item(0), c.item(1), c.LEFT == c.RIGHT, how=how)
        .as_type(list)
        .execute(data)
    )
    for cond in (
        c.and_(c.LEFT == c.RIGHT, op(default=default)),
        (c.LEFT == c.RIGHT) & op(default=default),
        op(default=default).and_(c.LEFT == c.RIGHT),
    ):
        conv = (
            c.join(c.item(0), c.item(1), cond, how=how)
            .as_type(list)
            .gen_converter()
        )
        assert conv(data) == expected_eq
        assert "if (True)" not in get_code_str(conv)


@pytest.mark.parametrize("how", ["inner", "left", "right", "full", "outer"])
def test_join_single_arg_eq(how):
    data = ([0, 1, 2], [0, 2, 3])
    for inner in (
        c.LEFT,
        c.RIGHT,
        c.LEFT < c.RIGHT,
        True,
        False,
        c.LEFT == c.RIGHT,
        c.and_(c.LEFT == c.RIGHT, c.LEFT > 0),
    ):
        expected = (
            c.join(c.item(0), c.item(1), inner, how=how)
            .as_type(list)
            .execute(data)
        )
        for wrapped in (c.eq(inner), c.and_(c.eq(inner))):
            assert (
                c.join(c.item(0), c.item(1), wrapped, how=how)
                .as_type(list)
                .execute(data)
                == expected
            )

    conv = (
        c.join(c.item(0), c.item(1), c.eq(c.input_arg("flag")), how=how)
        .as_type(list)
        .gen_converter()
    )
    expected_conv = (
        c.join(c.item(0), c.item(1), c.input_arg("flag"), how=how)
        .as_type(list)
        .gen_converter()
    )
    for flag in (True, False):
        assert conv(data, flag=flag) == expected_conv(data, flag=flag)


def test_join_deeply_nested_and():
    condition = c.LEFT == c.RIGHT
    for _ in range(600):
        condition = c.and_(condition)
    result = (
        c.join(c.item(0), c.item(1), condition)
        .as_type(list)
        .execute(([1, 2], [2, 3]))
    )
    assert result == [(2, 2)]
