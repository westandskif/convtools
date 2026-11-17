```python
from convtools import conversion as c

# Amounts are cents. The paid-total report receives one currency at a time.
orders = [
    dict(id=1, merchant="A", currency="USD", ts=3, status="paid", cents=20),
    dict(id=2, merchant="A", currency="EUR", ts=None, status="paid", cents=10),
    dict(id=3, merchant="A", currency="USD", ts=1, status="refunded", cents=5),
]

paid_total = c.ReduceFuncs.Sum(
    c.item("cents"), where=c.item("status") == "paid"
)
by_merchant = c.group_by(c.item("merchant")).aggregate(
    {"merchant": c.item("merchant"), "paid_total": paid_total}
)

# Now let the caller choose both the dimensions and the metrics.
metrics = {
    "paid_total": paid_total,
    "refund_count": c.ReduceFuncs.Count(where=c.item("status") == "refunded"),
    "latest_order": c.ReduceFuncs.MaxRow(c.item("ts")).item(
        "id", default=None
    ),
}


def build_report(dimensions, metric_names):
    keys = {name: c.item(name) for name in dimensions}
    fields = {name: metrics[name] for name in metric_names}
    return (
        c.group_by(*keys.values())
        .aggregate({**keys, **fields})
        .gen_converter()
    )


paid = build_report(["merchant"], ["paid_total"])
usd = [row for row in orders if row["currency"] == "USD"]
assert paid(iter(usd)) == by_merchant.execute(iter(usd)) == [
    {"merchant": "A", "paid_total": 20}
]

activity = build_report(
    ["merchant", "currency"], ["refund_count", "latest_order"]
)
assert activity(iter(orders)) == [
    dict(merchant="A", currency="USD", refund_count=1, latest_order=1),
    dict(merchant="A", currency="EUR", refund_count=0, latest_order=None),
]

```
