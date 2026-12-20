"""Implements streaming operations on table-like data and csv files.

Conversions are defined in realtime based on table headers and called methods:
 - update
 - take
 - drop
 - join

"""

import csv
import json
from collections.abc import Callable, Sized
from itertools import chain, zip_longest
from typing import (
    Any,
    Iterable,
    List,
    Mapping,
    Optional,
    Sequence,
    TextIO,
    Tuple,
    Union,
    cast,
)

from .._aggregations import Aggregate, GroupBy
from .._base import (
    And,
    BaseConversion,
    CallFunc,
    ConverterOptionsCtx,
    EscapedString,
    GeneratorComp,
    GetItem,
    If,
    InlineExpr,
    InputArg,
    NaiveConversion,
    Namespace,
    This,
    Tuple_,
    ensure_conversion,
)
from .._columns import ColumnChanges, ColumnRef, ColumnScope, MetaColumns
from .._joins import JoinConversion, LeftJoinCondition, RightJoinCondition
from .._reducers import ReduceFuncs

_none = BaseConversion._none
_UPDATE_ALL = "__update_all"
_UPDATE_ALL_ROW = "__update_all_row"


class CloseFileIterator:
    """Iterator wrapper, which closes file in the end."""

    def __init__(self, file_to_close):
        """Init instance.

        Args:
          file_to_close: file descriptor to be closed the first time __next__
            is called on this wrapper
        """
        self.file_to_close = file_to_close

    def __iter__(self):
        """Returns empty iterator."""
        return self

    def __next__(self):
        """Stops iteration and closes the underlying file descriptor."""
        self.file_to_close.close()
        self.file_to_close = None
        raise StopIteration

    def __del__(self):
        """Closes the file descriptor on garbage collection."""
        # Consider rewriting with: weakref.finalize
        if self.file_to_close:
            self.file_to_close.close()
            self.file_to_close = None


class CustomCsvDialect(csv.Dialect):
    """Create custom csv dialects without defining classes."""

    def __init__(
        self,
        delimiter=csv.excel.delimiter,
        quotechar=csv.excel.quotechar,
        escapechar=csv.excel.escapechar,
        doublequote=csv.excel.doublequote,
        skipinitialspace=csv.excel.skipinitialspace,
        lineterminator=csv.excel.lineterminator,
        quoting=csv.excel.quoting,
    ):
        """Init self."""
        self.delimiter = delimiter
        self.quotechar = quotechar
        self.escapechar = escapechar
        self.doublequote = doublequote
        self.skipinitialspace = skipinitialspace
        self.lineterminator = lineterminator
        self.quoting = quoting
        super().__init__()


def _prepare_column_names(names: Sequence[Any]):
    """Prepares column name from pieces, convertible to str."""
    return " - ".join(map(str, names))


