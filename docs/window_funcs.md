# Window functions

/// admonition | Prerequisites
    type: info

Start with [Basics](./basics.md) for conversion fundamentals,
[Collections](./collections.md) for iterable helpers, and
[Aggregations](./aggregations.md) for reducers used over window frames.
///

/// admonition | See also
    type: tip

For reducer behavior, see [`c.ReduceFuncs`](./aggregations.md#creducefuncs)
and [Reducers API](./aggregations.md#reducers-api). For SQL terminology, see
[PostgreSQL's window functions](https://www.postgresql.org/docs/current/sql-expressions.html#SYNTAX-WINDOW-FUNCTIONS).
///

`c.this.window(...).over(...)` applies SQL-style window calculations to a
Python iterable. It sorts rows into partitions, finds a frame for each row, and
returns one result for every input row.

Window calculations accept any finite iterable, including generators, but
buffer the entire input in memory before producing results. This applies even
without partitioning or ordering and with a small bounded frame. Memory usage
therefore depends on the full input size, not just the frame size.

The first argument to `window(...)` is a conversion evaluated for each output
row. It may contain `c.WindowFuncs` references to the current row, partition,
peer group, and frame metadata. It may also contain `c.ReduceFuncs` reducers,
which are evaluated over the current window frame.

When no ordering key is specified, all rows have the same ordering key and fall
in one peer group. Row and peer-group indexes are zero-based; add `1` when you
want SQL-style one-based numbering.

## Common SQL equivalents

### Row numbering and ranking

`RowIndex() + 1` is equivalent to `row_number()`,
`PeerGroupFirstRowIndex() + 1` is equivalent to `rank()`, and
`PeerGroupIndex() + 1` is equivalent to `dense_rank()`.

--8<-- "docs/examples-md/api__window_funcs_ranking.md"

### Aggregate over a window

Reducers inside `window(...)` behave like aggregate window functions. This
example is equivalent to `sum(amount) over (order by day rows between 1
preceding and current row)`.

--8<-- "docs/examples-md/api__window_funcs_rolling_sum.md"

### Lag and lead

`RowPreceding(offset)` is equivalent to `lag(...)`, and
`RowFollowing(offset)` is equivalent to `lead(...)`. A negative offset flips
direction (`RowFollowing(-n)` is `RowPreceding(n)`, as `lead(x, -n)` =
`lag(x, n)`). Out-of-range rows yield `default` in both directions.

--8<-- "docs/examples-md/api__window_funcs_lag_lead.md"

## `c.WindowFuncs`

| Function | Arguments | Returns | SQL equivalent |
| --- | --- | --- | --- |
| `Row()` | none | The current row from the current partition. | Current row reference |
| `RowIndex()` | none | Zero-based row index within the current partition. | `row_number() - 1` |
| `RowPreceding(offset, default=None)` | `offset`: rows before the current row (negative flips to following); `default`: value when missing | The row at `offset` rows before the current row, or `default`. | `lag(row, offset, default)` |
| `RowFollowing(offset, default=None)` | `offset`: rows after the current row (negative flips to preceding); `default`: value when missing | The row at `offset` rows after the current row, or `default`. | `lead(row, offset, default)` |
| `PeerGroupFirstRow()` | none | The first row in the current peer group. | First row among ties |
| `PeerGroupLastRow()` | none | The last row in the current peer group. | Last row among ties |
| `PeerGroupFirstRowIndex()` | none | Zero-based index of the first row in the current peer group. | `rank() - 1` |
| `PeerGroupLastRowIndex()` | none | Zero-based index of the last row in the current peer group. | End index of rank peer group |
| `PeerGroupIndex()` | none | Zero-based peer-group index within the current partition. | `dense_rank() - 1` |
| `FrameFirstRow(default=None)` | `default`: value for an empty frame | First row in the current frame, or `default`. | `first_value(row)` |
| `FrameLastRow(default=None)` | `default`: value for an empty frame | Last row in the current frame, or `default`. | `last_value(row)` |
| `FrameNthRow(n, default=None)` | `n`: zero-based row offset in the frame; `default`: value when missing | The `n`th row in the current frame, or `default`. | `nth_value(row, n + 1)` |

Use `.item(...)`, `.attr(...)`, or any other conversion on row-returning
functions to extract fields:

```python
c.WindowFuncs.RowPreceding(1).item("amount", default=0)
```

## `.over(...)` parameters

| Parameter | Default | Description |
| --- | --- | --- |
| `partition_by` | not set | Conversion used to split input rows into independent partitions. Use a tuple or list of conversions for multi-key partitions. |
| `order_by` | not set | Conversion, or tuple or list of conversions, used to order rows inside each partition. Equal ordering keys form a peer group. Supports sorting helpers such as `.desc()` and `none_last=True`. |
| `frame_mode` | `"RANGE"` | Frame interpretation: `"RANGE"` uses ordering-key values, `"ROWS"` uses row offsets, and `"GROUPS"` uses peer-group offsets. |
| `frame_start` | `"UNBOUNDED PRECEDING"` | Start boundary. Accepts `"UNBOUNDED PRECEDING"`, `"CURRENT ROW"`, or `(offset, "PRECEDING" / "FOLLOWING")`. |
| `frame_end` | `"CURRENT ROW"` | End boundary. Accepts `"UNBOUNDED FOLLOWING"`, `"CURRENT ROW"`, or `(offset, "PRECEDING" / "FOLLOWING")`. |
| `frame_exclusion` | `"NO OTHERS"` | Exclusion rule: `"NO OTHERS"`, `"CURRENT ROW"`, `"GROUP"`, or `"TIES"`. |

Frame modes follow PostgreSQL terminology:

| Mode | Frame offset meaning |
| --- | --- |
| `"RANGE"` | Offsets are added to or subtracted from the current row's ordering key. Offset frames require `order_by`. Numbers and `timedelta` offsets must be non-negative. |
| `"ROWS"` | Offsets are non-negative int row counts before or after the current row. |
| `"GROUPS"` | Offsets are non-negative int peer-group counts before or after the current peer group. |

Offsets are non-negative (int for ROWS/GROUPS). The offset in
`(offset, "PRECEDING" / "FOLLOWING")` cannot be `None`. Same-direction frames
with non-zero offsets whose start lies past the end are valid and empty, as
in PostgreSQL.

A `0` offset is treated as `CURRENT ROW` and the `PRECEDING` / `FOLLOWING`
keyword no longer decides validity. This diverges from PostgreSQL in four
cases: accepted here but rejected by PostgreSQL: `CURRENT ROW .. 0 PRECEDING`
and `0 FOLLOWING .. CURRENT ROW`; rejected here ("frame start cannot be after
frame end") but accepted by PostgreSQL as an empty frame: `0 PRECEDING .. 1
PRECEDING` and `1 FOLLOWING .. 0 FOLLOWING`.

Each frame is aggregated independently, so a full-frame reducer (e.g. `Sum`)
over the default `UNBOUNDED PRECEDING .. CURRENT ROW` frame is quadratic in
partition size. Bounded frames cost O(rows × frame width). Both `First`
and `FrameFirstRow` scan the full frame even though they return its first
matching value or row.

For available reducers, see [`c.ReduceFuncs`](./aggregations.md#creducefuncs).

## Frame mode examples

/// tab | RANGE mode
--8<-- "docs/examples-md/api__window_funcs_range.md"
///
/// tab | ROWS mode
--8<-- "docs/examples-md/api__window_funcs_rows.md"
///
/// tab | GROUPS mode
--8<-- "docs/examples-md/api__window_funcs_groups.md"
///
