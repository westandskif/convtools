# Breaking changes

## Planned for 2.0

If `v2` happens one day, passing `initial` to the following reducers (whose
internal accumulators are private) will raise `ValueError` instead of emitting
`DeprecationWarning`:

* `ArrayDistinct`
* `ArraySorted`
* `Correlation`
* `CountDistinct`
* `Covariance`
* `Dict`
* `DictArray`
* `DictArrayDistinct`
* `DictCount`
* `DictCountDistinct`
* `DictFirst`
* `DictFirstN`
* `DictLast`
* `DictLastN`
* `DictMax`
* `DictMin`
* `DictSum`
* `DictSumOrNone`
* `First`
* `FirstN`
* `Last`
* `LastN`
* `MaxRow`
* `MinRow`
* `Median`
* `Mode`
* `Percentile`
* `PopulationStdDev`
* `PopulationVariance`
* `StdDev`
* `TopK`
* `Variance`


## 1.19.0 (2026-12-20)

### Reducer evaluation order and sharing

- **No cross-reducer expression sharing or accumulator deduplication**:
  `aggregate` and `group_by` now evaluate reducers in strict declaration order
  with independent accumulators. Reusing the same expression in multiple
  reducers can repeat function calls, consume a one-shot iterator more than
  once, or produce distinct mutable result objects.

    *How to adapt:* Pipe a shared value into the reducers that need it, or
    pre-compute it with `c.iter(...)` if grouping keys also need it:

    ```python
    R = c.ReduceFuncs

    # Share across sibling reducers:
    c.aggregate(
        c.call_func(parse_row, c.this).pipe(
            {"min": R.Min(c.item("amount")), "max": R.Max(c.item("amount"))}
        )
    )

    # Share across group keys and reducers:
    c.iter(c.call_func(parse_row, c.this)).pipe(
        c.group_by(c.item("group")).aggregate(
            {"group": c.item("group"), "total": R.Sum(c.item("amount"))}
        )
    )
    ```

- **Piped reducer inputs evaluate before `where=` and `First` guards**:
  When a piped expression is consumed by one or more reducers, it is now
  evaluated once per row before those reducers check `where=` or whether
  `First` has already matched (an unconsumed pipe such as
  `expr.pipe(R.Count())` still skips evaluating `expr`). Previously, a
  failing `where=` could skip evaluating the piped expression.

    *How to adapt:* Move conditional expressions inside the reducer when they
    must stay guarded by `where=`:

    ```python
    # Previously returned 0 on [{}]; now raises KeyError because c.item("x")
    # runs before where= is checked:
    c.aggregate(c.item("x").pipe(c.ReduceFuncs.Sum(c.this, where=False)))

    # Keep c.item("x") guarded by where=:
    c.aggregate(c.ReduceFuncs.Sum(c.item("x"), where=False))
    ```

- **Repeated placeholders in custom inline reducers**: In
  `c.reduce(c.inline_expr(...), ...)`, repeating a placeholder can now
  evaluate the corresponding argument more than once per row. Pre-compute
  expensive or stateful arguments in `c.iter(...).pipe(c.aggregate(...))`.

### Input consumption and grouped results

- **Reducer-free `c.aggregate(...)` exhausts input iterators**: Calling
  `c.aggregate(expr)` without any reducers now consumes the input iterable
  instead of leaving an iterator untouched. Use `c.naive(value)` (or avoid
  wrapping in `c.aggregate`) when you do not want to drain the input.

- **Reusing complex computed `group_by` keys in the output**: Nested
  aggregations, comprehensions, pipes capturing outer variables, and piped
  keys mixed across a raw `c.inline_expr(...)` boundary compile independently
  and may fail to match when repeated in both `group_by(...)` and
  `aggregate(...)`. When a key fails to match, compilation either raises
  `ConversionException` or silently re-evaluates the expression at output
  time (which can return wrong results on one-shot iterators or repeat side
  effects).

    *How to adapt:* Pre-compute the key in `c.iter(...)` and reference it by
    item lookup in both `group_by` and `aggregate`:

    ```python
    c.iter({"k": complex_key_conv, "row": c.this}).pipe(
        c.group_by(c.item("k")).aggregate(
            {"key": c.item("k"), "count": c.ReduceFuncs.Count()}
        )
    )
    ```

### Expressions and labels inside reducers

- **`c.cumulative` and `c.cumulative_reset` disallowed inside reducers**:
  Using `c.cumulative` or `c.cumulative_reset` inside reducer arguments now
  raises `ConversionException` at compile time.

    *How to adapt:* Pre-compute running values before aggregating:

    ```python
    c.iter(
        {"running": c.cumulative(c.item("x"), c.item("x") + c.PREV)}
    ).pipe(
        c.aggregate(c.ReduceFuncs.Max(c.item("running")))
    )
    ```

- **User-label restriction from `1.18.0` reverted**: Compile-time label-scope
  restrictions on user labels (`add_label`, `label_input`, `label_output`,
  `c.label`) inside reducers have been removed. User labels now follow
  execution order and are shared across reducers and groups (write a label
  before reading it).

