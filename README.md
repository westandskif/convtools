<!-- --8<-- [start:intro] -->
# convtools — write transformations as expressions, run them as Python

**convtools** lets you declare data transformations in plain Python, then
compiles them into tiny, optimized Python functions at runtime. You keep your
data in native iterables (lists, dicts, generators, CSV streams)—no heavy
container required.

[![License](https://img.shields.io/github/license/westandskif/convtools.svg)](https://github.com/westandskif/convtools/blob/master/LICENSE.txt)
[![codecov](https://codecov.io/gh/westandskif/convtools/branch/master/graph/badge.svg)]( https://codecov.io/gh/westandskif/convtools)
[![Tests status](https://github.com/westandskif/convtools/workflows/tests/badge.svg)](https://github.com/westandskif/convtools/actions/workflows/pytest.yml)
[![Docs status](https://readthedocs.org/projects/convtools/badge/?version=latest)](https://convtools.readthedocs.io/en/latest/?badge=latest)
[![PyPI](https://badge.fury.io/py/convtools.svg)](https://pypi.org/project/convtools/)
[![Downloads](https://static.pepy.tech/badge/convtools)](https://pepy.tech/project/convtools)
[![Python versions](https://img.shields.io/pypi/pyversions/convtools.svg)](https://pypi.org/project/convtools/)

### Why pick convtools?

  * **Stay in Python.** Compose transformations as expressions: pipes, filters,
  joins, group‑bys, reducers, window functions, and more. Then call
  `.gen_converter()` to get a real Python function.
  * **Stream‑friendly.** Works directly on iterators and files; the Table
  helper processes CSV‑like data without loading everything into memory.
  * **Powerful aggregations.** Rich reducers (Sum, CountDistinct, MaxRow,
  ArraySorted, Dict*, TopK…) with per‑reducer `where` filters and defaults.
  Nested aggregations are first‑class.
  * **Debuggable & inspectable.** Print the generated code with `debug=True` or
  set global options via `c.OptionsCtx`. Works with `pdb`/`pydevd`.
  * **Plays nicely with Pandas/Polars.** It’s not a DataFrame; it’s a
  code‑generation layer. Use it when you want lean, composable transforms over
  native Python data.

## Installation

```bash
pip install convtools
```

Requires Python 3.6+ (CI tests CPython 3.8–3.15, including free-threaded 3.15t).
<!-- --8<-- [end:intro] -->

## Documentation

* **[convtools.readthedocs.io](https://convtools.readthedocs.io/en/latest/)**

* 🤖 LLM-friendly docs: [llms.txt](https://convtools.readthedocs.io/en/latest/llms.txt) — a concise, machine-readable overview of convtools for AI assistants and code generators


## Build a report from the caller's selection

A dashboard lets merchants choose grouping columns and metrics. Define the
metrics once, then compile a function for each report shape you need:

```python
from convtools import conversion as c

metrics = {
    "paid_total": c.ReduceFuncs.Sum(
        c.item("cents"), where=c.item("status") == "paid"
    ),
    "refund_count": c.ReduceFuncs.Count(where=c.item("status") == "refunded"),
}


def build_report(dimensions, metric_names):
    keys = {name: c.item(name) for name in dimensions}
    fields = {name: metrics[name] for name in metric_names}
    return c.group_by(*keys.values()).aggregate({**keys, **fields}).gen_converter()


sales = build_report(["merchant"], ["paid_total"])
refunds = build_report(["merchant", "currency"], ["refund_count"])

orders = [dict(merchant="A", currency="USD", status="paid", cents=250)]
assert sales(iter(orders)) == [{"merchant": "A", "paid_total": 250}]
assert refunds(iter(orders)) == [
    {"merchant": "A", "currency": "USD", "refund_count": 0}
]
```

Each function runs only its selected metrics. See the [full report example and
generated loop](https://convtools.readthedocs.io/en/latest/#build-the-report-your-caller-selects).

##### Built-in reducers like `c.ReduceFuncs.First`

<!-- reducer-inventory:start -->
Built-in reducers are exposed as `c.ReduceFuncs.*`:

* Value reducers: `Array`, `ArrayDistinct`, `ArraySorted`, `Average`, `Correlation`, `Count`, `CountDistinct`, `Covariance`, `First`, `FirstN`, `Last`, `LastN`, `Max`, `MaxRow`, `Median`, `Min`, `MinRow`, `Mode`, `Percentile`, `PopulationStdDev`, `PopulationVariance`, `StdDev`, `Sum`, `SumOrNone`, `TopK`, `Variance`
* Dict reducers: `Dict`, `DictArray`, `DictArrayDistinct`, `DictCount`, `DictCountDistinct`, `DictFirst`, `DictFirstN`, `DictLast`, `DictLastN`, `DictMax`, `DictMin`, `DictSum`, `DictSumOrNone`

Dict reducers aggregate into dictionaries whose values are reduced per key. For reducer arguments, defaults, `None` handling, and examples, see [Aggregations](https://convtools.readthedocs.io/en/latest/aggregations/#creducefuncs).

You can also define custom reducers with `c.reduce` by passing any two-argument reduce function.
<!-- reducer-inventory:end -->

---

<!-- --8<-- [start:when_to_use] -->
## When should I reach for convtools?

* You need **composable transforms** over native Python data
(lists/dicts/generators/CSV), not a DataFrame.
* You want to **express business rules declaratively** and generate fast,
readable Python functions.
* You need **aggregations/joins/pipes** that you can **reuse** across scripts
and services.
<!-- --8<-- [end:when_to_use] -->

---

<!-- --8<-- [start:contributing] -->
## Contributing

* Star the repo and share use‑cases in Discussions -- it really helps.

* To report a bug or suggest enhancements, please open [an
issue](https://github.com/westandskif/convtools/issues) and/or submit [a pull
request](https://github.com/westandskif/convtools/pulls).

* **Reporting a Security Vulnerability**: see the [security
policy](https://github.com/westandskif/convtools/security/policy).
<!-- --8<-- [end:contributing] -->
