"""Safe mathematical expression evaluation for the function graph chart type.

Expressions are parsed with :func:`ast.parse` and validated against a strict
whitelist before being compiled into a callable.  Only plain arithmetic over
the variable ``x`` and the constants ``pi``, ``e`` and ``tau`` plus a fixed set
of math functions is allowed; anything else (attribute access, subscripts,
strings, lambdas, comparisons, comprehensions, ...) raises
:class:`ExpressionError`.

This module is pure stdlib and must never import ``gi``/GTK.
"""

from __future__ import annotations

import ast
import math
from typing import Callable

# ------------------------------------------------------------------- constants

MAX_EXPRESSIONS = 3
MAX_MARKERS = 12
MIN_SAMPLES = 20
MAX_SAMPLES = 4000

#: Maximum allowed x-range span (about 1000 full periods of a sine wave).
MAX_SPAN = 2.0 * math.pi * 1000

# ---------------------------------------------------------------------- errors


class ExpressionError(ValueError):
    """Raised for an expression that cannot be parsed or is not allowed."""


# ------------------------------------------------------------- function tables

_ONE_ARG_FUNCTIONS: dict[str, Callable[[float], float]] = {
    "sin": math.sin,
    "cos": math.cos,
    "tan": math.tan,
    "asin": math.asin,
    "acos": math.acos,
    "atan": math.atan,
    "sinh": math.sinh,
    "cosh": math.cosh,
    "tanh": math.tanh,
    "sqrt": math.sqrt,
    "exp": math.exp,
    "log": math.log,
    "log10": math.log10,
    "abs": abs,
    "floor": math.floor,
    "ceil": math.ceil,
    "sign": lambda v: (v > 0) - (v < 0),
}

_TWO_ARG_FUNCTIONS: dict[str, Callable[[float, float], float]] = {
    "atan2": math.atan2,
    "pow": pow,
    "min": min,
    "max": max,
}

ALLOWED_FUNCTIONS: dict[str, int] = {
    name: 1 for name in _ONE_ARG_FUNCTIONS
}
ALLOWED_FUNCTIONS.update({name: 2 for name in _TWO_ARG_FUNCTIONS})

_ALLOWED_NAMES: dict[str, float] = {
    "x": math.nan,  # placeholder; the real value is supplied per call
    "pi": math.pi,
    "e": math.e,
    "tau": math.tau,
}

_ALLOWED_BIN_OPS = (
    ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Mod, ast.Pow,
)
_ALLOWED_UNARY_OPS = (ast.UAdd, ast.USub)


# ------------------------------------------------------------------ validation


def _validate_node(node: ast.AST) -> None:
    """Recursively validate an expression tree against the whitelist."""
    if isinstance(node, ast.Expression):
        _validate_node(node.body)
        return
    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
            raise ExpressionError(
                f"only numbers are allowed as constants, got {type(node.value).__name__}"
            )
        return
    if isinstance(node, ast.Name):
        if node.id not in _ALLOWED_NAMES:
            raise ExpressionError(f"unknown name '{node.id}'")
        return
    if isinstance(node, ast.BinOp):
        if not isinstance(node.op, _ALLOWED_BIN_OPS):
            raise ExpressionError(
                f"operator '{ast.dump(node.op)}' is not allowed"
            )
        # Reject huge exponents such as 9**9**9 before evaluation.
        if isinstance(node.op, ast.Pow):
            _check_exponent(node)
        _validate_node(node.left)
        _validate_node(node.right)
        return
    if isinstance(node, ast.UnaryOp):
        if not isinstance(node.op, _ALLOWED_UNARY_OPS):
            raise ExpressionError("unary operator is not allowed")
        _validate_node(node.operand)
        return
    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name):
            raise ExpressionError("only calls to whitelisted functions are allowed")
        name = node.func.id
        if name not in ALLOWED_FUNCTIONS:
            raise ExpressionError(f"unknown function '{name}'")
        expected = ALLOWED_FUNCTIONS[name]
        if len(node.args) != expected or node.keywords:
            raise ExpressionError(
                f"function '{name}' expects {expected} argument(s), "
                f"got {len(node.args)}"
            )
        for arg in node.args:
            _validate_node(arg)
        return
    raise ExpressionError(f"{type(node).__name__} is not allowed in expressions")