- **Piped reducer `default=` evaluates in the piped scope**: `default=` on a
  piped reducer now resolves against the active piped scope (matching reducer
  values, `where=`, and `initial=`) rather than the outer row.

    ```python
    # On [{"fallback": 30, "inner": {"fallback": 42, "v": None}}]:
    # Previously returned [30] (outer "fallback"); now returns [42] (inner):
    c.group_by(c.item("fallback"), c.item("inner", "fallback")).aggregate(
        c.item("inner").pipe(
            c.ReduceFuncs.Max(c.item("v"), default=c.item("fallback"))
        )
    )
    ```

- **Bare reducers inside comprehensions and filters raise at compile time**:
  Placing an outer reducer directly inside `iter`, `list_comp`, `set_comp`,
  `tuple_comp`, `dict_comp`, or `filter` bodies now raises
  `ConversionException` at compile time (including input-independent reducers
  like `Count()`). Move the reducer outside the comprehension, or use a
  nested `c.aggregate(...)` when reducing each inner collection.

### Numeric reducers and memory usage

- **Statistical reducers now use `O(N)` memory per group**: `Variance`,
  `PopulationVariance`, `StdDev`, `PopulationStdDev`, `Covariance`, and
  `Correlation` now store accepted values in lists for two-pass calculation
  (matching `Median` and `Percentile`) instead of using `O(1)` online Welford
  accumulators. Check memory limits if you aggregate very large groups.

- **Explicit `Average(..., weight=...)` multiplies `value * weight`**:
  Passing any explicit `weight=` (including constant weights like `weight=1`
  or `weight=1.0`) now runs the weighted path and evaluates `value * weight`
  on non-`None` rows (rows with `None` value or weight are still skipped).
  This can change result types or raise `TypeError` for incompatible types
  (for example, `Decimal` values with a `float` weight). Omit `weight` for an
  unweighted average.

- **`Sum` and `SumOrNone` always use `+`**: Even when passed a factory
  initializer such as `initial=list`, `Sum` and `SumOrNone` now use `+`
  rather than in-place `+=`. Repeated list concatenation with `initial=list`
  now takes `O(n^2)` time, and types that relied on in-place `__iadd__`
  behavior will now invoke `__add__`.

    *How to adapt (for inputs containing only lists, with no `None` values):*

    ```python
    c.aggregate(c.ReduceFuncs.Array(c.this, default=list)).flatten().as_type(
        list
    )
    ```

### Stricter evaluation and validation

- **`Count(expr)` and `DictCount(key, expr)` evaluate `expr`**: Removed
  internal `NOT_NONE` shortcuts that skipped evaluating expressions assumed
  never to return `None` (such as `len(...)` or `int(...)`). Those
  expressions now run on every row passing `where=` and can raise exceptions
  on bad rows. Use `Count()` or `DictCount(key)` when you only want to count
  rows.

- **`GeneratorComp.iter` no longer invokes plain callable values**: Passing a
  raw Python callable such as `.iter(str)` on a generator comprehension now
  yields the callable object itself instead of calling it (matching other
  conversions). Wrap callables as `.iter(c.this.pipe(str))` or
  `.iter(c.call_func(str, c.this))`.

- **`Table.pivot` rejects colliding or invalid column names**: `Table.pivot`
  now raises `ValueError` on duplicate `rows` entries or colliding generated
  and grouping column names, and `TypeError` if `prepare_column_names`
  returns a non-string.

- **`c.input_arg(...)` Unicode identifier normalization**: `c.input_arg(...)`
  now NFKC-normalizes parameter names and rejects names whose normalized form
  is a Python keyword, reserved name, or `__debug__`.


## 1.18.1 (2026-11-10)

- `c.this.desc(*, none_last=None, none_first=None)` now accepts keyword
  arguments only, matching `c.this.asc(*, none_last=None, none_first=None)`.


## 1.18.0 (2026-10-18)

- Labels written inside a reducer argument (`where`, a value expression,
  `initial`, or `default`) can now only be read within that same argument;
  reading them from another argument of the reducer, a sibling reducer, the
  aggregate / `group_by` output, or `group_by` keys raises
  `ConversionException` at compile time. Use `c.ReduceFuncs.Last` for a last
  value.
- A custom `BaseReducer` subclass with empty `prepare_first_lines` now raises
  `ConversionException` at compile time.


## 1.17.4 (2026-09-23)

- Removed the undocumented `BaseConversion.replace_word` helper.


## 1.17.3 (2026-09-13)

- `c.if_` no longer accepts the `no_input_caching` parameter.
- `split_buffer` and `split_buffer_n_decode` no longer close the passed buffer;
  the caller owns and closes it.
- `c.input_arg("self")` and `c.input_arg("cls")` now raise at `gen_converter`
  unless `method=True` / `class_method=True` (or a custom `signature=` includes
  the name).
- `FirstN(..., initial=...)` no longer seeds the collected list; like `LastN`,
  `initial=` is deprecated and only serves as the empty-input result.
