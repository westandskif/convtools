# Aggregations

/// admonition | Prerequisites
    type: info

Start with [Basics](./basics.md) for conversion fundamentals and
[Collections](./collections.md) for iterable helpers used before and inside
aggregations.
///

/// admonition | See also
    type: tip

For reducer details, see [`c.ReduceFuncs`](#creducefuncs) and
[Reducers API](#reducers-api). For row-wise aggregate calculations over
windows, see [Window functions](./window_funcs.md).
///

The syntax to define aggregations is as follows:

 * `c.group_by(key1, key2, ...).aggregate(result)` returns list of results
 * `c.aggregate(result)` returns the result

where `result` is any conversion (_`dict`, `c.call_func`, whatever_) made up
of:

 * keys - `key1, key2, ...`
 * reducers - e.g. `c.ReduceFuncs.Sum(c.item("abc"))`

Reducer arguments are evaluated against each input row, so `c.this` and
shortcuts like `c.item(...)` refer to the row currently being reduced. See
[Placeholders & Special References](./basics.md#placeholders-special-references)
for the broader context-reference rules.


## c.group_by

--8<-- "docs/examples-md/welcome__group_by.md"

## c.aggregate

--8<-- "docs/examples-md/welcome__aggregations.md"


## c.ReduceFuncs

<!-- reducer-inventory:start -->
The public reducer inventory is generated from `c.ReduceFuncs`:

##### Value reducers

| Reducer | Description |
| ------- | ----------- |
| `Array` | Collects values as a list. |
| `ArrayDistinct` | Collects distinct values as a list, preserving order. |
| `ArraySorted` | Collects values as a sorted list; optional `key=` / `reverse=` like `sorted`. |
| `Average` | `Average(value)` or `Average(value, weight)`: arithmetic or weighted mean; both forms skip rows where value (or weight) is `None`. |
| `Correlation` | Calculates Pearson correlation between two variables, skipping `None`. |
| `Count` | `Count()` counts rows; `Count(value)` counts non-`None` values. |
| `CountDistinct` | Counts distinct non-`None` values. |
| `Covariance` | Calculates sample covariance between two variables, skipping `None`. |
| `First` | Returns the first encountered value. |
| `FirstN` | `FirstN(n, value)`: collects the first `n` encountered values as a list. |
| `Last` | Returns the last encountered value. |
| `LastN` | `LastN(n, value)`: collects the last `n` encountered values as a list. |
| `Max` | Returns the max value, skipping `None`. |
| `MaxRow` | Returns the row with the max value, skipping `None` comparison values. |
| `Median` | Calculates the median value, skipping `None`. |
| `Min` | Returns the min value, skipping `None`. |
| `MinRow` | Returns the row with the min value, skipping `None` comparison values. |
| `Mode` | Returns the most common non-`None` value; on ties, the first encountered value wins. |
| `Percentile` | `Percentile(percentile, value, interpolation="linear")`: calculates a percentile (`percentile` in `[0, 100]`), skipping `None`. |
| `PopulationStdDev` | Calculates population standard deviation, skipping `None`. |
| `PopulationVariance` | Calculates population variance, skipping `None`. |
| `StdDev` | Calculates sample standard deviation, skipping `None`. |
| `Sum` | Sums values, treating `None` (and other falsy values) as `0`; default is `0`. Summing lists/tuples uses `result = result + value` (never mutates the first row's object) and is O(n^2); pass `initial=list` for linear in-place list accumulation (`Sum` still treats empty lists as `0`, which then raises). |
| `SumOrNone` | Sums values; any `None` makes the result `None`. Summing lists/tuples uses `result = result + value` (never mutates the first row's object) and is O(n^2); pass `initial=list` for linear in-place list accumulation. |
| `TopK` | `TopK(k, value)`: returns a list of the `k` most frequent non-`None` values, sorted by descending frequency. |
| `Variance` | Calculates sample variance, skipping `None`. |

##### Dict reducers

| Reducer | Description |
| ------- | ----------- |
| `Dict` | Builds a dict whose values are the last value per key. |
| `DictArray` | Builds a dict whose values are lists of values per key. |
| `DictArrayDistinct` | Builds a dict whose values are distinct lists per key, preserving order. |
| `DictCount` | `DictCount(key)` counts rows per key; `DictCount(key, value)` counts non-`None` values per key. |
| `DictCountDistinct` | Builds a dict whose values are counts of distinct non-`None` values per key. |
| `DictFirst` | Builds a dict whose values are first encountered values per key. |
| `DictFirstN` | `DictFirstN(n, key, value)`: builds a dict whose values are the first `n` encountered values per key. |
| `DictLast` | Builds a dict whose values are last encountered values per key. |
| `DictLastN` | `DictLastN(n, key, value)`: builds a dict whose values are the last `n` encountered values per key. |
| `DictMax` | Builds a dict whose values are max values per key, skipping `None`. |
| `DictMin` | Builds a dict whose values are min values per key, skipping `None`. |
| `DictSum` | Builds a dict whose values are sums per key, treating `None` as `0`. Summing lists/tuples per key uses `result[k] = result[k] + value` and is O(n^2); `DictSum` does not support `initial=` (use `DictArray` to collect lists per key). |
| `DictSumOrNone` | Builds a dict whose values are sums per key; any `None` makes that key's result `None`. |

Dict reducers aggregate into dictionaries whose values are reduced per key. See [Reducers API](#reducers-api) below for argument counts, defaults, `None` handling, `initial=` support, and edge-case notes.

You can also define custom reducers with `c.reduce` by passing any two-argument reduce function, for example `c.reduce(lambda a, b: a + b, c.item("amount"), initial=0)`.
<!-- reducer-inventory:end -->

#### Reducers API

Reducers accept the following keyword arguments:

 * `where` - a condition evaluated for each input row before the reducer sees
   the row's value. Evaluated against the same input as the reducer's value
   expressions (the piped value when a conversion is piped into the reducer).
 * `default` - a value returned when the reducer hasn't reduced any values.
   A conversion passed as `default` is evaluated like any other aggregate
   output expression against the outer aggregation scope (including on piped
   `Average`): it may reference group-by keys, `c.input_arg(...)`,
   `c.label(...)` and naive values, but not the input rows (that raises at
   compile time).
 * `initial` - an initial accumulator value for reducers that support it.
   Evaluated against the same input as the reducer's value expressions (the
   piped value when a conversion is piped into the reducer). When `default`
   is not passed and `initial` does not read the input (a constant or a
   factory like `list`), it is also the result for empty input / all rows
   rejected by `where` (the factory is called fresh per group).
   `Average` does not accept this argument. For other reducers that do not
   support it, passing `initial` is deprecated and v2 will raise `ValueError`;
   prefer `default=` unless the table marks `initial` as supported.

The table below gives the following info on builtin reducers:

 * how many positional arguments they can accept
 * what are their default values (_returned when no rows are reduced_)
 * whether they skip `None` during reducing
 * whether they support `initial` keyword argument.

| Reducer           | 0-args  | 1-args | 2-args  | 3-args  | default | skips None | supports initial |
| ----------------- | ------- | ------ | ------- | ------- | ------- | ---------- | ---------------- |
| Array             |         | v      |         |         | None    |            | v                |
| ArrayDistinct     |         | v      |         |         | None    |            |                  |
| ArraySorted       |         | v      |         |         | None    |            |                  |
| Average           |         | v      | note 7  |         | None    | note 7     |                  |
| Count             | v       | v      |         |         | 0       | note 1     | v                |
| CountDistinct     |         | v      |         |         | 0       | v          |                  |
| First             |         | v      |         |         | None    |            |                  |
| Last              |         | v      |         |         | None    |            |                  |
| Max               |         | v      |         |         | None    | v          | v                |
| MaxRow            |         | v      |         |         | None    | v          |                  |
| Median            |         | v      |         |         | None    | v          |                  |
| Min               |         | v      |         |         | None    | v          | v                |
| MinRow            |         | v      |         |         | None    | v          |                  |
| Mode              |         | v      |         |         | None    | v          |                  |
| Percentile        |         |        | note 3  |         | None    | v          |                  |
| Sum               |         | v      |         |         | 0       | note 8     | v                |
| SumOrNone         |         | v      |         |         | None    |            | v                |
| TopK              |         |        | note 4  |         | None    | v          |                  |
| FirstN            |         |        | note 5  |         | None    |            |                  |
| LastN             |         |        | note 5  |         | None    |            |                  |
| Variance          |         | v      |         |         | None    | v          |                  |
| StdDev            |         | v      |         |         | None    | v          |                  |
| PopulationVariance|         | v      |         |         | None    | v          |                  |
| PopulationStdDev  |         | v      |         |         | None    | v          |                  |
| Covariance        |         |        | v       |         | None    | v          |                  |
| Correlation       |         |        | v       |         | None    | v          |                  |
| Dict              |         |        | v       |         | None    |            |                  |
| DictArray         |         |        | v       |         | None    |            |                  |
| DictArrayDistinct |         |        | v       |         | None    |            |                  |
| DictCount         |         | v      | v       |         | None    | note 2     |                  |
| DictCountDistinct |         |        | v       |         | None    | v          |                  |
| DictFirst         |         |        | v       |         | None    |            |                  |
| DictLast          |         |        | v       |         | None    |            |                  |
| DictMax           |         |        | v       |         | None    | v          |                  |
| DictMin           |         |        | v       |         | None    | v          |                  |
| DictSum           |         |        | v       |         | None    | note 8     |                  |
| DictSumOrNone     |         |        | v       |         | None    |            |                  |
| DictFirstN        |         |        |         | note 6  | None    |            |                  |
| DictLastN         |         |        |         | note 6  | None    |            |                  |

Notes:

 * note 1: `Count()` counts rows; `Count(value)` counts non-`None` values.
 * note 2: `DictCount(key)` counts rows per key; `DictCount(key, value)`
   counts non-`None` values per key.
 * note 3: `Percentile(percentile, value)` — first positional arg is the
   percentile in `[0, 100]`, not the reduced value. Optional
   `interpolation=` is one of `"linear"` (default), `"lower"`, `"higher"`,
   `"midpoint"`, `"nearest"`.
 * note 4: `TopK(k, value)` — first positional arg is `k` (positive int),
   second is the value conversion.
 * note 5: `FirstN(n, value)` / `LastN(n, value)` — first positional arg is
   `n` (positive int), second is the value conversion.
 * note 6: `DictFirstN(n, key, value)` / `DictLastN(n, key, value)` — first
   positional arg is `n` (positive int); key and value are row conversions.
 * note 7: Both forms skip `None` values; the weighted
   form also skips rows with a `None` weight. A zero total
   weight returns `default`.
 * note 8: `Sum` / `DictSum` do not skip `None`; they treat `None` (and other
   falsy values) as `0`. `DictSum` / `DictSumOrNone` are numeric reducers
   (values must support `+` with the `int` 0 seed of a new key); to collect
   lists per key use `DictArray`. Summing lists or tuples accumulates by
   `result = result + value` (never mutates the first row's object) and is
   O(n^2); pass `initial=list` for linear in-place list accumulation, e.g.
   `c.ReduceFuncs.Sum(c.item("tags"), initial=list)` (`Sum` still treats
   empty lists as `0`, which then raises). `DictSum` does not support
   `initial=`. To sum `timedelta`s (or other types where a zero value is falsy)
   use `c.reduce(lambda a, b: a + b, c.item("d"), initial=timedelta())`.

Special parameters:

 * `ArraySorted(value, key=None, reverse=False)` — `key` and `reverse` have
   the same meaning as in Python's `sorted`.

Statistical reducers follow the usual sample/population edge cases after
`where` and `None` filtering: `Variance` and `StdDev` return `None` for empty
input or fewer than two reduced values; `PopulationVariance` and
`PopulationStdDev` return `None` for empty input and `0` for one reduced value.
Shifted Welford accumulation avoids catastrophic cancellation on large offsets,
but mixing exact `int` values beyond `2**53` with `float` in the same series
can lose precision when an integer origin is rounded on float subtraction.


## Advanced: execution order, expression sharing, and label scoping

* **Strict user-declaration execution order:** Within each input row, reducers
  execute strictly in the order you declare them — a `where=`-guarded reducer
  written first runs before an unguarded reducer written second, and
  interleaved guards never reorder. Init-only `First` checks its
  uninitialized-slot guard outermost so its `where=`, piped producer, and value
  expressions stop running after initialization.
* **Intra-reducer binding, adjacent pure-projection sharing, demand-site piped
  producers, and pure-`where=` coalescing:** `c.aggregate` and `c.group_by`
  never hoist arbitrary calls across sibling reducers or reorder across guards.
  - Within a **single** reducer, repeated eager uses of an operand (such as
    `Max(f(x))`, `DictSum(f(x), g(x))`, `Average(f(x))`, `Count(v, where=v)`,
    or identical conversion-object operands `expr_1 is expr_0` in built-in
    numeric two-operand reducers `Average(v, weight=v)`, `Covariance(v, v)`,
    `Correlation(v, v)` and guard-only `DictCount(v, v)`) bind locally inside
    the reducer's active branch. For non-projection `where=` predicates, a
    value shares the `where=` evaluation only when the exact same conversion
    object is passed to both (`expr is where`); pure row projections also share
    by equal projection path. `Dict*` active operands (e.g. `Dict(v, v)`,
    `DictSum(v, v)`) and custom `c.reduce(fn, v, v)` keep operands independent,
    and custom `c.reduce(c.inline_expr(...), ...)` templates substitute
    arguments conservatively like macros.
  - Adjacent built-in reducers (same surrounding guard, no custom `initial=`)
    reading the exact same **pure row projection** (e.g. `Sum(c.item("x"))`,
    `Average(c.item("x"))`, `Min(c.item("x"))`, `Max(c.item("x"))`) bind that
    projection once and coalesce adjacent matching `is not None` sub-runs
    strictly in declaration order.
  - Non-trivial **piped producers** evaluate at their actual **demand sites**:
    proven single-evaluation uses inline directly (preserving `FirstN`,
    `DictFirst`, `initial=`, `if_`, and short-circuit `where=`), unconditionally
    demanded multi-consumer pipes bind once at first use, and conditional or
    multi-reference pipes memoize lazily per row via a per-loop getter so the
    producer runs at most once per row and only when reached. Memoization is
    scoped to synchronous reducer execution — raw escaping Python closures
    constructed inside a reducer operand (e.g. `c.inline_expr("lambda: {0}")`)
    should capture explicitly (`lambda x={0}: ...`). Because multi-consumer
    pipes share one evaluated value per row, callers who need independent
    traversals of an iterator producer should materialize it (e.g.
    `c.list_comp(...)`) or construct separate pipes.
  - Adjacent non-init-only reducers sharing an identical **pure `where=`
    predicate** (pure row projections, immutable scalar literals,
    `c.input_arg`, boolean/comparison/identity operators, and `in_`/`not_in`
    against immutable scalar containers — no calls, dynamic indexes, mutable
    containers, or labels) coalesce into a single `if` block without reordering.
  - To share arbitrary computed expressions across sibling reducers — or to
    share computed inputs and sorted accumulators across multiple `Percentile`
    reducers — pre-project each row explicitly with
    `c.iter(...).pipe(c.aggregate(...))` or a multi-reducer `expr.pipe({...})`:

  ```python
  # Pre-project once per row, then aggregate over the parsed dicts:
  c.iter(c.call_func(json.loads, c.this)).pipe(
      c.aggregate({
          "sum_a": c.ReduceFuncs.Sum(c.item("a")),
          "max_b": c.ReduceFuncs.Max(c.item("b")),
      })
  )
  ```
* **Accumulator deduplication & stable-projection contract:** Reusing the
  **same reducer instance** under the same rendered recipe always shares one
  accumulator slot. Across separately constructed reducers, structural
  deduplication applies only to safe built-ins on pure row projections with an
  optional pure `where=` predicate and no explicit `initial=` (e.g.
  `Sum`/`SumOrNone`, `Average` with sibling `Average`/`Count`, `Count`,
  `Min`/`Max`, `First`/`Last`, `MaxRow`/`MinRow`, `Mode`/`TopK`, `Percentile`,
  `Variance`/`Covariance`/`Correlation`, `ArrayDistinct`, `LastN`, and
  post-converting `Dict*` reducers), plus `Percentile` reducers sharing the
  same piped producer with an optional pure `where=`. Literal item/attribute
  projections used for adjacent binding or structural sharing are assumed to
  return stable values throughout processing of a row, reducers must not mutate
  values observed by sibling reducers, and shared `Percentile` sorting assumes
  deterministic ordering. Note that uninitialized `Sum`/`SumOrNone`
  deduplication assumes immutable/value semantics (if two separate
  `Sum(c.item("x"))` sum lists, they share the slot; pass `initial=list` to
  isolate them). Mutable-container reducers (`Array`, `FirstN`, `ArraySorted`,
  raw `Dict*`, custom `c.reduce`) accumulate independently unless you
  intentionally reuse the same reducer instance.
* **Label scoping inside reducers:** A label written inside a reducer argument
  (`where`, a value expression, `initial`, or `default`; via `add_label`,
  `label_input`, `label_output`, or `c.cumulative` / `c.cumulative_reset`) is
  visible only within that same argument. Reading it from another argument of
  the reducer, a sibling reducer, the aggregate output, or `group_by` keys
  raises `ConversionException` at compile time. For a last value use
  `c.ReduceFuncs.Last`; to reuse an expensive row calculation across reducers,
  pre-project with `c.iter(...).pipe(c.aggregate(...))` or a multi-reducer
  `expr.pipe({...})`. (This check is per aggregate: reads inside a nested
  aggregate, or after the aggregate via `.pipe(...)` or an enclosing
  expression, are not checked.)
