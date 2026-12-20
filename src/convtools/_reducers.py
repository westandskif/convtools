"""Built-in reducers and the Reduce primitive."""

import ast
import warnings
from collections import deque
from decimal import Decimal
from fractions import Fraction
from math import ceil, fsum, isfinite
from operator import is_, itemgetter
from typing import (
    TYPE_CHECKING,
    Any,
    Callable,
    ClassVar,
    Dict,
    Optional,
    Tuple,
    Union,
    cast,
)

from ._base import (
    BaseConversion,
    CallFunc,
    ConversionException,
    EscapedString,
    GetItem,
    If,
    InlineExpr,
    List_,
    NaiveConversion,
    This,
    Tuple_,
    _None,
    _none,
    ensure_conversion,
)
from ._utils import Code

if TYPE_CHECKING:
    from ._aggregations import ReduceManager


_ITEMGETTER_1 = itemgetter(1)


def _has_runtime_name(code: str) -> bool:
    """Return True when ``code`` has a runtime Name CPython won't fold."""
    try:
        tree = ast.parse(code, mode="eval")
    except RecursionError:
        return False
    return any(
        isinstance(node, ast.Name) and node.id != "__debug__"
        for node in ast.walk(tree)
    )


def _none_check_code(
    expr: BaseConversion, expr_code: str, ctx, negated: bool
) -> Optional[str]:
    """Return a warning-free ``is [not] None`` condition, or None if always True.

    Design decision: emit native ``is None`` / ``is not None`` whenever the
    expression AST has a runtime ``ast.Name`` (excluding ``__debug__``, which
    CPython folds to a constant) so Python 3.8+ never emits ``SyntaxWarning``
    on literal identity checks. Fold ``NaiveConversion`` at compile time, and
    lazily fall back to ``operator.is_`` only for other name-free constants.
    """
    if isinstance(expr, NaiveConversion):
        is_none = expr.value is None
        if negated:
            return "False" if is_none else None
        return "True" if is_none else "False"
    if _has_runtime_name(expr_code):
        op = "is not" if negated else "is"
        return f"({expr_code}) {op} None"
    ctx["operator_is"] = is_
    if negated:
        return f"not operator_is(({expr_code}), None)"
    return f"operator_is(({expr_code}), None)"


class BaseReducer(BaseConversion):
    """Base reduce operation to be used during the aggregation.

    A callable ``initial`` is called per group and must return a new object
    each time (like ``defaultdict``'s factory); the reducer may then
    accumulate in place.
    """

    default: Union[_None, BaseConversion] = _none
    initial: Union[_None, BaseConversion] = _none
    internals_are_public: bool
    where: Union[_None, BaseConversion]

    self_content_type = (
        (
            BaseConversion.self_content_type
            & ~BaseConversion.ContentTypes.FUNCTION_OF_INPUT
        )
        | BaseConversion.ContentTypes.REDUCER
        | BaseConversion.ContentTypes.NONE_USAGE
    )

    def __init__(self, *expressions, initial=_none, default=_none, where=None):
        super().__init__()
        self.expressions = tuple(
            self.ensure_conversion(expression) for expression in expressions
        )
        self.default, self.initial = self.prepare_default_n_initial(
            default, initial
        )
        self.check_expressions()
        self.where = (
            _none
            if (where is None or where is _none)
            else self.ensure_conversion(where)
        )

    def check_expressions(self):
        if not self.internals_are_public and not isinstance(
            self.initial, _None
        ):
            warnings.warn(
                "2.0 will raise ValueError if initial is "
                f"passed to {self.__class__.__name__}",
                DeprecationWarning,
                stacklevel=1,
            )

    def prepare_default_n_initial(self, default, initial):
        initial_from_caller = initial is not _none
        if not initial_from_caller:
            initial = self.initial

        if initial is not _none:
            initial = self.ensure_conversion(initial)
            # Only auto-call naive Python callables (e.g. list, lambda: 0);
            # calling a bound InlineExpr (e.g. c.this % 3) would be wrong.
            if isinstance(initial, NaiveConversion) and callable(
                initial.value
            ):
                initial = initial.call()

            # a caller-passed initial (or a class initial with no class
            # default) that ignores the input is the empty-input result
            if (
                default is _none
                and (initial_from_caller or self.default is _none)
                and initial.ignores_input()
            ):
                default = initial

        if default is _none:
            default = self.default
        if default is _none:
            raise ValueError("default is not provided")

        default = self.ensure_conversion(default)
        if isinstance(default, NaiveConversion) and callable(default.value):
            default = default.call()

        return default, initial

    def get_option(self, name, ctx, default=_none):
        if default is _none:
            option_value = getattr(self, name)
        else:
            option_value = getattr(self, name, default)
        if callable(option_value):
            return option_value(ctx)
        return option_value

    @staticmethod
    def _get_reduce_manager(ctx) -> "ReduceManager":
        managers = ctx.get("current_reduce_manager")
        if not managers or not managers[-1].accepts_reducers:
            raise ConversionException(
                "reducers are only allowed inside aggregate/group_by "
                "reducer expressions"
            )
        return managers[-1]

    def _compile_default(
        self,
        code_input: str,
        reduce_manager: "ReduceManager",
        ctx,
    ) -> str:
        # Design decision: whatever is piped becomes the input for everything
        # piped to, including reducer default= (both post-loop code_input and
        # active per-row loop_input for reducer-containing defaults like
        # Average).
        default_conv = cast(BaseConversion, self.default)
        with reduce_manager.reducer_arg_scope():
            return default_conv.gen_code_and_update_ctx(code_input, ctx)

    def _gen_result_code(self, new_code_input, default_code, ctx) -> str:
        post_conversion = self.get_option("post_conversion", ctx, None)
        return If(
            This.is_(EscapedString("_none")),
            EscapedString(default_code),
            (This if post_conversion is None else post_conversion),
        ).gen_code_and_update_ctx(new_code_input, ctx)

    def _render_first_lines(self, args, ctx):
        first_lines = self.get_option("prepare_first_lines", ctx)
        if not first_lines:
            raise ConversionException(
                f"{type(self).__name__} defines no first-row init lines "
                "(prepare_first_lines)"
            )
        return tuple(line % args for line in first_lines)

    def _render_reduce_lines(self, args, ctx):
        return tuple(
            line % args for line in self.get_option("reduce_lines", ctx)
        )

    bind_operands: Tuple[bool, ...] = ()

    _BIND_OVERRIDE_ATTRS = (
        "prepare_first_lines",
        "reduce_lines",
        "_render_first_lines",
        "_render_reduce_lines",
    )

    _DIRECT_INIT_OVERRIDE_ATTRS = (
        "prepare_first_lines",
        "reduce_lines",
        "_render_first_lines",
        "_render_reduce_lines",
        "post_conversion",
    )

    def _effective_bind_operands(
        self, uses_public_initial: bool
    ) -> Tuple[bool, ...]:
        if uses_public_initial or not self.bind_operands:
            return ()
        if any(attr in vars(self) for attr in self._BIND_OVERRIDE_ATTRS):
            return ()
        # Skip inherited bind_operands if a subclass overrides first/reduce
        # rendering without re-declaring bind_operands itself.
        for cls in type(self).__mro__:
            if "bind_operands" in cls.__dict__:
                return self.bind_operands
            if any(attr in cls.__dict__ for attr in self._BIND_OVERRIDE_ATTRS):
                return ()
        return ()  # pragma: no cover

    def _direct_init_code(self, manager: "ReduceManager") -> Optional[str]:
        return None

    def _gen_direct_result_code(
        self, slot: str, code_input: str, manager: "ReduceManager", ctx
    ) -> str:
        raise NotImplementedError

    def gen_code_and_update_ctx(self, code_input, ctx) -> str:
        manager = self._get_reduce_manager(ctx)
        row = manager.loop_input
        not_none = self.get_option("works_with_not_none_only", ctx)
        init_code = (
            None
            if any(
                attr in vars(self) for attr in self._DIRECT_INIT_OVERRIDE_ATTRS
            )
            else self._direct_init_code(manager)
        )
        uses_public_initial = self.internals_are_public and not isinstance(
            self.initial, _None
        )
        raw_reduce = (
            None
            if (
                "_render_reduce_lines" in vars(self)
                or type(self)._render_reduce_lines
                is not BaseReducer._render_reduce_lines
            )
            else tuple(self.get_option("reduce_lines", ctx))
        )
        is_init_only = (
            init_code is None
            and not uses_public_initial
            and raw_reduce is not None
            and not raw_reduce
        )
        slot = manager.next_slot(
            init_code if init_code is not None else "_none"
        )
        code = Code()
        args = {"result": slot, "row": row}
        if is_init_only:
            code.add_line(f"if {slot} is _none:", 1)
        if not isinstance(self.where, _None):
            with manager.reducer_arg_scope():
                where = self.where.gen_code_and_update_ctx(row, ctx)
            code.add_line(f"if {where}:", 1)

        # Design decision: built-in reducers explicitly declare eagerly
        # multi-used operands via `bind_operands` (never when `initial=` runs
        # first or when a subclass/instance overrides first/reduce lines),
        # binding non-trivial expressions once per row inside guards.
        # `not_none` operands bind before their `is not None` check; remaining
        # operands bind only after all `not_none` guards pass, preserving
        # short-circuiting and lazy First/FirstN/DictFirst/DictFirstN semantics.
        bind_flags = self._effective_bind_operands(uses_public_initial)
        not_none_indices = []
        other_indices = []
        for i in range(len(self.expressions)):
            if i < len(not_none) and not_none[i]:
                not_none_indices.append(i)
            else:
                other_indices.append(i)

        for indices, check_not_none in (
            (not_none_indices, True),
            (other_indices, False),
        ):
            for i in indices:
                expression = self.expressions[i]
                with manager.reducer_arg_scope():
                    value = expression.gen_code_and_update_ctx(row, ctx)
                if (
                    i < len(bind_flags)
                    and bind_flags[i]
                    and not isinstance(expression, NaiveConversion)
                    and not value.isidentifier()
                ):
                    v_name = self.gen_random_name("v", ctx)
                    code.add_line(f"{v_name} = {value}", 0)
                    args[f"value{i}"] = v_name
                    if check_not_none:
                        code.add_line(f"if {v_name} is not None:", 1)
                else:
                    args[f"value{i}"] = value
                    if check_not_none:
                        check = _none_check_code(
                            expression, value, ctx, negated=True
                        )
                        if check is not None:
                            code.add_line(f"if {check}:", 1)

        if is_init_only:
            for line in self._render_first_lines(args, ctx):
                code.add_line(line, 0)
        else:
            reduce_lines = (
                tuple(line % args for line in raw_reduce)
                if raw_reduce is not None
                else self._render_reduce_lines(args, ctx)
            )
            if init_code is not None:
                for line in reduce_lines:
                    code.add_line(line, 0)
            elif uses_public_initial:
                code.add_line(f"if {slot} is _none:", 1)
                with manager.reducer_arg_scope():
                    initial = cast(
                        BaseConversion, self.initial
                    ).gen_code_and_update_ctx(row, ctx)
                code.add_line(f"{slot} = {initial}", -1)
                for line in reduce_lines:
                    code.add_line(line, 0)
            else:
                first_lines = self._render_first_lines(args, ctx)
                if first_lines == reduce_lines:
                    for line in reduce_lines:
                        code.add_line(line, 0)
                else:
                    code.add_line(f"if {slot} is _none:", 1)
                    for line in first_lines:
                        code.add_line(line, 0)
                    code.incr_indent_level(-1)
                    if reduce_lines:
                        code.add_line("else:", 1)
                        for line in reduce_lines:
                            code.add_line(line, 0)
        manager.emit_reducer_code(code, init_only=is_init_only)

        if init_code is not None:
            return self._gen_direct_result_code(slot, code_input, manager, ctx)
        default_code = self._compile_default(code_input, manager, ctx)
        return self._gen_result_code(slot, default_code, ctx)