class Table:
    """Streaming operations on table-like data and csv files.

    >>> Table.from_csv("input.csv", header=True).update(
    >>>     c=c.item("a") + c.item("b")
    >>> ).into_csv("output.csv")

    >>> list(
    >>>     Table.from_rows(
    >>>         [
    >>>             ("a", "b"),
    >>>             (1, 2),
    >>>             (3, 4),
    >>>         ],
    >>>         header=True,
    >>>     )
    >>>     .update(c=c.col("a") + c.col("b"))
    >>>     .into_iter_rows()
    >>> )
    [("a", "b", "c"), (1, 2, 3), (3, 4, 7)]

    """

    def __init__(
        self,
        row_type: "Optional[type]",
        rows_objects: "List[Iterable]",
        meta_columns: "MetaColumns",
        pending_changes: int,
        pipeline: "Optional[BaseConversion]" = None,
        file_to_close=None,
    ):
        """For internal use only. Use from_rows and from_csv methods."""
        self.row_type = row_type
        self.rows_objects: "Optional[List[Iterable]]" = rows_objects
        self.meta_columns = meta_columns
        self.pending_changes = pending_changes
        self.pipeline = pipeline
        self.file_to_close = file_to_close
        self.row_type = row_type

    def get_columns(self) -> "List[str]":
        """Return list of column names."""
        return [column.name for column in self.meta_columns.columns]

    columns = property(get_columns)

    @classmethod
    def from_rows(
        cls,
        rows: "Iterable[Union[dict, tuple, list, Any]]",
        header: """Optional[
            Union[
                bool, List[str], Tuple[str, ...], Mapping[str, Union[str, int]]
            ]
        ]""" = None,
        # Literal["raise", "keep", "drop", "mangle"]
        duplicate_columns: str = "raise",
        skip_rows: int = 0,
        file_to_close=None,
    ) -> "Table":
        """Initialize a table from an iterable of rows.

        Args:
          rows: can be either an iterable of any objects if no header inference
            is required OR an iterable of dicts, tuples or lists
          header: specifies header inference mode:

             * True: takes either the first tuple/list or keys of the first
               dict as a header. For dict rows, the first row is still emitted
               as data.
             * False: there's no header in input data, use numbered columns
               instead: COLUMN_0, COLUMN_1, etc.
             * list/tuple of str: there's no header in input data, so this is
               the header to be used (raises ValueError if numbers of columns
               don't match)
             * dict: its keys form the header, values are str/int indices to
               take values of columns from input rows (raises ValueError if
               numbers of columns don't match)
             * None: inspects the first row and if it's a dict, then takes its
               keys as a header and still emits the row as data

          duplicate_columns: either of following ("raise" by default):

            * "raise": ValueError is raise if a duplicate column is detected
            * "keep": duplicate columns are left as is, but when referenced the
              first one is used
            * "drop": duplicate columns are skipped
            * "mangle": names of duplicate columns are mangled like: "name",
              "name_1", "name_2", etc.

          skip_rows: number of rows to skip at the beginning. Useful when input
            data contains a header, but you provide your own - in this case
            it's convenient to skip the heading row from the input

          file_to_close: for internal use

        When the first row already has the requested ``into_iter_rows`` type
        and no column changes are pending, rows pass through unchanged, so the
        output row type is guaranteed only for homogeneous input.

        """
        columns = MetaColumns(duplicate_columns=duplicate_columns)

        rows = iter(rows)

        if skip_rows:
            for _ in range(skip_rows):
                if next(rows, _none) is _none:
                    break

        first_row = next(rows, _none)
        input_exhausted = first_row is _none
        first_row_is_sized = isinstance(first_row, Sized) and not isinstance(
            first_row, (str, bytes, bytearray)
        )
        row_type = tuple if first_row is _none else type(first_row)
        pending_changes = 0

        index: "Union[str, int]"
        if isinstance(header, (tuple, list)):
            if first_row is _none:
                for index, name in enumerate(header):
                    pending_changes |= columns.add(name, index, None)[1]

            elif first_row_is_sized:
                first_row = cast(Sized, first_row)
                if len(header) != len(first_row):
                    raise ValueError("non-matching number of columns")
                if isinstance(first_row, dict):
                    for name, index in zip(header, first_row):
                        pending_changes |= columns.add(name, index, None)[1]
                else:
                    for index, column in enumerate(header):
                        pending_changes |= columns.add(column, index, None)[1]
            else:
                if len(header) != 1:
                    raise ValueError("non-matching number of columns")
                pending_changes |= columns.add(header[0], None, This())[1]

        elif isinstance(header, dict):
            if first_row is _none:
                for name, index in header.items():
                    pending_changes |= columns.add(name, index, None)[1]

            elif first_row_is_sized:
                first_row = cast(Sized, first_row)
                if len(header) != len(first_row):
                    raise ValueError("non-matching number of columns")
                for name, index in header.items():
                    pending_changes |= columns.add(name, index, None)[1]
            else:
                raise ValueError(
                    "first row is not sized to apply header as dict"
                )

        # inferring a header
        elif isinstance(first_row, dict):
            if header is False:
                for key in first_row:
                    pending_changes |= columns.add(None, key, None)[1]
                pending_changes |= ColumnChanges.MUTATE
            else:
                for key in first_row:
                    pending_changes |= columns.add(key, key, None)[1]

        elif isinstance(first_row, (tuple, list)):
            if header is True:
                for index, column_name in enumerate(first_row):
                    pending_changes |= columns.add(column_name, index, None)[1]
                first_row = next(rows, _none)
                input_exhausted = first_row is _none
                row_type = tuple if first_row is _none else type(first_row)

            else:
                for index in range(len(first_row)):
                    pending_changes |= columns.add(None, index, None)[1]

        elif header is True:
            if first_row is _none:
                raise ValueError(
                    "impossible to infer header of an empty sequence"
                )
            pending_changes |= columns.add(first_row, None, This())[1]
            first_row = next(rows, _none)
            input_exhausted = first_row is _none
            row_type = tuple if first_row is _none else type(first_row)
            pending_changes |= ColumnChanges.MUTATE
        elif first_row is not _none:
            pending_changes |= columns.add(None, None, This())[1]
            pending_changes |= ColumnChanges.MUTATE

        if isinstance(header, (tuple, list, dict)) and first_row is not _none:
            if isinstance(first_row, dict):
                if any(
                    column.index != column.name for column in columns.columns
                ):
                    pending_changes |= ColumnChanges.REARRANGE
            elif any(
                column.index != index
                for index, column in enumerate(columns.columns)
            ):
                pending_changes |= ColumnChanges.REARRANGE

        rows_objects: "List[Iterable]" = [] if input_exhausted else [rows]
        if first_row is not _none:
            rows_objects.insert(0, (first_row,))

        if input_exhausted and file_to_close is not None:
            file_to_close.close()
            file_to_close = None

        return cls(
            row_type=row_type,
            rows_objects=rows_objects,
            meta_columns=columns,
            pending_changes=pending_changes,
            file_to_close=file_to_close,
        )

    csv_dialect = CustomCsvDialect

    @classmethod
    def from_csv(
        cls,
        filepath_or_buffer: "Union[str, TextIO]",
        header: """Optional[
            Union[
                bool, List[str], Tuple[str], Mapping[str, Union[str, int]]
            ]
        ]""" = None,
        duplicate_columns: str = "mangle",
        skip_rows: int = 0,
        dialect: "Union[str, CustomCsvDialect]" = "excel",
        encoding: str = "utf-8",
    ) -> "Table":
        """Initialize a table conversion from a csv-like object.

        Args:
          filepath_or_buffer: a filepath or something `csv.reader` can
            read

          header: specifies header inference mode:
             * True: takes either the first tuple/list or keys of the first
               dict as a header. For dict rows, the first row is still emitted
               as data.
             * False: there's no header in input data, use numbered columns
               instead: COLUMN_0, COLUMN_1, etc.
             * list/tuple of str: there's no header in input data, so this is
               the header to be used (raises ValueError if numbers of columns
               don't match)
             * dict: its keys form the header, values are str/int indices to
               take values of columns from input rows (raises ValueError if
               numbers of columns don't match)
             * None: inspects the first row and if it's a dict, then takes its
               keys as a header and still emits the row as data

          duplicate_columns: either of following ("mangle" by default):
            * "raise": ValueError is raise if a duplicate column is detected
            * "keep": duplicate columns are left as is, but when referenced the
              first one is used
            * "drop": duplicate columns are skipped
            * "mangle": names of duplicate columns are mangled like: "name",
              "name_1", "name_2", etc.

          skip_rows: number of non-empty records to skip at the beginning.
            Blank lines are skipped and do not count. Useful when input data
            contains a header, but you provide your own - in this case it's
            convenient to skip the heading row from the input

          dialect: a dialect acceptable by `csv.reader` There's a
            helper method:
            `Table.csv_dialect` to create
            dialects without defining classes

          encoding: encoding to pass to `open`
        """
        file_to_close: "Optional[TextIO]"
        buffer: "TextIO"
        if isinstance(filepath_or_buffer, str):
            buffer = file_to_close = (
                open(  # pylint: disable=consider-using-with # noqa: SIM115
                    filepath_or_buffer,
                    "r",
                    encoding=encoding,
                    newline="",
                )
            )
        else:
            buffer = filepath_or_buffer
            file_to_close = None

        def csv_rows():
            # Per row: skip empty records, one len, one tuple() (tuple already
            # paid today). Width is taken from the first yielded record so a
            # differently shaped preamble can be skip_rows'd first.
            # Design decision: split preamble/width setup from the hot loop
            # only for exact int skip_rows so skipped < skip_rows is guaranteed
            # monotonic (stateful int subclasses stay in the general loop).
            reader = csv.reader(buffer, dialect=dialect)
            len_ = len
            tuple_ = tuple
            exact_int = type(skip_rows) is int

            def raise_width_error(width, expected_width):
                if file_to_close is not None:
                    file_to_close.close()
                raise ValueError(
                    f"row on line {reader.line_num} has {width} columns,"
                    f" expected {expected_width}"
                )

            expected_width = None
            skipped = 0
            for record in reader:
                if not record:
                    continue
                if skipped < skip_rows:
                    skipped += 1
                    continue
                width = len_(record)
                if expected_width is None:
                    expected_width = width
                elif width != expected_width:
                    raise_width_error(width, expected_width)
                yield tuple_(record)
                if exact_int:
                    break
            else:
                return

            for record in reader:
                if not record:
                    continue
                width = len_(record)
                if width != expected_width:
                    raise_width_error(width, expected_width)
                yield tuple_(record)

        try:
            return cls.from_rows(
                csv_rows(),
                header,
                duplicate_columns,
                skip_rows=0,
                file_to_close=file_to_close,
            )
        except BaseException:
            if file_to_close is not None:
                file_to_close.close()
            raise

    @classmethod
    def from_jsonl(
        cls,
        filepath_or_buffer: "Union[str, TextIO]",
        header: """Optional[
            Union[
                bool, List[str], Tuple[str], Mapping[str, Union[str, int]]
            ]
        ]""" = None,
        duplicate_columns: str = "mangle",
        skip_rows: int = 0,
        encoding: str = "utf-8",
    ) -> "Table":
        """Initialize a table conversion from a JSONL (JSON Lines) file.

        Args:
          filepath_or_buffer: a filepath or a text buffer to read from

          header: specifies header inference mode:
             * True: takes either the first tuple/list or keys of the first
               dict as a header. For dict rows, the first row is still emitted
               as data.
             * False: there's no header in input data, use numbered columns
               instead: COLUMN_0, COLUMN_1, etc.
             * list/tuple of str: there's no header in input data, so this is
               the header to be used (raises ValueError if numbers of columns
               don't match)
             * dict: its keys form the header, values are str/int indices to
               take values of columns from input rows (raises ValueError if
               numbers of columns don't match)
             * None: inspects the first row and if it's a dict, then takes its
               keys as a header and still emits the row as data

          duplicate_columns: either of following ("mangle" by default):
            * "raise": ValueError is raise if a duplicate column is detected
            * "keep": duplicate columns are left as is, but when referenced the
              first one is used
            * "drop": duplicate columns are skipped
            * "mangle": names of duplicate columns are mangled like: "name",
              "name_1", "name_2", etc.

          skip_rows: number of non-empty records to skip before header
            handling; blank and whitespace-only lines are skipped and do not
            count. Useful when input data contains a header, but you provide
            your own - in this case it's convenient to skip the heading row
            from the input

          encoding: encoding to pass to `open`
        """
        file_to_close: "Optional[TextIO]"
        buffer: "TextIO"
        if isinstance(filepath_or_buffer, str):
            buffer = file_to_close = (
                open(  # pylint: disable=consider-using-with # noqa: SIM115
                    filepath_or_buffer,
                    "r",
                    encoding=encoding,
                )
            )
        else:
            buffer = filepath_or_buffer
            file_to_close = None

        def parse_jsonl(buffer):
            for line in buffer:
                trimmed_line = line.strip()
                if trimmed_line:
                    yield json.loads(trimmed_line)

        try:
            rows = parse_jsonl(buffer)

            return cls.from_rows(
                rows,
                header,
                duplicate_columns,
                skip_rows=skip_rows,
                file_to_close=file_to_close,
            )
        except BaseException:
            if file_to_close is not None:
                file_to_close.close()
            raise

    def embed_conversions(self) -> "Table":
        """For internal use only.

        There's no need in calling this directly, it's done automatically
        when you use `Table.update` or
        `Table.join` See the explanation
        below:

        Since each column is either:
          * simply taken by index (cheap)
          * or obtained by performing arbitrary convtools conversion (may be
            expensive)

        it's important to have multiple layers of processing when something
        depends on something which may be expensive to calculate.

        This method adds a new processing stage to a pipeline and exposes all
        "cheap" columns to further conversions.
        """
        if any(column.conversion for column in self.meta_columns.columns) or (
            self.row_type is not dict
            and self.pending_changes & ColumnChanges.REARRANGE
        ):
            column_conversions = []
            for index, column in enumerate(self.meta_columns.columns):
                if column.index is None:
                    column_conversions.append(column.conversion)
                    column.conversion = None
                else:
                    column_conversions.append(GetItem(column.index))
                column.index = index

            conversion = GeneratorComp(tuple(column_conversions), _none, _none)

            self.pipeline = (
                conversion
                if self.pipeline is None
                else self.pipeline.pipe(conversion)
            )
            self.pending_changes = 0
            self.row_type = tuple

        return self

    def _set_col_indexes(self, name_to_column, conversions):
        refs = []
        needs_embedding = False
        missing_columns = set()
        for conversion in conversions:
            for ref in conversion.get_dependencies(types=ColumnRef):
                column = name_to_column.get(ref.name)
                if column is None:
                    missing_columns.add(ref.name)
                    continue
                needs_embedding = (
                    needs_embedding or column.conversion is not None
                )
                refs.append(ref)
        if missing_columns:
            raise ValueError("missing columns", missing_columns)
        if needs_embedding:
            self.embed_conversions()

        return {
            (ref.id_, ref.name): name_to_column[ref.name].index for ref in refs
        }

    def filter(self, condition: "BaseConversion") -> "Table":
        """Keep rows where ``condition`` resolves to `True`."""
        condition = ensure_conversion(condition)
        mapping = self._set_col_indexes(
            self.meta_columns.get_name_to_column(),
            (condition,),
        )
        if mapping:
            condition = ColumnScope(condition, mapping)
        self.pipeline = (self.pipeline or This()).filter(condition)
        return self

    def update(self, **column_to_conversion) -> "Table":
        """The main method to mutate table-like data.

        Args:
          column_to_conversion: dict where keys are new or existing columns and
            values are conversions to be applied row-wise
        """
        column_name_to_column = self.meta_columns.get_name_to_column()
        column_to_conversion = {
            k: ensure_conversion(v) for k, v in column_to_conversion.items()
        }
        mapping = self._set_col_indexes(
            column_name_to_column,
            column_to_conversion.values(),
        )

        for column_name, conversion in column_to_conversion.items():
            if mapping and any(conversion.get_dependencies(types=ColumnRef)):
                col_conv = ColumnScope(conversion, mapping)
            else:
                col_conv = conversion
            if column_name in column_name_to_column:
                column = column_name_to_column[column_name]
                column.conversion = col_conv
                column.index = None
            else:
                column, state = self.meta_columns.add(
                    column_name, None, col_conv
                )
                self.pending_changes |= state
                column_name_to_column[column.name] = column

            self.pending_changes |= ColumnChanges.MUTATE

        return self

    def update_all(self, *conversions) -> "Table":
        """Table-wide mutations, applied to each value of each column.

        Args:
          conversions: conversion to apply to each value of each column
        """
        conversion: "BaseConversion" = This()
        for conversion_ in conversions:
            conversion = conversion.pipe(conversion_)

        if any(column.conversion for column in self.meta_columns.columns):
            self.embed_conversions()

        name_to_column = self.meta_columns.get_name_to_column()
        mapping = self._set_col_indexes(name_to_column, (conversion,))

        for column in self.meta_columns.columns:
            cell_ref = ColumnRef(column.name, id_=_UPDATE_ALL)
            if mapping:
                column.conversion = Namespace(
                    ColumnScope(
                        cell_ref.pipe(
                            ColumnScope(
                                conversion, mapping, row_name=_UPDATE_ALL_ROW
                            )
                        ),
                        {(_UPDATE_ALL, column.name): column.index},
                    ),
                    {_UPDATE_ALL_ROW: True},
                )
            else:
                column.conversion = ColumnScope(
                    cell_ref.pipe(conversion),
                    {(_UPDATE_ALL, column.name): column.index},
                )
            column.index = None

        self.pending_changes |= ColumnChanges.MUTATE
        return self

    def rename(
        self, columns: "Union[Tuple[str], List[str], Mapping[str, str]]"
    ) -> "Table":
        """Rename columns.

        The behavior depends on type of columns argument.

        Args:
          columns:
            * tuple/list: then it defines new column names (length of
              passed columns should match number of columns inside).
            * dict: defines a mapping from old column names to new ones.
        """
        renamed = False
        if isinstance(columns, dict):
            new_names = []
            for column_ in self.meta_columns.columns:
                if column_.name in columns:
                    new_names.append(columns[column_.name])
                    renamed = True
                else:
                    new_names.append(column_.name)

        elif isinstance(columns, (tuple, list)):
            if len(columns) != len(self.meta_columns.columns):
                raise ValueError("non-matching number of columns")
            new_names = list(columns)
            renamed = True

        else:
            raise TypeError("unsupported columns type")

        if renamed:
            self.pending_changes |= self.meta_columns.rename(new_names)
            if self.row_type is dict:
                self.pending_changes |= ColumnChanges.MUTATE

        return self

    def take(self, *column_names: "Union[str, Any]") -> "Table":
        """Leave only specified columns, omitting the rest.

        ``...`` references non-mentioned columns, so it's easy to both take a
        few columns:

        >>> table.take("a", "b")

        and rearrange them:

        >>> table.take("c", "d", ...)

        Args:
          column_names: columns to keep
        """
        old_columns = self.meta_columns
        self.meta_columns = old_columns.take(*column_names)
        if not (
            self.row_type is not dict
            and self.meta_columns.is_same_as(old_columns)
        ):
            self.pending_changes |= ColumnChanges.REARRANGE
        return self

    def drop(self, *column_names: str) -> "Table":
        """Drops specified columns, keeping the rest.

        Args:
          column_names: columns to drop
        """
        self.meta_columns = self.meta_columns.drop(*column_names)
        if column_names:
            self.pending_changes |= ColumnChanges.REARRANGE
        return self

    def zip(self, table: "Table", fill_value=None) -> "Table":
        """Zip tables one to another.

        Before using this method, make sure you are not looking for
        `convtools.contrib.tables.Table.join`

        Let's assume fill_value is set to " ":

        >>> Table 1      Table 2
        >>> | a | b |    | b | c |
        >>> | 1 | 2 |    | 3 | 4 |
        >>>              | 5 | 6 |
        >>>
        >>> table1.zip(table2, fill_value=" ")
        >>>
        >>> Result:
        >>> | a | b | b | c |
        >>> | 1 | 2 | 3 | 4 |
        >>> |   |   | 5 | 6 |

        Args:
          table: table to be chained
          fill_value: value to use for filling gaps
        """
        new_columns = MetaColumns(duplicate_columns="keep")
        left_columns = self.meta_columns.columns
        right_columns = table.meta_columns.columns

        left_fill_value = tuple(fill_value for _ in range(len(left_columns)))
        right_fill_value = tuple(fill_value for _ in range(len(right_columns)))

        for index, column in enumerate(left_columns):
            new_columns.add(column.name, None, GetItem(0, index))
        for index, column in enumerate(right_columns):
            new_columns.add(column.name, None, GetItem(1, index))

        new_rows = (
            (
                (left_fill_value, t[1])
                if t[0] is None
                else ((t[0], right_fill_value) if t[1] is None else t)
            )
            for t in zip_longest(
                self.into_iter_rows(tuple), table.into_iter_rows(tuple)
            )
        )
        return Table(
            row_type=tuple,
            rows_objects=[new_rows],
            meta_columns=new_columns,
            pending_changes=ColumnChanges.MUTATE,
        )

    def chain(
        self,
        table: "Table",
        fill_value=None,
    ) -> "Table":
        """Chain tables, putting them one after another.

        Let's assume fill_value is set to " ":

        >>> Table 1      Table 2
        >>> | a | b |    | b | c |
        >>> | 1 | 2 |    | 3 | 4 |
        >>>
        >>> table1.chain(table2, fill_value=" ")
        >>>
        >>> Result:
        >>> | a | b | c |
        >>> | 1 | 2 |   |
        >>> |   | 3 | 4 |

        Args:
          table: table to be chained
          fill_value: value to use for filling gaps

        Tables with duplicate names (``duplicate_columns="keep"``) keep them
        only on the identical-schema fast path; otherwise columns align by
        name using the first column of each name.
        """
        if self.rows_objects is None:
            raise AssertionError("move_rows called the 2nd time")
        if (
            self.meta_columns.is_same_as(table.meta_columns)
            and not self.pending_changes
            and not self.pipeline
            and not table.pending_changes
            and not table.pipeline
            and self.row_type is table.row_type
        ):
            self.rows_objects.extend(table.move_rows_objects())
            return self

        first_name_to_columns = self.meta_columns.get_name_to_column()
        second_name_to_columns = table.meta_columns.get_name_to_column()

        new_columns = MetaColumns(duplicate_columns="raise")
        first_columns = MetaColumns(
            duplicate_columns=self.meta_columns.duplicate_columns,
        )
        second_columns = MetaColumns(
            duplicate_columns=table.meta_columns.duplicate_columns,
        )
        fill_value_conversion = NaiveConversion(fill_value)

        index = 0
        for name, first_column in first_name_to_columns.items():
            new_columns.add(name, index, None)
            first_columns.add(*first_column.as_tuple())
            if name in second_name_to_columns:
                second_columns.add(*second_name_to_columns[name].as_tuple())
            else:
                second_columns.add(name, None, fill_value_conversion)
            index += 1

        for name, second_column in second_name_to_columns.items():
            if name in first_name_to_columns:
                continue
            new_columns.add(name, index, None)
            first_columns.add(name, None, fill_value_conversion)
            second_columns.add(*second_column.as_tuple())
            index += 1

        if not self.meta_columns.is_same_as(first_columns):
            self.pending_changes |= ColumnChanges.MUTATE
        self.meta_columns = first_columns

        if not table.meta_columns.is_same_as(second_columns):
            table.pending_changes |= ColumnChanges.MUTATE
        table.meta_columns = second_columns

        rows_objects = (
            self.into_list_of_iterables() + table.into_list_of_iterables()
        )
        return Table(
            row_type=tuple,
            rows_objects=rows_objects,
            meta_columns=new_columns,
            pending_changes=0,
        )

    def join(
        self,
        table: "Table",
        on: "Union[BaseConversion, str, Iterable[str]]",
        how: str,
        suffixes=("_LEFT", "_RIGHT"),
    ) -> "Table":
        """Classic table join.

        Args:
          table: another table conversion to join to self
          on:
            * either a join conversion like
              ``c.LEFT.col("a") == c.RIGHT.col("A")``
            * or iterable of column names to join on

          how: either of these: "inner", "left", "right", "full"
          suffixes: tuple of two strings: the first one is the suffix to be
            added to left columns, having conflicting names with right columns;
            the second one is added to conflicting right ones. When ``on`` is
            an iterable of strings, these columns are excluded from suffixing.
        """
        how = JoinConversion.validate_how(how)
        left = self.embed_conversions()
        right = table.embed_conversions()

        left_join_conversion = LeftJoinCondition()
        right_join_conversion = RightJoinCondition()
        left_column_name_to_column = left.meta_columns.get_name_to_column()
        right_column_name_to_column = right.meta_columns.get_name_to_column()

        after_join_conversions: "List[BaseConversion]" = []
        after_join_column_names: "List[str]" = []

        if isinstance(on, BaseConversion):
            # intentionally left blank to force suffixing
            join_columns = set()
            join_condition = on
            mapping = {}
            missing_columns = set()
            for ref in join_condition.get_dependencies(types=ColumnRef):
                if ref.id_ == left_join_conversion.NAME:
                    name_to_column = left_column_name_to_column
                elif ref.id_ == right_join_conversion.NAME:
                    name_to_column = right_column_name_to_column
                else:
                    raise ValueError("ambiguous column", ref.name)
                column = name_to_column.get(ref.name)
                if column is None:
                    missing_columns.add(ref.name)
                    continue
                mapping[(ref.id_, ref.name)] = column.index
            if missing_columns:
                raise ValueError("missing columns", missing_columns)
        else:
            mapping = {}
            on = [on] if isinstance(on, str) else list(on)
            join_columns = set(on)
            missing_columns = set()
            for column_name in on:
                if column_name not in left_column_name_to_column:
                    missing_columns.add(column_name)
                if column_name not in right_column_name_to_column:
                    missing_columns.add(column_name)
            if missing_columns:
                raise ValueError("missing columns", missing_columns)
            join_condition = And(
                *(
                    left_join_conversion.item(
                        left_column_name_to_column[column_name].index
                    )
                    == right_join_conversion.item(
                        right_column_name_to_column[column_name].index
                    )
                    for column_name in on
                )
            )
        del on

        only_left_values_matter = how in ("left", "inner")
        left_is_optional = how in ("right", "full")
        right_is_optional = how in ("left", "full")
        for column in left.meta_columns.columns:
            index = column.index
            column_name = column.name
            if column_name in right_column_name_to_column:
                if column_name in join_columns:
                    after_join_column_names.append(column_name)
                    if only_left_values_matter:
                        after_join_conversions.append(GetItem(0, index))
                    elif how == "right":
                        after_join_conversions.append(
                            GetItem(
                                1,
                                right_column_name_to_column[column_name].index,
                            )
                        )
                    else:  # full
                        after_join_conversions.append(
                            If(
                                GetItem(0).is_(None),
                                GetItem(
                                    1,
                                    right_column_name_to_column[
                                        column_name
                                    ].index,
                                ),
                                GetItem(0, index),
                            )
                        )
                else:
                    after_join_column_names.append(
                        f"{column_name}{suffixes[0]}"
                    )
                    after_join_conversions.append(
                        If(GetItem(0).is_(None), None, GetItem(0, index))
                        if left_is_optional
                        else GetItem(0, index)
                    )
            else:
                after_join_column_names.append(column_name)
                after_join_conversions.append(
                    If(GetItem(0).is_(None), None, GetItem(0, index))
                    if left_is_optional
                    else GetItem(0, index)
                )

        for column in right.meta_columns.columns:
            index = column.index
            column_name = column.name
            if column_name in left_column_name_to_column:
                if column_name in join_columns:
                    # handled above
                    pass
                else:
                    after_join_column_names.append(
                        f"{column_name}{suffixes[1]}"
                    )
                    after_join_conversions.append(
                        If(GetItem(1).is_(None), None, GetItem(1, index))
                        if right_is_optional
                        else GetItem(1, index)
                    )
            else:
                after_join_column_names.append(column_name)
                after_join_conversions.append(
                    If(GetItem(1).is_(None), None, GetItem(1, index))
                    if right_is_optional
                    else GetItem(1, index)
                )

        join_conversion: "BaseConversion" = JoinConversion(
            This(),
            InputArg("right"),
            join_condition,
            how,
        )
        if mapping:
            join_conversion = ColumnScope(join_conversion, mapping)
        new_rows = join_conversion.execute(
            left._iter_aligned_rows(),  # pylint: disable=protected-access
            right=right._iter_aligned_rows(),  # pylint: disable=protected-access
            debug=ConverterOptionsCtx.get_option_value("debug"),
        )
        new_columns = MetaColumns(
            duplicate_columns="raise",
        )
        for column_name, conversion in zip(
            after_join_column_names, after_join_conversions
        ):
            new_columns.add(column_name, None, conversion)

        return Table(
            row_type=tuple,
            rows_objects=[new_rows],
            meta_columns=new_columns,
            pending_changes=ColumnChanges.MUTATE,
        )

    def explode(
        self, column_name: str, *other_column_names: str, fill_value=None
    ):
        """Explode a table by unnesting columns with iterables.

        When multiple columns are provided, they are exploded together using
        zip_longest semantics (like PostgreSQL's multiple unnest in same
        SELECT). Shorter arrays are padded with None.

        >>> | a |   b    |
        >>> | 1 | [2, 3] |
        >>> | 4 | [5, 6] |
        >>>
        >>> table.explode("b")
        >>>
        >>> | a | b |
        >>> | 1 | 2 |
        >>> | 1 | 3 |
        >>> | 4 | 5 |
        >>> | 4 | 6 |

        Multiple columns example:

        >>> | a |   b    |     c       |
        >>> | 1 | [2, 3] | [10, 20, 30]|
        >>>
        >>> table.explode("b", "c")
        >>>
        >>> | a |  b   |  c  |
        >>> | 1 |  2   | 10  |
        >>> | 1 |  3   | 20  |
        >>> | 1 | None | 30  |

        Args:
          column_name: column with iterables to be exploded
          other_column_names: additional columns to explode together
          fill_value: value to use for padding shorter arrays when exploding
            multiple columns together. Defaults to None.
        """
        columns = self.columns
        all_column_names = (column_name,) + other_column_names
        indices = []
        for name in all_column_names:
            try:
                indices.append(columns.index(name))
            except ValueError as e:
                raise ValueError("unknown column", name) from e

        c_row = EscapedString("row_")

        if len(indices) == 1:
            # Single column: keep original efficient implementation
            index = indices[0]
            c_value = EscapedString("value_")
            c_values = c_row.item(index)

            new_rows = (
                InlineExpr(
                    """({new_row} for {row} in {rows} for {value} in {values})"""
                )
                .pass_args(
                    new_row=Tuple_(
                        *(
                            c_value if i == index else c_row.item(i)
                            for i in range(len(columns))
                        )
                    ),
                    row=c_row,
                    rows=This,
                    value=c_value,
                    values=c_values,
                )
                .execute(self.into_iter_rows(tuple, include_header=False))
            )
        else:
            # Multiple columns: use zip_longest
            c_zipped_values = EscapedString("values_")
            index_set = set(indices)
            index_to_zip_pos = {idx: pos for pos, idx in enumerate(indices)}

            new_rows = (
                InlineExpr(
                    """({new_row} for {row} in {rows} for {values} in {zipped})"""
                )
                .pass_args(
                    new_row=Tuple_(
                        *(
                            (
                                c_zipped_values.item(index_to_zip_pos[i])
                                if i in index_set
                                else c_row.item(i)
                            )
                            for i in range(len(columns))
                        )
                    ),
                    row=c_row,
                    rows=This,
                    values=c_zipped_values,
                    zipped=NaiveConversion(zip_longest).call(
                        *(c_row.item(idx) for idx in indices),
                        fillvalue=fill_value,
                    ),
                )
                .execute(self.into_iter_rows(tuple, include_header=False))
            )

        return Table.from_rows(
            new_rows,
            header=columns,
            duplicate_columns=self.meta_columns.duplicate_columns,
        )

    def wide_to_long(
        self,
        col_for_names: str = "name",
        col_for_values: str = "value",
        prepare_name: "Optional[Callable[[str], str]]" = None,
        prepare_value: "Optional[Callable[[str], str]]" = None,
        keep_cols: "Sequence[str]" = (),
    ):
        """Turn wide table into a long form.

        This is an operation, which is opposite to pivot operation:
        >>> assert list(
        >>>     Table.from_rows(
        >>>         [{"name": "John", "height": 200, "age": 30, "mood": "good"}]
        >>>     )
        >>>     .wide_to_long(
        >>>         col_for_names="metric",
        >>>         col_for_values="value",
        >>>         keep_cols=("name",)
        >>>     )
        >>>     .into_iter_rows(dict)
        >>> ) == [
        >>>     {"name": "John", "metric": "height", "value": 200},
        >>>     {"name": "John", "metric": "age", "value": 30},
        >>>     {"name": "John", "metric": "mood", "value": "good"},
        >>> ]

        Args:
          col_for_names: name of the column with names of processed columns
          col_for_values: name of the column with values of processed columns
          prepare_name (optional): callable or conversion to prepare a name
          prepare_value (optional): callable or conversion to prepare a value
          keep_cols: column names to keep as is
        Returns: a new Table.
        """
        columns = self.columns
        seen = set()
        for name in (col_for_names, col_for_values, *keep_cols):
            if name in seen:
                raise ValueError("such column already exists", name)
            seen.add(name)
        name_to_index = {}
        for index, name in enumerate(columns):
            if name not in name_to_index:
                name_to_index[name] = index
        missing_columns = set()
        for name in keep_cols:
            if name not in name_to_index:
                missing_columns.add(name)
        if missing_columns:
            raise ValueError("missing columns", missing_columns)
        keep_indexes = {name_to_index[name] for name in keep_cols}
        collapse_items = tuple(
            (i, col) for i, col in enumerate(columns) if i not in keep_indexes
        )
        resulting_cols = tuple(keep_cols) + (col_for_names, col_for_values)

        new_rows = (
            InlineExpr(
                """(new_row for row_ in {rows} for new_row in {new_rows})"""
            )
            .pass_args(
                rows=This,
                new_rows=Tuple_(
                    *(
                        (
                            *(
                                EscapedString("row_").item(
                                    name_to_index[keep_col]
                                )
                                for keep_col in keep_cols
                            ),
                            (
                                collapse_col
                                if prepare_name is None
                                else This.pipe(prepare_name).execute(
                                    collapse_col
                                )
                            ),
                            EscapedString("row_")
                            .item(collapse_index)
                            .pipe(
                                This
                                if prepare_value is None
                                else prepare_value
                            ),
                        )
                        for collapse_index, collapse_col in collapse_items
                    )
                ),
            )
            .execute(self.into_iter_rows(tuple, include_header=False))
        )
        return Table.from_rows(
            new_rows,
            header=resulting_cols,
            duplicate_columns=self.meta_columns.duplicate_columns,
        )

    def pivot(
        self,
        rows: "Sequence[str]",
        columns: "Sequence[str]",
        values: "Mapping[str, BaseConversion]",
        prepare_column_names: "Callable[[Sequence[str]], str]" = _prepare_column_names,
    ) -> "Table":
        """Create a pivot table.

        >>> assert list(
        >>>     Table.from_rows([
        >>>        {"dept": 1, "year": 2023, "currency": "USD", "revenue": 100},
        >>>        {"dept": 1, "year": 2024, "currency": "USD", "revenue": 300},
        >>>        {"dept": 1, "year": 2024, "currency": "CNY", "revenue": 200},
        >>>        {"dept": 1, "year": 2024, "currency": "CNY", "revenue": 111},
        >>>     ])
        >>>     .pivot(
        >>>         rows=["year", "dept"],
        >>>         columns=["currency"],
        >>>         values={
        >>>             "sum": c.ReduceFuncs.Sum(c.col("revenue")),
        >>>             "min": c.ReduceFuncs.Min(c.col("revenue")),
        >>>         },
        >>>     )
        >>>     .into_iter_rows(dict)
        >>> ) == [
        >>>     {
        >>>         "CNY - min": None,
        >>>         "CNY - sum": None,
        >>>         "USD - min": 100,
        >>>         "USD - sum": 100,
        >>>         "dept": 1,
        >>>         "year": 2023,
        >>>     },
        >>>     {
        >>>         "CNY - min": 111,
        >>>         "CNY - sum": 311,
        >>>         "USD - min": 300,
        >>>         "USD - sum": 300,
        >>>         "dept": 1,
        >>>         "year": 2024,
        >>>     },
        >>> ]

        Args:
          rows: columns to group by; must be non-empty
          columns: columns to take names of new columns from
          values: mapping of name to reducer of column value/values
          prepare_column_names: callable to create column names from column
            values and reducer name. By default, every part is converted to
            str and joined with " - ", for example "USD - sum".

        """
        if not rows:
            raise ValueError("pivot requires at least one column in rows")
        name_to_index_cols = {}
        for col_name in rows:
            col_ref = ColumnRef(col_name)
            if col_name in name_to_index_cols:
                raise ValueError("such column already exists", col_name)
            name_to_index_cols[col_name] = col_ref

        self.embed_conversions()

        name_to_column = self.meta_columns.get_name_to_column()
        column_refs = [ColumnRef(col_name) for col_name in columns]
        del columns

        values = {k: ensure_conversion(v) for k, v in values.items()}

        mapping = self._set_col_indexes(
            name_to_column,
            chain(
                name_to_index_cols.values(),
                column_refs,
                values.values(),
            ),
        )

        aggregated_data = ColumnScope(
            GroupBy(*name_to_index_cols.values()).aggregate(
                (
                    *name_to_index_cols.values(),
                    ReduceFuncs.DictArray(tuple(column_refs), This()),
                )
            ),
            mapping,
        ).execute(self._iter_aligned_rows())

        index_ = len(name_to_index_cols)
        new_col_keys = list(
            {key: 0 for row in aggregated_data for key in row[index_]}
        )

        value_name_to_aggregator = {
            key: ColumnScope(Aggregate(value), mapping).gen_converter()
            for key, value in values.items()
        }

        new_columns = MetaColumns(duplicate_columns="raise")
        for col_index, col_name in enumerate(name_to_index_cols):
            new_columns.add(col_name, col_index, None)

        for new_col_key in new_col_keys:
            for value_name, aggregator in value_name_to_aggregator.items():
                col_name = prepare_column_names(new_col_key + (value_name,))
                if not isinstance(col_name, str):
                    raise TypeError(
                        "prepare_column_names must return str", col_name
                    )
                new_columns.add(
                    col_name,
                    None,
                    GetItem(index_)
                    .call_method("get", NaiveConversion(new_col_key))
                    .and_then(CallFunc(aggregator, This())),
                )

        return Table(
            row_type=tuple,
            rows_objects=[aggregated_data],
            meta_columns=new_columns,
            pending_changes=ColumnChanges.MUTATE | ColumnChanges.REARRANGE,
        )

    def move_rows_objects(
        self, conversion: "Optional[BaseConversion]" = None
    ) -> "List[Iterable]":
        """For internal use.

        Moves out rows objects including files to be closed later.
        """
        if self.rows_objects is None:
            raise AssertionError("move_rows called the 2nd time")

        converter = (
            conversion.gen_converter() if conversion is not None else None
        )
        rows_objects = self.rows_objects
        self.rows_objects = None

        if self.file_to_close:
            rows_objects.append(CloseFileIterator(self.file_to_close))
            self.file_to_close = None

        if converter is not None and rows_objects:
            rows = (
                rows_objects[0]
                if len(rows_objects) == 1
                else chain.from_iterable(rows_objects)
            )
            return [converter(rows)]
        return rows_objects

    def _iter_aligned_rows(self) -> "Iterable[Any]":
        """Iterate rows matching ColumnDef.index after embed_conversions()."""
        return chain.from_iterable(self.move_rows_objects(self.pipeline))

    supported_types = (tuple, list, dict)

    def into_list_of_iterables(
        self, type_=tuple, include_header=None
    ) -> "List[Iterable]":
        """For internal use."""
        if type_ not in self.supported_types:
            raise TypeError("unsupported type_", type_)

        no_pending_changes = (
            type_ is self.row_type and not self.pending_changes
        )

        if no_pending_changes:
            conversion = None if self.pipeline is None else self.pipeline
        else:
            row_conversion: "Union[dict, tuple, list]"
            if type_ is dict:
                row_conversion = {}
                for column in self.meta_columns.columns:
                    if column.name in row_conversion:
                        continue
                    row_conversion[column.name] = (
                        column.conversion
                        if column.index is None
                        else GetItem(column.index)
                    )
                include_header = False
            else:
                row_conversion = type_(
                    (
                        column.conversion
                        if column.index is None
                        else GetItem(column.index)
                    )
                    for column in self.meta_columns.columns
                )
            conversion = (self.pipeline or This()).iter(row_conversion)

        rows_objects = self.move_rows_objects(conversion)

        if type_ is not dict and include_header:
            header = type_(self.get_columns())
            rows_objects.insert(0, (header,))

        return rows_objects

    def into_iter_rows(
        self, type_=tuple, include_header=None
    ) -> "Iterable[Any]":
        """Return iterable of processed rows.

        Args:
          type_: casts output rows to the type. Accepts the following values:

            * `dict`
            * `tuple`
            * `list`
          include_header: whether to include header row in the result or not

        When the first row already has the requested type and no column changes
        are pending, rows pass through unchanged, so the output row type is
        guaranteed only for homogeneous input.

        """
        return chain.from_iterable(
            self.into_list_of_iterables(
                type_=type_, include_header=include_header
            )
        )

    def into_csv(
        self,
        filepath_or_buffer: "Union[str, TextIO]",
        include_header: bool = True,
        dialect: "Union[str, CustomCsvDialect]" = "excel",
        encoding="utf-8",
    ):
        """Writes rows to a file.

        Args:
          filepath_or_buffer: a filepath or something `csv.writer` can
            write to
          include_header: self-explanatory bool
          dialect: a dialect acceptable by `csv.writer` There's a
            helper method:
            `Table.csv_dialect` to create
            dialects without defining classes
          encoding: encoding to pass to `open`
        """
        row_type = list if self.row_type is list else tuple

        f_to_close = None
        f: "TextIO"
        if isinstance(filepath_or_buffer, str):
            f = f_to_close = (
                open(  # pylint:disable=consider-using-with  # noqa: SIM115
                    filepath_or_buffer,
                    "w",
                    encoding=encoding,
                    newline="",
                )
            )
        else:
            f = filepath_or_buffer

        try:
            writer = csv.writer(f, dialect=dialect)
            if include_header:
                writer.writerow(self.get_columns())
            for chunk in self.into_list_of_iterables(
                row_type, include_header=False
            ):
                writer.writerows(chunk)
        finally:
            if f_to_close is not None:
                f_to_close.close()

    def into_jsonl(
        self,
        filepath_or_buffer: "Union[str, TextIO]",
        encoding="utf-8",
    ):
        """Writes rows to a JSONL (JSON Lines) file.

        Args:
          filepath_or_buffer: a filepath or a text buffer to write to
          encoding: encoding to pass to `open`
        """
        f_to_close = None
        f: "TextIO"
        if isinstance(filepath_or_buffer, str):
            f = f_to_close = (
                open(  # pylint:disable=consider-using-with  # noqa: SIM115
                    filepath_or_buffer, "w", encoding=encoding
                )
            )
        else:
            f = filepath_or_buffer

        try:
            # Design decision: hoist JSONEncoder(ensure_ascii=False).encode and
            # f.write to serialize each full row before a single write() per
            # row; serialization errors raise without writing a partial JSON
            # prefix to f (trading away per-token streaming and single-row
            # buffering vs json.dump/iterencode).
            encode = json.JSONEncoder(ensure_ascii=False).encode
            write = f.write
            for chunk in self.into_list_of_iterables(
                dict, include_header=False
            ):
                for row in chunk:
                    write(encode(row) + "\n")
        finally:
            if f_to_close is not None:
                f_to_close.close()
