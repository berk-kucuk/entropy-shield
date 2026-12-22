"""Mullvad's event stream and what the window does when the tunnel is blocked,
driven off screen in a child process with a home folder of its own."""
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core import mullvad  # noqa: E402

CONNECTED = {"state": "connected", "details": {"location": {
    "city": "Stockholm", "country": "Sweden", "ipv4": "192.0.2.7"}}}
OFFLINE = {"state": "error", "details": {
    "cause": {"reason": "is_offline"}, "block_failure": None}}
# What `mullvad status --json listen` prints besides tunnel states.
OTHERS = [{"etag": "x", "countries": [{"name": "Sweden", "code": "se", "cities": []}]},
          {"relay_settings": {}, "allow_lan": True, "auto_connect": True},
          {"supported": True, "suggested_upgrade": None},
          {"cause": "updated", "new_state": {"logged_in": {}}}]


class EventTest(unittest.TestCase):
    def test_only_tunnel_states_count(self):
        for other in OTHERS + [{"state": "new"}, [], 3]:
            self.assertIsNone(mullvad.parse_event(json.dumps(other)), other)
        self.assertIsNone(mullvad.parse_event("not json"))
        self.assertEqual(mullvad.parse_event(json.dumps(CONNECTED)).city, "Stockholm")
        st = mullvad.parse_event(json.dumps(OFFLINE))
        self.assertEqual((st.state, st.error, st.locked_down), ("error", "is offline", True))


SCRIPT = textwrap.dedent("""
    import json, os, sys
    sys.path.insert(0, %r)
    from PyQt6.QtWidgets import QApplication
    from PyQt6.QtTest import QTest
    app = QApplication([])
    from core import mullvad
    from core.config import cfg
    cfg().set("autostart", False)
    cfg().set("mode", "mullvad")
    ST = mullvad.Status
    calls, now = [], [ST(state="connected", city="Stockholm")]
    mullvad.available = lambda: True
    mullvad.account = lambda: mullvad.Account(logged_in=True, expiry="2030-01-01 1")
    mullvad.settings = lambda: mullvad.Settings(lockdown=False)
    mullvad.relays = lambda: []
    mullvad.status = lambda: now[0]
    for f in ("connect", "disconnect", "reconnect"):
        setattr(mullvad, f, lambda f=f: calls.append(f))
    feed = os.environ["FEED"]
    mullvad.listen_command = lambda: ["sh", "-c", 'cat "$1"; exec sleep 60', "sh", feed]
    import gui.main_window as M
    M.MainWindow._build_tray = lambda self: setattr(self, "_tray_proc", None)
    M.MainWindow._MULLVAD_RETRY = (1, 2)
    notes = []
    M.MainWindow._notify = lambda self, title, *a: notes.append(title)
    w = M.MainWindow(); w.show()
    w._mode = "mullvad"; w._show_mode("mullvad")
    seen = []
    w._mullvad.status_changed.connect(lambda st: seen.append(st.state))
    QTest.qWait(1500)
    out = {"stream": [sorted(set(seen)), w._mullvad.status.state, list(calls)]}

    def go(state, **kw):
        now[0] = ST(state=state, **kw)
        w._mullvad._on_status(True, "", now[0])

    def took(ms):
        got = calls[:]; calls.clear(); QTest.qWait(ms)
        return calls[:]

    # A real block: connected again by itself, and the button connects.
    notes.clear(); go("error", error="start tunnel error")
    out["button"] = [w._connect_btn.text(), w._connect_btn.isChecked()]
    out["first"] = [took(1400), notes[:]]
    go("connecting"); go("disconnecting"); go("error", error="start tunnel error")
    out["second"] = [took(1300), notes[:], took(1100)]
    go("connected")
    out["healed"] = [took(1500), w._mullvad_retries]

    # Pressing the button while blocked does what it says, in the window and
    # from the panel widget.
    cfg().set("auto_reconnect", "enabled", False)
    go("error", error="start tunnel error")
    out["off"] = took(1500)
    w._connect_btn.click(); out["click"] = took(300)
    w.run_remote_command("toggle"); out["widget"] = took(300)
    cfg().set("auto_reconnect", "enabled", True)

    # The user's own disconnect stays disconnected.
    go("connected"); w._connect_btn.click(); out["disconnect"] = took(300)
    go("disconnecting"); go("disconnected"); out["stays"] = took(1500)
    # ... and one asked for while blocked stops the retries.
    go("connected"); w._mullvad._user_disconnect = 0; go("error", error="x")
    w.run_remote_command("disconnect"); out["blocked_disconnect"] = took(300)
    go("disconnected"); out["blocked_stays"] = took(1500)
    # An expired account is not hammered.
    w._mullvad._user_disconnect = 0
    go("error", error="auth failed"); out["auth"] = took(1500)

    # Reconnect: only offered with a connection; the same from everywhere.
    b = w._reconnect_btn
    go("disconnected"); shown = [b.isVisible()]
    go("connected"); shown.append(b.isVisible() and b.isEnabled())
    calls.clear(); b.click(); one = took(300)
    calls.clear(); w.run_remote_command("reconnect"); two = took(300)
    go("connecting"); shown.append(b.isVisible())
    go("error", error="auth failed"); shown.append(b.isVisible())
    calls.clear(); w.run_remote_command("reconnect"); three = took(300)
    out["reconnect"] = [shown, one, two, three]
    # Entropy: disconnect, then connect with the same layers.
    go("disconnected"); w._finish_mode_switch("entropy")
    real, steps = w._start_worker, []
    w._start_worker = lambda a, l: steps.append([a, l])
    w._connected, w._active_layers = True, ["tor"]
    w._render_entropy_state(); vis = b.isVisible() and b.isEnabled()
    b.click(); waiting = b.isVisible()
    w._on_worker_done(True, "disconnect"); QTest.qWait(400)
    out["entropy_reconnect"] = [vis, waiting, [a for a, _ in steps],
                                steps[-1][1] == w._layers_selected()]
    w._start_worker, w._connected = real, False
    w._render_entropy_state(); out["gone"] = b.isVisible()

    # Without its app the mode is locked, whoever asks; installing unlocks it.
    go("disconnected"); w._finish_mode_switch("entropy")
    mullvad.available = lambda: False
    w._mullvad.deactivate(); go("unavailable")
    w._mode_btns["mullvad"].click()
    out["locked"] = [w._mullvad_locked, w._mode, w._problem.isVisible(),
                     cfg().get("mode")]
    calls.clear(); cfg().set("mode", "mullvad"); w._show_mode("mullvad")
    started = []
    w._start_worker = lambda *a: started.append(a)
    w._auto_connect()
    out["no_tor_instead"] = [w._mode, started, calls[:]]
    mullvad.available = lambda: True
    go("disconnected")
    out["unlocked"] = [w._mullvad_locked, w._mode, w._problem.isVisible()]
    print("OUT" + json.dumps(out)); sys.stdout.flush()
    w._mullvad.deactivate(); os._exit(0)
""") % str(ROOT)


