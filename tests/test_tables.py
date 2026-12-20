import io
from collections import OrderedDict, deque, namedtuple
from unittest.mock import MagicMock

import pytest

from convtools import conversion as c
from convtools._columns import (
    ColumnChanges,
    ColumnDef,
    ColumnScope,
    MetaColumns,
)
from convtools.contrib.tables import CloseFileIterator, Table


def test_table_base_init():
    list(
        Table.from_rows([(1, -2), (2, -3)], ["a", "b"])
        .update(c=c.col("a") + c.col("b"))  # adding new column: "c"
        .update(c=c.call_func(abs, c.col("c")))  # updating new column: "c"
        .into_iter_rows(dict)
    )
    result = list(
        Table.from_rows(
            [(1, 2, 3), (2, 3, 4)], ["a", "b", "c"]
        ).into_iter_rows(include_header=True)
    )
    assert result == [
        ("a", "b", "c"),
        (1, 2, 3),
        (2, 3, 4),
    ]
    result = list(
        Table.from_rows(
            [(1, 2, 3), (2, 3, 4)], {"a": 2, "b": 1, "c": 0}
        ).into_iter_rows(dict)
    )
    assert result == [
        {"a": 3, "b": 2, "c": 1},
        {"a": 4, "b": 3, "c": 2},
    ]

    input_data = [("a", "a", "b"), (1, 2, 3)]
    with pytest.raises(ValueError):
        Table.from_rows(input_data, True)
    with pytest.raises(ValueError):
        Table.from_rows(input_data, True, duplicate_columns="raise")

    result = list(
        Table.from_rows(
            input_data, True, duplicate_columns="keep"
        ).into_iter_rows(include_header=True)
    )
    assert result == input_data

    result = list(
        Table.from_rows(
            input_data, True, duplicate_columns="drop"
        ).into_iter_rows(include_header=True)
    )
    assert result == [("a", "b"), (1, 3)]

    result = list(
        Table.from_rows(
            input_data, True, duplicate_columns="mangle"
        ).into_iter_rows(include_header=True)
    )
    assert result == [("a", "a_1", "b"), (1, 2, 3)]

    result = list(
        Table.from_rows(input_data, None).into_iter_rows(include_header=True)
    )
    assert result == [
        ("COLUMN_0", "COLUMN_1", "COLUMN_2"),
        ("a", "a", "b"),
        (1, 2, 3),
    ]

    result = list(
        Table.from_rows(input_data, {"a": 0, "b": 1, "c": 2}).into_iter_rows(
            include_header=True
        )
    )
    assert result == [("a", "b", "c"), ("a", "a", "b"), (1, 2, 3)]

    result = list(
        Table.from_rows(
            input_data, {"a": 1, "b": 0, "c": 2}, skip_rows=1
        ).into_iter_rows(dict)
    )
    assert result == [{"a": 2, "b": 1, "c": 3}]

    result = list(
        Table.from_rows([{"a": 1, "b": 2, "c": 3}]).into_iter_rows(dict)
    )
    assert result == [{"a": 1, "b": 2, "c": 3}]

    result = list(
        Table.from_rows(
            [{"a": 1, "b": 2, "c": 3}], header=False
        ).into_iter_rows(dict)
    )
    assert result == [{"COLUMN_0": 1, "COLUMN_1": 2, "COLUMN_2": 3}]

    assert list(
        Table.from_rows([1, (1,), (2,)], header=True)
        .update(**{"abc": c.col("1").item(0)})
        .take("abc")
        .into_iter_rows(dict)
    ) == [
        {"abc": 1},
        {"abc": 2},
    ]

    Table.from_rows(range(3), header=False).update(a=c.col("COLUMN_0"))

    assert list(
        Table.from_rows(["name", "cde"], header=True).into_iter_rows(dict)
    ) == [{"name": "cde"}]
    assert list(
        Table.from_rows(["name", "cde"], header=False).into_iter_rows(dict)
    ) == [{"COLUMN_0": "name"}, {"COLUMN_0": "cde"}]

    assert list(Table.from_rows([0, 1, 2]).into_iter_rows(dict)) == [
        {"COLUMN_0": 0},
        {"COLUMN_0": 1},
        {"COLUMN_0": 2},
    ]
    assert list(
        Table.from_rows([0, 1, 2], header=["a"]).into_iter_rows(dict)
    ) == [
        {"a": 0},
        {"a": 1},
        {"a": 2},
    ]
    table = Table.from_rows((), header=("a", "b"))
    assert list(table.into_iter_rows(dict)) == [] and table.columns == [
        "a",
        "b",
    ]
    table = Table.from_rows((), header={"a": 1, "b": 2})
    assert list(table.into_iter_rows(dict)) == [] and table.columns == [
        "a",
        "b",
    ]

    with pytest.raises(ValueError):
        Table.from_rows([0, 1, 2], header=["a", "b"]).into_iter_rows(dict)
    with pytest.raises(ValueError):
        Table.from_rows([0, 1, 2], header={"a": 1}).into_iter_rows(dict)

    with pytest.raises(ValueError):
        Table.from_rows((), header=True)


@pytest.mark.parametrize(
    "header, expected_columns, expected_row",
    [
        (
            ["a", "a", "a_1"],
            ["a", "a_1", "a_1_1"],
            {"a": 1, "a_1": 2, "a_1_1": 3},
        ),
        (
            ["a", "a_1", "a"],
            ["a", "a_1", "a_2"],
            {"a": 1, "a_1": 2, "a_2": 3},
        ),
    ],
)
def test_table_mangle_skips_occupied_names(
    header, expected_columns, expected_row
):
    table = Table.from_rows(
        [(1, 2, 3)], header=header, duplicate_columns="mangle"
    )
    assert table.columns == expected_columns
    assert len(set(table.columns)) == 3
    row = next(iter(table.into_iter_rows(dict)))
    assert row == expected_row


@pytest.mark.parametrize(
    "header",
    [
        [None, "COLUMN_0"],
        ["COLUMN_0", None],
    ],
)
def test_table_mangle_none_skips_occupied_column_n(header):
    table = Table.from_rows(
        [(1, 2)], header=header, duplicate_columns="mangle"
    )
    assert len(set(table.columns)) == 2
    row = next(iter(table.into_iter_rows(dict)))
    assert set(row.values()) == {1, 2}


@pytest.mark.parametrize(
    "policy, expected_columns, expected_tuple_row",
    [
        ("drop", ["COLUMN_0"], (1,)),
        ("keep", ["COLUMN_0", "COLUMN_0"], (1, 2)),
    ],
)
def test_table_none_then_column_0_follows_duplicate_policy(
    policy, expected_columns, expected_tuple_row
):
    header = [None, "COLUMN_0"]
    table = Table.from_rows([(1, 2)], header=header, duplicate_columns=policy)
    assert table.columns == expected_columns
    assert next(iter(table.into_iter_rows(tuple))) == expected_tuple_row
    table = Table.from_rows([(1, 2)], header=header, duplicate_columns=policy)
    assert next(iter(table.into_iter_rows(dict))) == {"COLUMN_0": 1}


def test_table_none_then_column_0_raises():
    with pytest.raises(ValueError) as exc:
        Table.from_rows(
            [(1, 2)], header=[None, "COLUMN_0"], duplicate_columns="raise"
        )
    assert exc.value.args == ("such column already exists", "COLUMN_0")


@pytest.mark.parametrize(
    "policy, expected_columns, expected_dict_row",
    [
        ("mangle", ["x", "x_1"], {"x": 1, "x_1": 2}),
        ("drop", ["x"], {"x": 1}),
        ("keep", ["x", "x"], {"x": 1}),
    ],
)
def test_table_rename_duplicate_names_follow_policy(
    policy, expected_columns, expected_dict_row
):
    table = Table.from_rows(
        [(1, 2)], header=["a", "b"], duplicate_columns=policy
    ).rename(["x", "x"])
    assert table.columns == expected_columns
    assert next(iter(table.into_iter_rows(dict))) == expected_dict_row


def test_table_rename_duplicate_names_raise():
    with pytest.raises(ValueError) as exc:
        Table.from_rows([(1, 2)], header=["a", "b"]).rename(["x", "x"])
    assert exc.value.args == ("such column already exists", "x")


def test_table_rename_raise_normalization_collision_leaves_table():
    table = Table.from_rows([(1, 2)], header=["a", "b"])
    with pytest.raises(ValueError) as exc:
        table.rename([1, "1"])
    assert exc.value.args == ("such column already exists", "1")
    assert table.columns == ["a", "b"]
    assert list(table.into_iter_rows(dict)) == [{"a": 1, "b": 2}]


def test_from_rows_preserves_leading_none():
    assert list(
        Table.from_rows([None, 1], header=["value"]).into_iter_rows(dict)
    ) == [{"value": None}, {"value": 1}]
    assert list(
        Table.from_rows([None, None], header=["value"]).into_iter_rows(dict)
    ) == [{"value": None}, {"value": None}]
    assert list(
        Table.from_rows([None, 1], header=False).into_iter_rows(dict)
    ) == [{"COLUMN_0": None}, {"COLUMN_0": 1}]
    assert list(
        Table.from_rows([None], header=["value"]).into_iter_rows(dict)
    ) == [{"value": None}]


def test_table_take():
    result = list(
        Table.from_rows(
            [(1, 2, 3), (2, 3, 4)], ["a", "b", "c"], duplicate_columns="keep"
        )
        .take("c", "a", "a")
        .into_iter_rows(include_header=True)
    )
    assert result == [
        ("c", "a", "a"),
        (3, 1, 1),
        (4, 2, 2),
    ]

    result = list(
        Table.from_rows([[1, 2, 3, 4]], header=["a", "b", "c", "d"])
        .take("b", "d", ...)
        .into_iter_rows(tuple, include_header=True)
    )
    assert result == [
        ("b", "d", "a", "c"),
        (2, 4, 1, 3),
    ]

    result = list(
        Table.from_rows([[1, 2, 3, 4]], header=["a", "b", "c", "d"])
        .take(..., "c", "a")
        .into_iter_rows(tuple, include_header=True)
    )
    assert result == [
        ("b", "d", "c", "a"),
        (2, 4, 3, 1),
    ]

    result = list(
        Table.from_rows([[1, 2, 3, 4]], header=["a", "b", "c", "d"])
        .take("b", ..., "a")
        .into_iter_rows(tuple, include_header=True)
    )
    assert result == [
        ("b", "c", "d", "a"),
        (2, 3, 4, 1),
    ]


def test_table_keep_duplicate_first_wins():
    result = list(
        Table.from_rows(
            [("a", "a", "b"), (1, 2, 3)],
            header=True,
            duplicate_columns="keep",
        ).into_iter_rows(dict)
    )
    assert result == [{"a": 1, "b": 3}]

    result = list(
        Table.from_rows(
            [("a", "a", "b"), (1, 2, 3)],
            header=True,
            duplicate_columns="keep",
        )
        .update(c=c.col("a"))
        .into_iter_rows(tuple)
    )
    assert result == [(1, 2, 3, 1)]

    result = list(
        Table.from_rows(
            [("a", "a", "b"), (1, 2, 3)],
            header=True,
            duplicate_columns="keep",
        )
        .update(a=c.col("b"))
        .into_iter_rows(tuple)
    )
    assert result == [(3, 2, 3)]

    result = list(
        Table.from_rows(
            [("a", "a", "b"), (1, 2, 3)],
            header=True,
            duplicate_columns="keep",
        )
        .take("a")
        .into_iter_rows(tuple)
    )
    assert result == [(1,)]

    result = list(
        Table.from_rows(
            [("a", "a", "b"), (1, 2, 3)],
            header=True,
            duplicate_columns="keep",
        )
        .take("b", ...)
        .into_iter_rows(tuple)
    )
    assert result == [(3, 1, 2)]

    result = list(
        Table.from_rows(
            [("a", "a", "b"), (1, 2, 3)],
            header=True,
            duplicate_columns="keep",
        )
        .filter(c.col("a") == 1)
        .into_iter_rows(tuple)
    )
    assert result == [(1, 2, 3)]