class OptionalExpressionReducer(BaseReducer):
    def check_expressions(self):
        super().check_expressions()
        if len(self.expressions) > 1:
            warnings.warn(
                "2.0 will raise TypeError if more than 1 expression is "
                f"passed to {self.__class__.__name__}",
                DeprecationWarning,
                stacklevel=1,
            )


class SingleExpressionReducer(BaseReducer):
    def check_expressions(self):
        super().check_expressions()
        expressions_len = len(self.expressions)
        if expressions_len < 1:
            raise ValueError("expected one expression")

        if expressions_len > 1:
            warnings.warn(
                "2.0 will raise TypeError if more than 1 expression is "
                f"passed to {self.__class__.__name__}",
                DeprecationWarning,
                stacklevel=1,
            )


class BaseDictReducer(BaseReducer):
    """Base reducer of two expressions.

    This reducer accepts 2 expressions:

    - the first one is used to calculate keys of the resulting dict
    - the second one is used to calculate values to be reduced and put as the
      final value, under the certain key.

    Effectively dict reducers allow for double grouping: the first one on the
    top level, the second one on DictReducer level.
    """

    def check_expressions(self):
        super().check_expressions()
        expressions_len = len(self.expressions)
        if expressions_len == 2:
            return

        if expressions_len == 1:
            expr = self.expressions[0]
            if (
                isinstance(expr, (Tuple_, List_))
                and expr.conversions is not None
                and len(expr.conversions) == 2
            ):
                self.expressions = tuple(expr.conversions)
                return
        raise ValueError("invalid dict reducer input: two values expected")


class SumReducer(SingleExpressionReducer):
    """Take a sum, None is considered as 0."""

    # Design decision: always accumulate with `+` (never in-place `+=`, even
    # with callable `initial=list`), accepting O(n^2) list concatenation rather
    # than mutating factory-returned accumulators or tracking ownership.
    default = NaiveConversion(0)
    internals_are_public = True
    works_with_not_none_only = (False,)
    prepare_first_lines = ("%(result)s = %(value0)s or 0",)
    reduce_lines = ("%(result)s = %(result)s + (%(value0)s or 0)",)


class SumOrNoneReducer(SingleExpressionReducer):
    """Take a sum. If at least one None is met, the result is None."""

    default = NaiveConversion(None)
    internals_are_public = True
    works_with_not_none_only = (False,)
    bind_operands = (True,)
    prepare_first_lines = ("%(result)s = %(value0)s",)
    reduce_lines: Any = None

    def _render_reduce_lines(self, args, ctx):
        if self.reduce_lines is not None:
            return super()._render_reduce_lines(args, ctx)
        result = args["result"]
        value = args["value0"]
        check = _none_check_code(
            self.expressions[0], value, ctx, negated=False
        )
        return (
            f"if {check}:",
            f"    {result} = None",
            f"elif {result} is not None:",
            f"    {result} = {result} + {value}",
        )


class _ComparisonReducer(SingleExpressionReducer):
    """Base class for reducers that compare values (Max/Min)."""

    comparison_op: str  # "<" for Max, ">" for Min

    default = NaiveConversion(None)
    internals_are_public = True
    works_with_not_none_only = (True,)
    bind_operands = (True,)
    prepare_first_lines = ("%(result)s = %(value0)s",)

    @property
    def reduce_lines(self):
        return (
            f"if %(result)s {self.comparison_op} %(value0)s:",
            "    %(result)s = %(value0)s",
        )


