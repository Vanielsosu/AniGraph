"""Allow ``python -m animated_charts``."""

import sys

from .app import run

if __name__ == "__main__":
    sys.exit(run())