def test_table_drop():
    result = list(
        Table.from_rows([(1, 2, 3), (2, 3, 4)], ["a", "b", "c"])
        .drop("a", "c")
        .into_iter_rows(include_header=True)
    )
    assert result == [
        ("b",),
        (2,),
        (3,),
    ]


def test_identity_take_tuple_skips_rearrange():
    table = Table.from_rows([(1, 2), (3, 4)], ["a", "b"])
    table.take("a", "b")
    assert not table.pending_changes & ColumnChanges.REARRANGE
    assert list(table.into_iter_rows(tuple)) == [(1, 2), (3, 4)]

    table = Table.from_rows([(1, 2), (3, 4)], ["a", "b"])
    table.take("b", "a")
    assert table.pending_changes & ColumnChanges.REARRANGE
    assert list(table.into_iter_rows(tuple)) == [(2, 1), (4, 3)]

    table = Table.from_rows([(1, 2)], ["a", "a"], duplicate_columns="keep")
    table.take("a", "a")
    assert table.pending_changes & ColumnChanges.REARRANGE
    assert list(table.into_iter_rows(tuple)) == [(1, 1)]

    rows = list(
        Table.from_rows([{"a": 1}, {"a": 2, "b": 3}])
        .take("a")
        .into_iter_rows(dict)
    )
    assert rows == [{"a": 1}, {"a": 2}]

    table = Table.from_rows([(1, 2), (3, 4, 5)], ["a", "b"])
    assert list(table.take("a", "b").into_iter_rows(tuple)) == [
        (1, 2),
        (3, 4, 5),
    ]


def test_table_update():
    result = list(
        Table.from_rows([(1,), (2,)], ["a"])
        .update(b=c.col("a") + 1)
        .into_iter_rows(include_header=True)
    )
    assert result == [
        ("a", "b"),
        (1, 2),
        (2, 3),
    ]
    result = list(
        Table.from_rows(result, True)
        .update(c=c.col("a") + c.col("b") + 1)
        .update(d=c.col("c") * -1)
        .take("a", "c", "d")
        .into_iter_rows(dict)
    )
    assert result == [
        {"a": 1, "c": 4, "d": -4},
        {"a": 2, "c": 6, "d": -6},
    ]
    result = list(
        Table.from_rows([(1,), (2,)], ["a"])
        .update(b=c.item(0) + 10)
        .into_iter_rows(dict)
    )
    assert result == [{"a": 1, "b": 11}, {"a": 2, "b": 12}]


def test_table_rename():
    result = list(
        Table.from_rows([(1, 2), (3, 4)], ["a", "b"])
        .rename(["A", "B"])
        .into_iter_rows(dict)
    )
    assert result == [{"A": 1, "B": 2}, {"A": 3, "B": 4}]

    result = list(
        Table.from_rows([(1, 2), (3, 4)], ["a", "b"])
        .rename({"b": "B"})
        .into_iter_rows(tuple, include_header=True)
    )
    assert result == [("a", "B"), (1, 2), (3, 4)]

    result = list(
        Table.from_rows([{"a": 1}]).rename({"a": "A"}).into_iter_rows(dict)
    )
    assert result == [{"A": 1}]

    result = list(
        Table.from_rows([{"a": 1}])
        .rename({"missing": "A"})
        .into_iter_rows(dict)
    )
    assert result == [{"a": 1}]

    result = list(
        Table.from_rows([{"a": 1}])
        .rename({"a": "b"})
        .update(a=2)
        .into_iter_rows(dict)
    )
    assert result == [{"b": 1, "a": 2}]

    result = list(
        Table.from_rows([(1,)], ["a"])
        .rename(["b"])
        .update(a=2)
        .into_iter_rows(dict)
    )
    assert result == [{"b": 1, "a": 2}]

    result = list(
        Table.from_rows([{"a": 1}], duplicate_columns="mangle")
        .rename({"a": "b"})
        .update(a=2)
        .into_iter_rows(dict)
    )
    assert result == [{"b": 1, "a": 2}]

    result = list(
        Table.from_rows([{"a": 1}], duplicate_columns="drop")
        .rename({"a": "b"})
        .update(a=2)
        .into_iter_rows(dict)
    )
    assert result == [{"b": 1, "a": 2}]


# BEFORE
def process_table(rows):
    return (
        Table.from_rows(rows, ["a", "b"])
        .filter(c.col("a") > 0)
        .into_iter_rows(dict)
    )


def test_table_filter():
    result = list(
        Table.from_rows([(-1, 0), (1, 2), (3, 4)], ["a", "b"])
        .filter(c.col("a") > 0)
        .into_iter_rows(dict)
    )
    assert result == [{"a": 1, "b": 2}, {"a": 3, "b": 4}]
    result = list(
        Table.from_rows([(-1, 0), (1, 2), (3, 4)], ["a", "b"])
        .update(c=c.col("a") * 100)
        .filter(c.col("c") > 0)
        .drop("c")
        .into_iter_rows(dict)
    )
    assert result == [{"a": 1, "b": 2}, {"a": 3, "b": 4}]
    result = list(
        Table.from_rows([(-1, 0), (1, 2), (3, 4)], ["a", "b"])
        .filter(c.item(0) > 0)
        .into_iter_rows(dict)
    )
    assert result == [{"a": 1, "b": 2}, {"a": 3, "b": 4}]


def test_table_columns():
    ref_columns = ["a", "b"]
    table = Table.from_rows([(1, 2), (3, 4)], ref_columns)
    columns = table.get_columns()
    columns2 = table.columns
    assert columns == ref_columns and columns2 == ref_columns


def test_table_inner_join():
    result = list(
        Table.from_rows([(1, 2), (2, 3)], ["a", "b"])
        .join(
            Table.from_rows([{"aa": 1, "cc": 3}, {"aa": 2, "cc": 4}]).rename(
                {"cc": "c", "aa": "a"}
            ),
            how="inner",
            on=["a"],
        )
        .into_iter_rows(dict)
    )
    assert result == [
        {"a": 1, "b": 2, "c": 3},
        {"a": 2, "b": 3, "c": 4},
    ]

    result = list(
        Table.from_rows([(1, 2), (2, 3)], ["a", "b"])
        .join(
            Table.from_rows([], ["a", "c"]),
            how="inner",
            on=["a"],
        )
        .into_iter_rows(dict)
    )
    assert result == []

    result = list(
        Table.from_rows([(1, 2), (2, 3)], ["a", "b"])
        .embed_conversions()
        .update()
        .drop()
        .join(
            Table.from_rows([(1, 3), (2, 4)], ["a", "c"]),
            how="inner",
            on=["a"],
        )
        .into_iter_rows(include_header=True)
    )
    assert result == [("a", "b", "c"), (1, 2, 3), (2, 3, 4)]

    with c.OptionsCtx() as o:
        o.debug = False
        result = list(
            Table.from_rows([(1, 2), (2, 3)], ["a", "b"])
            .join(
                Table.from_rows([(0, -1), (3, 4)], ["a", "c"]),
                how="inner",
                on=c.LEFT.col("a") < c.RIGHT.col("a"),
            )
            .into_iter_rows(include_header=True)
        )
    assert result == [
        ("a_LEFT", "b", "a_RIGHT", "c"),
        (1, 2, 3, 4),
        (2, 3, 3, 4),
    ]

    result = list(
        Table.from_rows(
            [
                {"aa": 1, "b": 2},
                {"aa": 2, "b": 3},
            ]
        )
        .rename({"aa": "a"})
        .join(
            Table.from_rows(
                [
                    (1, 10),
                    (2, 20),
                ],
                header=["a", "c"],
            ),
            on="a",
            how="inner",
        )
        .into_iter_rows(dict)
    )
    assert result == [
        {"a": 1, "b": 2, "c": 10},
        {"a": 2, "b": 3, "c": 20},
    ]


def test_table_left_simple():
    result = list(
        Table.from_rows([(1, 2), (2, 3)], ["a", "b"])
        .join(
            Table.from_rows([(1, 3), (2, 4)], ["a", "c"]),
            how="left",
            on=["a"],
        )
        .into_iter_rows(include_header=True)
    )
    assert result == [
        ("a", "b", "c"),
        (1, 2, 3),
        (2, 3, 4),
    ]

    result = list(
        Table.from_rows([(1, 2), (2, 3)], ["a", "b"])
        .join(
            Table.from_rows([], ["a", "c"]),
            how="left",
            on=["a"],
        )
        .into_iter_rows(include_header=True)
    )
    assert result == [
        ("a", "b", "c"),
        (1, 2, None),
        (2, 3, None),
    ]


def test_table_left_join():
    with c.OptionsCtx() as options:
        options.debug = False
        result = list(
            Table.from_rows([(1, 2), (2, 3)], ["a", "b"])
            .join(
                Table.from_rows([(1, 3), (2, 4)], ["a", "c"]),
                how="left",
                on=["a"],
            )
            .join(
                Table.from_rows(
                    [
                        (2, 4, 7),
                    ],
                    ["a", "c", "d"],
                ),
                how="left",
                on=["a", "c"],
            )
            .into_iter_rows(include_header=True)
        )
    assert result == [
        ("a", "b", "c", "d"),
        (1, 2, 3, None),
        (2, 3, 4, 7),
    ]


def test_table_right_join():
    result = list(
        Table.from_rows([(1, 2), (2, 3)], ["a", "b"])
        .join(
            Table.from_rows([(4, 3), (2, 4)], ["a", "c"]),
            how="right",
            on=["a"],
        )
        .into_iter_rows(include_header=True)
    )
    assert result == [
        ("a", "b", "c"),
        (4, None, 3),
        (2, 3, 4),
    ]
    result = list(
        Table.from_rows([(1, 2), (2, 3)], ["a", "b"])
        .join(
            Table.from_rows([], ["a", "c"]),
            how="right",
            on=["a"],
        )
        .into_iter_rows(include_header=True)
    )
    assert result == [("a", "b", "c")]


def test_table_outer_join():
    result = list(
        Table.from_rows([(1, 2, 10), (2, 3, 11)], ["a", "b", "d"])
        .join(
            Table.from_rows([(4, 3, 20), (2, 4, 21)], ["a", "c", "d"]),
            how="full",
            on=["a"],
        )
        .into_iter_rows(include_header=True)
    )
    assert result == [
        ("a", "b", "d_LEFT", "c", "d_RIGHT"),
        (1, 2, 10, None, None),
        (2, 3, 11, 4, 21),
        (4, None, None, 3, 20),
    ]

    result = list(
        Table.from_rows([(1, 2, 10), (2, 3, 11)], ["a", "b", "d"])
        .join(
            Table.from_rows([], ["a", "c", "d"]),
            how="full",
            on=["a"],
        )
        .into_iter_rows(include_header=True)
    )
    assert result == [
        ("a", "b", "d_LEFT", "c", "d_RIGHT"),
        (1, 2, 10, None, None),
        (2, 3, 11, None, None),
    ]


def test_table_csv():
    Table.from_csv("tests/csvs/ab.csv", True).into_csv("tests/csvs/out.csv")
    result = list(Table.from_csv("tests/csvs/out.csv", True).into_iter_rows())
    assert result == [("1", "2"), ("2", "3")]

    result = list(
        Table.from_csv("tests/csvs/ab.csv", True)
        .update_all(int)
        .join(
            Table.from_csv(
                "tests/csvs/ac.csv",
                True,
                dialect=Table.csv_dialect(delimiter="\t"),
            ).update_all(int),
            on=["a"],
            how="inner",
        )
        .into_iter_rows(include_header=True)
    )
    assert result == [
        ("a", "b", "c"),
        (1, 2, 3),
        (2, 3, 4),
    ]

    with open("tests/csvs/ab.csv", "r") as f_in, open(
        "tests/csvs/out.csv", "w"
    ) as f_out:
        result = Table.from_csv(
            f_in, header=["A", "B"], skip_rows=True
        ).into_csv(f_out)
    result = list(Table.from_csv("tests/csvs/out.csv").into_iter_rows())
    assert result == [("A", "B"), ("1", "2"), ("2", "3")]

    Table.from_rows([{"a": 1}]).into_csv("tests/csvs/out.csv")
    result = list(Table.from_csv("tests/csvs/out.csv").into_iter_rows())
    assert result == [("a",), ("1",)]

    Table.from_rows([{"a": 1}]).into_csv(
        "tests/csvs/out.csv", include_header=False
    )
    result = list(Table.from_csv("tests/csvs/out.csv").into_iter_rows())
    assert result == [("1",)]

    with open("tests/csvs/out.csv", "w") as f_out:
        Table.from_rows([{"a": 1}]).into_csv(f_out, include_header=False)
    result = list(Table.from_csv("tests/csvs/out.csv").into_iter_rows())
    assert result == [("1",)]