class MaxReducer(_ComparisonReducer):
    """Find maximum value, skips None."""

    comparison_op = "<"


class MinReducer(_ComparisonReducer):
    """Find minimum value, skips None."""

    comparison_op = ">"


class CountReducer(OptionalExpressionReducer):
    """Counts objects.

    It accepts either zero or one expression as an argument:
      - if zero expressions passed: counts number of rows
      - one expression: counts not None values of the evaluated expression
    """

    default = NaiveConversion(0)
    internals_are_public = True
    prepare_first_lines = ("%(result)s = 1",)
    reduce_lines = ("%(result)s += 1",)

    works_with_not_none_only = (True,)

    # Design decision: ordinary Count always holds a library-created exact int
    # starting at 0 (immutable, safe in grouped defaultdict([...].copy) and
    # matching CountReducer.default), so we skip the per-row `is _none` branch
    # and return the slot directly post-loop. Identity-checking `self.default`
    # preserves custom/typed defaults (e.g. False, 0.0, None), while exact-type
    # and `vars(self)` checks protect subclasses and instance overrides.
    def _direct_init_code(self, manager: "ReduceManager") -> Optional[str]:
        if (
            type(self) is CountReducer
            and self.initial is _none
            and self.default is CountReducer.default
        ):
            return "0"
        return None

    def _gen_direct_result_code(
        self, slot: str, code_input: str, manager: "ReduceManager", ctx
    ) -> str:
        return slot


class CountDistinctReducer(SingleExpressionReducer):
    default = NaiveConversion(0)
    internals_are_public = False
    works_with_not_none_only = (True,)
    bind_operands = (True,)
    prepare_first_lines = ("%(result)s = {%(value0)s}",)
    reduce_lines = ("%(result)s.add(%(value0)s)",)
    post_conversion = CallFunc(len, This)


class FirstReducer(SingleExpressionReducer):
    default = NaiveConversion(None)
    internals_are_public = False
    works_with_not_none_only = (False,)
    prepare_first_lines = ("%(result)s = %(value0)s",)
    reduce_lines = ()


class LastReducer(SingleExpressionReducer):
    default = NaiveConversion(None)
    internals_are_public = False
    works_with_not_none_only = (False,)
    prepare_first_lines = ("%(result)s = %(value0)s",)
    reduce_lines = ("%(result)s = %(value0)s",)


class FirstNReducer(SingleExpressionReducer):
    """Return the first N values."""

    default = NaiveConversion(None)
    internals_are_public = False
    works_with_not_none_only = (False,)

    def __init__(self, n: int, expr, *args, **kwargs):
        if not isinstance(n, int):
            raise TypeError("n must be an integer")
        if n < 1:
            raise ValueError("n must be a positive integer")
        self.n = n
        super().__init__(expr, *args, **kwargs)

    def prepare_first_lines(self, _):
        return ("%(result)s = [%(value0)s]",)

    def reduce_lines(self, _):
        return (
            f"if len(%(result)s) < {self.n}: %(result)s.append(%(value0)s)",
        )


class LastNReducer(SingleExpressionReducer):
    """Return the last N values."""

    default = NaiveConversion(None)
    internals_are_public = False
    works_with_not_none_only = (False,)

    def __init__(self, n: int, expr, *args, **kwargs):
        if not isinstance(n, int):
            raise TypeError("n must be an integer")
        if n < 1:
            raise ValueError("n must be a positive integer")
        self.n = n
        super().__init__(expr, *args, **kwargs)

    def prepare_first_lines(self, ctx):
        ctx["__deque__"] = deque
        return (f"%(result)s = __deque__([%(value0)s], maxlen={self.n})",)

    def reduce_lines(self, _):
        return ("%(result)s.append(%(value0)s)",)

    post_conversion = This.as_type(list)


class _RowComparisonReducer(SingleExpressionReducer):
    """Base class for reducers returning a row with an extreme key."""

    self_content_type = (
        BaseReducer.self_content_type
        | BaseConversion.ContentTypes.FUNCTION_OF_INPUT
    )

    comparison_op: str  # "<" for MaxRow, ">" for MinRow

    default = NaiveConversion(None)
    internals_are_public = False
    post_conversion = GetItem(1)

    works_with_not_none_only = (True,)
    bind_operands = (True,)
    prepare_first_lines = ("%(result)s = (%(value0)s, %(row)s)",)

    @property
    def reduce_lines(self):
        return (
            f"if %(result)s[0] {self.comparison_op} %(value0)s:",
            "    %(result)s = (%(value0)s, %(row)s)",
        )


class MaxRowReducer(_RowComparisonReducer):
    """Return a row with a max value of an argument."""

    comparison_op = "<"


class MinRowReducer(_RowComparisonReducer):
    """Return a row with a min value of an argument."""

    comparison_op = ">"


class ArrayReducer(SingleExpressionReducer):
    """Collect values into an array."""

    default = NaiveConversion(None)
    internals_are_public = True
    works_with_not_none_only = (False,)
    prepare_first_lines = ("%(result)s = [%(value0)s]",)
    reduce_lines = ("%(result)s.append(%(value0)s)",)

    # Design decision: strictly ungrouped ordinary Array pre-allocates `[]`
    # (never in grouped mode, where list.copy() would alias the list across
    # groups) and checks truthiness post-loop (exact bijection with `_none`,
    # keeping single-__iter__ semantics on Python 3.13+ vs ListComp). CPython's
    # `[].append(x)` capacity over-allocation vs `[x]` is not a contract.
    def _direct_init_code(self, manager: "ReduceManager") -> Optional[str]:
        if (
            not manager.grouped
            and type(self) is ArrayReducer
            and self.initial is _none
            and len(self.expressions) == 1
        ):
            return "[]"
        return None

    def _gen_direct_result_code(
        self, slot: str, code_input: str, manager: "ReduceManager", ctx
    ) -> str:
        default_code = self._compile_default(code_input, manager, ctx)
        return f"({slot} if {slot} else ({default_code}))"


def _safe_sqrt(x):
    """Square root that works with float, Decimal, and None."""
    if x is None:
        return None
    if isinstance(x, Decimal):
        return x.sqrt()
    return x**0.5


def _interpolate(left, right, fraction):
    """Interpolate between neighbours (numpy semantics for float inputs).

    ``left * (1 - f) + right * f`` cannot overflow on opposite-sign finite
    endpoints and yields the infinite endpoint when only one is infinite
    (``-inf`` / ``+inf`` gives ``nan``, as numpy does).
    """
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return left * (1 - fraction) + right * fraction
    if isinstance(left, Decimal) or isinstance(right, Decimal):
        fraction = Decimal(str(fraction))
    # datetime / date and other orderable types with `-` and `+`
    return left + (right - left) * fraction


# Design decision: Variance, StdDev, Covariance, and Correlation collect
# non-None values into lists (O(N) memory per group, matching Median /
# Percentile, for C-level list.append loops and permutation invariance on
# int/Fraction/float and within active precision on Decimal) and center each
# series independently in its own native Python numeric domain: exact
# `x * n - sum(xs)` for pure int, active `decimal.getcontext()` 2-pass for
# Decimal, Fraction for Fraction, and math.fsum float64 when float is mixed
# with int/Fraction (no Decimal-to-Fraction coercion or int > 2**53
# float-to-Fraction promotion; Python's operators handle cross-column
# promotion and TypeErrors).


