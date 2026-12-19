"""Translation: t("English text") gives the text in the language of the current request.

The English text is the key, so the code and templates stay readable and a missing translation is shown in English.
The catalogs are plain dicts in app/locale/<code>.py. Use {name} in the text for values and pass them as keyword
arguments: t("{n} files", n=3). The language is the ``lang`` cookie, else the browser's Accept-Language, else English."""
from __future__ import annotations

from contextvars import ContextVar
from importlib import import_module

LANGUAGES = {"en": "English", "ja": "日本語"}  # code -> its own name, shown in the drop-down
COOKIE = "lang"
_current: ContextVar[str] = ContextVar("apcloud_language", default="en")
_catalogs: dict[str, dict[str, str]] = {}


def catalog(code: str) -> dict[str, str]:
    if code not in _catalogs:
        try:
            _catalogs[code] = import_module(f"app.locale.{code}").MESSAGES if code != "en" else {}
        except ImportError:
            _catalogs[code] = {}
    return _catalogs[code]


def current() -> str:
    return _current.get()


def set_language(code: str) -> None:
    _current.set(code if code in LANGUAGES else "en")


def t(text: str, **values) -> str:
    out = catalog(current()).get(text, text)
    return out.format(**values) if values else out


# the texts the browser scripts show; base.html hands the current language's version to them as window.APCLOUD_T
JS_TEXTS = ("filter", "Nothing to show", "Could not load the details.", "Street map", "Satellite", "Terrain",
            "No track recorded for this flight.", "Drag to resize the map", "Copied")


def js_texts() -> dict[str, str]:
    return {k: t(k) for k in JS_TEXTS}


def from_accept(header: str) -> str:
    """The first language in an Accept-Language header that we have (ja-JP and ja both give ja)."""
    ranges = []
    for part in header.split(","):
        code, _, q = part.strip().partition(";q=")
        try:
            weight = float(q) if q else 1.0
        except ValueError:
            continue
        if weight > 0:  # q=0 means "not acceptable"
            ranges.append((weight, code.strip().lower().split("-")[0]))
    for _, code in sorted(ranges, key=lambda r: -r[0]):
        if code in LANGUAGES:
            return code
    return "en"


def for_request(request) -> str:
    code = request.cookies.get(COOKIE, "")
    return code if code in LANGUAGES else from_accept(request.headers.get("accept-language", ""))
