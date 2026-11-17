"""Run from the checkout with python -m benchmarks.configurable_report."""

import platform
from collections import defaultdict
from math import ceil
from operator import itemgetter
from pathlib import Path
from runpy import run_path
from statistics import median
from timeit import Timer, repeat


def fixed_paid(rows):
    totals = defaultdict(int)
    for row in rows:
        merchant = row["merchant"]
        if row["status"] == "paid":
            totals[merchant] += row["cents"]
        else:
            totals.setdefault(merchant, 0)
    return [{"merchant": k, "paid_total": v} for k, v in totals.items()]


def latest(previous, row):
    ts = row["ts"]
    if ts is not None and (previous is None or ts > previous["ts"]):
        return row
    return previous


def fixed_activity(rows):
    groups = {}
    for row in rows:
        key = row["merchant"], row["currency"]
        count, last = groups.get(key, (0, None))
        groups[key] = count + (row["status"] == "refunded"), latest(last, row)
    return [
        dict(
            merchant=m, currency=c, refund_count=n, latest_order=r and r["id"]
        )
        for (m, c), (n, r) in groups.items()
    ]


def interpreted(dimensions, metric_names):
    key = itemgetter(*dimensions)
    updates = {
        "paid_total": (
            0,
            lambda v, r: v + r["cents"] if r["status"] == "paid" else v,
        ),
        "refund_count": (0, lambda v, r: v + (r["status"] == "refunded")),
        "latest_order": (None, latest),
    }
    selected = [(name, *updates[name]) for name in metric_names]
    defaults = {name: initial for name, initial, update in selected}

    def report(rows):
        groups = defaultdict(defaults.copy)
        for row in rows:
            state = groups[key(row)]
            for name, _, update in selected:
                state[name] = update(state[name], row)
        if "latest_order" in metric_names:
            for state in groups.values():
                last = state["latest_order"]
                state["latest_order"] = last and last["id"]
        return [
            {
                **dict(zip(dimensions, (k,) if len(dimensions) == 1 else k)),
                **state,
            }
            for k, state in groups.items()
        ]

    return report


def measure(func):
    count, _ = Timer(func).autorange()
    return median(repeat(func, number=count, repeat=5)) / count


if __name__ == "__main__":
    example = (
        Path(__file__).resolve().parents[1]
        / "docs/examples-raw/welcome_report.py"
    )
    build = run_path(str(example))["build_report"]
    print(platform.python_version(), platform.machine(), flush=True)
    for dimensions, metrics, fixed in (
        (["merchant"], ["paid_total"], fixed_paid),
        (
            ["merchant", "currency"],
            ["refund_count", "latest_order"],
            fixed_activity,
        ),
    ):
        args = dimensions, metrics
        compiled = build(*args)
        dynamic = interpreted(*args)
        compile_time = measure(lambda: build(*args))
        setup = measure(lambda: interpreted(*args))
        print(
            metrics,
            f"build + compile: {compile_time * 1000:.3f} ms",
            flush=True,
        )
        for size in (100, 10000):
            rows = [
                dict(
                    id=i,
                    merchant=i % 20,
                    currency="USD" if fixed is fixed_paid or i % 3 else "EUR",
                    status="refunded" if i % 7 == 0 else "paid",
                    cents=i % 53,
                    ts=None if i % 20 == 0 else i % 97,
                )
                for i in range(size)
            ]
            assert (
                compiled(iter(rows))
                == fixed(iter(rows))
                == dynamic(iter(rows))
            )
            generated, handwritten, generic = [
                measure(lambda: func(iter(rows)))
                for func in (compiled, fixed, dynamic)
            ]
            print(
                size,
                "rows; compiled, fixed, interpreted (ms):",
                *(
                    round(t * 1000, 4)
                    for t in (generated, handwritten, generic)
                ),
                flush=True,
            )
            for label, baseline, extra_setup in (
                ("fixed", handwritten, compile_time),
                ("interpreted", generic, compile_time - setup),
            ):
                saving = baseline - generated
                print(
                    label,
                    "break-even batches:",
                    ceil(extra_setup / saving) if saving > 0 else "never",
                    flush=True,
                )