def _float_scale(ds):
    scale = 0
    for d in ds:
        if not isinstance(d, (int, Fraction)) and not isfinite(d):
            return d
        scale = max(scale, abs(d))
    return scale


def _center_series(xs):
    n = len(xs)
    all_int = True
    all_rat = True
    has_decimal = False
    for x in xs:
        t = type(x)
        if t is int:
            continue
        if t is float:
            all_int = False
            all_rat = False
        elif isinstance(x, int):
            continue
        elif isinstance(x, Decimal):
            has_decimal = True
            all_int = False
            all_rat = False
        elif isinstance(x, Fraction):
            all_int = False
        else:
            all_int = False
            all_rat = False
    if all_int:
        total = sum(xs)
        return [x * n - total for x in xs], n, "int"
    if has_decimal:
        x0 = xs[0]
        if (isinstance(x0, int) or x0.is_finite()) and all(
            isinstance(x, (int, Decimal)) and x == x0 for x in xs
        ):
            return [Decimal(0)] * n, 1, "decimal"
        mean = sum(xs, Decimal(0)) / n
        return [x - mean for x in xs], 1, "decimal"
    if all_rat:
        mean = sum(xs, Fraction(0)) / n
        return [x - mean for x in xs], 1, "fraction"
    try:
        mean = fsum(xs) / n
    except ValueError:
        mean = float("nan")
    except OverflowError:
        scale = _float_scale(xs)
        mean = (
            (fsum(x / scale for x in xs) / n) * float(scale)
            if isinstance(scale, (int, Fraction)) or isfinite(scale)
            else scale
        )
    return [x - mean for x in xs], 1, "float"


def _as_decimal_series(ds, q, kind):
    if kind == "decimal":
        return ds
    dq = Decimal(q)
    return [d / dq for d in ds]


def _norm_decimal(ds):
    if all(d.is_finite() for d in ds):
        s = max(abs(d) for d in ds)
        return [d / s for d in ds] if s else None
    return ds


def _decimal_dot(dxs, dys, n):
    is_self = dxs is dys
    total = sum(
        (
            (d * d for d in dxs)
            if is_self
            else (dx * dy for dx, dy in zip(dxs, dys))
        ),
        Decimal(0),
    )
    if total.is_finite():
        sx = sum(dxs, Decimal(0))
        sy = sx if is_self else sum(dys, Decimal(0))
        if sx and sy:
            total -= (sx * sy) / n
            if is_self and total < 0:  # pragma: no cover
                return Decimal(0)
    return total


def _corrected_dot(dxs, dys, n):
    # Chan-Golub-LeVeque corrected two-pass dot product: cancels mean-rounding
    # bias (e.g. [1e15, 1e15 + 0.125]) without distorting opposite-sign
    # outliers. Callers only pass bounded finite series (<= 1e150 or [-1, 1]).
    is_self = dxs is dys
    total = fsum(
        (d * d for d in dxs)
        if is_self
        else (dx * dy for dx, dy in zip(dxs, dys))
    )
    sx = fsum(dxs)
    sy = sx if is_self else fsum(dys)
    if sx and sy:
        total -= (sx * sy) / n
        if is_self and total < 0.0:  # pragma: no cover
            return 0.0
    return total


def _unit_float(xs, dxs, qx):
    sx = _float_scale(dxs)
    if not isinstance(sx, (int, Fraction)) and not isfinite(sx):
        raw = _float_scale(xs)
        if not isinstance(raw, (int, Fraction)) and not isfinite(raw):
            return None, sx
        um = fsum(x / raw for x in xs) / len(xs)
        dxs = [float(x / raw) - um for x in xs]
        sx = _float_scale(dxs)
        return [d / sx for d in dxs], Fraction(sx) * Fraction(raw)
    if sx == 0:
        return dxs, Fraction(0)
    return [float(d / sx) for d in dxs], Fraction(sx) / qx


def _cov(xs, ys, ddof):
    n = len(xs)
    if n <= ddof:
        return None
    is_self = xs is ys
    if n == 1:
        x0 = xs[0]
        if isinstance(x0, Decimal):
            return Decimal(0)
        if isinstance(x0, Fraction):
            return Fraction(0)
        return 0.0
    dxs, qx, kx = _center_series(xs)
    dys, qy, ky = (dxs, qx, kx) if is_self else _center_series(ys)
    denom = n - ddof
    if kx == "decimal" or ky == "decimal":
        dxs = _as_decimal_series(dxs, qx, kx)
        dys = dxs if is_self else _as_decimal_series(dys, qy, ky)
        return _decimal_dot(dxs, dys, n) / denom
    if kx != "float" and ky != "float":
        prods = (
            (d * d for d in dxs)
            if is_self
            else (dx * dy for dx, dy in zip(dxs, dys))
        )
        return sum(prods) / (qx * qy * denom)
    sx = _float_scale(dxs)
    if is_self and sx == 0:
        return 0.0
    sy = sx if is_self else _float_scale(dys)
    try:
        in_range = (
            1e-150 <= float(sx) / qx <= 1e150
            and 1e-150 <= float(sy) / qy <= 1e150
        )
    except OverflowError:
        in_range = False
    if in_range:
        if kx != "float":
            dxs = [float(d / qx) for d in dxs]
        if ky != "float":
            dys = [float(d / qy) for d in dys]
        return _corrected_dot(dxs, dys, n) / denom
    ux, fsx = _unit_float(xs, dxs, qx)
    uy, fsy = (ux, fsx) if is_self else _unit_float(ys, dys, qy)
    if ux is None or uy is None:
        return float("nan")
    dot = _corrected_dot(ux, uy, n) / denom
    if not dot:
        return 0.0
    try:
        return float(Fraction(dot) * fsx * fsy)
    except OverflowError:
        return float("inf") if dot > 0 else float("-inf")


def _sample_variance(xs):
    return _cov(xs, xs, 1)


def _population_variance(xs):
    return _cov(xs, xs, 0)


def _sample_covariance(pair):
    return _cov(pair[0], pair[1], 1)


def _pearson_correlation(pair):
    xs, ys = pair
    n = len(xs)
    if n < 2:
        return None
    dxs, qx, kx = _center_series(xs)
    dys, qy, ky = _center_series(ys)
    if kx == "decimal" or ky == "decimal":
        ndxs = _norm_decimal(_as_decimal_series(dxs, qx, kx))
        ndys = _norm_decimal(_as_decimal_series(dys, qy, ky))
        if ndxs is None or ndys is None:
            return None
        m2_x = _decimal_dot(ndxs, ndxs, n)
        m2_y = _decimal_dot(ndys, ndys, n)
        if m2_x == 0 or m2_y == 0:  # pragma: no cover
            return None
        c = _decimal_dot(ndxs, ndys, n)
        denom = m2_x if m2_x == m2_y else m2_x.sqrt() * m2_y.sqrt()
        dec_corr = c / denom
        if not dec_corr.is_nan():
            return max(Decimal(-1), min(Decimal(1), dec_corr))
        return dec_corr
    if kx != "float" and ky != "float":
        # Design decision: normalize exact scalar moments by s = max|dx|*max|dy|
        # so 1 <= (m2_x * m2_y) / s^2 <= n^2, avoiding float overflow on huge
        # ints and squaring underflow on tiny (< 1e-162) correlations without
        # ldexp.
        m2_x = sum(d * d for d in dxs)
        m2_y = sum(d * d for d in dys)
        if m2_x == 0 or m2_y == 0:
            return None
        c = sum(dx * dy for dx, dy in zip(dxs, dys))
        s = Fraction(max(abs(d) for d in dxs)) * Fraction(
            max(abs(d) for d in dys)
        )
        corr = (
            float(Fraction(c) / s)
            / float(Fraction(m2_x * m2_y) / (s * s)) ** 0.5
        )
        return max(-1.0, min(1.0, corr))
    ux, _ = _unit_float(xs, dxs, qx)
    uy, _ = _unit_float(ys, dys, qy)
    m2_x = float("nan") if ux is None else _corrected_dot(ux, ux, n)
    m2_y = float("nan") if uy is None else _corrected_dot(uy, uy, n)
    if m2_x == 0.0 or m2_y == 0.0:
        return None
    if ux is None or uy is None:
        return float("nan")
    corr = _corrected_dot(ux, uy, n) / (m2_x * m2_y) ** 0.5
    return max(-1.0, min(1.0, corr))