def test_from_csv_preserves_crlf_in_quoted_field(tmp_path):
    path = tmp_path / "crlf.csv"
    path.write_bytes(b'a,b\r\n"x\r\ny",2\r\n')
    result = list(Table.from_csv(str(path), header=True).into_iter_rows(dict))
    assert result == [{"a": "x\r\ny", "b": "2"}]


def test_into_csv_embedded_crlf_roundtrip(tmp_path):
    path = tmp_path / "out.csv"
    Table.from_rows([("a", "b"), ("x\r\ny", "2")], header=True).into_csv(
        str(path)
    )
    raw = path.read_bytes()
    assert raw == b'a,b\r\n"x\r\ny",2\r\n'
    assert b"\r\r\n" not in raw
    result = list(Table.from_csv(str(path), header=True).into_iter_rows(dict))
    assert result == [{"a": "x\r\ny", "b": "2"}]


def test_table_jsonl():
    # Basic round-trip test with file path
    Table.from_rows([{"a": 1, "b": 2}, {"a": 3, "b": 4}]).into_jsonl(
        "tests/csvs/out.jsonl"
    )
    result = list(
        Table.from_jsonl("tests/csvs/out.jsonl").into_iter_rows(dict)
    )
    assert result == [{"a": 1, "b": 2}, {"a": 3, "b": 4}]

    # Test with buffer (read and write)
    with open("tests/csvs/out.jsonl", "w") as f_out:
        Table.from_rows([{"x": 10, "y": 20}]).into_jsonl(f_out)
    with open("tests/csvs/out.jsonl", "r") as f_in:
        result = list(Table.from_jsonl(f_in).into_iter_rows(dict))
    assert result == [{"x": 10, "y": 20}]

    # Test header=True (infer from first row)
    Table.from_rows([{"a": 1}]).into_jsonl("tests/csvs/out.jsonl")
    result = list(
        Table.from_jsonl("tests/csvs/out.jsonl", header=True).into_iter_rows(
            tuple, include_header=True
        )
    )
    assert result == [("a",), (1,)]

    # Test header=False (use numbered columns)
    with open("tests/csvs/out.jsonl", "w") as f:
        f.write("[1, 2, 3]\n[4, 5, 6]\n")
    result = list(
        Table.from_jsonl("tests/csvs/out.jsonl", header=False).into_iter_rows(
            tuple, include_header=True
        )
    )
    assert result == [
        ("COLUMN_0", "COLUMN_1", "COLUMN_2"),
        (1, 2, 3),
        (4, 5, 6),
    ]

    # Test with custom header list
    with open("tests/csvs/out.jsonl", "w") as f:
        f.write("[1, 2]\n[3, 4]\n")
    result = list(
        Table.from_jsonl(
            "tests/csvs/out.jsonl", header=["col_a", "col_b"]
        ).into_iter_rows(dict)
    )
    assert result == [{"col_a": 1, "col_b": 2}, {"col_a": 3, "col_b": 4}]

    # Test skip_rows
    with open("tests/csvs/out.jsonl", "w") as f:
        f.write('{"a": 1}\n{"a": 2}\n{"a": 3}\n')
    result = list(
        Table.from_jsonl("tests/csvs/out.jsonl", skip_rows=1).into_iter_rows(
            dict
        )
    )
    assert result == [{"a": 2}, {"a": 3}]

    # Test empty lines are skipped
    with open("tests/csvs/out.jsonl", "w") as f:
        f.write('{"a": 1}\n\n{"a": 2}\n   \n{"a": 3}\n')
    result = list(
        Table.from_jsonl("tests/csvs/out.jsonl").into_iter_rows(dict)
    )
    assert result == [{"a": 1}, {"a": 2}, {"a": 3}]

    # Test unicode handling
    Table.from_rows([{"name": "日本語", "emoji": "🎉"}]).into_jsonl(
        "tests/csvs/out.jsonl"
    )
    result = list(
        Table.from_jsonl("tests/csvs/out.jsonl").into_iter_rows(dict)
    )
    assert result == [{"name": "日本語", "emoji": "🎉"}]

    # Test pipeline transformations
    result = list(
        Table.from_rows([{"a": 1, "b": 2}, {"a": 3, "b": 4}])
        .update(c=c.col("a") + c.col("b"))
        .take("a", "c")
        .into_iter_rows(dict)
    )
    # Write through JSONL and read back
    Table.from_rows(result).into_jsonl("tests/csvs/out.jsonl")
    result2 = list(
        Table.from_jsonl("tests/csvs/out.jsonl").into_iter_rows(dict)
    )
    assert result2 == [{"a": 1, "c": 3}, {"a": 3, "c": 7}]


def test_table_jsonl_errors():
    import json

    # Test invalid JSON raises JSONDecodeError
    with open("tests/csvs/out.jsonl", "w") as f:
        f.write('{"a": 1}\n{invalid json}\n')
    with pytest.raises(json.JSONDecodeError):
        list(Table.from_jsonl("tests/csvs/out.jsonl").into_iter_rows(dict))

    # Test missing file raises FileNotFoundError
    with pytest.raises(FileNotFoundError):
        list(
            Table.from_jsonl("tests/csvs/nonexistent.jsonl").into_iter_rows(
                dict
            )
        )


def test_meta_columns_add_preserves_names():
    n = 8000
    meta = MetaColumns(duplicate_columns="raise")
    for i in range(n):
        meta.add("c{}".format(i), i, None)
    assert [column.name for column in meta.columns] == [
        "c{}".format(i) for i in range(n)
    ]

    mangled = MetaColumns(duplicate_columns="mangle")
    mangled.add("a", 0, None)
    mangled.add("a", 1, None)
    mangled.add("a_1", 2, None)
    assert [column.name for column in mangled.columns] == [
        "a",
        "a_1",
        "a_1_1",
    ]

    none_names = MetaColumns()
    none_names.add(None, 0, None)
    none_names.add(None, 1, None)
    assert [column.name for column in none_names.columns] == [
        "COLUMN_0",
        "COLUMN_1",
    ]

    renamed = MetaColumns()
    renamed.add("a", 0, None)
    renamed.add("b", 1, None)
    renamed.rename(["x", "y"])
    with pytest.raises(ValueError):
        renamed.add("x", 2, None)
    assert [column.name for column in renamed.columns] == ["x", "y"]


def test_table_exceptions():
    with pytest.raises(c.ConversionException):
        c.col("tst").gen_converter()
    with pytest.raises(ValueError):
        c.col(1)
    with pytest.raises(ValueError):
        ColumnDef("abc", None, None)
    with pytest.raises(ValueError):
        ColumnDef("abc", 0, c.this)
    with pytest.raises(ValueError):
        MetaColumns(duplicate_columns="abc")
    with pytest.raises(ValueError):
        Table.from_rows([("a",), (1,)], True).take("b")
    with pytest.raises(ValueError):
        Table.from_rows([("a",), (1,)], True).drop("b")

    with pytest.raises(ValueError):
        it = (
            Table.from_rows([(1, 2), (2, 3)], ["a", "b"])
            .join(
                Table.from_rows([(0, -1), (3, 4)], ["a", "c"]),
                how="inner",
                on=c.LEFT.col("a") < c.col("d"),
            )
            .into_iter_rows(include_header=True)
        )
    table = Table.from_rows([(1, 2), (2, 3)], ["a", "b"])
    with pytest.raises(TypeError):
        table.into_iter_rows(object)
    with pytest.raises(ValueError):
        table.rename(["A"])
    with pytest.raises(TypeError):
        table.rename({"A"})

    for header in [("a",), ["a"], {"a": "a"}]:
        with pytest.raises(ValueError):
            table.from_rows([[1, 2], [2, 3]], header=header)


def test_table_edge_cases():
    mock = MagicMock()
    item = CloseFileIterator(mock)
    list(item)
    item.__del__()
    mock.close.assert_called_once()

    mock = MagicMock()
    item = CloseFileIterator(mock)
    item.__del__()
    mock.close.assert_called_once()


def _patch_open_tracking(monkeypatch):
    import convtools.contrib.tables as tables_module

    closed = []
    builtin_open = open

    def tracking_open(*args, **kwargs):
        f = builtin_open(*args, **kwargs)
        orig_close = f.close

        def close():
            closed.append(True)
            orig_close()

        f.close = close
        return f

    monkeypatch.setattr(tables_module, "open", tracking_open, raising=False)
    return closed


def test_from_csv_closes_opened_file_on_header_mismatch(monkeypatch):
    closed = _patch_open_tracking(monkeypatch)
    with pytest.raises(ValueError, match="non-matching number of columns"):
        Table.from_csv("tests/csvs/ab.csv", header=["x", "y", "z"])
    assert closed


def test_from_csv_closes_opened_file_on_bad_dialect(monkeypatch):
    import csv

    closed = _patch_open_tracking(monkeypatch)
    with pytest.raises(csv.Error):
        Table.from_csv("tests/csvs/ab.csv", dialect="nope")
    assert closed


def test_from_jsonl_closes_opened_file_on_skip_past_end(monkeypatch, tmp_path):
    path = tmp_path / "one.jsonl"
    path.write_text('{"a": 1}\n', encoding="utf-8")
    closed = _patch_open_tracking(monkeypatch)
    table = Table.from_jsonl(str(path), skip_rows=5)
    assert closed
    assert list(table.into_iter_rows(dict)) == []


def test_from_csv_closes_opened_file_on_empty_and_skip_past_end(
    monkeypatch, tmp_path
):
    empty = tmp_path / "empty.csv"
    empty.write_text("", encoding="utf-8")
    closed = _patch_open_tracking(monkeypatch)
    table = Table.from_csv(str(empty))
    assert closed
    assert table.columns == []
    assert list(table.into_iter_rows(tuple)) == []

    short = tmp_path / "short.csv"
    short.write_text("a,b\n1,2\n", encoding="utf-8")
    closed = _patch_open_tracking(monkeypatch)
    table = Table.from_csv(str(short), skip_rows=5)
    assert closed
    assert list(table.into_iter_rows(tuple)) == []


def test_from_jsonl_closes_opened_file_on_invalid_first_line(
    monkeypatch, tmp_path
):
    import json

    path = tmp_path / "bad.jsonl"
    path.write_text("{not json\n", encoding="utf-8")
    closed = _patch_open_tracking(monkeypatch)
    with pytest.raises(json.JSONDecodeError):
        Table.from_jsonl(str(path))
    assert closed


def test_from_csv_leaves_caller_buffer_open_on_header_mismatch():
    import io

    buf = io.StringIO("1,2\n3,4\n")
    with pytest.raises(ValueError, match="non-matching number of columns"):
        Table.from_csv(buf, header=["x", "y", "z"])
    assert buf.closed is False


def test_from_jsonl_leaves_caller_buffer_open_on_header_mismatch():
    import io

    buf = io.StringIO("[1, 2]\n")
    with pytest.raises(ValueError, match="non-matching number of columns"):
        Table.from_jsonl(buf, header=["x", "y", "z"])
    assert buf.closed is False


def test_table_integration():
    input_data = [["a", "b"], [1, 2], [3, 4]]
    conversion = c.this.pipe(
        lambda it: Table.from_rows(it, header=True).into_iter_rows(dict)
    ).as_type(list)
    conversion.execute(input_data)


