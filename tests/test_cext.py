import pytest

from convtools import conversion as c
from convtools._base import (
    GetAttr,
    get_attr_deep_default_callable,
    get_attr_deep_default_simple,
    get_item_deep_default_callable,
    get_item_deep_default_simple,
)


class Obj:
    def __init__(self, attr, value):
        setattr(self, attr, value)


if get_attr_deep_default_simple:

    def test_cext_get_item():
        d = {1: {}}
        d2 = {1: {"2": {}}}
        assert get_item_deep_default_simple(d, 1, 7) is d[1]
        assert get_item_deep_default_simple(d, 2, 7) == 7

        assert get_item_deep_default_callable(d, 1, int) is d[1]
        assert get_item_deep_default_callable(d, 2, int) == 0

        assert get_item_deep_default_simple(d2, 1, "2", 7) is d2[1]["2"]
        assert get_item_deep_default_simple(d2, 1, "3", 7) == 7

        f = lambda: -1
        assert get_item_deep_default_callable(d2, 1, "2", f) is d2[1]["2"]
        assert get_item_deep_default_callable(d2, 1, "3", f) == -1

        # from benchmarks.timer import SimpleTimer

        # for data_ in (d2, d):
        #     conv = c.item(1, "2", default=7)
        #     conv.hardcoded_version = None
        #     iterations, time_taken = SimpleTimer(
        #         "f(data_)", globals={"f": conv.gen_converter(), "data_": data_}
        #     ).auto_measure()
        #     baseline_time = time_taken / iterations
        #     print(f" raw get_item: {baseline_time:e}")

        #     iterations, time_taken = SimpleTimer(
        #         "f(data_)",
        #         globals={
        #             "f": c.item(1, "2", default=7).gen_converter(),
        #             "data_": data_,
        #         },
        #     ).auto_measure()
        #     cext_time = time_taken / iterations
        #     print(f"CEXT get_item: {cext_time:e}")
        #     print(f"     SPEED-UP: {(baseline_time / cext_time):f}")

    def test_cext_get_attr():
        a_b = Obj("a", Obj("b", 1))
        a_x = Obj("a", Obj("x", 1))
        x_x = Obj("x", Obj("x", 1))

        assert get_attr_deep_default_simple(a_b, "a", "b", 7) == 1
        assert get_attr_deep_default_simple(a_x, "a", "b", 7) == 7
        assert get_attr_deep_default_simple(x_x, "a", "b", 7) == 7

        assert get_attr_deep_default_callable(a_b, "a", "b", int) == 1
        assert get_attr_deep_default_callable(a_x, "a", "b", int) == 0
        assert get_attr_deep_default_callable(x_x, "a", "b", int) == 0

    def test_cext_exact_dict_fast_path_edge_cases():
        from collections import defaultdict

        # Exact dict hits, misses, terminal None vs intermediate None
        nested = {"a": {"b": None}, "n": None}
        assert get_item_deep_default_simple(nested, "a", "b", "D") is None
        assert get_item_deep_default_simple(nested, "a", "missing", "D") == "D"
        assert get_item_deep_default_simple(nested, "n", "b", "D") == "D"
        assert get_item_deep_default_simple(nested, "missing", "b", "D") == "D"
        assert get_item_deep_default_simple({}, "a", "D") == "D"

        # Dict subclasses must stay on PyObject_GetItem (__missing__/__getitem__)
        dd = defaultdict(lambda: 42)
        assert get_item_deep_default_simple(dd, "k", -1) == 42
        assert dd["k"] == 42

        class MissingDict(dict):
            def __missing__(self, key):
                return f"missing:{key}"

        class CustomGetItemDict(dict):
            def __getitem__(self, key):
                return f"custom:{key}"

        assert (
            get_item_deep_default_simple(MissingDict(), "x", -1) == "missing:x"
        )
        assert (
            get_item_deep_default_callable(MissingDict(), "x", lambda: -1)
            == "missing:x"
        )
        assert (
            get_item_deep_default_simple(CustomGetItemDict(), "x", -1)
            == "custom:x"
        )

        # Unhashable keys -> default
        for unhashable in ([], {}):
            assert (
                get_item_deep_default_simple({"a": 1}, unhashable, "D") == "D"
            )
            assert (
                get_item_deep_default_callable(
                    {"a": 1}, unhashable, lambda: "D"
                )
                == "D"
            )

        # Exceptions raised inside __hash__ / __eq__
        for exc_cls in (KeyError, IndexError, TypeError):

            class HashRaises:
                def __hash__(self, exc=exc_cls):
                    raise exc("boom")

            class EqRaises:
                def __hash__(self):
                    return hash("a")

                def __eq__(self, other, exc=exc_cls):
                    raise exc("boom")

            assert (
                get_item_deep_default_simple({"a": 1}, HashRaises(), "D")
                == "D"
            )
            assert (
                get_item_deep_default_callable(
                    {"a": 1}, HashRaises(), lambda: "D"
                )
                == "D"
            )
            assert (
                get_item_deep_default_simple({"a": 1}, EqRaises(), "D") == "D"
            )
            assert (
                get_item_deep_default_callable(
                    {"a": 1}, EqRaises(), lambda: "D"
                )
                == "D"
            )

        for exc_cls in (ValueError, RuntimeError):

            class HashPropagates:
                def __hash__(self, exc=exc_cls):
                    raise exc("propagate")

            class EqPropagates:
                def __hash__(self):
                    return hash("a")

                def __eq__(self, other, exc=exc_cls):
                    raise exc("propagate")

            with pytest.raises(exc_cls, match="propagate"):
                get_item_deep_default_simple({"a": 1}, HashPropagates(), "D")
            with pytest.raises(exc_cls, match="propagate"):
                get_item_deep_default_callable(
                    {"a": 1}, HashPropagates(), lambda: "D"
                )
            with pytest.raises(exc_cls, match="propagate"):
                get_item_deep_default_simple({"a": 1}, EqPropagates(), "D")
            with pytest.raises(exc_cls, match="propagate"):
                get_item_deep_default_callable(
                    {"a": 1}, EqPropagates(), lambda: "D"
                )

        # Mutating dict inside __eq__ must not crash
        target = {"a": 1}

        class MutatingKey:
            def __hash__(self):
                return hash("a")

            def __eq__(self, other):
                target.clear()
                return False

        assert get_item_deep_default_simple(target, MutatingKey(), "D") == "D"

        # Reference lifetime: intermediate dict only owner of returned value
        import gc
        import weakref

        class Payload:
            pass

        class EphemeralContainer:
            def __getitem__(self, key):
                return {"inner": Payload()}

        for getter, default in (
            (get_item_deep_default_simple, None),
            (get_item_deep_default_callable, lambda: None),
        ):
            res = getter(EphemeralContainer(), "step1", "inner", default)
            assert isinstance(res, Payload)
            ref = weakref.ref(res)
            gc.collect()
            assert ref() is res
            del res
            gc.collect()
            assert ref() is None

        # Callable default: 0 calls on hit, 1 call on miss; errors propagate
        calls = 0

        def factory():
            nonlocal calls
            calls += 1
            return "default_val"

        assert get_item_deep_default_callable({"a": 1}, "a", factory) == 1
        assert calls == 0
        assert (
            get_item_deep_default_callable({"a": 1}, "b", factory)
            == "default_val"
        )
        assert calls == 1

        def failing_factory():
            raise RuntimeError("factory failed")

        with pytest.raises(RuntimeError, match="factory failed"):
            get_item_deep_default_callable({"a": 1}, "b", failing_factory)

        # Argument count validation
        with pytest.raises(ValueError):
            get_item_deep_default_simple({}, "a")
        with pytest.raises(ValueError):
            get_item_deep_default_callable({}, "a")


@pytest.mark.parametrize("use_cext", [True, False])
def test_attr_default_on_intermediate_none_parity(monkeypatch, use_cext):
    # both paths follow getattr semantics: None has real attributes
    if use_cext:
        if get_attr_deep_default_simple is None:
            pytest.skip("C extension is not available")
    else:
        monkeypatch.setattr(GetAttr, "getter_default_simple", None)
        monkeypatch.setattr(GetAttr, "getter_default_callable", None)
    obj = Obj("n", None)
    assert c.attr("n", "__class__", default="DEFAULT").execute(obj) is type(
        None
    )
    assert c.attr("n", "__class__", default=c.input_arg("d")).execute(
        obj, d=0
    ) is type(None)
    assert c.attr("n", "missing", default="DEFAULT").execute(obj) == "DEFAULT"
    assert (
        c.attr("n", "missing", default=c.input_arg("d")).execute(obj, d=-1)
        == -1
    )
    # callable getter path
    assert c.attr("n", "__class__", default=c.naive(int).call()).execute(
        obj
    ) is type(None)
    assert (
        c.attr("n", "missing", default=c.naive(int).call()).execute(obj) == 0
    )