class ArraySortedReducer(SingleExpressionReducer):
    """Reduce values to a sorted array."""

    default = NaiveConversion(None)
    internals_are_public = False
    works_with_not_none_only = (False,)
    prepare_first_lines: Any = None

    def __init__(self, *args, key=None, reverse=False, **kwargs):
        super().__init__(*args, **kwargs)

        self.key = self.ensure_conversion(key)
        self.reverse = self.ensure_conversion(reverse)
        self._has_default_sort_args = (
            self.prepare_first_lines is None
            and isinstance(self.key, NaiveConversion)
            and self.key.value is None
            and isinstance(self.reverse, NaiveConversion)
            and self.reverse.value is False
        )

    def _render_first_lines(self, args, ctx):
        if self.prepare_first_lines is not None:
            return super()._render_first_lines(args, ctx)
        result = args["result"]
        value = args["value0"]
        if self._has_default_sort_args:
            return (f"{result} = [{value}]",)
        reduce_manager = ctx["current_reduce_manager"][-1]
        bind_value = (
            (not self.key.ignores_input() or not self.reverse.ignores_input())
            and not isinstance(self.expressions[0], NaiveConversion)
            and not value.isidentifier()
        )
        if bind_value:
            v_name = self.gen_random_name("v", ctx)
            with reduce_manager.reducer_arg_scope():
                key_code = self.key.gen_code_and_update_ctx(v_name, ctx)
            with reduce_manager.reducer_arg_scope():
                reverse_code = self.reverse.gen_code_and_update_ctx(
                    v_name, ctx
                )
            return (
                f"{v_name} = {value}",
                f"{result} = ([{v_name}], {key_code}, {reverse_code})",
            )
        with reduce_manager.reducer_arg_scope():
            key_code = self.key.gen_code_and_update_ctx(value, ctx)
        with reduce_manager.reducer_arg_scope():
            reverse_code = self.reverse.gen_code_and_update_ctx(value, ctx)
        return (f"{result} = ([{value}], {key_code}, {reverse_code})",)

    def reduce_lines(self, _):
        if self._has_default_sort_args:
            return ("%(result)s.append(%(value0)s)",)
        return ("%(result)s[0].append(%(value0)s)",)

    def post_conversion(self, ctx):  # pylint: disable=unused-argument
        if self._has_default_sort_args:
            return CallFunc(sorted, This)
        return CallFunc(
            sorted, This.item(0), key=This.item(1), reverse=This.item(2)
        )


class ArrayDistinctReducer(SingleExpressionReducer):
    default = NaiveConversion(None)
    internals_are_public = False
    works_with_not_none_only = (False,)
    prepare_first_lines = ("%(result)s = { %(value0)s: None }",)
    reduce_lines = ("%(result)s[%(value0)s] = None",)
    post_conversion = This.as_type(list)


class VarianceReducer(SingleExpressionReducer):
    """Sample variance using 2-pass compensated summation."""

    default = NaiveConversion(None)
    internals_are_public = False
    works_with_not_none_only = (True,)
    bind_operands = (True,)
    prepare_first_lines = ("%(result)s = [%(value0)s]",)
    reduce_lines = ("%(result)s.append(%(value0)s)",)
    post_conversion = CallFunc(_sample_variance, This)


class PopulationVarianceReducer(VarianceReducer):
    """Population variance using 2-pass compensated summation."""

    post_conversion = CallFunc(_population_variance, This)


# Design decision: apply _safe_sqrt in post_conversion on VarianceReducer /
# PopulationVarianceReducer subclasses (rather than .pipe(...) wrappers) so
# empty-input `default=` is returned untouched without passing through
# _safe_sqrt, while keeping `(conv, *args, **kwargs)` signature compatibility.
class StdDevReducer(VarianceReducer):
    """Sample standard deviation."""

    post_conversion = CallFunc(_safe_sqrt, VarianceReducer.post_conversion)

    def __init__(self, conv, *args, **kwargs):
        super().__init__(conv, *args, **kwargs)


class PopulationStdDevReducer(PopulationVarianceReducer):
    """Population standard deviation."""

    post_conversion = CallFunc(
        _safe_sqrt, PopulationVarianceReducer.post_conversion
    )

    def __init__(self, conv, *args, **kwargs):
        super().__init__(conv, *args, **kwargs)


class CovarianceReducer(BaseDictReducer):
    """Sample covariance using 2-pass compensated summation."""

    default = NaiveConversion(None)
    internals_are_public = False
    works_with_not_none_only = (True, True)
    bind_operands = (True, True)
    prepare_first_lines = ("%(result)s = ([%(value0)s], [%(value1)s])",)
    reduce_lines = (
        "%(result)s[0].append(%(value0)s)",
        "%(result)s[1].append(%(value1)s)",
    )
    post_conversion = CallFunc(_sample_covariance, This)


class CorrelationReducer(CovarianceReducer):
    """Pearson correlation using 2-pass compensated summation."""

    post_conversion = CallFunc(_pearson_correlation, This)


class DictReducer(BaseDictReducer):
    """Reduce two values to a dict.

    Keys: defined by the first argument.
    Values: defined by the second argument, reduced with Last.
    """

    default = NaiveConversion(None)
    internals_are_public = False
    works_with_not_none_only = (False, False)
    prepare_first_lines = ("%(result)s = { %(value0)s: %(value1)s }",)
    # Design decision: keep __setitem__(k, v) instead of result[k] = v so
    # updates evaluate key before value, matching prepare_first_lines {k: v}.
    reduce_lines = ("%(result)s.__setitem__(%(value0)s, %(value1)s)",)


lock_default_dict_conversion = InlineExpr(
    'setattr({this_}, "default_factory", None) or {this_}'
).pass_args(this_=This)


class DictArrayReducer(BaseDictReducer):
    """Reduce two values to a dict.

    Keys: defined by the first argument.
    Values: defined by the second argument, reduced with Array.
    """

    default = NaiveConversion(None)
    internals_are_public = False
    works_with_not_none_only = (False, False)
    prepare_first_lines = (
        "%(result)s = defaultdict(list)",
        "%(result)s[%(value0)s].append(%(value1)s)",
    )
    reduce_lines = ("%(result)s[%(value0)s].append(%(value1)s)",)
    post_conversion = lock_default_dict_conversion


class DictArrayDistinctReducer(BaseDictReducer):
    """Reduce two values to a dict.

    Keys: defined by the first argument
    Values: defined by the second argument, reduced with ArrayDistinct.
    """

    default = NaiveConversion(None)
    internals_are_public = False
    works_with_not_none_only = (False, False)
    prepare_first_lines = (
        "%(result)s = defaultdict(dict)",
        "%(result)s[%(value0)s][%(value1)s] = None",
    )
    reduce_lines = ("%(result)s[%(value0)s][%(value1)s] = None",)
    post_conversion = InlineExpr(
        "{{k_: list(v_) for k_, v_ in {}.items()}}"
    ).pass_args(This)