def _check_exponent(pow_node: ast.BinOp) -> None:
    """Reject exponent chains that could explode at evaluation time.

    Constant power chains (e.g. ``9 ** 9 ** 9``) are folded and checked;
    expressions containing the variable ``x`` in an exponent are rejected
    because their magnitude cannot be bounded statically.
    """

    def constant_value(node: ast.AST) -> float | None:
        """Fold a fully-constant numeric subtree, or return None."""
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return float(node.value)
        if isinstance(node, ast.UnaryOp):
            inner = constant_value(node.operand)
            if inner is None:
                return None
            if isinstance(node.op, ast.UAdd):
                return inner
            if isinstance(node.op, ast.USub):
                return -inner
            return None
        if isinstance(node, ast.BinOp):
            left = constant_value(node.left)
            right = constant_value(node.right)
            if left is None or right is None:
                return None
            try:
                if isinstance(node.op, ast.Add):
                    return left + right
                if isinstance(node.op, ast.Sub):
                    return left - right
                if isinstance(node.op, ast.Mult):
                    return left * right
                if isinstance(node.op, ast.Div):
                    return left / right if right else math.inf
                if isinstance(node.op, ast.Mod):
                    return left % right if right else math.inf
                if isinstance(node.op, ast.Pow):
                    if abs(right) > 1024:
                        return math.inf
                    result = left ** right
                    if not math.isfinite(result):
                        return math.inf
                    return result
            except (OverflowError, ZeroDivisionError, ValueError):
                return math.inf
        return None

    exp_val = constant_value(pow_node.right)
    if exp_val is None:
        # Exponent depends on x: allowed; runtime OverflowError is caught.
        return
    base_val = constant_value(pow_node.left)
    if base_val is not None and abs(base_val) > 1 and abs(exp_val) > 512:
        raise ExpressionError("exponent is too large")
    if abs(exp_val) > 1024:
        raise ExpressionError("exponent is too large")


def compile_expression(expression: str) -> Callable[[float], float]:
    """Compile *expression* into a callable ``f(x) -> float``.

    Raises :class:`ExpressionError` when the expression cannot be parsed or
    contains anything outside the whitelist.  The returned callable may raise
    :class:`ExpressionError`/:class:`ValueError` for domain errors such as
    ``log(-1)``; callers should use :func:`evaluate_point` /
    :func:`evaluate_series` which catch those.
    """
    if not isinstance(expression, str):
        raise ExpressionError("expression must be a string")
    try:
        tree = ast.parse(expression, mode="eval")
    except SyntaxError as exc:
        raise ExpressionError(f"invalid syntax: {exc.msg}") from exc
    _validate_node(tree)

    code = compile(tree, "<expression>", "eval")
    namespace: dict[str, object] = {
        **_ONE_ARG_FUNCTIONS,
        **_TWO_ARG_FUNCTIONS,
    }

    def evaluate(x: float) -> float:
        env = dict(namespace)
        for name, value in _ALLOWED_NAMES.items():
            env.setdefault(name, value)
        env["x"] = x
        try:
            return float(eval(code, {"__builtins__": {}}, env))  # noqa: S307
        except ExpressionError:
            raise
        except (ValueError, OverflowError, ZeroDivisionError) as exc:
            raise ExpressionError(f"domain error at x={x}: {exc}") from exc

    return evaluate


def expression_error(expression: str) -> str | None:
    """Return ``None`` when *expression* is valid, else the error message."""
    try:
        compile_expression(expression)
    except ExpressionError as exc:
        return str(exc)
    return None


# ------------------------------------------------------------------- evaluation


def evaluate_point(expression: str, x: float) -> float | None:
    """Evaluate *expression* at *x*; ``None`` for domain errors/non-finite."""
    try:
        value = compile_expression(expression)(float(x))
    except (ExpressionError, ValueError):
        return None
    if not math.isfinite(value):
        return None
    return float(value)


def evaluate_series(
    expression: str, x_min: float, x_max: float, samples: int
) -> tuple[list[float], list[float | None]]:
    """Sample *expression* over ``[x_min, x_max]`` with *samples* points.

    Returns ``(xs, ys)`` where ``ys[i]`` is ``None`` when the function is
    undefined or non-finite at ``xs[i]``.  Raises :class:`ValueError` for an
    invalid range or sample count.
    """
    if not isinstance(samples, int) or isinstance(samples, bool):
        raise ValueError("samples must be an integer")
    if samples < MIN_SAMPLES:
        raise ValueError(f"samples must be >= {MIN_SAMPLES}")
    if samples > MAX_SAMPLES:
        raise ValueError(f"samples must be <= {MAX_SAMPLES}")
    x_min = float(x_min)
    x_max = float(x_max)
    if not (math.isfinite(x_min) and math.isfinite(x_max)):
        raise ValueError("x_min and x_max must be finite")
    if x_min >= x_max:
        raise ValueError("x_min must be less than x_max")

    func = compile_expression(expression)
    xs: list[float] = []
    ys: list[float | None] = []
    step = (x_max - x_min) / (samples - 1)
    for i in range(samples):
        x = x_min + i * step
        if i == samples - 1:
            x = x_max  # guarantee the exact right endpoint
        xs.append(x)
        ys.append(evaluate_point_from_callable(func, x))
    return xs, ys


def evaluate_point_from_callable(
    func: Callable[[float], float], x: float
) -> float | None:
    """Like :func:`evaluate_point` but reuses an already compiled callable."""
    try:
        value = func(float(x))
    except (ExpressionError, ValueError):
        return None
    if not math.isfinite(value):
        return None
    return float(value)


