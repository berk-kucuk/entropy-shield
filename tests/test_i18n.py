"""The translation tables must cover every interface string the code asks for."""
from __future__ import annotations

import ast
import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core import config  # noqa: E402
from gui import i18n  # noqa: E402

_SOURCES = sorted((ROOT / "gui").glob("*.py")) + [ROOT / "core" / "tray_helper.py"]
# _set_status() passes English capitals ('CONNECTING...') through _title_case()
# and then _tr(); these are the keys that reaches.
_STATUS_TITLES = ("Re-login Needed", "Daemon Offline", "Connecting...", "Protected",
                  "Reconnecting…", "Disconnected", "Error", "Auto-reconnect", "Panic",
                  "Blocked")


def _keys() -> set[str]:
    keys = set(_STATUS_TITLES)
    for path in _SOURCES:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                    and node.func.id == "_tr" and node.args
                    and isinstance(node.args[0], ast.Constant)):
                keys.add(node.args[0].value)
    return keys


def _fields(text: str) -> list[str]:
    return sorted(re.findall(r"\{(\w+)\}", text))


class CatalogueTest(unittest.TestCase):
    def test_every_language_has_every_key_with_its_placeholders(self):
        keys = _keys()
        self.assertGreater(len(keys), 150)
        for code, _name in i18n.LANGUAGES:
            if code == "en":
                continue
            with self.subTest(lang=code):
                table = json.loads((ROOT / "gui" / "locales" / f"{code}.json")
                                   .read_text(encoding="utf-8"))
                self.assertEqual(sorted(keys - table.keys()), [])
                for key in keys:
                    self.assertTrue(table[key].strip(), key)
                    self.assertEqual(_fields(table[key]), _fields(key), key)

    def test_status_titles_match_title_case(self):
        from gui.main_window import _title_case  # noqa: PLC0415
        for raw in ("RE-LOGIN NEEDED", "DAEMON OFFLINE", "CONNECTING...", "PROTECTED",
                    "RECONNECTING…", "DISCONNECTED", "ERROR", "AUTO-RECONNECT", "PANIC",
                    "BLOCKED"):
            self.assertIn(_title_case(raw), _STATUS_TITLES)

    def test_config_accepts_exactly_the_offered_languages(self):
        check = config._VALIDATORS[("language",)]
        for code in [i18n.SYSTEM] + [c for c, _n in i18n.LANGUAGES]:
            self.assertEqual(check(code), code)
        with self.assertRaises(config._Invalid):
            check("xx")

    def test_lookup_formats_and_falls_back(self):
        try:
            i18n.set_language("tr")
            self.assertEqual(i18n._("Connect"), "Bağlan")
            self.assertEqual(i18n._("Exit {country}", country="DE"), "Çıkış DE")
            self.assertEqual(i18n._("not a catalogue key"), "not a catalogue key")
        finally:
            i18n.set_language("en")
        self.assertEqual(i18n._("Exit {country}", country="DE"), "Exit DE")

    def test_resolve_and_issue_link(self):
        self.assertEqual(i18n.normalize("pt_BR.UTF-8"), "pt_BR")
        self.assertEqual(i18n.normalize("zh-HK"), "zh_TW")
        self.assertEqual(i18n.normalize("de_AT"), "de")
        self.assertIsNone(i18n.normalize("xx_YY"))
        self.assertEqual(i18n.resolve("fa"), "fa")
        try:
            i18n.set_language("ja")
            self.assertTrue(i18n.issue_url().startswith(i18n.ISSUES_URL + "?title="))
            self.assertIn("%5Bja%5D", i18n.issue_url())
        finally:
            i18n.set_language("en")


if __name__ == "__main__":
    unittest.main()
