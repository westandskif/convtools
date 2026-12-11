```python
from convtools import conversion as c

converter = c(
    {
        "-a": -c.item(0),
        "a + b": c.item(0) + c.item(1),
        "a - b": c.item(0) - c.item(1),
        "a * b": c.item(0) * c.item(1),
        "a ** b": c.item(0) ** c.item(1),
        "a / b": c.item(0) / c.item(1),
        "a // b": c.item(0) // c.item(1),
        "a % b": c.item(0) % c.item(1),
        "a == b": c.item(0) == c.item(1),
        "a != b": c.item(0) != c.item(1),
        "eq": c.eq(c.item(0), c.item(1), 6),
        "a >= b": c.item(0) >= c.item(1),
        "a <= b": c.item(0) <= c.item(1),
        "a < b": c.item(0) < c.item(1),
        "a > b": c.item(0) > c.item(1),
        # `|`, `&`, `~` compile to Python's logical `or`, `and`, `not`.
        "or": c.or_(c.item(0), c.item(1)),
        "or_pipe": c.item(0) | c.item(1),
        "and": c.and_(c.item(0), c.item(1)),
        "and_amp": c.item(0) & c.item(1),
        "not": c.not_(c.item(0)),
        "not_tilde": ~c.item(0),
        "a is None": c.item(0).is_(None),
        "a is not None": c.item(0).is_not(None),
        "a in b": c.item(0).in_(c.item(2)),
        "a not in b": c.item(0).not_in(c.item(2)),
    }
).gen_converter()

assert converter((6, 3, [3, 6])) == {
    "-a": -6,
    "a + b": 9,
    "a - b": 3,
    "a * b": 18,
    "a ** b": 216,
    "a / b": 2.0,
    "a // b": 2,
    "a % b": 0,
    "a == b": False,
    "a != b": True,
    "eq": False,
    "a >= b": True,
    "a <= b": False,
    "a < b": False,
    "a > b": True,
    "or": 6,
    "or_pipe": 6,  # `6 or 3` -> 6 (bitwise `6 | 3` -> 7)
    "and": 3,
    "and_amp": 3,  # `6 and 3` -> 3 (bitwise `6 & 3` -> 2)
    "not": False,
    "not_tilde": False,  # `not 6` -> False (bitwise `~6` -> -7)
    "a is None": False,
    "a is not None": True,
    "a in b": True,
    "a not in b": False,
}

```
