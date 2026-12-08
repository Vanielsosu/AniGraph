"""Tests for animated_charts.functions (pure stdlib, pytest-compatible)."""

import math

import pytest

from animated_charts import functions as f


# ------------------------------------------------------------------ constants


def test_constants():
    assert f.MAX_EXPRESSIONS == 3
    assert f.MAX_MARKERS == 12
    assert f.MIN_SAMPLES == 20
    assert f.MAX_SAMPLES == 4000


def test_allowed_functions_table():
    one_arg = {
        "sin", "cos", "tan", "asin", "acos", "atan", "sinh", "cosh", "tanh",
        "sqrt", "exp", "log", "log10", "abs", "floor", "ceil", "sign",
    }
    two_arg = {"atan2", "pow", "min", "max"}
    assert one_arg | two_arg == set(f.ALLOWED_FUNCTIONS)
    for name in one_arg:
        assert f.ALLOWED_FUNCTIONS[name] == 1
    for name in two_arg:
        assert f.ALLOWED_FUNCTIONS[name] == 2


# ------------------------------------------------------------- whitelist rejects


@pytest.mark.parametrize(
    "expr",
    [
        "x.real",              # attribute access
        "__import__('os')",    # unknown name / call
        "[1, 2][0]",           # subscript
        "'hello'",             # string constant
        "lambda: x",           # lambda
        "x > 3",               # comparison
        "x and 1",             # boolean op
        "y + 1",               # unknown name
        "[i for i in range(3)]",  # comprehension
        "1j",                  # complex constant
        "True",                # bool constant
        "sin(x, 2)",           # wrong arg count (too many)
        "atan2(x)",            # wrong arg count (too few)
        "sqrt()",              # missing argument
        "min(1, 2, 3)",        # wrong arg count for min
        "x ** 9 ** 9",         # huge exponent
        "9 ** 9 ** 9",         # huge constant exponent
        "x ; y",               # syntax error (two statements)
        "x +",                 # syntax error (incomplete)
        "abs(x, y)",           # wrong arg count for abs
    ],
)
def test_invalid_expressions_rejected(expr):
    with pytest.raises(f.ExpressionError) as excinfo:
        f.compile_expression(expr)
    assert str(excinfo.value)  # non-empty message


def test_expression_error_returns_message_or_none():
    assert f.expression_error("sin(x)") is None
    msg = f.expression_error("foo(x)")
    assert isinstance(msg, str) and msg


# ------------------------------------------------------------- valid evaluation


def test_operator_precedence():
    fn = f.compile_expression("2 + 3 * 4")
    assert fn(0.0) == 14.0
    fn = f.compile_expression("(2 + 3) * 4")
    assert fn(0.0) == 20.0
    fn = f.compile_expression("2 ** 3 ** 2")  # right assoc: 2**(3**2)=512
    assert fn(0.0) == 512.0
    fn = f.compile_expression("-2 ** 2")  # unary binds looser: -(2**2)
    assert fn(0.0) == -4.0
    fn = f.compile_expression("7 % 3")
    assert fn(0.0) == 1.0
    fn = f.compile_expression("7 / 2")
    assert fn(0.0) == 3.5


def test_trig_and_constants():
    assert f.evaluate_point("sin(pi / 2)", 0.0) == pytest.approx(1.0)
    assert f.evaluate_point("cos(tau)", 0.0) == pytest.approx(1.0)
    assert f.evaluate_point("e ** 1", 0.0) == pytest.approx(math.e)
    assert f.evaluate_point("sin(x)", math.pi / 2) == pytest.approx(1.0)
    assert f.evaluate_point("atan2(1, 1)", 0.0) == pytest.approx(math.pi / 4)
    assert f.evaluate_point("pow(2, 10)", 0.0) == 1024.0
    assert f.evaluate_point("min(3, x)", 5.0) == 3.0
    assert f.evaluate_point("max(3, x)", 5.0) == 5.0


def test_log_and_sqrt():
    assert f.evaluate_point("log(e)", 0.0) == pytest.approx(1.0)
    assert f.evaluate_point("log10(1000)", 0.0) == pytest.approx(3.0)
    assert f.evaluate_point("sqrt(x)", 9.0) == pytest.approx(3.0)
    assert f.evaluate_point("abs(-x)", 4.0) == 4.0
    assert f.evaluate_point("floor(x)", 2.7) == 2.0
    assert f.evaluate_point("ceil(x)", 2.1) == 3.0
    assert f.evaluate_point("sign(x)", -3.0) == -1.0


def test_domain_errors_give_none():
    assert f.evaluate_point("log(x)", -1.0) is None
    assert f.evaluate_point("sqrt(x)", -4.0) is None
    assert f.evaluate_point("asin(x)", 2.0) is None
    assert f.evaluate_point("1 / x", 0.0) is None  # ZeroDivisionError -> None
    assert f.evaluate_point("exp(x * 1000)", 10.0) is None  # overflow -> None


