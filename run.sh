#!/usr/bin/env bash
# Launch Animated Charts using the project virtualenv when available.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV="${ANIMATED_CHARTS_VENV:-$(dirname "$HERE")/animated-charts-venv}"
if [[ -x "$VENV/bin/python" ]]; then
    PY="$VENV/bin/python"
else
    PY="python3"
fi
# Compile the Russian gettext catalog on demand (needs msgfmt).
PO="$HERE/locale/ru/LC_MESSAGES/animated_charts.po"
MO="$HERE/locale/ru/LC_MESSAGES/animated_charts.mo"
if command -v msgfmt >/dev/null 2>&1 && [[ -f "$PO" ]]; then
    if [[ ! -f "$MO" || "$PO" -nt "$MO" ]]; then
        "$PY" "$HERE/scripts/build_locale.py" ru >/dev/null 2>&1 || true
    fi
fi
exec "$PY" -m animated_charts "$@"