def test_table_chain():
    with c.OptionsCtx() as o:
        o.debug = True
        result = list(
            Table.from_rows([["a", "b"], [1, 2]], header=True)
            .chain(Table.from_rows([["b", "a", "c"], [4, 3, 5]], header=True))
            .into_iter_rows(tuple, include_header=True)
        )
    assert result == [
        ("a", "b", "c"),
        (1, 2, None),
        (3, 4, 5),
    ]

    result = list(
        Table.from_rows([["a", "b"], [1, 2], [5, 6]], header=True)
        .chain(Table.from_rows([["c", "a"], [4, 3]], header=True))
        .into_iter_rows(tuple, include_header=True)
    )
    assert result == [
        ("a", "b", "c"),
        (1, 2, None),
        (5, 6, None),
        (3, None, 4),
    ]

    result = list(
        Table.from_rows([["a"], ["1"]], header=True)
        .update(a=c.col("a").as_type(int) + 10)
        .chain(
            Table.from_rows([["b"], ["2"]], header=True).update_all(int),
            fill_value=False,
        )
        .into_iter_rows(tuple, include_header=True)
    )
    assert result == [
        ("a", "b"),
        (11, False),
        (False, 2),
    ]

    result = list(
        Table.from_rows([["a"], ["1"]], header=True)
        .chain(Table.from_rows([["a"], ["2"]], header=True))
        .into_iter_rows(include_header=True)
    )
    assert result == [
        ("a",),
        ("1",),
        ("2",),
    ]

    result = list(
        Table.from_rows([["a"], ["1"]], header=True)
        .update(a=c.col("a").as_type(int))
        .chain(Table.from_rows([["a"], ["2"]], header=True))
        .into_iter_rows()
    )
    assert result == [(1,), ("2",)]

    result = list(
        Table.from_rows([["a"], ["1"]], header=True)
        .chain(
            Table.from_rows([["a"], ["2"]], header=True).update(
                a=c.col("a").as_type(int)
            )
        )
        .into_iter_rows()
    )
    assert result == [("1",), (2,)]

    result = list(
        Table.from_rows([["a"], ["1"]], header=True)
        .update(a=c.col("a").as_type(int))
        .embed_conversions()
        .chain(Table.from_rows([["a"], ["2"]], header=True))
        .into_iter_rows()
    )
    assert result == [(1,), ("2",)]


def test_table_zip():
    result = list(
        Table.from_rows([["a", "b"], [1, 2]], header=True)
        .zip(
            Table.from_rows([["b", "a"], [4, 3], [6, 5]], header=True),
            fill_value=False,
        )
        .into_iter_rows(tuple, include_header=True)
    )
    assert result == [
        ("a", "b", "b", "a"),
        (1, 2, 4, 3),
        (False, False, 6, 5),
    ]

    result = list(
        Table.from_rows([["a"], ["1"], ["2"], ["3"]], header=True)
        .update_all(int, int)
        .zip(
            Table.from_rows([["a"], ["4"]], header=True).update(
                a=c.col("a").as_type(int)
            )
        )
        .into_iter_rows(tuple, include_header=True)
    )
    assert result == [
        ("a", "a"),
        (1, 4),
        (2, None),
        (3, None),
    ]

    keep = Table.from_rows(
        [("a", "a", "b"), (1, 2, 3)], header=True, duplicate_columns="keep"
    )
    result = list(
        keep.zip(Table.from_rows([("c",), (9,)], header=True)).into_iter_rows(
            tuple, include_header=True
        )
    )
    assert result == [
        ("a", "a", "b", "c"),
        (1, 2, 3, 9),
    ]

    keep = Table.from_rows(
        [("a", "a", "b"), (1, 2, 3)], header=True, duplicate_columns="keep"
    )
    result = list(
        Table.from_rows([("c",), (9,)], header=True)
        .zip(keep)
        .into_iter_rows(tuple, include_header=True)
    )
    assert result == [
        ("c", "a", "a", "b"),
        (9, 1, 2, 3),
    ]


def test_table_update_all_keep_duplicates():
    result = list(
        Table.from_rows(
            [("a", "a", "b"), ("1", "2", "3")],
            header=True,
            duplicate_columns="keep",
        )
        .update_all(int)
        .into_iter_rows(tuple)
    )
    assert result == [(1, 2, 3)]

    result = list(
        Table.from_rows(
            [("a", "a", "b"), ("1", "2", "3")],
            header=True,
            duplicate_columns="keep",
        )
        .update(b=c.col("b").pipe(int))
        .update_all(c.this.pipe(str))
        .into_iter_rows(tuple)
    )
    assert result == [("1", "2", "3")]

    result = list(
        Table.from_rows([([1, 2], [3, 4])], header=["a", "b"])
        .update_all(c.col("b"))
        .into_iter_rows(tuple)
    )
    assert result == [([3, 4], [3, 4])]


def test_table_explode():
    result = list(
        Table.from_rows(
            [["a", "b", "c"], [1, [2, 3], 10], [4, [5, 6], 20]], header=True
        )
        .explode("b")
        .into_iter_rows(dict)
    )
    assert result == [
        {"a": 1, "b": 2, "c": 10},
        {"a": 1, "b": 3, "c": 10},
        {"a": 4, "b": 5, "c": 20},
        {"a": 4, "b": 6, "c": 20},
    ]
    with pytest.raises(ValueError):
        (
            Table.from_rows([["a", "b"]], header=True)
            .explode("c")
            .into_iter_rows(dict)
        )


def test_table_explode_multiple_columns():
    # Two columns with same length arrays
    result = list(
        Table.from_rows([["a", "b", "c"], [1, [2, 3], [10, 20]]], header=True)
        .explode("b", "c")
        .into_iter_rows(dict)
    )
    assert result == [
        {"a": 1, "b": 2, "c": 10},
        {"a": 1, "b": 3, "c": 20},
    ]

    # Two columns with different length arrays (None padding)
    result = list(
        Table.from_rows(
            [["a", "b", "c"], [1, [2, 3], [10, 20, 30]]], header=True
        )
        .explode("b", "c")
        .into_iter_rows(dict)
    )
    assert result == [
        {"a": 1, "b": 2, "c": 10},
        {"a": 1, "b": 3, "c": 20},
        {"a": 1, "b": None, "c": 30},
    ]

    # Multiple rows with multiple columns
    result = list(
        Table.from_rows(
            [
                ["a", "b", "c"],
                [1, [2, 3], [10, 20]],
                [4, [5], [30, 40, 50]],
            ],
            header=True,
        )
        .explode("b", "c")
        .into_iter_rows(dict)
    )
    assert result == [
        {"a": 1, "b": 2, "c": 10},
        {"a": 1, "b": 3, "c": 20},
        {"a": 4, "b": 5, "c": 30},
        {"a": 4, "b": None, "c": 40},
        {"a": 4, "b": None, "c": 50},
    ]

    # Three or more columns
    result = list(
        Table.from_rows(
            [["a", "b", "c", "d"], [1, [2], [10, 20], [100, 200, 300]]],
            header=True,
        )
        .explode("b", "c", "d")
        .into_iter_rows(dict)
    )
    assert result == [
        {"a": 1, "b": 2, "c": 10, "d": 100},
        {"a": 1, "b": None, "c": 20, "d": 200},
        {"a": 1, "b": None, "c": None, "d": 300},
    ]

    # Error handling for unknown column in multi-column case
    with pytest.raises(ValueError):
        list(
            Table.from_rows([["a", "b"]], header=True)
            .explode("a", "unknown")
            .into_iter_rows(dict)
        )

    # Custom fill_value for padding
    result = list(
        Table.from_rows(
            [["a", "b", "c"], [1, [2, 3], [10, 20, 30]]], header=True
        )
        .explode("b", "c", fill_value=-1)
        .into_iter_rows(dict)
    )
    assert result == [
        {"a": 1, "b": 2, "c": 10},
        {"a": 1, "b": 3, "c": 20},
        {"a": 1, "b": -1, "c": 30},
    ]


def test_table_wide_to_long():
    result = list(
        Table.from_rows([("a", "b", "c"), (1, 2, 3), (4, 5, 6)], header=True)
        .wide_to_long(
            col_for_names="metric",
            col_for_values="value",
            keep_cols=["a"],
        )
        .into_iter_rows(dict)
    )
    assert result == [
        {"a": 1, "metric": "b", "value": 2},
        {"a": 1, "metric": "c", "value": 3},
        {"a": 4, "metric": "b", "value": 5},
        {"a": 4, "metric": "c", "value": 6},
    ]

    result = list(
        Table.from_rows([("a", "b", "c"), (1, 2, 3), (4, 5, 6)], header=True)
        .wide_to_long(
            col_for_names="metric",
            col_for_values="value",
            prepare_name=lambda name: f"n_{name}",
            prepare_value=c("v_{}").call_method("format", c.this),
        )
        .into_iter_rows(dict)
    )
    assert result == [
        {"metric": "n_a", "value": "v_1"},
        {"metric": "n_b", "value": "v_2"},
        {"metric": "n_c", "value": "v_3"},
        {"metric": "n_a", "value": "v_4"},
        {"metric": "n_b", "value": "v_5"},
        {"metric": "n_c", "value": "v_6"},
    ]

    assert list(
        Table.from_rows(
            [
                {"name": "John", "height": 200, "age": 30},
            ]
        )
        .wide_to_long(
            col_for_names="metric", col_for_values="value", keep_cols=("name",)
        )
        .into_iter_rows(dict)
    ) == [
        {"name": "John", "metric": "height", "value": 200},
        {"name": "John", "metric": "age", "value": 30},
    ]


def test_table_pivot():
    data = [
        ("a", 1, "temp", 20),
        ("a", 1, "vel", 2.0),
        ("a", 1, "vel", 10.0),
        ("b", 1, "vel", 3.0),
        ("c", 1, "height", 7.0),
    ]
    result = list(
        Table.from_rows(data, header=("dim", "dim2", "param", "value"))
        .update(dim2=c.col("dim2") + 1)
        .pivot(
            rows=["dim", "dim2"],
            columns=["param"],
            values={
                "sum": c.ReduceFuncs.Sum(c.col("value")),
                "median": c.ReduceFuncs.Median(c.col("value")),
            },
            prepare_column_names="_".join,
        )
        .into_iter_rows(dict)
    )
    assert result == [
        {
            "dim": "a",
            "dim2": 2,
            "height_median": None,
            "height_sum": None,
            "temp_median": 20,
            "temp_sum": 20,
            "vel_median": 6.0,
            "vel_sum": 12.0,
        },
        {
            "dim": "b",
            "dim2": 2,
            "height_median": None,
            "height_sum": None,
            "temp_median": None,
            "temp_sum": None,
            "vel_median": 3.0,
            "vel_sum": 3.0,
        },
        {
            "dim": "c",
            "dim2": 2,
            "height_median": 7.0,
            "height_sum": 7.0,
            "temp_median": None,
            "temp_sum": None,
            "vel_median": None,
            "vel_sum": None,
        },
    ]
    result = list(
        Table.from_rows(
            [
                {"dept": 1, "year": 2023, "currency": "USD", "revenue": 100},
                {"dept": 1, "year": 2024, "currency": "USD", "revenue": 300},
                {"dept": 1, "year": 2024, "currency": "CNY", "revenue": 200},
                {"dept": 1, "year": 2024, "currency": "CNY", "revenue": 111},
            ]
        )
        .pivot(
            rows=["year", "dept"],
            columns=["currency"],
            values={
                "sum": c.ReduceFuncs.Sum(c.col("revenue")),
                "min": c.ReduceFuncs.Min(c.col("revenue")),
            },
        )
        .into_iter_rows(dict)
    )
    assert result == [
        {
            "CNY - min": None,
            "CNY - sum": None,
            "USD - min": 100,
            "USD - sum": 100,
            "dept": 1,
            "year": 2023,
        },
        {
            "CNY - min": 111,
            "CNY - sum": 311,
            "USD - min": 300,
            "USD - sum": 300,
            "dept": 1,
            "year": 2024,
        },
    ]

    result = list(
        Table.from_rows(
            [
                {"a": 1, "b": [1, 2], "c": 0},
                {"a": 2, "b": [1, 2], "c": 1},
                {"a": 3, "b": [1, 3], "c": 0},
                {"a": 4, "b": [1, 4], "c": 1},
            ]
        )
        .update(b=c.col("b").as_type(tuple))
        .explode("b")
        .update(d=c.col("b"))
        .drop("b")
        .pivot(
            rows=["c"],
            columns=["d"],
            values={
                "x": c.ReduceFuncs.Count(),
            },
        )
        .into_iter_rows(tuple, include_header=True)
    )
    assert result == [
        ("c", "1 - x", "2 - x", "3 - x", "4 - x"),
        (0, 2, 1, 1, None),
        (1, 2, 1, None, 1),
    ]

    consumed = []

    def gen():
        consumed.append("first")
        yield {"dept": 1, "year": 2023, "currency": "USD", "revenue": 100}
        consumed.append("second")
        yield {"dept": 1, "year": 2024, "currency": "USD", "revenue": 300}

    table = Table.from_rows(gen())
    assert consumed == ["first"]
    with pytest.raises(ValueError, match="rows"):
        table.pivot(
            rows=[],
            columns=["currency"],
            values={"sum": c.ReduceFuncs.Sum(c.col("revenue"))},
        )
    assert consumed == ["first"]


