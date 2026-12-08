"""Tests for animated_charts.formatting (SPEC_V2.md, Task F2)."""

import math

import pytest

from animated_charts.formatting import EM_DASH, format_number, format_value, resolve_decimals


# --- compact vs fixed -------------------------------------------------------

def test_compact_default_is_g_style():
    assert format_number(24) == "24"
    assert format_number(0.5) == "0.5"
    assert format_number(1_200_000) == "1.2e+06"


def test_fixed_decimals_basic():
    assert format_number(24.0, decimals=0) == "24"
    assert format_number(1234.5, decimals=1) == "1,234.5"
    assert format_number(3.14159, decimals=2) == "3.14"
    assert format_number(3.14159, decimals=4) == "3.1416"


def test_thousands_separators():
    assert format_number(1234567.891, decimals=2) == "1,234,567.89"
    assert format_number(1000, decimals=0) == "1,000"


def test_thousands_disabled():
    assert format_number(1234.5, decimals=1, thousands=False) == "1234.5"


# --- negatives / zero -------------------------------------------------------

def test_negative_values():
    assert format_number(-1234.5, decimals=1) == "-1,234.5"
    assert format_number(-0.5) == "-0.5"


def test_zero_and_negative_zero():
    assert format_number(0) == "0"
    assert format_number(0.0, decimals=2) == "0.00"
    assert format_number(-0.0) == "0"
    assert format_number(-0.0, decimals=1) == "0.0"


# --- prefix / suffix --------------------------------------------------------

def test_prefix_and_suffix():
    assert format_number(1234.5, decimals=1, prefix="$") == "$1,234.5"
    assert format_number(87.5, decimals=1, suffix="%") == "87.5%"
    assert format_number(12, suffix=" ms") == "12 ms"
    assert format_number(1234.5, decimals=1, prefix="$", suffix=" USD") == "$1,234.5 USD"


# --- non-finite / None ------------------------------------------------------

@pytest.mark.parametrize("value", [None, float("nan"), float("inf"), float("-inf")])
def test_non_finite_and_none_are_em_dash(value):
    assert format_number(value) == EM_DASH == "\u2014"
    assert len(format_number(value)) == 1


def test_em_dash_ignores_prefix_suffix():
    assert format_number(None, prefix="$", suffix="%") == EM_DASH


# --- bools ------------------------------------------------------------------

def test_bools_format_as_one_zero():
    assert format_number(True) == "1"
    assert format_number(False) == "0"
    assert format_number(True, decimals=2) == "1"  # bools always use %g
    assert format_number(False, prefix="$") == "$0"


# --- resolve_decimals -------------------------------------------------------

@pytest.mark.parametrize("value", ["", "auto", None])
def test_resolve_decimals_auto_variants(value):
    assert resolve_decimals(value) is None


@pytest.mark.parametrize("value", [0, 1, 2, 3, 4])
def test_resolve_decimals_ints_pass_through(value):
    assert resolve_decimals(value) == value


def test_resolve_decimals_digit_string():
    assert resolve_decimals("2") == 2
    assert resolve_decimals("0") == 0


@pytest.mark.parametrize("value", ["abc", "5", -1, 7, True, False, 3.5, "auto2"])
def test_resolve_decimals_invalid_returns_none(value):
    assert resolve_decimals(value) is None


# --- format_value with a style dict -----------------------------------------

def test_format_value_with_style_dict():
    style = {
        "number_decimals": 1,
        "number_prefix": "$",
        "number_suffix": "%",
    }
    assert format_value(1234.5, style) == "$1,234.5%"


def test_format_value_defaults():
    assert format_value(24, {}) == "24"
    assert format_value(None, {"number_decimals": 2}) == EM_DASH


# --- decimals clamping / out-of-range ---------------------------------------

def test_decimals_clamped_to_range():
    assert format_number(1234.56789, decimals=9) == "1,234.5679"  # clamped to 4
    assert format_number(1234.56789, decimals=-3) == "1,235"      # clamped to 0


def test_format_number_non_numeric_is_em_dash():
    assert format_number("abc") == EM_DASH
    assert format_number([1]) == EM_DASH
