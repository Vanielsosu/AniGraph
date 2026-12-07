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
exec "$PY" -m animated_charts "$@"