# ------------------------------------------------------------- evaluate_series


def test_evaluate_series_endpoints_and_count():
    xs, ys = f.evaluate_series("x", 0.0, 1.0, 20)
    assert len(xs) == 20 and len(ys) == 20
    assert xs[0] == 0.0
    assert xs[-1] == 1.0
    assert ys[0] == 0.0
    assert ys[-1] == 1.0


def test_evaluate_series_domain_none_entries():
    xs, ys = f.evaluate_series("log(x)", -1.0, 1.0, 21)
    assert len(xs) == 21
    # negative x values must produce None entries
    none_count = sum(1 for y in ys if y is None)
    assert none_count > 0
    # x == 0 exactly is a domain error too; positive side is defined
    assert any(y is not None for y in ys)
    assert all(y is None or math.isfinite(y) for y in ys)


def test_evaluate_series_invalid_inputs():
    with pytest.raises(ValueError):
        f.evaluate_series("x", 1.0, 1.0, 20)   # x_min >= x_max
    with pytest.raises(ValueError):
        f.evaluate_series("x", 2.0, 1.0, 20)   # reversed range
    with pytest.raises(ValueError):
        f.evaluate_series("x", 0.0, 1.0, 19)   # below MIN_SAMPLES
    with pytest.raises(ValueError):
        f.evaluate_series("x", 0.0, 1.0, 4001)  # above MAX_SAMPLES


# ------------------------------------------------------- validate_function_settings


def _valid(**overrides):
    base = {
        "expressions": ["sin(x)", "cos(x)"],
        "x_min": -math.pi,
        "x_max": math.pi,
        "samples": 200,
        "markers": [0.0],
    }
    base.update(overrides)
    return base


def test_validate_empty_dict_is_not_a_function_chart():
    assert f.validate_function_settings({}) == []


def test_validate_valid_settings_no_issues():
    assert f.validate_function_settings(_valid()) == []


def test_validate_too_many_expressions():
    issues = f.validate_function_settings(
        _valid(expressions=["x", "x + 1", "x + 2", "x + 3"])
    )
    assert any(level == "error" and "expression" in msg for level, msg, _ in issues)


def test_validate_empty_expression_string():
    issues = f.validate_function_settings(_valid(expressions=["sin(x)", "  "]))
    assert any(level == "error" for level, _, _ in issues)


def test_validate_invalid_expression_message_nonempty():
    issues = f.validate_function_settings(_valid(expressions=["sin(x", "cos(x)"]))
    errors = [(lvl, msg, hint) for lvl, msg, hint in issues if lvl == "error"]
    assert errors
    for _, msg, hint in errors:
        assert msg and hint


def test_validate_duplicate_expressions_warning():
    issues = f.validate_function_settings(_valid(expressions=["sin(x)", "sin(x)"]))
    assert any(level == "warning" for level, _, _ in issues)
    assert not any(level == "error" for level, _, _ in issues)


def test_validate_bad_range():
    issues = f.validate_function_settings(_valid(x_min=1.0, x_max=-1.0))
    assert any(level == "error" and "x_min" in msg for level, msg, _ in issues)


def test_validate_equal_range_warning():
    issues = f.validate_function_settings(_valid(x_min=0.0, x_max=0.0))
    assert any(level == "warning" for level, _, _ in issues)


def test_validate_span_too_wide():
    issues = f.validate_function_settings(
        _valid(x_min=0.0, x_max=2 * math.pi * 1000 + 10)
    )
    assert any(level == "error" for level, _, _ in issues)


def test_validate_bad_samples():
    issues = f.validate_function_settings(_valid(samples=5))
    assert any(level == "error" and "samples" in msg for level, msg, _ in issues)
    issues = f.validate_function_settings(_valid(samples=4001))
    assert any(level == "error" for level, _, _ in issues)


def test_validate_too_many_markers():
    issues = f.validate_function_settings(
        _valid(markers=[float(i) for i in range(13)])
    )
    assert any(level == "error" and "marker" in msg for level, msg, _ in issues)


def test_validate_marker_out_of_range():
    issues = f.validate_function_settings(_valid(markers=[99.0]))
    assert any(level == "error" and "marker" in msg for level, msg, _ in issues)


def test_validate_marker_non_finite():
    issues = f.validate_function_settings(_valid(markers=[float("nan")]))
    assert any(level == "error" for level, _, _ in issues)


def test_validate_duplicate_markers_warning_only():
    issues = f.validate_function_settings(_valid(markers=[0.0, 0.0]))
    assert any(level == "warning" and "marker" in msg for level, msg, _ in issues)
    assert not any(level == "error" for level, _, _ in issues)


# ------------------------------------------------------------- compile/eval misc


def test_compile_expression_rejects_non_string():
    with pytest.raises(f.ExpressionError):
        f.compile_expression(42)  # type: ignore[arg-type]


def test_builtins_not_available():
    with pytest.raises(f.ExpressionError):
        f.compile_expression("print('x')")