class DictSumReducer(BaseDictReducer):
    """Reduce two values to a dict.

    Keys: defined by the first argument
    Values: defined by the second argument, reduced with Sum
       * None is considered 0
    """

    default = NaiveConversion(None)
    internals_are_public = False
    works_with_not_none_only = (False, False)
    bind_operands = (True, False)
    prepare_first_lines = (
        "%(result)s = defaultdict(int, { %(value0)s: %(value1)s or 0 })",
    )
    post_conversion = lock_default_dict_conversion

    reduce_lines = (
        "%(result)s[%(value0)s] = %(result)s[%(value0)s]"
        " + (%(value1)s or 0)",
    )


class DictSumOrNoneReducer(BaseDictReducer):
    """Reduce two values to a dict.

    Keys: defined by the first argument
    Values: defined by the second argument, reduced with SumOrNone
       * if at least one None is met, the result is None
    """

    default = NaiveConversion(None)
    internals_are_public = False
    works_with_not_none_only = (False, False)
    bind_operands = (True, False)
    prepare_first_lines = (
        "%(result)s = defaultdict(int, { %(value0)s: %(value1)s })",
    )
    post_conversion = lock_default_dict_conversion
    reduce_lines: Any = None

    def _render_reduce_lines(self, args, ctx):
        if self.reduce_lines is not None:
            return super()._render_reduce_lines(args, ctx)
        result = args["result"]
        key = args["value0"]
        value = args["value1"]
        if (
            not isinstance(self.expressions[1], NaiveConversion)
            and not value.isidentifier()
        ):
            v_name = self.gen_random_name("v", ctx)
            return (
                f"if {result}[{key}] is not None:",
                f"    {v_name} = {value}",
                f"    if {v_name} is None:",
                f"        {result}[{key}] = None",
                "    else:",
                f"        {result}[{key}] = {result}[{key}] + {v_name}",
            )
        check = _none_check_code(
            self.expressions[1], value, ctx, negated=False
        )
        return (
            f"if {result}[{key}] is None or {check}:",
            f"    {result}[{key}] = None",
            "else:",
            f"    {result}[{key}] = {result}[{key}] + {value}",
        )


class _DictComparisonReducer(BaseDictReducer):
    """Base class for dict reducers that compare values (DictMax/DictMin)."""

    comparison_op: str  # ">" for DictMax, "<" for DictMin

    default = NaiveConversion(None)
    internals_are_public = False
    prepare_first_lines = ("%(result)s = { %(value0)s: %(value1)s }",)

    works_with_not_none_only = (False, True)
    bind_operands = (True, True)

    def reduce_lines(self, ctx):  # pylint: disable=unused-argument
        return (
            f"if %(value0)s not in %(result)s or %(value1)s {self.comparison_op} %(result)s[%(value0)s]:",
            "    %(result)s[%(value0)s] = %(value1)s",
        )


class DictMaxReducer(_DictComparisonReducer):
    """Reduce two values to a dict.

    Keys: defined by the first argument
    Values: defined by the second argument, reduced with Max.
    """

    comparison_op = ">"


class DictMinReducer(_DictComparisonReducer):
    """Reduce two values to a dict.

    Keys: defined by the first argument
    Values: defined by the second argument, reduced with Min.
    """

    comparison_op = "<"


class DictCountReducer(BaseDictReducer):
    """Reduce two values to a dict.

    Keys: defined by the first argument
    Values: defined by the second argument (optional), reduced with Count.
       * counts rows if no 2nd arg is passed
       * counts non None values if 2nd arg is passed
    """

    default = NaiveConversion(None)
    internals_are_public = False
    prepare_first_lines = ("%(result)s = { %(value0)s: 1 }",)
    reduce_lines = (
        "if %(value0)s not in %(result)s:",
        "    %(result)s[%(value0)s] = 1",
        "else:",
        "    %(result)s[%(value0)s] += 1",
    )

    def check_expressions(self):
        BaseReducer.check_expressions(self)
        expressions_len = len(self.expressions)
        if expressions_len == 2:
            return

        if expressions_len == 1:
            expr = self.expressions[0]
            if (
                isinstance(expr, (Tuple_, List_))
                and expr.conversions is not None
                and len(expr.conversions) == 2
            ):
                self.expressions = tuple(expr.conversions)
        else:
            raise ValueError("invalid dict reducer input: two values expected")

    works_with_not_none_only = (False, True)
    bind_operands = (True, False)


class DictCountDistinctReducer(BaseDictReducer):
    """Reduce two values to a dict.

    Keys: defined by the first argument
    Values: defined by the second argument, reduced with CountDistinct.
    """

    default = NaiveConversion(None)
    internals_are_public = False
    prepare_first_lines = ("%(result)s = { %(value0)s: { %(value1)s } }",)
    reduce_lines = (
        "if %(value0)s not in %(result)s:",
        "    %(result)s[%(value0)s] = { %(value1)s }",
        "else:",
        "    %(result)s[%(value0)s].add(%(value1)s)",
    )
    post_conversion = InlineExpr(
        "{{ k_: len(v_) for k_, v_ in {}.items() }}"
    ).pass_args(This)

    works_with_not_none_only = (False, True)
    bind_operands = (True, True)


class DictFirstReducer(BaseDictReducer):
    """Reduce two values to a dict.

    Keys: defined by the first argument
    Values: defined by the second argument, reduced with First.
    """

    default = NaiveConversion(None)
    internals_are_public = False
    works_with_not_none_only = (False, False)
    bind_operands = (True, False)
    prepare_first_lines = ("%(result)s = { %(value0)s: %(value1)s }",)
    reduce_lines = (
        "if %(value0)s not in %(result)s:",
        "    %(result)s[%(value0)s] = %(value1)s",
    )


class DictLastReducer(BaseDictReducer):
    """Reduce two values to a dict.

    Keys: defined by the first argument
    Values: defined by the second argument, reduced with Last.
    """

    default = NaiveConversion(None)
    internals_are_public = False
    works_with_not_none_only = (False, False)
    prepare_first_lines = ("%(result)s = { %(value0)s: %(value1)s }",)
    # Design decision: keep __setitem__(k, v) instead of result[k] = v so
    # updates evaluate key before value, matching prepare_first_lines {k: v}.
    reduce_lines = ("%(result)s.__setitem__(%(value0)s, %(value1)s)",)


class DictFirstNReducer(BaseDictReducer):
    """Reduce two values to a dict.

    Keys: defined by the first argument
    Values: defined by the second argument, reduced with FirstN (first N values per key).
    """

    default = NaiveConversion(None)
    internals_are_public = False
    works_with_not_none_only = (False, False)
    bind_operands = (True, False)

    def __init__(self, n: int, key_expr, value_expr, *args, **kwargs):
        if not isinstance(n, int):
            raise TypeError("n must be an integer")
        if n < 1:
            raise ValueError("n must be a positive integer")
        self.n = n
        super().__init__(key_expr, value_expr, *args, **kwargs)

    def prepare_first_lines(self, _):
        return ("%(result)s = { %(value0)s: [%(value1)s] }",)

    def reduce_lines(self, _):
        return (
            "if %(value0)s not in %(result)s:",
            "    %(result)s[%(value0)s] = [%(value1)s]",
            f"elif len(%(result)s[%(value0)s]) < {self.n}:",
            "    %(result)s[%(value0)s].append(%(value1)s)",
        )


