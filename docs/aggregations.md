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

 * `c.group_by(key1, key2, ...).aggregate(result)` returns a list of results.
   Chaining iterator methods (`.to_iter()`, `.iter(...)`, `.take_while(...)`,
   `.drop_while(...)`, `.flatten()`, `.iter_mut(...)`, `.iter_windows(...)`,
   `.iter_unique()`, or `.to_iter().filter(...)`) streams per-group outputs
   lazily as an iterator; `.filter(...)` and `.as_type(...)` also stream from
   that generator to avoid an intermediate list while still materializing the
   final collection (`.as_type(list)` returns the list directly).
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
| `Sum` | Sums values, treating falsy values as zero. The default is zero. |
| `SumOrNone` | Sums values. Any `None` makes the result `None`. |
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
| `DictSum` | Builds a dict whose values are sums per key, treating falsy values as `0` (new keys after row 1 start from `0`). |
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
   A conversion passed as `default` is evaluated in the same active scope as
   the reducer (including piped inputs): it may reference group-by keys,
   `c.input_arg(...)`, `c.label(...)`, naive values, and (for `Average`)
   fallback reducers, but not bare input rows (that raises at compile time).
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
 * note 7: `Average(value)` accumulates values and counts directly without
   multiplying by `1`; `Average(value, weight)` sums `value * weight` and
   divides by the sum of the weights (including when `weight=1` is passed
   explicitly). A row with a `None` value or weight is skipped. A zero total
   weight returns `default`.
 * note 8: `Sum` and `DictSum` treat every falsy value as `0`. This includes
   empty lists. `Sum` and `SumOrNone` use `+` even with `initial=list`, so
   repeated list concatenation takes quadratic time. For lists per key, use
   `DictArray`. Both `DictSum` and `DictSumOrNone` require values that support
   addition with the integer zero for new keys. To sum `timedelta` values,
   use `c.reduce(lambda a, b: a + b, c.item("d"), initial=timedelta())`.

Special parameters:

 * `ArraySorted(value, key=None, reverse=False)` — `key` and `reverse` have
   the same meaning as in Python's `sorted`.

Statistical reducers follow the usual sample/population edge cases after
`where` and `None` filtering: empty input returns `default` (`None` by
default); for fewer than two reduced values, `Variance`, `StdDev`,
`Covariance`, and `Correlation` return `None`, while `PopulationVariance` and
`PopulationStdDev` return `0` for one reduced value. `Variance`,
`PopulationVariance`, `StdDev`, `PopulationStdDev`, `Covariance`, and
`Correlation` collect non-`None` values per group (O(N) memory per group, like
`Median` and `Percentile`) and compute corrected 2-pass statistics using
Python's native arithmetic: exact sums for pure `int` and `Fraction`, active
`decimal` context arithmetic for `Decimal`, and float64 for `float`
(including `float` mixed with `int` or `Fraction`; mixing finite `Decimal`
with `float` or `Fraction` raises `TypeError`). When native `sum()` succeeds
on a finite constant `int`, `Fraction`, `float`, or `Decimal` series (subject
to the sample-size rules above), variance and standard deviation are exact
zero, and paired `Covariance` / `Correlation` yield exact zero / `None`
provided intermediate arithmetic on the other series also stays finite;
ill-conditioned non-constant series remain subject to native Python `sum()`
and active `decimal` context precision.


## Advanced: execution order, operand evaluation, and labels

* **Input consumption and lazy grouped output**. `group_by` reads the full
  input before producing results; ungrouped `c.aggregate` also scans the full
  input except when every reducer is `First`, in which case it breaks as soon
  as every `First` slot is filled. Inside both `aggregate` and `group_by`,
  `First` skips `where=` and value evaluation once its slot is filled.
  Chaining iterator methods (`.to_iter()`, `.iter(...)`, `.take_while(...)`,
  etc.) onto `group_by(...).aggregate(...)` (directly or through unlabeled
  pipes) still consumes the input rows eagerly at call time, then evaluates
  each group's output expression lazily as the returned iterator advances
  (`drop_while` consumes through the first retained group, and delayed
  closures reading `c.label(...)` still observe shared label state).
* **Evaluation order**. Reducers run in declaration order for each row.
  Each occurrence accumulates independently (no cross-reducer sharing).
  - A **piped input** consumed by one or more reducers is bound once per row
    into a loop local immediately before the first consuming reducer — so
    `c.call_func(f, c.this).pipe((c.ReduceFuncs.Min(c.this), c.ReduceFuncs.Max(c.this)))`
    calls `f` once per row (including on rows skipped by `where=` or `First`).
    Earlier input-independent sibling reducers run first, and pipes whose
    output no reducer reads (such as `expr.pipe(c.ReduceFuncs.Count())`) are
    not evaluated in the loop.
  - Within a single **built-in reducer**, eagerly multi-used operands (such as
    `Max(f(x))`, `Average(f(x), weight=g(x))`, `Mode(f(x))`, `DictMax(k, v)`)
    are bound once per row inside `where=` and `None` guards — including when
    a public `initial=` is passed (`Max`/`Min` bind before checking `None` and
    evaluating `initial=`; `SumOrNone` binds after evaluating `initial=` on
    the first accepted row). `FirstN` / `DictFirst` / `DictFirstN` keep value
    evaluation lazy when full, and custom `c.reduce(c.inline_expr(...), ...)`
    templates substitute arguments like macros. To share an expensive
    calculation across separate top-level reducers or group keys, pre-project
    with `c.iter(...).pipe(c.aggregate(...))`:

  ```python
  c.iter(c.call_func(json.loads, c.this)).pipe(
      c.aggregate({
          "sum_a": c.ReduceFuncs.Sum(c.item("a")),
          "max_b": c.ReduceFuncs.Max(c.item("b")),
      })
  )
  ```

* **Computed group keys**. A key in the output must match the generated
  expression used for grouping. Nested aggregations, comprehensions, pipes
  that capture outer variables, and piped keys mixed across a raw
  `c.inline_expr(...)` boundary (where pipe inlining is disabled) can generate
  distinct helper or loop-variable names even when you reuse the same
  conversion. When a key fails to match, compilation either raises
  `ConversionException` (if a row reference remains) or silently re-evaluates
  the expression independently at output time (if its inputs only reference
  other group keys, `c.input_arg(...)`, or constants — which can re-consume
  exhausted iterators or repeat side effects). Compute such a key in `c.iter`
  first and use `c.item("key")` in both the grouping and the output.
* **Labels and `c.cumulative` inside reducers**. User labels (`add_label`,
  `label_input`, `label_output`, `c.label`) share the converter's `_labels`
  dictionary and follow execution order — callers own read/write ordering
  (for example, writing a label in `where=` and reading it in a reducer
  value, or reading across sibling reducers in declaration order). Using
  `c.cumulative` or `c.cumulative_reset` inside reducer arguments raises
  `ConversionException` at compile time; pre-compute running values with
  `c.iter(...).pipe(c.aggregate(...))` instead.