@pytest.mark.parametrize(
    "rows,header,pivot_rows,pivot_cols,prepare_names,expected_col",
    [
        (
            [("x", 1, 4), ("x", "1", 7)],
            ("id", "k", "v"),
            ["id"],
            ["k"],
            None,
            "1 - sum",
        ),
        (
            [("x", "a - b", "c", 1), ("x", "a", "b - c", 2)],
            ("id", "k1", "k2", "v"),
            ["id"],
            ["k1", "k2"],
            None,
            "a - b - c - sum",
        ),
        (
            [("x", "a", 1), ("x", "b", 2)],
            ("id", "k", "v"),
            ["id"],
            ["k"],
            lambda parts: "same",
            "same",
        ),
        (
            [("x", 1, 4)],
            ("1 - sum", "k", "v"),
            ["1 - sum"],
            ["k"],
            None,
            "1 - sum",
        ),
        (
            [("x", "a", 4)],
            ("id", "k", "v"),
            ["id"],
            ["k"],
            lambda parts: "id",
            "id",
        ),
    ],
)
def test_table_pivot_column_collisions(
    rows, header, pivot_rows, pivot_cols, prepare_names, expected_col
):
    kwargs = {}
    if prepare_names is not None:
        kwargs["prepare_column_names"] = prepare_names
    with pytest.raises(ValueError) as exc:
        Table.from_rows(rows, header=header).pivot(
            rows=pivot_rows,
            columns=pivot_cols,
            values={"sum": c.ReduceFuncs.Sum(c.col("v"))},
            **kwargs,
        )
    assert exc.value.args == ("such column already exists", expected_col)


def test_table_pivot_column_collisions_and_edge_cases():
    # Collision always raises even when source table uses mangle/keep/drop
    for policy in ("mangle", "keep", "drop"):
        with pytest.raises(ValueError) as exc:
            Table.from_rows(
                [("x", 1, 4), ("x", "1", 7)],
                header=("id", "k", "v"),
                duplicate_columns=policy,
            ).pivot(
                rows=["id"],
                columns=["k"],
                values={"sum": c.ReduceFuncs.Sum(c.col("v"))},
            )
        assert exc.value.args == ("such column already exists", "1 - sum")

    # Duplicate rows raises before consuming input
    consumed = []

    def gen():
        consumed.append("first")
        yield {"id": "x", "k": "a", "v": 1}
        consumed.append("second")
        yield {"id": "y", "k": "b", "v": 2}

    table = Table.from_rows(gen())
    assert consumed == ["first"]
    with pytest.raises(ValueError) as exc:
        table.pivot(
            rows=["id", "id"],
            columns=["k"],
            values={"sum": c.ReduceFuncs.Sum(c.col("v"))},
        )
    assert exc.value.args == ("such column already exists", "id")
    assert consumed == ["first"]

    # Non-string return from prepare_column_names raises TypeError
    for bad_name in (None, 123):
        with pytest.raises(TypeError):
            Table.from_rows([("x", "a", 1)], header=("id", "k", "v")).pivot(
                rows=["id"],
                columns=["k"],
                values={"sum": c.ReduceFuncs.Sum(c.col("v"))},
                prepare_column_names=lambda parts, n=bad_name: n,
            )

    # Empty input table
    empty_pivoted = Table.from_rows([], header=("id", "k", "v")).pivot(
        rows=["id"],
        columns=["k"],
        values={"sum": c.ReduceFuncs.Sum(c.col("v"))},
    )
    assert empty_pivoted.columns == ["id"]
    assert list(empty_pivoted.into_iter_rows(tuple, include_header=True)) == [
        ("id",)
    ]
    assert (
        list(
            Table.from_rows([], header=("id", "k", "v"))
            .pivot(
                rows=["id"],
                columns=["k"],
                values={"sum": c.ReduceFuncs.Sum(c.col("v"))},
            )
            .into_iter_rows(dict)
        )
        == []
    )

    # Empty values={} never leaks internal dict slot even after embed_conversions
    no_values = Table.from_rows(
        [("x", "a", 1), ("y", "b", 2)], header=("id", "k", "v")
    ).pivot(rows=["id"], columns=["k"], values={})
    no_values.embed_conversions()
    assert list(no_values.into_iter_rows(tuple, include_header=True)) == [
        ("id",),
        ("x",),
        ("y",),
    ]
    assert list(
        Table.from_rows(
            [("x", "a", 1), ("y", "b", 2)], header=("id", "k", "v")
        )
        .pivot(rows=["id"], columns=["k"], values={})
        .into_iter_rows(dict)
    ) == [{"id": "x"}, {"id": "y"}]

    # Downstream chaining: update, filter, take, join, and second pivot
    base_rows = [
        ("g1", "a", "p", 10),
        ("g1", "a", "q", 20),
        ("g2", "b", "p", 30),
    ]
    chained = (
        Table.from_rows(base_rows, header=("g", "sub", "k", "v"))
        .pivot(
            rows=["g", "sub"],
            columns=["k"],
            values={"sum": c.ReduceFuncs.Sum(c.col("v"))},
        )
        .update(total=c.col("p - sum") + (c.col("q - sum").or_(0)))
        .filter(c.col("total") >= 30)
        .take("g", "total")
        .join(
            Table.from_rows([("g1", "L1"), ("g2", "L2")], header=("g", "lbl")),
            on=["g"],
            how="inner",
        )
    )
    assert list(chained.into_iter_rows(dict)) == [
        {"g": "g1", "total": 30, "lbl": "L1"},
        {"g": "g2", "total": 30, "lbl": "L2"},
    ]

    double_pivoted = (
        Table.from_rows(base_rows, header=("g", "sub", "k", "v"))
        .pivot(
            rows=["g", "sub"],
            columns=["k"],
            values={"sum": c.ReduceFuncs.Sum(c.col("v"))},
        )
        .pivot(
            rows=["g"],
            columns=["sub"],
            values={"p": c.ReduceFuncs.Sum(c.col("p - sum"))},
        )
    )
    assert list(double_pivoted.into_iter_rows(dict)) == [
        {"g": "g1", "a - p": 10, "b - p": None},
        {"g": "g2", "a - p": None, "b - p": 30},
    ]


def test_join_after_take_drop():
    cases = [
        (
            Table.from_rows([("a", "b", "c"), (1, 2, 3)], header=True).take(
                "c", "a"
            ),
            Table.from_rows([("a", "d"), (1, 4)], header=True),
            ["a"],
            "inner",
            [{"c": 3, "a": 1, "d": 4}],
        ),
        (
            Table.from_rows([["a", "b", "c"], [1, 2, 3]], header=True).take(
                "c", "a"
            ),
            Table.from_rows([["a", "d"], [1, 4]], header=True),
            ["a"],
            "inner",
            [{"c": 3, "a": 1, "d": 4}],
        ),
        (
            Table.from_rows([("x", "a", "b"), (0, 1, 2)], header=True).drop(
                "x"
            ),
            Table.from_rows([("a", "d"), (1, 4)], header=True),
            ["a"],
            "inner",
            [{"a": 1, "b": 2, "d": 4}],
        ),
        (
            Table.from_rows([("a", "b", "c"), (1, 2, 3)], header=True).take(
                "c", "a"
            ),
            Table.from_rows([("a", "d"), (1, 4)], header=True),
            c.LEFT.col("a") == c.RIGHT.col("a"),
            "inner",
            [{"c": 3, "a_LEFT": 1, "a_RIGHT": 1, "d": 4}],
        ),
        (
            Table.from_rows([("a", "c"), (1, 3)], header=True),
            Table.from_rows([("a", "b", "d"), (1, 2, 4)], header=True).take(
                "a", "d"
            ),
            ["a"],
            "inner",
            [{"a": 1, "c": 3, "d": 4}],
        ),
        (
            Table.from_rows([], header=["x", "k"]).drop("x"),
            Table.from_rows([(9, 2)], header=["v", "k"]),
            ["k"],
            "full",
            [{"k": 2, "v": 9}],
        ),
        (
            Table.from_rows([], header=["k"]),
            Table.from_rows([(9, 2)], header=["v", "k"]),
            ["k"],
            "full",
            [{"k": 2, "v": 9}],
        ),
        (
            Table.from_rows([("x", "k"), (1, 2)], header=True).drop("x"),
            Table.from_rows([("v", "k"), (9, 3)], header=True),
            ["k"],
            "right",
            [{"k": 3, "v": 9}],
        ),
        (
            Table.from_rows([("x", "k"), (1, 2)], header=True).drop("x"),
            Table.from_rows([("v", "k"), (9, 2), (8, 3)], header=True),
            ["k"],
            "full",
            [{"k": 2, "v": 9}, {"k": 3, "v": 8}],
        ),
        (
            Table.from_rows([{"a": 1, "b": 2, "c": 3}]).take("c", "a"),
            Table.from_rows([{"a": 1, "d": 4}]),
            ["a"],
            "inner",
            [{"c": 3, "a": 1, "d": 4}],
        ),
        (
            Table.from_rows([{"a": 1, "b": 2}]).rename({"b": "c"}),
            Table.from_rows([{"a": 1, "d": 4}]),
            ["a"],
            "inner",
            [{"a": 1, "c": 2, "d": 4}],
        ),
        (
            Table.from_rows([("a", "b"), (1, 2)], header=True),
            Table.from_rows([("a", "c"), (1, 3)], header=True),
            ["a"],
            "inner",
            [{"a": 1, "b": 2, "c": 3}],
        ),
    ]
    for left, right, on, how, expected in cases:
        assert (
            list(left.join(right, on=on, how=how).into_iter_rows(dict))
            == expected
        )


def test_join_full_take_trimmed_right_spy():
    consumed = []

    def spy(rows):
        for row in rows:
            consumed.append(row)
            yield row

    result = list(
        Table.from_rows([("a", "c"), (1, 3)], header=True)
        .join(
            Table.from_rows(
                spy([("x", "a", "d"), (0, 1, 4)]), header=True
            ).take("a", "d"),
            on=["a"],
            how="full",
        )
        .into_iter_rows(dict)
    )
    assert result == [{"a": 1, "c": 3, "d": 4}]
    assert consumed == [("x", "a", "d"), (0, 1, 4)]


def test_join_pivot_no_extra_pipeline_stage():
    rearranged = Table.from_rows(
        [("a", "b", "c"), (1, 2, 3)], header=True
    ).take("c", "a")
    rearranged.embed_conversions()
    assert rearranged.pipeline is not None
    assert [col.index for col in rearranged.meta_columns.columns] == [0, 1]

    renamed = Table.from_rows([("a", "b"), (1, 2)], header=True).rename(
        {"a": "A"}
    )
    renamed.embed_conversions()
    assert renamed.pipeline is None

    fresh = Table.from_rows([("a", "b"), (1, 2)], header=True)
    fresh.embed_conversions()
    assert fresh.pipeline is None