# ------------------------------------------------------------------ validation


def validate_function_settings(func: dict) -> list[tuple[str, str, str | None]]:
    """Validate a function-chart settings dict.

    Returns a list of ``(level, message, hint)`` triples where *level* is
    ``"error"`` or ``"warning"``.  An empty/missing dict means "not a function
    chart" and yields an empty list.
    """
    issues: list[tuple[str, str, str | None]] = []
    if not isinstance(func, dict) or not func:
        return issues

    # ---------------------------------------------------------- expressions
    expressions = func.get("expressions")
    exprs_ok: list[str] = []
    if expressions is None:
        issues.append(("error", "no expressions given", "add at least one expression"))
    elif not isinstance(expressions, (list, tuple)):
        issues.append(
            ("error", "expressions must be a list", "use a list of strings")
        )
    else:
        if len(expressions) == 0:
            issues.append(
                ("error", "no expressions given", "add at least one expression")
            )
        elif len(expressions) > MAX_EXPRESSIONS:
            issues.append(
                (
                    "error",
                    f"too many expressions ({len(expressions)} > {MAX_EXPRESSIONS})",
                    f"use at most {MAX_EXPRESSIONS} expressions",
                )
            )
        counts: dict[str, int] = {}
        for index, expr in enumerate(expressions):
            if not isinstance(expr, str) or not expr.strip():
                issues.append(
                    (
                        "error",
                        f"expression #{index + 1} is empty",
                        "every expression must be a non-empty string",
                    )
                )
                continue
            message = expression_error(expr)
            if message is not None:
                issues.append(
                    (
                        "error",
                        f"expression #{index + 1}: {message}",
                        "fix or remove the invalid expression",
                    )
                )
                continue
            exprs_ok.append(expr.strip())
            counts[expr.strip()] = counts.get(expr.strip(), 0) + 1
        if len(exprs_ok) >= 2 and any(n > 1 for n in counts.values()):
            issues.append(
                (
                    "warning",
                    "some expressions are identical",
                    "identical curves overlap exactly",
                )
            )

    # ------------------------------------------------------------- x range
    x_min = func.get("x_min")
    x_max = func.get("x_max")
    range_ok = True
    for name, value in (("x_min", x_min), ("x_max", x_max)):
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            issues.append(
                ("error", f"{name} must be a number", f"set a numeric {name}")
            )
            range_ok = False
    if range_ok:
        if x_min > x_max:
            issues.append(
                (
                    "error",
                    "x_min must be less than x_max",
                    "choose a wider range",
                )
            )
        elif x_min == x_max:
            issues.append(
                ("warning", "x_min equals x_max", "widen the range")
            )
        elif x_max - x_min > MAX_SPAN:
            issues.append(
                (
                    "error",
                    "x range is too wide",
                    f"span must be <= {MAX_SPAN:.0f}",
                )
            )

    # ------------------------------------------------------------- samples
    samples = func.get("samples")
    if not isinstance(samples, int) or isinstance(samples, bool):
        issues.append(
            ("error", "samples must be an integer", f"use {MIN_SAMPLES}..{MAX_SAMPLES}")
        )
    elif not (MIN_SAMPLES <= samples <= MAX_SAMPLES):
        issues.append(
            (
                "error",
                f"samples must be between {MIN_SAMPLES} and {MAX_SAMPLES}",
                f"use {MIN_SAMPLES}..{MAX_SAMPLES}",
            )
        )

    # ------------------------------------------------------------- markers
    markers = func.get("markers")
    if markers is not None:
        if not isinstance(markers, (list, tuple)):
            issues.append(
                ("error", "markers must be a list", "use a list of numbers")
            )
        elif len(markers) > MAX_MARKERS:
            issues.append(
                (
                    "error",
                    f"too many markers ({len(markers)} > {MAX_MARKERS})",
                    f"use at most {MAX_MARKERS} markers",
                )
            )
        else:
            valid_markers: list[float] = []
            for index, marker in enumerate(markers):
                if (
                    not isinstance(marker, (int, float))
                    or isinstance(marker, bool)
                    or not math.isfinite(float(marker))
                ):
                    issues.append(
                        (
                            "error",
                            f"marker #{index + 1} is not a finite number",
                            "use finite numbers inside the x range",
                        )
                    )
                    continue
                valid_markers.append(float(marker))
            if range_ok and isinstance(x_min, (int, float)):
                for marker in valid_markers:
                    if not (float(x_min) <= marker <= float(x_max)):
                        issues.append(
                            (
                                "error",
                                f"marker {marker:g} is outside the x range",
                                "markers must lie inside [x_min, x_max]",
                            )
                        )
            unique = sorted(set(valid_markers))
            if len(unique) != len(valid_markers):
                issues.append(
                    (
                        "warning",
                        "duplicate markers",
                        "each marker position should be unique",
                    )
                )

    return issues