class DictLastNReducer(BaseDictReducer):
    """Reduce two values to a dict.

    Keys: defined by the first argument
    Values: defined by the second argument, reduced with LastN (last N values per key).
    """

    default = NaiveConversion(None)
    internals_are_public = False
    works_with_not_none_only = (False, False)

    def __init__(self, n: int, key_expr, value_expr, *args, **kwargs):
        if not isinstance(n, int):
            raise TypeError("n must be an integer")
        if n < 1:
            raise ValueError("n must be a positive integer")
        self.n = n
        super().__init__(key_expr, value_expr, *args, **kwargs)

    def prepare_first_lines(self, ctx):
        ctx["__deque__"] = deque
        return (
            f"%(result)s = defaultdict(lambda: __deque__(maxlen={self.n}))",
            "%(result)s[%(value0)s].append(%(value1)s)",
        )

    def reduce_lines(self, _):
        return ("%(result)s[%(value0)s].append(%(value1)s)",)

    post_conversion = InlineExpr(
        "{{k_: list(v_) for k_, v_ in {}.items()}}"
    ).pass_args(This)


class AverageReducer(BaseReducer):
    """Average with a default weight of one.

    Design decision: when ``weight`` is omitted, accumulate ``[sum, count]``
    directly without multiplying by ``1`` (skipping weight ``None`` and
    zero-weight checks). Explicitly passing ``weight=1`` or ``weight=None``
    uses the weighted path, preserving custom ``__mul__`` and zero-weight
    semantics.
    """

    default = NaiveConversion(None)
    internals_are_public = False
    bind_operands = (True, True)

    def __init__(self, value, weight=_none, default=None, where=None):
        default_conv = ensure_conversion(default)
        if default_conv.contents & BaseConversion.ContentTypes.REDUCER:
            default = _AverageDefault(default_conv)
        self._weighted = weight is not _none
        if self._weighted:
            super().__init__(value, weight, default=default, where=where)
        else:
            super().__init__(value, default=default, where=where)

    def works_with_not_none_only(self, _):
        return (True, True) if self._weighted else (True,)

    def prepare_first_lines(self, _):
        if self._weighted:
            return ("%(result)s = [%(value0)s * %(value1)s, %(value1)s]",)
        return ("%(result)s = [%(value0)s, 1]",)

    def reduce_lines(self, _):
        if self._weighted:
            return (
                "%(result)s[0] = %(result)s[0] + %(value0)s * %(value1)s",
                "%(result)s[1] = %(result)s[1] + %(value1)s",
            )
        return (
            "%(result)s[0] = %(result)s[0] + %(value0)s",
            "%(result)s[1] += 1",
        )

    def _gen_result_code(self, new_code_input, default_code, ctx) -> str:
        cond: BaseConversion = EscapedString(new_code_input).is_not(
            EscapedString("_none")
        )
        if self._weighted:
            cond = cond.and_(EscapedString(new_code_input).item(1))
        return If(
            cond,
            EscapedString(new_code_input).item(0)
            / EscapedString(new_code_input).item(1),
            EscapedString(default_code),
        ).gen_code_and_update_ctx(new_code_input, ctx)


class _AverageDefault(BaseConversion):
    """Wrap reducer-containing Average defaults so BaseReducer allows them."""

    self_content_type = (
        BaseConversion.self_content_type
        & ~BaseConversion.ContentTypes.FUNCTION_OF_INPUT
    )

    def __init__(self, conversion: BaseConversion):
        super().__init__()
        self.conversion = self.ensure_conversion(conversion)
        self.contents &= ~self.ContentTypes.REDUCER

    def gen_code_and_update_ctx(self, code_input, ctx) -> str:
        return self.conversion.gen_code_and_update_ctx(code_input, ctx)


class _FrequencyReducer(SingleExpressionReducer):
    """Collect frequencies of non-None values."""

    default = NaiveConversion(None)
    internals_are_public = False
    works_with_not_none_only = (True,)
    bind_operands = (True,)
    prepare_first_lines = ("%(result)s = { %(value0)s: 1 }",)
    reduce_lines = (
        "if %(value0)s not in %(result)s:",
        "    %(result)s[%(value0)s] = 1",
        "else:",
        "    %(result)s[%(value0)s] += 1",
    )


class TopReducer(_FrequencyReducer):
    """Return a list of the most frequent values.

    The resulting list is sorted in descending order of value frequency.
    """

    def __init__(self, k: int, key_conv, *args, **kwargs):
        if not isinstance(k, int):
            raise TypeError("K must be an integer.")

        if k < 1:
            raise ValueError("K must be a positive integer greater than 0.")

        self.k = k
        super().__init__(key_conv, *args, **kwargs)

    def post_conversion(self, ctx):
        ctx["operator_itemgetter_1"] = _ITEMGETTER_1
        # Design decision: exact-int TopK(1) uses linear `max` instead of
        # `sorted(...)[:1]`, preserving exact insertion-order tie-breaking
        # without comparing or hashing keys (bool/int subclasses stay on
        # sorted). Raw c.inline_expr may not shadow Python builtins used by
        # built-in reducers (matching PipeConversion and ModeReducer).
        if type(self) is TopReducer and type(self.k) is int and self.k == 1:
            return InlineExpr(
                "[max({data}.items(), key=operator_itemgetter_1)[0]]"
            ).pass_args(data=This)
        return InlineExpr(
            "[k for k, v in sorted({data}.items(), key=operator_itemgetter_1, reverse=True)[:{k}]]"
        ).pass_args(data=This, k=self.k)


class ModeReducer(_FrequencyReducer):
    def __init__(self, conv, *args, **kwargs):
        super().__init__(conv, *args, **kwargs)

    def post_conversion(self, ctx):
        ctx["operator_itemgetter_1"] = _ITEMGETTER_1
        return InlineExpr(
            "max({data}.items(), key=operator_itemgetter_1)[0]"
        ).pass_args(data=This)


class PercentileReducer(ArraySortedReducer):
    """Calculates percentile (float: from 0 to 100 inclusive).

    >>> c.ReduceFuncs.Percentile(95, c.item("amount"))
    >>> c.ReduceFuncs.Percentile(95, c.item("amount"), interpolation="lower")

    interpolation options:
      * "linear"
      * "lower"
      * "higher"
      * "midpoint"
      * "nearest"
    """

    interpolation_to_method: ClassVar[Dict[str, Callable]] = {}
    works_with_not_none_only = (True,)
    bind_operands = (True,)

    def __init__(
        self, percentile: float, conv, *args, interpolation="linear", **kwargs
    ):
        """Init self.

        Args:
          percentile: 0.0-100.0 inclusive
          conv: conversion to apply before reduce phase
          args: unused
          interpolation: one of:
            * "linear"
            * "lower"
            * "higher"
            * "midpoint"
            * "nearest"
          kwargs: can accept `where`=conversion to pre-filter reduced values
        """
        self.percentile = percentile
        try:
            self.method = self.interpolation_to_method[interpolation]
        except KeyError as e:
            raise ValueError("unsupported interpolation type") from e

        super().__init__(conv, *args, **kwargs)
        if not 0 <= percentile <= 100:
            raise ValueError(
                "percentile must be a float between 0 and 100 inclusive"
            )

    @staticmethod
    def _percentile_index(data, percentile):
        return (len(data) - 1) * percentile / 100

    @staticmethod
    def percentile_linear(data, percentile):
        index = PercentileReducer._percentile_index(data, percentile)
        left_index = int(index)
        left_value = data[left_index]
        if left_index == index:
            return left_value

        return _interpolate(
            left_value, data[left_index + 1], index - left_index
        )

    @staticmethod
    def percentile_lower(data, percentile):
        return data[int(PercentileReducer._percentile_index(data, percentile))]

    @staticmethod
    def percentile_higher(data, percentile):
        return data[
            ceil(PercentileReducer._percentile_index(data, percentile))
        ]

    @staticmethod
    def percentile_midpoint(data, percentile):
        index = PercentileReducer._percentile_index(data, percentile)
        left_index = int(index)
        if left_index == index:
            return data[left_index]

        return _interpolate(data[left_index], data[left_index + 1], 0.5)

    @staticmethod
    def percentile_nearest(data, percentile):
        index = PercentileReducer._percentile_index(data, percentile)
        return data[round(index)]

    def post_conversion(self, ctx):
        return CallFunc(
            self.method,
            super().post_conversion(ctx),
            self.percentile,
        )