def test_pivot_after_take_and_rename():
    result = list(
        Table.from_rows(
            [("k", "v", "n"), ("x", "p", 1), ("x", "q", 2)], header=True
        )
        .take("n", "v", "k")
        .pivot(
            rows=["k"],
            columns=["v"],
            values={"n": c.ReduceFuncs.Sum(c.col("n"))},
        )
        .into_iter_rows(dict)
    )
    assert result == [{"k": "x", "p - n": 1, "q - n": 2}]

    result = list(
        Table.from_rows(
            [{"k": "x", "v": "p", "n": 1}, {"k": "x", "v": "q", "n": 2}]
        )
        .rename({"n": "num"})
        .pivot(
            rows=["k"],
            columns=["v"],
            values={"n": c.ReduceFuncs.Sum(c.col("num"))},
        )
        .into_iter_rows(dict)
    )
    assert result == [{"k": "x", "p - n": 1, "q - n": 2}]


def test_table_chain_row_types():
    result = list(
        Table.from_rows([{"a": 1}])
        .chain(Table.from_rows([("a",), (2,)], header=True))
        .into_iter_rows(dict)
    )
    assert result == [{"a": 1}, {"a": 2}]

    result = list(
        Table.from_rows([{"a": 1}])
        .chain(Table.from_rows([{"b": 2}]))
        .into_iter_rows(dict)
    )
    assert result == [{"a": 1, "b": None}, {"a": None, "b": 2}]

    result = list(
        Table.from_rows([{"a": 1}])
        .chain(Table.from_rows([{"b": 2}]))
        .into_iter_rows(tuple)
    )
    assert result == [(1, None), (None, 2)]

    result = list(
        Table.from_rows([["a"], [1]], header=True)
        .chain(Table.from_rows([("a",), (2,)], header=True))
        .into_iter_rows(list)
    )
    assert result == [[1], [2]]
    assert all(isinstance(row, list) for row in result)

    left = Table.from_rows([("a",), (1,)], header=True)
    right = Table.from_rows([("a",), (2,)], header=True)
    chained = left.chain(right)
    assert chained is left
    assert chained.pipeline is None
    assert list(chained.into_iter_rows(tuple)) == [(1,), (2,)]

    result = list(
        Table.from_rows([{"a": 1}])
        .chain(Table.from_rows([{"a": 2}]))
        .into_iter_rows(dict)
    )
    assert result == [{"a": 1}, {"a": 2}]

    result = list(
        Table.from_rows([{"a": 1}])
        .chain(Table.from_rows([{"a": 2}]))
        .into_iter_rows(tuple)
    )
    assert result == [(1,), (2,)]


def test_col_ref_reuse_across_tables():
    col = c.col("a")
    t1 = Table.from_rows([("x", "a"), (1, 2)], header=True).update(b=col + 1)
    t2 = Table.from_rows([("a", "x"), (3, 4)], header=True).update(b=col + 1)
    assert list(t2.into_iter_rows(dict)) == [{"a": 3, "x": 4, "b": 4}]
    assert list(t1.into_iter_rows(dict)) == [{"x": 1, "a": 2, "b": 3}]


def test_col_ref_reuse_across_stages():
    col = c.col("a")
    t = (
        Table.from_rows([("x", "a"), (1, 2)], header=True)
        .update(b=col + 1)
        .take("a", "x", "b")
        .update(d=c.col("b") + col)
    )
    assert list(t.into_iter_rows(dict)) == [{"a": 2, "x": 1, "b": 3, "d": 5}]


def test_col_ref_reuse_across_join_sides():
    col = c.col("a")
    t = (
        Table.from_rows([("x", "a"), (1, 2)], header=True)
        .update(y=col)
        .join(
            Table.from_rows([("a", "z"), (3, 4)], header=True).update(w=col),
            on=c.LEFT.col("y") == c.RIGHT.col("z") - 2,
            how="inner",
        )
    )
    assert list(t.into_iter_rows(dict)) == [
        {
            "x": 1,
            "a_LEFT": 2,
            "y": 2,
            "a_RIGHT": 3,
            "z": 4,
            "w": 3,
        }
    ]


def test_join_condition_reuse_different_positions():
    on = c.LEFT.col("k") == c.RIGHT.col("k")
    t1 = Table.from_rows([("k", "a"), (1, 2)], header=True).join(
        Table.from_rows([("k", "b"), (1, 3)], header=True),
        on=on,
        how="inner",
    )
    t2 = Table.from_rows([("x", "k"), (9, 1)], header=True).join(
        Table.from_rows([("z", "k"), (8, 1)], header=True),
        on=on,
        how="inner",
    )
    assert list(t1.into_iter_rows(dict)) == [
        {"k_LEFT": 1, "a": 2, "k_RIGHT": 1, "b": 3}
    ]
    assert list(t2.into_iter_rows(dict)) == [
        {"x": 9, "k_LEFT": 1, "z": 8, "k_RIGHT": 1}
    ]


def test_col_ref_outside_table_raises():
    with pytest.raises(c.ConversionException):
        c.col("a").execute({"a": 1})


def test_column_scope_tracks_inner():
    conv = c.col("a") + 1
    scoped = ColumnScope(conv, {(None, "a"): 0})
    assert scoped.contents == conv.contents
    assert list(scoped.get_dependencies(types=c.col)) == list(
        conv.get_dependencies(types=c.col)
    )


def test_column_ref_falls_back_to_outer_scope():
    inner = ColumnScope(c.col("a"), {(None, "missing"): 1})
    outer = ColumnScope(inner, {(None, "a"): 0})
    assert outer.execute((10, 20)) == 10


def test_from_rows_explicit_header_rebuilds_non_identity():
    assert list(
        Table.from_rows([(1, 2)], header={"y": 1, "x": 0}).into_iter_rows(
            tuple, include_header=True
        )
    ) == [("y", "x"), (2, 1)]

    buf = io.StringIO()
    Table.from_rows([(1, 2)], header={"y": 1, "x": 0}).into_csv(buf)
    assert buf.getvalue() == "y,x\r\n2,1\r\n"

    assert list(
        Table.from_rows(
            [{"a": 1, "b": 2}], header={"y": "b", "x": "a"}
        ).into_iter_rows(dict)
    ) == [{"y": 2, "x": 1}]

    assert list(
        Table.from_rows([{"a": 1, "b": 2}], header=["y", "x"]).into_iter_rows(
            dict
        )
    ) == [{"y": 1, "x": 2}]

    row = (1, 2)
    table = Table.from_rows([row], header=["a", "b"])
    assert table.pending_changes == 0
    assert next(iter(table.into_iter_rows(tuple))) is row

    row = {"a": 1, "b": 2}
    table = Table.from_rows([row], header={"a": "a", "b": "b"})
    assert table.pending_changes == 0
    assert next(iter(table.into_iter_rows(dict))) is row


def test_from_rows_str_bytes_are_scalar_for_header():
    assert list(
        Table.from_rows(["a", "bc"], header=["x"]).into_iter_rows(tuple)
    ) == [("a",), ("bc",)]
    assert list(
        Table.from_rows([b"a", b"bc"], header=["x"]).into_iter_rows(tuple)
    ) == [(b"a",), (b"bc",)]
    with pytest.raises(ValueError, match="first row is not sized"):
        Table.from_rows(["a", "bc"], header={"x": 0})


def test_from_csv_skips_blanks_and_rejects_ragged(monkeypatch, tmp_path):
    buf = io.StringIO("a,b\n1,2\n\n3,4\n")
    assert list(Table.from_csv(buf, header=True).into_iter_rows(dict)) == [
        {"a": "1", "b": "2"},
        {"a": "3", "b": "4"},
    ]

    buf = io.StringIO("a,b\n1,2\n\n3,4\n")
    assert list(Table.from_csv(buf, header=True).into_iter_rows(tuple)) == [
        ("1", "2"),
        ("3", "4"),
    ]

    with pytest.raises(
        ValueError, match="row on line 2 has 1 columns, expected 2"
    ):
        list(
            Table.from_csv(
                io.StringIO("a,b\n1\n"), header=True
            ).into_iter_rows(tuple)
        )
    with pytest.raises(
        ValueError, match="row on line 2 has 3 columns, expected 2"
    ):
        list(
            Table.from_csv(
                io.StringIO("a,b\n1,2,3\n"), header=True
            ).into_iter_rows(tuple)
        )

    buf = io.StringIO("only-one\na,b\n1,2\n")
    assert list(
        Table.from_csv(buf, header=True, skip_rows=1).into_iter_rows(dict)
    ) == [{"a": "1", "b": "2"}]

    buf = io.StringIO("\nonly-one\n\na,b\n1,2\n")
    assert list(
        Table.from_csv(buf, header=True, skip_rows=1).into_iter_rows(dict)
    ) == [{"a": "1", "b": "2"}]

    path = tmp_path / "ragged.csv"
    path.write_text("a,b\n1,2,3\n", encoding="utf-8")
    closed = _patch_open_tracking(monkeypatch)
    with pytest.raises(
        ValueError, match="row on line 2 has 3 columns, expected 2"
    ):
        list(Table.from_csv(str(path), header=True).into_iter_rows(tuple))
    assert closed


def test_explode_and_wide_to_long_keep_duplicates():
    result = list(
        Table.from_rows([["a"], [[1, 2]]], header=True)
        .zip(Table.from_rows([["a"], [10]], header=True))
        .explode("a")
        .into_iter_rows(tuple, include_header=True)
    )
    assert result == [("a", "a"), (1, 10), (2, 10)]

    result = list(
        Table.from_rows(
            [("a", "a", "b"), (1, 2, [3, 4])],
            header=True,
            duplicate_columns="keep",
        )
        .explode("b")
        .into_iter_rows(tuple, include_header=True)
    )
    assert result == [("a", "a", "b"), (1, 2, 3), (1, 2, 4)]

    result = list(
        Table.from_rows(
            [("a", "a", "b"), (1, 2, 3)],
            header=True,
            duplicate_columns="keep",
        )
        .wide_to_long(keep_cols=["a"])
        .into_iter_rows(tuple, include_header=True)
    )
    assert result == [
        ("a", "name", "value"),
        (1, "a", 2),
        (1, "b", 3),
    ]

    with pytest.raises(ValueError) as exc:
        Table.from_rows([(1, 2)], header=["a", "b"]).wide_to_long(
            col_for_names="a", keep_cols=["a"]
        )
    assert exc.value.args == ("such column already exists", "a")


def test_into_iter_rows_passthrough_mixed_row_types():
    assert list(Table.from_rows([(1, 2), [3, 4]]).into_iter_rows(tuple)) == [
        (1, 2),
        [3, 4],
    ]


def test_drop_keep_removes_first_duplicate_only():
    result = list(
        Table.from_rows(
            [("a", "a", "b"), (1, 2, 3)],
            header=True,
            duplicate_columns="keep",
        )
        .drop("a")
        .into_iter_rows(tuple, include_header=True)
    )
    assert result == [("a", "b"), (2, 3)]


def test_rename_raises_on_collision_unless_keep():
    with pytest.raises(ValueError) as exc:
        Table.from_rows([(1, 2)], header=["a", "b"]).rename({"a": "b"})
    assert exc.value.args == ("such column already exists", "b")

    result = list(
        Table.from_rows([(1, 2)], header=["a", "b"])
        .rename({"a": "b", "b": "a"})
        .into_iter_rows(tuple, include_header=True)
    )
    assert result == [("b", "a"), (1, 2)]

    result = list(
        Table.from_rows([(1, 2)], header=["a", "b"], duplicate_columns="keep")
        .rename({"a": "b"})
        .into_iter_rows(tuple, include_header=True)
    )
    assert result == [("b", "b"), (1, 2)]


def test_skip_rows_past_end_empty_and_header_true_by_path_yields_data(
    tmp_path,
):
    table = Table.from_rows([(1, 2)], header=["a", "b"], skip_rows=5)
    assert table.columns == ["a", "b"]
    assert list(table.into_iter_rows(tuple)) == []

    csv_path = tmp_path / "t.csv"
    csv_path.write_text("a,b\n1,2\n3,4\n", encoding="utf-8")
    assert list(
        Table.from_csv(str(csv_path), header=True).into_iter_rows(tuple)
    ) == [("1", "2"), ("3", "4")]

    jsonl_path = tmp_path / "t.jsonl"
    jsonl_path.write_text('{"a": 1}\n{"a": 2}\n', encoding="utf-8")
    assert list(
        Table.from_jsonl(str(jsonl_path), header=True).into_iter_rows(dict)
    ) == [{"a": 1}, {"a": 2}]