- `DictComp.filter(..., cast=None)` returns a `dict` (same as omitting `cast`)
  instead of a generator of `(key, value)` pairs.
- `sort(key=...)`, `over(order_by=...)`, and `over(partition_by=...)` treat a
  `list` as a sequence of keys (same as `tuple`); plain callables inside key
  sequences raise `TypeError` (wrap as `c.call_func(f, c.this)`).


## 1.17.2 (2026-09-06)

- Join condition terms referencing `c.LEFT` or `c.RIGHT` can no longer read the
  outer join input (`c.this`); they raise `ConversionException` at
  `gen_converter()`. Pass outer values via `c.input_arg(...)` or `c.label(...)`,
  or attach the expression to `c.LEFT` / `c.RIGHT` with `.pipe(...)`.
- `c.expect(..., error_msg=...)` only uses `"condition is not met"` when
  `error_msg` is `None`; falsy values such as `""` or `0` are preserved.
- `c.input_arg` rejects reserved and invalid parameter names (`data_`, `_none`,
  Python keywords, non-identifiers).
- Reducer `default=` conversions that depend on row inputs now raise at compile
  time.


## 1.14.6 (2025-08-10)

- `Average`, `Percentile`, `TopK`, `CountDistinct`, and `DictCountDistinct` now
  skip `None` values, matching `Min` and `Max`.


## 1.14.5 (2025-07-31)

- `c.item(..., default=...)` suppresses only `(TypeError, KeyError, IndexError)`
  and `c.attr(..., default=...)` suppresses only `AttributeError`, rather than
  catching arbitrary `Exception` subclasses.


## 1.2.0 (2023-04-10)

- `c.ReduceFuncs.Mode` and `TopK` sort by frequency only instead of `(count,
  value)` pairs, so `Mode` breaks ties by first-encountered order (and works on
  mutually unorderable values).
- Passing `initial=` to reducers whose internal accumulators are private was
  deprecated (`DeprecationWarning`, raising `ValueError` in 2.0).


## 1.0.0 (2023-03-23)

- renamed all non-public modules so the only supported way to import is
  directly from "convtools", e.g.:

    * `from convtools import conversion as c`
    * `from convtools import DateGrid, DateTimeGrid`

- contrib ones are left as is:

    * `from convtools.contrib.tables import Table`
    * `from convtools.contrib.fs import split_buffer`


## 0.37.0 (2022-09-29)

Changed `add_label` signature from:
```python
(...).add_label(label_name: t.Union[str, dict], conversion)
```
to:
```python
(...).add_label(label_name: t.Union[str, dict])
```
The reason is that it had confusing behavior of applying the conversion after
labeling.


## 0.24.0 (2022-05-29)

**Clean-up**

When you use ``c.item(c.item("key"))``, it generates ``data_[data_["key"]]``
under the hood. However reducers (``c.ReduceFuncs`` objects) used to replace
the input data for subsequent conversions with the reducer result, which was an
inconsistency (so that "key" was taken off of the reducer result, not its
input).

Now, the following is impossible: ``c.aggregate(reducer.item(c.item("key")))``
because ``c.item("key")`` is neither a group by field, nor a reducer.


## 0.19.0 (2021-10-28)

**Clean-up**

Normally you use ``c.ReduceFuncs.Sum(c.this())`` to reduce something, but it's
possible to use custom reduce functions like this:

* ``c.reduce(lambda x, y: x + y, c.this(), initial=0)``
* ``c.reduce(c.inline_expr("{} + {}"), c.this(), initial=0)``

``c.reduce`` used to support ``prepare_first`` parameter which was adding
confusion. Now it's dropped.


## 0.12.0 (2021-05-10)

**Bugfix**

- ``.filter`` was unified across the library to work with previous step results
  only, no longer injecting conditions inside comprehensions & reducers.
  Now to pass conditions to comprehensions & reducers, use the following:

```python
# REPLACE THIS
c.ReduceFuncs.Array(c.item("a")).filter(c.item("b") == "bar")
# WITH THAT
c.ReduceFuncs.Array(c.item("a"), where=c.item("b") == "bar")
# if the condition is to be applied before the aggregation
# or leave as is if you want to filter the resulting array
```


- ``c.generator_comp(...).filter(condition)`` no longer pushes condition inside
  the comprehension, the filtering works on resulting generator

```python
# REPLACE THIS
c.generator_comp(c.item("a")).filter(c.item("b") == "bar")
# WITH THAT
c.generator_comp(c.item("a"), where=c.item("b") == "bar")
# if the condition is to be put to the IF clause of the comprehension to
# work with the input elements or leave it as is if you want to filter the
# resulting generator
```

  The same applies to:

   * ``c.list_comp``
   * ``c.tuple_comp``
   * ``c.set_comp``
   * ``c.dict_comp``


----

## 0.11.0 (2021-05-06)

**Bugfix**

- fixed ``GroupBy.filter`` method to return generator by default, instead of
  list
