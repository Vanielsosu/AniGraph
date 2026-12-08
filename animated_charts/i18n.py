"""gettext-based internationalisation for the animated_charts app.

The English source strings are used as msgids; Russian translations live in
``locale/ru/LC_MESSAGES/animated_charts.mo`` (compiled from the ``.po`` by
``scripts/build_locale.py``).

``_`` is a module-level *function* that delegates to a mutable global
translation object, so ``from .i18n import _`` keeps working after a later
:func:`setup` call.  Nothing here ever raises when the catalog is missing or
malformed — lookups simply fall back to the source string.
"""

from __future__ import annotations

import gettext as _gettext
from pathlib import Path

LANGUAGES: dict[str, str] = {"en": "English", "ru": "Русский"}

_DOMAIN = "animated_charts"
_LOCALEDIR = Path(__file__).resolve().parent.parent / "locale"

_global: _gettext.NullTranslations = _gettext.NullTranslations()
_current_language = "en"
_cache: dict[str, _gettext.NullTranslations] = {}


def _load(language: str) -> _gettext.NullTranslations:
    """Return the translation object for *language*, never raising."""
    if language == "en":
        return _gettext.NullTranslations()
    try:
        return _gettext.translation(
            _DOMAIN, localedir=str(_LOCALEDIR), languages=[language], fallback=True
        )
    except Exception:  # pragma: no cover - defensive: never crash the UI
        return _gettext.NullTranslations()


def setup(language: str) -> None:
    """Install *language* as the active translation.  Idempotent, safe."""
    global _global, _current_language
    if language not in LANGUAGES:
        language = "en"
    # Reloading is cheap and keeps setup() idempotent even after an unknown
    # language was requested in between.
    _global = _load(language)
    _current_language = language


def current_language() -> str:
    """Return the currently installed language code."""
    return _current_language


def _(message: str) -> str:
    """Translate *message* with the active catalog (source string fallback)."""
    return _global.gettext(message)


def gettext(message: str) -> str:  # noqa: A001 - deliberate public alias
    """Alias of :func:`_` for callers that prefer the stdlib name."""
    return _(message)


def translate(message: str, language: str | None = None) -> str:
    """Translate *message* with *language*'s catalog without changing global state.

    Results are cached per language; unknown languages fall back to English
    (the source string).  Never raises.
    """
    if language is None:
        return _(message)
    if language not in LANGUAGES:
        language = "en"
    catalog = _cache.get(language)
    if catalog is None:
        catalog = _load(language)
        _cache[language] = catalog
    return catalog.gettext(message)