PercentileReducer.interpolation_to_method = {
    "linear": PercentileReducer.percentile_linear,
    "lower": PercentileReducer.percentile_lower,
    "higher": PercentileReducer.percentile_higher,
    "midpoint": PercentileReducer.percentile_midpoint,
    "nearest": PercentileReducer.percentile_nearest,
}


def MedianReducer(  # pylint:disable=invalid-name
    conv, *args, **kwargs
) -> BaseConversion:
    return PercentileReducer(50, conv, *args, **kwargs)


class ReduceFuncs:
    """Expose the list of reduce functions."""

    # pylint: disable=invalid-name

    #: Sums values, treating falsy values as zero. The default is zero.
    Sum = SumReducer
    #: Sums values. Any `None` makes the result `None`.
    SumOrNone = SumOrNoneReducer

    #: Returns the max value, skipping `None`.
    Max = MaxReducer
    #: Returns the row with the max value, skipping `None` comparison values.
    MaxRow = MaxRowReducer

    #: Returns the min value, skipping `None`.
    Min = MinReducer
    #: Returns the row with the min value, skipping `None` comparison values.
    MinRow = MinRowReducer

    #: `Count()` counts rows; `Count(value)` counts non-`None` values.
    Count = CountReducer
    #: Counts distinct non-`None` values.
    CountDistinct = CountDistinctReducer

    #: Returns the first encountered value.
    First = FirstReducer
    #: Returns the last encountered value.
    Last = LastReducer
    #: `FirstN(n, value)`: collects the first `n` encountered values as a list.
    FirstN = FirstNReducer
    #: `LastN(n, value)`: collects the last `n` encountered values as a list.
    LastN = LastNReducer

    #: `Average(value)` or `Average(value, weight)`: arithmetic or weighted
    #: mean; both forms skip rows where value (or weight) is `None`.
    Average = AverageReducer
    #: Calculates the median value, skipping `None`.
    Median = MedianReducer
    #: Calculates sample variance, skipping `None`.
    Variance = VarianceReducer
    #: Calculates sample standard deviation, skipping `None`.
    StdDev = StdDevReducer
    #: Calculates population variance, skipping `None`.
    PopulationVariance = PopulationVarianceReducer
    #: Calculates population standard deviation, skipping `None`.
    PopulationStdDev = PopulationStdDevReducer
    #: Calculates sample covariance between two variables, skipping `None`.
    Covariance = CovarianceReducer
    #: Calculates Pearson correlation between two variables, skipping `None`.
    Correlation = CorrelationReducer
    #: `Percentile(percentile, value, interpolation="linear")`: calculates a
    #: percentile (`percentile` in `[0, 100]`), skipping `None`.
    Percentile = PercentileReducer
    #: Returns the most common non-`None` value; on ties, the first encountered
    #: value wins.
    Mode = ModeReducer
    #: `TopK(k, value)`: returns a list of the `k` most frequent non-`None`
    #: values, sorted by descending frequency.
    TopK = TopReducer

    #: Collects values as a list.
    Array = ArrayReducer
    #: Collects distinct values as a list, preserving order.
    ArrayDistinct = ArrayDistinctReducer
    #: Collects values as a sorted list; optional `key=` / `reverse=` like
    #: `sorted`.
    ArraySorted = ArraySortedReducer

    #: Builds a dict whose values are the last value per key.
    Dict = DictReducer
    #: Builds a dict whose values are lists of values per key.
    DictArray = DictArrayReducer
    #: Builds a dict whose values are distinct lists per key, preserving order.
    DictArrayDistinct = DictArrayDistinctReducer
    #: Builds a dict whose values are sums per key, treating falsy values as
    #: `0` (new keys after row 1 start from `0`).
    DictSum = DictSumReducer
    #: Builds a dict whose values are sums per key; any `None` makes that
    #: key's result `None`.
    DictSumOrNone = DictSumOrNoneReducer
    #: Builds a dict whose values are max values per key, skipping `None`.
    DictMax = DictMaxReducer
    #: Builds a dict whose values are min values per key, skipping `None`.
    DictMin = DictMinReducer
    #: `DictCount(key)` counts rows per key; `DictCount(key, value)` counts
    #: non-`None` values per key.
    DictCount = DictCountReducer
    #: Builds a dict whose values are counts of distinct non-`None` values
    #: per key.
    DictCountDistinct = DictCountDistinctReducer
    #: Builds a dict whose values are first encountered values per key.
    DictFirst = DictFirstReducer
    #: Builds a dict whose values are last encountered values per key.
    DictLast = DictLastReducer
    #: `DictFirstN(n, key, value)`: builds a dict whose values are the first
    #: `n` encountered values per key.
    DictFirstN = DictFirstNReducer
    #: `DictLastN(n, key, value)`: builds a dict whose values are the last
    #: `n` encountered values per key.
    DictLastN = DictLastNReducer


class Reduce(BaseReducer):
    """Reduce operation, which is based on a callable / expression."""

    internals_are_public = True

    def __init__(
        self,
        to_call_with_2_args: Union[Callable, InlineExpr],
        *expressions: Tuple[Any, ...],
        initial: Union[_None, Callable, InlineExpr, Any],
        default: Union[_None, Callable, Any] = _none,
        unconditional_init: bool = False,
        where=None,
    ):
        """Init self.

        Args:
          to_call_with_2_args: defines the reduce function/expression
          expressions: args to be passed to `to_call_with_2_args` after the
            aggregation value
          initial: defines the very first item to be passed to
            `to_call_with_2_args` item. If callable, then the result of a call
            is used. If a conversion is passed, it is resolved on the first
            row met.
          default: defines the value to be returned when there was nothing to
            reduce in a group (e.g. the current reduce operation has filtered
            out some rows, while an adjacent reduce operation has got
            something to reduce, forming a group). If callable, then the result
            of a call is used.  When default is not passed, initial is used if
            it doesn't depend on input data.
          unconditional_init: tells whether the first call initializes the
            aggregation value OR there is a condition for that
          where: condition conversion to pre-filter values to be reduced.
        """
        super().__init__(
            *expressions, initial=initial, default=default, where=where
        )

        self.to_call_with_2_args = self.ensure_conversion(to_call_with_2_args)
        if unconditional_init:
            warnings.warn(
                "unconditional_init is no longer needed",
                DeprecationWarning,
                stacklevel=1,
            )

    def works_with_not_none_only(self, ctx):  # pylint: disable=unused-argument
        return (False,) * len(self.expressions)

    def _render_reduce_lines(self, args, ctx):
        result = EscapedString(args["result"])
        values = [
            EscapedString(args[f"value{i}"])
            for i in range(len(self.expressions))
        ]
        to_call = self.to_call_with_2_args
        if isinstance(to_call, InlineExpr):
            conv = to_call.pass_args(result, *values)
        elif isinstance(to_call, NaiveConversion) and callable(to_call.value):
            conv = to_call.call(result, *values)
        else:
            raise AssertionError("unexpected callable", to_call)
        code = conv.gen_code_and_update_ctx(args["row"], ctx)
        return (f"{args['result']} = {code}",)
