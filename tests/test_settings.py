"""The settings menu, driven off screen in a child process with a home folder
of its own: what is written, what is not, and that everything can be found."""
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

SCRIPT = textwrap.dedent("""
    import json, os, sys
    sys.path.insert(0, %r)
    from PyQt6.QtCore import QPoint, QPointF, Qt
    from PyQt6.QtGui import QWheelEvent
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QApplication, QWidget
    app = QApplication(sys.argv)
    from core import autostart, mullvad
    from core.config import _FILE, cfg
    # The real Mullvad and the daemon stay out of this.
    calls = []
    mullvad.available = lambda: True
    mullvad.settings = lambda: mullvad.Settings(lockdown=False)
    mullvad.account = lambda: mullvad.Account()
    mullvad.devices = lambda: []
    mullvad.version = lambda: "1"
    mullvad.relays = lambda: []
    mullvad.excluded_pids = lambda: []
    mullvad.set_flag = lambda k, v: calls.append([k, v])
    from gui import settings_panel
    from gui.settings_ui import find
    settings_panel._daemon_status = lambda: ("ok", "ok")
    root = QWidget(); root.resize(560, 800); root.show()
    s = settings_panel.SettingsPanel(root, lambda _m: None)
    saved = []
    s.saved.connect(lambda c: saved.append(sorted(map(list, c))))
    out = {}

    s.open()
    QTest.qWait(400)
    out["untouched"] = [saved[:], _FILE.exists()]
    for key in s.pages:
        s._go(key)
        assert s._stack.currentWidget() is s._areas[key]
    QTest.qWait(300)
    out["after_browsing"] = saved[:]

    def control(page, title):
        e = next(e for e in s.pages[page].entries if e.title == title)
        row = e.label.parentWidget()
        return row.layout().itemAt(0).layout().itemAt(1).widget()

    # A switch is written at once, alone; a value changed elsewhere survives.
    cfg().set("mac_randomize", True)
    QTest.mouseClick(control("protection", "Kill Switch"), Qt.MouseButton.LeftButton)
    QTest.qWait(300)
    disk = json.loads(_FILE.read_text())
    out["switch"] = [saved[-1], disk["kill_switch"], disk["mac_randomize"]]

    # Two services on one port: said, not saved; saved once it is resolved.
    s._go("tor")
    dns, socks = control("tor", "DNS Port"), control("tor", "SOCKS Port")
    free = cfg().get("tor", "socks_port")
    n = len(saved)
    dns.setValue(free)
    QTest.qWait(300)
    out["conflict"] = [len(saved) - n, cfg().get("tor", "dns_port") == free,
                       s._notice.isVisible()]
    socks.setValue(9555)
    QTest.qWait(300)
    out["resolved"] = [cfg().get("tor", "dns_port") == free,
                       cfg().get("tor", "socks_port"), s._notice.isVisible()]

    # Typed text is kept when the menu is closed right away.
    control("tor", "Exit Nodes").setText("{de}")
    s.close_panel()
    out["typed"] = cfg().get("tor", "exit_nodes")
    QTest.qWait(500)
    out["closed"] = not s.isVisible()

    # Scrolling the page leaves the number under the pointer alone.
    s.open("tor")
    QTest.qWait(400)
    before = socks.value()
    app.sendEvent(socks, QWheelEvent(
        QPointF(5, 5), QPointF(socks.mapToGlobal(QPoint(5, 5))), QPoint(), QPoint(0, 120),
        Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase, False))
    out["wheel"] = socks.value() == before

    # Search: by name and by words of the explanation, both split halves.
    pages = list(s.pages.values())
    out["find"] = [[e.page.key for e in find(pages, q)][:1]
                   for q in ("lockdown", "exit nodes", "SOCKS port", "zzz")]
    out["split"] = sorted({e.segment for e in find(pages, "domains outside")})
    s._go()
    s._search.setText("domains outside tor")
    e = next(x for x in find(pages, "domains outside tor"))
    s._reveal(e)
    out["reveal"] = [s._stack.currentWidget() is s._areas["split"], e.label.isVisible()]

    # A Mullvad switch goes to Mullvad, not to the config.
    n = len(saved)
    s._go("vpn")
    QTest.qWait(400)
    QTest.mouseClick(control("vpn", "Lockdown mode"), Qt.MouseButton.LeftButton)
    QTest.qWait(400)
    out["mullvad"] = [calls, len(saved) - n]

    # Escape: page, menu (search cleared), closed.
    s._on_escape()
    out["escape"] = [s._stack.currentWidget() is s._home]
    s._on_escape(); s._on_escape()
    QTest.qWait(500)
    out["escape"].append(s.isVisible())

    # Without Mullvad its settings are neither listed nor found.
    mullvad.available = lambda: False
    s.open()
    s._search.setText("lockdown")
    out["no_mullvad"] = [any(w.isVisibleTo(s._menu) for w in s._groups["mullvad"]),
                         s._results.itemAt(0).widget().objectName()]
    print("OUT" + json.dumps(out))
    sys.stdout.flush()
    os._exit(0)
""") % ROOT


class SettingsMenuTest(unittest.TestCase):
    def test_menu(self):
        with tempfile.TemporaryDirectory() as home:
            env = dict(os.environ, QT_QPA_PLATFORM="offscreen", HOME=home,
                       XDG_CONFIG_HOME=os.path.join(home, ".config"),
                       XDG_DATA_HOME=os.path.join(home, ".local/share"))
            r = subprocess.run([sys.executable, "-c", SCRIPT], capture_output=True,
                               text=True, timeout=120, env=env)
        line = next((x for x in r.stdout.splitlines() if x.startswith("OUT")), None)
        self.assertIsNotNone(line, r.stderr[-3000:])
        self.assertEqual(json.loads(line[3:]), {
            "untouched": [[], False], "after_browsing": [],
            "switch": [[["kill_switch"]], False, True],
            "conflict": [0, False, True], "resolved": [True, 9555, False],
            "typed": "{de}", "closed": True, "wheel": True,
            "find": [["vpn"], ["tor"], ["tor"], []], "split": [0, 1],
            "reveal": [True, True], "mullvad": [[["lockdown", True]], 0],
            "escape": [True, False], "no_mullvad": [False, "settingHint"],
        })


if __name__ == "__main__":
    unittest.main()
