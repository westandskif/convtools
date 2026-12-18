"""Cumulative conversions."""

from typing import Any, Optional
from uuid import uuid4

from ._base import (
    BaseConversion,
    ConversionException,
    EscapedString,
    If,
    LabelConversion,
    LazyEscapedString,
    NaiveConversion,
    Namespace,
    PipeConversion,
)


def _check_not_in_reducer(ctx):
    # Design decision: c.cumulative and c.cumulative_reset track running state
    # in a single _labels slot across evaluations, which conflicts with
    # per-group state and repeated non-piped reducer operand evaluation.
    # Pre-compute cumulative values before aggregating via
    # c.iter(...).pipe(c.aggregate(...)).
    if any(
        manager.scope_label_writes is not None
        for manager in ctx.get("current_reduce_manager", ())
    ):
        raise ConversionException(
            "c.cumulative and c.cumulative_reset cannot be used inside "
            "reducers; pre-compute with c.iter(...).pipe(c.aggregate(...))"
        )


class CumulativeReset(BaseConversion):
    """Reset cumulative value to its initial state.

    >>> assert (
    >>>     c.iter(
    >>>         c.cumulative_reset("abc")
    >>>         .iter(c.cumulative(c.this, c.this + c.PREV, label_name="abc"))
    >>>         .as_type(list)
    >>>     )
    >>>     .as_type(list)
    >>>     .execute([[0, 1, 2], [3, 4]])
    >>> ) == [[0, 1, 3], [3, 7]]
    """

    def __init__(self, parent: "Any", label_name: str):
        super().__init__()
        self.label_name = label_name
        self.parent = self.ensure_conversion(parent)
        self.contents |= BaseConversion.ContentTypes.NEW_LABEL

    def gen_code_and_update_ctx(self, code_input, ctx):
        _check_not_in_reducer(ctx)
        return (
            f"(_labels.pop({repr(self.label_name)}, None), "
            f"{self.parent.gen_code_and_update_ctx(code_input, ctx)})[1]"
        )


class Cumulative(BaseConversion):
    """Calculate cumulative values within iterables.

    Example:
    >>> assert (
    >>>     c.iter(c.cumulative(c.this, c.this + c.PREV))
    >>>     .as_type(list)
    >>>     .execute([0, 1, 2, 3, 4])
    >>> ) == [0, 1, 3, 6, 10]
    """

    PREV = LazyEscapedString("prev_value")

    def __init__(
        self,
        parent: "Any",
        prepare_first: "Any",
        reduce_two: "Any",
        label_name: "Optional[str]" = None,
    ):
        """Initialize cumulative conversion.

        Args:
          parent: conversion which is used as an input
          prepare_first: conversion to apply to the first element
          reduce_two: conversion to reduce two values to one
          label_name: custom name of cumulative to be used. It is needed when
            `c.cumulative_reset(label_name)`
        """
        super().__init__()
        self.label_name = label_name or uuid4().hex

        self.parent = self.ensure_conversion(parent)

        label_conversion = LabelConversion(self.label_name)

        self.prepare_first = self.ensure_conversion(prepare_first)
        self.reduce_two = self.ensure_conversion(
            Namespace(
                reduce_two,
                name_to_code={
                    self.PREV.name: label_conversion.gen_code_and_update_ctx(
                        None, label_conversion._init_ctx()
                    )
                },
            )
        )
        self.contents |= BaseConversion.ContentTypes.NEW_LABEL

    def gen_code_and_update_ctx(self, code_input, ctx):
        _check_not_in_reducer(ctx)
        return PipeConversion(
            self.parent,
            If(
                NaiveConversion(self.label_name).in_(
                    EscapedString(LabelConversion.labels_code_name)
                ),
                self.reduce_two,
                self.prepare_first,
            ),
            label_output=self.label_name,
        ).gen_code_and_update_ctx(code_input, ctx)