def test_update_all_col_reads_row():
    result = list(
        Table.from_rows([("a", "b"), ("xy", "zw")], header=True)
        .update_all(c.this + c.col("b"))
        .into_iter_rows(dict)
    )
    assert result == [{"a": "xyzw", "b": "zwzw"}]

    assert list(
        Table.from_rows([("a", "b"), ("xy", "zw")], header=True)
        .update_all(c.col("a").pipe(c.this + c.col("b")))
        .into_iter_rows(tuple)
    ) == [("xyzw", "xyzw")]

    result = list(
        Table.from_rows([("a", "b"), ("xy", "zw")], header=True)
        .update(c=c.col("a") + c.col("b"))
        .update_all(c.this + c.col("b"))
        .into_iter_rows(dict)
    )
    assert result == [
        {"a": "xyzw", "b": "zwzw", "c": "xyzwzw"},
    ]


def test_from_rows_header_true_row_type_from_first_data_row(tmp_path):
    types = [
        type(r)
        for r in Table.from_rows(
            [("a", "b"), [1, 2], [3, 4]], header=True
        ).into_iter_rows(tuple)
    ]
    assert types == [tuple, tuple]

    table = Table.from_rows([("a", "b")], header=True)
    assert table.columns == ["a", "b"]
    assert list(table.into_iter_rows(tuple)) == []

    csv_path = tmp_path / "header_only.csv"
    csv_path.write_text("a,b\n", encoding="utf-8")
    table = Table.from_csv(str(csv_path), header=True)
    assert table.columns == ["a", "b"]
    assert list(table.into_iter_rows(tuple)) == []

    assert list(
        Table.from_csv(io.StringIO("a,b\n1,2\n"), header=True).into_iter_rows(
            list
        )
    ) == [["1", "2"]]

    with pytest.raises(
        ValueError, match="row on line 2 has 3 columns, expected 2"
    ):
        Table.from_csv(io.StringIO("a,b\n1,2,3\n"), header=True)

    assert list(
        Table.from_rows(["name", "cde"], header=True).into_iter_rows(dict)
    ) == [{"name": "cde"}]
    assert list(
        Table.from_rows([{"a": 1, "b": 2}], header=True).into_iter_rows(dict)
    ) == [{"a": 1, "b": 2}]


def test_from_csv_header_only_by_path_closes_file(monkeypatch, tmp_path):
    path = tmp_path / "header_only.csv"
    path.write_text("a,b\n", encoding="utf-8")
    closed = _patch_open_tracking(monkeypatch)
    table = Table.from_csv(str(path), header=True)
    assert closed
    assert table.columns == ["a", "b"]
    assert list(table.into_iter_rows(tuple)) == []


def test_empty_input_header_none_has_no_columns(tmp_path):
    table = Table.from_rows([], header=None)
    assert table.columns == []
    assert list(table.into_iter_rows(dict)) == []

    empty_csv = tmp_path / "empty.csv"
    empty_csv.write_text("", encoding="utf-8")
    table = Table.from_csv(str(empty_csv))
    assert table.columns == []
    assert list(table.into_iter_rows(dict)) == []

    table = Table.from_jsonl(io.StringIO(""), header=None)
    assert table.columns == []
    assert list(table.into_iter_rows(dict)) == []

    empty_jsonl = tmp_path / "empty.jsonl"
    empty_jsonl.write_text("", encoding="utf-8")
    table = Table.from_jsonl(str(empty_jsonl))
    assert table.columns == []
    assert list(table.into_iter_rows(dict)) == []

    with pytest.raises(ValueError):
        Table.from_rows([], header=True)


def test_unknown_columns_raise_missing_columns():
    table = Table.from_rows([(1, 2)], header=["a", "b"])

    with pytest.raises(ValueError) as exc:
        table.update(x=c.col("z"))
    assert exc.value.args == ("missing columns", {"z"})

    with pytest.raises(ValueError) as exc:
        Table.from_rows([(1, 2)], header=["a", "b"]).update(
            x=c.col("z") + c.col("w")
        )
    assert exc.value.args == ("missing columns", {"z", "w"})

    with pytest.raises(ValueError) as exc:
        Table.from_rows([(1, 2)], header=["a", "b"]).filter(c.col("z"))
    assert exc.value.args == ("missing columns", {"z"})

    with pytest.raises(ValueError) as exc:
        Table.from_rows([(1, 2)], header=["a", "b"]).pivot(
            rows=["z"],
            columns=["b"],
            values={"s": c.ReduceFuncs.Sum(c.col("a"))},
        )
    assert exc.value.args == ("missing columns", {"z"})

    with pytest.raises(ValueError) as exc:
        Table.from_rows([(1, 2)], header=["a", "b"]).wide_to_long(
            keep_cols=["z"]
        )
    assert exc.value.args == ("missing columns", {"z"})

    left = Table.from_rows([(1, 2)], header=["a", "b"])
    right = Table.from_rows([(1, 3)], header=["a", "c"])
    with pytest.raises(ValueError) as exc:
        left.join(right, on=c.LEFT.col("z") == c.RIGHT.col("a"), how="inner")
    assert exc.value.args == ("missing columns", {"z"})

    left = Table.from_rows([(1, 2)], header=["a", "b"])
    right = Table.from_rows([(1, 3)], header=["a", "c"])
    with pytest.raises(ValueError) as exc:
        left.join(right, on=c.LEFT.col("a") == c.RIGHT.col("z"), how="inner")
    assert exc.value.args == ("missing columns", {"z"})

    left = Table.from_rows([(1, 2)], header=["a", "b"])
    right = Table.from_rows([(1, 3)], header=["a", "c"])
    with pytest.raises(ValueError) as exc:
        left.join(right, on=["c"], how="inner")
    assert exc.value.args == ("missing columns", {"c"})

    left = Table.from_rows([(1, 2)], header=["a", "b"])
    right = Table.from_rows([(1, 3)], header=["a", "c"])
    with pytest.raises(ValueError) as exc:
        left.join(right, on=["b"], how="inner")
    assert exc.value.args == ("missing columns", {"b"})


def test_table_cumulative_update_and_reset():
    def cum(col="a"):
        return c.col(col).cumulative(c.this, c.this + c.PREV)

    expected_dicts = [
        {"a": 1, "total": 1},
        {"a": 2, "total": 3},
        {"a": 3, "total": 6},
    ]
    for rows, header, col, out_type, include_header, expected in (
        (
            [{"a": 1}, {"a": 2}, {"a": 3}],
            None,
            "a",
            dict,
            False,
            expected_dicts,
        ),
        (
            [("a",), (1,), (2,), (3,)],
            True,
            "a",
            tuple,
            True,
            [("a", "total"), (1, 1), (2, 3), (3, 6)],
        ),
        (
            [(1,), (2,), (3,)],
            False,
            "COLUMN_0",
            tuple,
            False,
            [(1, 1), (2, 3), (3, 6)],
        ),
        ([[1], [2], [3]], ["a"], "a", dict, False, expected_dicts),
    ):
        assert (
            list(
                Table.from_rows(rows, header=header)
                .update(total=cum(col))
                .into_iter_rows(out_type, include_header=include_header)
            )
            == expected
        )

    assert list(
        Table.from_rows(
            [
                {"a": 1, "r": False},
                {"a": 2, "r": False},
                {"a": 10, "r": True},
                {"a": 5, "r": False},
            ]
        )
        .update(
            total=c.if_(
                c.col("r"),
                c.col("a").cumulative_reset("run"),
                c.col("a"),
            ).cumulative(c.this, c.this + c.PREV, label_name="run")
        )
        .into_iter_rows(dict)
    ) == [
        {"a": 1, "r": False, "total": 1},
        {"a": 2, "r": False, "total": 3},
        {"a": 10, "r": True, "total": 10},
        {"a": 5, "r": False, "total": 15},
    ]

    # Filter, chained updates, and cross-chain cumulative state
    assert list(
        Table.from_rows([{"a": 2}, {"a": 2}, {"a": 1}])
        .filter(cum() <= 3)
        .into_iter_rows(dict)
    ) == [{"a": 2}]

    assert list(
        Table.from_rows([{"a": 1}, {"a": 2}, {"a": 3}])
        .update(total=cum())
        .update(doubled=c.col("total") * 2)
        .into_iter_rows(dict)
    ) == [
        {"a": 1, "total": 1, "doubled": 2},
        {"a": 2, "total": 3, "doubled": 6},
        {"a": 3, "total": 6, "doubled": 12},
    ]

    for left_rows, right_rows, expected in (
        (
            [{"a": 1}, {"a": 2}],
            [{"a": 3}, {"a": 4}],
            [
                {"a": 1, "total": 1},
                {"a": 2, "total": 3},
                {"a": 3, "total": 6},
                {"a": 4, "total": 10},
            ],
        ),
        (
            [{"a": 1, "b": "x"}, {"a": 2, "b": "y"}],
            [{"a": 3, "c": "z"}, {"a": 4, "c": "w"}],
            [
                {"a": 1, "b": "x", "c": None, "total": 1},
                {"a": 2, "b": "y", "c": None, "total": 3},
                {"a": 3, "b": None, "c": "z", "total": 6},
                {"a": 4, "b": None, "c": "w", "total": 10},
            ],
        ),
    ):
        assert (
            list(
                Table.from_rows(left_rows)
                .chain(Table.from_rows(right_rows))
                .update(total=cum())
                .into_iter_rows(dict)
            )
            == expected
        )


def test_table_cumulative_from_csv_and_outputs(monkeypatch, tmp_path):
    import json

    csv_path = tmp_path / "nums.csv"
    csv_path.write_text("a\n1\n2\n3\n", encoding="utf-8")

    closed = _patch_open_tracking(monkeypatch)
    it = (
        Table.from_csv(str(csv_path), header=True)
        .update(
            total=c.col("a").as_type(int).cumulative(c.this, c.this + c.PREV)
        )
        .into_iter_rows(dict)
    )
    assert not closed
    assert list(it) == [
        {"a": "1", "total": 1},
        {"a": "2", "total": 3},
        {"a": "3", "total": 6},
    ]
    assert closed

    csv_out = io.StringIO()
    Table.from_rows([{"a": 1}, {"a": 2}, {"a": 3}]).update(
        total=c.col("a").cumulative(c.this, c.this + c.PREV)
    ).into_csv(csv_out)
    assert csv_out.getvalue().splitlines() == ["a,total", "1,1", "2,3", "3,6"]

    jsonl_out = io.StringIO()
    Table.from_rows([{"a": 1}, {"a": 2}, {"a": 3}]).update(
        total=c.col("a").cumulative(c.this, c.this + c.PREV)
    ).into_jsonl(jsonl_out)
    assert [
        json.loads(line) for line in jsonl_out.getvalue().splitlines()
    ] == [
        {"a": 1, "total": 1},
        {"a": 2, "total": 3},
        {"a": 3, "total": 6},
    ]


def test_table_cumulative_empty_and_passthrough():
    import itertools

    assert (
        list(
            Table.from_rows([], header=["a"])
            .update(total=c.col("a").cumulative(c.this, c.this + c.PREV))
            .into_iter_rows(dict)
        )
        == []
    )
    assert list(
        Table.from_rows([], header=["a"])
        .update(total=c.col("a").cumulative(c.this, c.this + c.PREV))
        .into_iter_rows(tuple, include_header=True)
    ) == [("a", "total")]

    chunks = Table.from_rows(
        [{"a": 1}, {"a": 2}, {"a": 3}]
    ).into_list_of_iterables(dict)
    assert len(chunks) == 2
    assert not any(isinstance(chunk, itertools.chain) for chunk in chunks)
    assert list(itertools.chain.from_iterable(chunks)) == [
        {"a": 1},
        {"a": 2},
        {"a": 3},
    ]