class WindowTest(unittest.TestCase):
    def test_block_and_buttons(self):
        with tempfile.TemporaryDirectory() as home:
            feed = os.path.join(home, "feed")
            Path(feed).write_text("\n".join(json.dumps(x) for x in [CONNECTED] + OTHERS) + "\n")
            env = dict(os.environ, QT_QPA_PLATFORM="offscreen", HOME=home, FEED=feed,
                       XDG_CONFIG_HOME=home + "/.config", XDG_DATA_HOME=home + "/data",
                       XDG_RUNTIME_DIR=home, LANG="C", LANGUAGE="en")
            r = subprocess.run([sys.executable, "-c", SCRIPT], capture_output=True,
                               text=True, timeout=60, env=env)
        line = next((x for x in r.stdout.splitlines() if x.startswith("OUT")), None)
        self.assertIsNotNone(line, r.stderr[-2000:])
        out = json.loads(line[3:])
        self.assertEqual(out["stream"], [["connected"], "connected", []])
        self.assertEqual(out["button"][1], False)
        self.assertEqual(out["first"], [["connect"], []])
        self.assertEqual(out["second"][0], [])          # waits longer each time
        self.assertEqual(len(out["second"][1]), 1)      # says so once
        self.assertEqual(out["second"][2], ["connect"])
        self.assertEqual(out["healed"], [[], 0])
        self.assertEqual(out["off"], [])
        self.assertEqual(out["click"], ["connect"])
        self.assertEqual(out["widget"], ["connect"])
        self.assertEqual(out["disconnect"], ["disconnect"])
        self.assertEqual(out["stays"], [])
        self.assertEqual(out["blocked_disconnect"], ["disconnect"])
        self.assertEqual(out["blocked_stays"], [])
        self.assertEqual(out["auth"], [])
        self.assertEqual(out["reconnect"], [[False, True, True, False],
                                            ["reconnect"], ["reconnect"], ["connect"]])
        self.assertEqual(out["entropy_reconnect"],
                         [True, True, ["disconnect", "connect"], True])
        self.assertFalse(out["gone"])
        self.assertEqual(out["locked"], [True, "entropy", True, "entropy"])
        self.assertEqual(out["no_tor_instead"], ["entropy", [], []])
        self.assertEqual(out["unlocked"], [False, "mullvad", False])


if __name__ == "__main__":
    unittest.main()
