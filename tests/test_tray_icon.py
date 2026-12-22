"""The tray icon: a drawing per state and panel, and what the menu sends."""
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["WAYLAND_DISPLAY"] = ""
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core import tray_helper as th  # noqa: E402
os.environ["QT_QPA_PLATFORM"] = "offscreen"      # the module picks a real one
app = th.QApplication.instance() or th.QApplication([])
LOGO = str(ROOT / "logos" / "oled.png")
STATES = ("disconnected", "connecting", "connected", "blocked")


class TrayIconTest(unittest.TestCase):
    def test_every_state_looks_different_on_both_panels(self):
        seen = []
        for dark in (True, False):
            for state in STATES:
                icon = th._state_icon(LOGO, state, dark)
                self.assertIsNotNone(icon, (state, dark))
                img = icon.pixmap(22, 22).toImage()
                self.assertEqual(img.pixelColor(0, 0).alpha(), 0)    # no tile
                self.assertNotIn(img, seen, (state, dark))
                seen.append(img)
        self.assertIsNone(th._state_icon(LOGO, "nonsense", True))

    def test_panel_tone(self):
        with tempfile.TemporaryDirectory() as d:
            def dark(desktop="KDE", **files):
                for f in ("plasmarc", "kdeglobals"):
                    Path(d, f).write_text(files.get(f, ""))
                with mock.patch.dict(os.environ, XDG_CONFIG_HOME=d,
                                     XDG_CURRENT_DESKTOP=desktop):
                    return th._panel_is_dark()
            light = "[Colors:Window]\nBackgroundNormal=239,240,241\n"
            self.assertFalse(dark(kdeglobals=light))
            self.assertTrue(dark(kdeglobals="[Colors:Window]\nBackgroundNormal=17,18,22\n"))
            self.assertTrue(dark(kdeglobals=light, plasmarc="[Theme]\nname=breeze-dark\n"))
            self.assertIsInstance(dark(kdeglobals="not a config"), bool)
            self.assertTrue(dark("ubuntu:GNOME", kdeglobals=light))

    def test_menu_follows_the_state(self):
        t = th.TrayHelper(LOGO)
        for state, sends in zip(STATES, ("connect", "disconnect", "disconnect", "connect")):
            t._on_cmd(state)
            with mock.patch("sys.stdout", io.StringIO()) as out:
                t._send_connect_toggle()
            self.assertEqual(out.getvalue(), sends + "\n", state)
            self.assertEqual(t._reconn_action.isVisible(), sends == "disconnect", state)


if __name__ == "__main__":
    unittest.main()
