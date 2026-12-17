"""Interface strings in the twenty languages of the Maze website.

The English text in the code is the key: `_("Connect")` looks the sentence up
in ./locales/<code>.json and falls back to the English itself, so a missing
translation shows an English label rather than an empty widget. Placeholders
are named, `_("Exit {country}", country=cc)`, and every translation must keep
the same ones — tests/test_i18n.py checks that, which is what keeps the
tables in step with the code.

The language is chosen once, before the window is built (main.py), and the
settings say a change applies the next time Entropy Shield opens. The
activity log stays in English: half of it comes from the root daemon, and its
colouring keys off English tags such as [ERR] and KILL SWITCH.

Pure Python on purpose: the tray helper imports it from its own process.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

# (code, native name) in website order.
LANGUAGES: tuple[tuple[str, str], ...] = (
    ("en", "English"),
    ("tr", "Türkçe"),
    ("az", "Azərbaycanca"),
    ("de", "Deutsch"),
    ("es", "Español"),
    ("fr", "Français"),
    ("it", "Italiano"),
    ("pt_BR", "Português (Brasil)"),
    ("nl", "Nederlands"),
    ("pl", "Polski"),
    ("id", "Bahasa Indonesia"),
    ("vi", "Tiếng Việt"),
    ("ru", "Русский"),
    ("uk", "Українська"),
    ("ar", "العربية"),
    ("fa", "فارسی"),
    ("hi", "हिन्दी"),
    ("zh_CN", "简体中文"),
    ("zh_TW", "繁體中文"),
    ("ja", "日本語"),
    ("ko", "한국어"),
)
SUPPORTED: frozenset[str] = frozenset(c for c, _n in LANGUAGES)
RTL: frozenset[str] = frozenset({"ar", "fa"})
SYSTEM = "system"
ISSUES_URL = "https://github.com/berk-kucuk/entropy-shield/issues/new"

_LOCALES = Path(__file__).resolve().parent / "locales"
_lang = "en"
_table: dict[str, str] = {}


def normalize(code: object) -> str | None:
    """'pt_BR.UTF-8', 'zh-hk', 'de_AT' → a supported code, or None."""
    if not isinstance(code, str) or not code.strip():
        return None
    c = code.strip().split(".")[0].split("@")[0].replace("-", "_")
    lang, _sep, region = c.partition("_")
    lang, region = lang.lower(), region.upper()
    if lang == "zh":
        return "zh_TW" if region in ("TW", "HK", "MO") else "zh_CN"
    if lang == "pt":
        return "pt_BR"
    return lang if lang in SUPPORTED else None


def system_language() -> str:
    """The language the system was installed in (LC_ALL, LC_MESSAGES, LANG,
    then LANGUAGE); English when Maze does not ship it."""
    for var in ("LC_ALL", "LC_MESSAGES", "LANG"):
        c = normalize(os.environ.get(var))
        if c:
            return c
    for part in (os.environ.get("LANGUAGE") or "").split(":"):
        c = normalize(part)
        if c:
            return c
    return "en"


def resolve(setting: object) -> str:
    """The language to show for a setting: "system" (or anything unknown)
    follows the system, a supported code is used as is."""
    if setting == SYSTEM:
        return system_language()
    return normalize(setting) or system_language()


def is_rtl(lang: str) -> bool:
    return lang in RTL


def load(lang: str) -> dict[str, str]:
    """One language's table; {} for English, an unknown or unreadable one."""
    if lang == "en" or lang not in SUPPORTED:
        return {}
    try:
        d = json.loads((_LOCALES / f"{lang}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(d, dict):
        return {}
    return {k: v for k, v in d.items() if isinstance(k, str) and isinstance(v, str) and v}


def set_language(lang: str) -> str:
    """Switch the process to *lang* (a supported code); returns what is used."""
    global _lang, _table
    _lang = lang if lang in SUPPORTED else "en"
    _table = load(_lang)
    return _lang


def current() -> str:
    return _lang


def _(text: str, **fields: object) -> str:
    """*text* in the current language, with its {placeholders} filled in."""
    out = _table.get(text, text)
    if fields:
        try:
            return out.format(**fields)
        except (KeyError, IndexError, ValueError):
            return text.format(**fields)
    return out


def issue_url() -> str:
    """The repository's new-issue page, titled with the current language."""
    from urllib.parse import quote
    return f"{ISSUES_URL}?title={quote(f'[{_lang}] Translation: ')}"