def test_table_join_non_exact_row_types():
    Row = namedtuple("Row", ["k", "v"])

    # Filtered namedtuple join: filter drops a key present on both sides
    left = Table.from_rows(
        [Row(1, 10), Row(2, 20)], header=["id", "val"]
    ).filter(c.col("id") != 2)
    right = Table.from_rows([Row(1, "x"), Row(2, "y")], header=["id", "tag"])
    assert list(
        left.join(right, on=["id"], how="inner").into_iter_rows(dict)
    ) == [{"id": 1, "val": 10, "tag": "x"}]

    # Default positional headers (header=None) on namedtuple rows
    assert list(
        Table.from_rows([Row(1, 10)])
        .join(Table.from_rows([Row(1, "x")]), on=["COLUMN_0"], how="inner")
        .into_iter_rows(tuple)
    ) == [(1, 10, "x")]

    # OrderedDict joined with deque using explicit conversion condition
    od_left = Table.from_rows([OrderedDict([("id", 1), ("a", "p")])])
    dq_right = Table.from_rows([deque([1, 100])], header=["rid", "score"])
    assert list(
        od_left.join(
            dq_right,
            on=c.LEFT.col("id") == c.RIGHT.col("rid"),
            how="inner",
        ).into_iter_rows(dict)
    ) == [{"id": 1, "a": "p", "rid": 1, "score": 100}]


@pytest.mark.parametrize(
    "kind,apply_filter,expected",
    [
        (
            "namedtuple",
            False,
            [{"dept": "eng", "USD - sum": 10, "EUR - sum": 20}],
        ),
        ("namedtuple", True, [{"dept": "eng", "EUR - sum": 20}]),
        (
            "ordered_dict",
            False,
            [{"dept": "eng", "USD - sum": 10, "EUR - sum": 20}],
        ),
        (
            "deque",
            False,
            [{"dept": "eng", "USD - sum": 10, "EUR - sum": 20}],
        ),
    ],
)
def test_table_pivot_non_exact_row_types(kind, apply_filter, expected):
    PivotRow = namedtuple("PivotRow", ["dept", "ccy", "rev"])
    raw = [("eng", "USD", 10), ("eng", "EUR", 20)]
    if kind == "namedtuple":
        rows, header = [PivotRow(*r) for r in raw], ["dept", "ccy", "rev"]
    elif kind == "ordered_dict":
        rows = [OrderedDict(zip(["dept", "ccy", "rev"], r)) for r in raw]
        header = None
    else:
        rows, header = [deque(r) for r in raw], ["dept", "ccy", "rev"]

    table = Table.from_rows(rows, header=header)
    if apply_filter:
        table = table.filter(c.col("rev") > 10)
    assert (
        list(
            table.pivot(
                rows=["dept"],
                columns=["ccy"],
                values={"sum": c.ReduceFuncs.Sum(c.col("rev"))},
            ).into_iter_rows(dict)
        )
        == expected
    )


@pytest.mark.parametrize(
    "rows,header,target_type,expected",
    [
        (
            [namedtuple("Row", ["id", "val"])(1, 2)],
            ["id", "val"],
            tuple,
            (1, 2),
        ),
        ([OrderedDict([("a", 1)])], None, dict, {"a": 1}),
        ([deque([1, 2])], ["id", "val"], list, [1, 2]),
    ],
)
def test_into_iter_rows_casts_non_exact_row_types(
    rows, header, target_type, expected
):
    out = list(
        Table.from_rows(rows, header=header).into_iter_rows(target_type)
    )
    assert out == [expected] and type(out[0]) is target_type


def test_table_failed_join_pivot_preserves_pending_rename():
    t1 = Table.from_rows([{"a": 1, "b": 2}]).rename({"a": "x"})
    t2 = Table.from_rows([{"x": 1}])
    with pytest.raises(ValueError, match="missing columns"):
        t1.join(t2, on=["missing"], how="inner")
    assert list(t1.into_iter_rows(dict)) == [{"x": 1, "b": 2}]

    t3 = Table.from_rows([{"a": 1, "b": 2}]).rename({"a": "x"})
    with pytest.raises(ValueError, match="missing columns"):
        t3.pivot(
            rows=["missing"],
            columns=["b"],
            values={"cnt": c.ReduceFuncs.Count()},
        )
    assert list(t3.into_iter_rows(dict)) == [{"x": 1, "b": 2}]


def test_into_jsonl_parity_custom_writer_and_empty(tmp_path):
    import json

    rows = [
        {
            "text": '日本語 🎉 "quote" \\slash\n\t',
            "nums": [1, -2.5, True, False, None],
            "nested": {"k": ["v", {"deep": 0}]},
        },
        {"text": "", "nums": [], "nested": {}},
    ]

    ref = io.StringIO()
    for row in rows:
        json.dump(row, ref, ensure_ascii=False)
        ref.write("\n")
    expected = ref.getvalue()

    buf = io.StringIO()
    Table.from_rows(rows).into_jsonl(buf)
    assert buf.getvalue() == expected
    assert buf.closed is False

    path = tmp_path / "out.jsonl"
    Table.from_rows(rows).into_jsonl(str(path))
    assert path.read_text(encoding="utf-8") == expected

    class RecordingWriter:
        def __init__(self):
            self.writes = []

        def write(self, data):
            self.writes.append(data)
            return len(data)

    writer = RecordingWriter()
    Table.from_rows(rows).into_jsonl(writer)
    assert len(writer.writes) == len(rows)
    assert all(chunk.endswith("\n") for chunk in writer.writes)
    assert "".join(writer.writes) == expected

    empty_writer = RecordingWriter()
    Table.from_rows([]).into_jsonl(empty_writer)
    assert empty_writer.writes == []

    empty_path = tmp_path / "empty.jsonl"
    Table.from_rows([]).into_jsonl(str(empty_path))
    assert empty_path.read_text(encoding="utf-8") == ""


def test_into_jsonl_serialization_error_no_partial_line_and_closes_file(
    monkeypatch, tmp_path
):
    rows = [{"a": 1, "b": "ok"}, {"a": 2, "b": object()}]

    buf = io.StringIO()
    with pytest.raises(TypeError):
        Table.from_rows(rows).into_jsonl(buf)
    assert buf.closed is False
    assert buf.getvalue() == '{"a": 1, "b": "ok"}\n'

    path = tmp_path / "err.jsonl"
    closed = _patch_open_tracking(monkeypatch)
    with pytest.raises(TypeError):
        Table.from_rows(rows).into_jsonl(str(path))
    assert closed
    assert path.read_text(encoding="utf-8") == '{"a": 1, "b": "ok"}\n'

    cycle = {}
    cycle["self"] = cycle
    cycle_buf = io.StringIO()
    with pytest.raises(ValueError, match="Circular reference"):
        Table.from_rows([{"a": 1}, {"a": cycle}]).into_jsonl(cycle_buf)
    assert cycle_buf.getvalue() == '{"a": 1}\n'


def test_from_csv_preamble_split_edge_cases():
    csv_text = (
        "\n"
        "meta-single-col\n"
        "\n"
        "p1,p2,p3,p4\n"
        "\n"
        "a,b\n"
        "\n"
        "1,2\n"
        "\n"
        "3,4\n"
    )
    assert list(
        Table.from_csv(
            io.StringIO(csv_text), header=True, skip_rows=2
        ).into_iter_rows(dict)
    ) == [{"a": "1", "b": "2"}, {"a": "3", "b": "4"}]

    # Negative exact int skips 0 rows, matching HEAD behavior
    assert list(
        Table.from_csv(
            io.StringIO("\na,b\n1,2\n"), header=True, skip_rows=-3
        ).into_iter_rows(dict)
    ) == [{"a": "1", "b": "2"}]

    # Blank-only and skip_rows >= non-empty rows yield empty tables
    for content, skip in [
        ("", 0),
        ("\n\n\n", 0),
        ("\n\n\n", 2),
        ("a,b\n1,2\n", 2),
        ("a,b\n1,2\n", 5),
    ]:
        assert (
            list(
                Table.from_csv(
                    io.StringIO(content), skip_rows=skip
                ).into_iter_rows(tuple)
            )
            == []
        )

    # Single-row CSV (header=False) and header-only CSV (header=True)
    assert list(
        Table.from_csv(
            io.StringIO("x\n1,2\n"), header=False, skip_rows=1
        ).into_iter_rows(tuple)
    ) == [("1", "2")]
    assert (
        list(
            Table.from_csv(
                io.StringIO("x\na,b\n"), header=True, skip_rows=1
            ).into_iter_rows(dict)
        )
        == []
    )


def test_from_csv_ragged_body_lazy_line_num_and_file_closure(
    monkeypatch, tmp_path
):
    # Line 1: a,b
    # Line 2-3: "x\ny",2  (valid first data row so Table.from_csv succeeds)
    # Line 4: blank
    # Line 5: 3,4,5      (ragged row hit lazily inside the tight body loop)
    csv_text = 'a,b\n"x\ny",2\n\n3,4,5\n'
    path = tmp_path / "lazy_ragged.csv"
    path.write_bytes(csv_text.encode("utf-8"))

    closed = _patch_open_tracking(monkeypatch)
    table = Table.from_csv(str(path), header=True)
    assert not closed
    it = iter(table.into_iter_rows(tuple))
    assert next(it) == ("x\ny", "2")
    with pytest.raises(
        ValueError, match="row on line 5 has 3 columns, expected 2"
    ):
        next(it)
    # Assert closure while table and iterator are still alive (not via __del__)
    assert closed
    assert it is not None and table is not None

    buf = io.StringIO(csv_text)
    buf_table = Table.from_csv(buf, header=True)
    buf_it = iter(buf_table.into_iter_rows(tuple))
    assert next(buf_it) == ("x\ny", "2")
    with pytest.raises(
        ValueError, match="row on line 5 has 3 columns, expected 2"
    ):
        next(buf_it)
    assert buf.closed is False


def test_from_csv_non_exact_int_skip_rows_fallback(monkeypatch, tmp_path):
    class StatefulSkip(int):
        def __new__(cls, responses):
            obj = super().__new__(cls, 0)
            obj._responses = iter(responses)
            return obj

        def __gt__(self, other):
            return next(self._responses, False)

    # Row 1 ("meta"): skip (True)
    # Row 2 ("a,b"): keep (False) -> header
    # Row 3 ("1,2"): keep (False) -> data
    # Row 4 ("skip,me,midstream"): skip (True) -> would fail width if not skipped
    # Row 5 ("3,4"): keep (False) -> data
    csv_text = "meta\na,b\n1,2\nskip,me,midstream\n3,4\n"
    skip = StatefulSkip([True, False, False, True, False])
    assert list(
        Table.from_csv(
            io.StringIO(csv_text), header=True, skip_rows=skip
        ).into_iter_rows(dict)
    ) == [{"a": "1", "b": "2"}, {"a": "3", "b": "4"}]

    # Fallback loop also enforces lazy ragged-row closure
    ragged_path = tmp_path / "fallback_ragged.csv"
    ragged_path.write_text("meta\na,b\n1,2\n3,4,5\n", encoding="utf-8")
    closed = _patch_open_tracking(monkeypatch)
    table = Table.from_csv(
        str(ragged_path),
        header=True,
        skip_rows=StatefulSkip([True, False, False, False]),
    )
    assert not closed
    it = iter(table.into_iter_rows(tuple))
    assert next(it) == ("1", "2")
    with pytest.raises(
        ValueError, match="row on line 4 has 3 columns, expected 2"
    ):
        next(it)
    assert closed
    assert it is not None and table is not None

    # bool and float go through the fallback loop with identical semantics
    assert list(
        Table.from_csv(
            io.StringIO("skip\na,b\n1,2\n"), header=True, skip_rows=True
        ).into_iter_rows(dict)
    ) == [{"a": "1", "b": "2"}]
    assert list(
        Table.from_csv(
            io.StringIO("s1\ns2\na,b\n1,2\n"), header=True, skip_rows=1.5
        ).into_iter_rows(dict)
    ) == [{"a": "1", "b": "2"}]

    # Non-comparable skip_rows still raises TypeError and closes opened file
    closed = _patch_open_tracking(monkeypatch)
    with pytest.raises(TypeError):
        Table.from_csv(str(ragged_path), header=True, skip_rows="1")
    assert closed
