"""Number formatting shared by the renderer and the UI (SPEC_V2.md, Task F2).

Public API:
    format_number(value, decimals=None, prefix="", suffix="", thousands=True)
    format_value(value, style)
    resolve_decimals(value)
"""

import math

EM_DASH = "\u2014"


def _is_finite_number(value) -> bool:
    """True for real (non-bool) numbers that are finite."""
    if isinstance(value, bool):
        return False
    if not isinstance(value, (int, float)):
        return False
    return math.isfinite(value)


def format_number(value, decimals=None, prefix="", suffix="", thousands=True) -> str:
    """Format *value* for display.

    - ``decimals`` is None -> compact ``%g`` style (e.g. 24, 0.5, 1.2e+06).
    - ``decimals`` int 0..4 -> fixed decimals with thousands separators
      (24.0 -> "24", 1234.5 with decimals=1 -> "1,234.5").
    - ``prefix``/``suffix`` wrap the formatted number ("$1,234.5", "87.5%").
    - None / NaN / +-inf / non-numeric -> a single em dash "\u2014".
    - bools are formatted as 1/0 like Python ``%g`` does (documented quirk).
    - Negative zero prints "0".
    """
    if value is None:
        return EM_DASH

    # Bools: format as 1/0 like %g does.
    if isinstance(value, bool):
        number = "%g" % (1 if value else 0)
        return f"{prefix}{number}{suffix}"

    if not _is_finite_number(value):
        return EM_DASH

    if decimals is None:
        number = "%g" % value
    else:
        # Clamp out-of-range decimals into the supported 0..4 range.
        d = int(decimals)
        d = max(0, min(4, d))
        number = f"{value:,.{d}f}" if thousands else f"{value:.{d}f}"

    # Negative zero must print "0".
    if number in ("-0", "-0.0", "-0.00", "-0.000", "-0.0000"):
        number = number[1:]

    return f"{prefix}{number}{suffix}"


def format_value(value, style: dict) -> str:
    """Convenience wrapper reading formatting options from a *style* dict."""
    return format_number(
        value,
        decimals=style.get("number_decimals"),
        prefix=style.get("number_prefix", ""),
        suffix=style.get("number_suffix", ""),
    )


def resolve_decimals(value):
    """Normalise a user-supplied decimals setting.

    "" / "auto" / None -> None (compact mode); ints 0..4 pass through;
    digit strings like "2" -> 2; anything else -> None.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if 0 <= value <= 4 else None
    if isinstance(value, str):
        text = value.strip()
        if text in ("", "auto"):
            return None
        if text.isdigit():
            n = int(text)
            return n if 0 <= n <= 4 else None
    return None
