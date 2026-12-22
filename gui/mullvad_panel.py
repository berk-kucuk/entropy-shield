"""Mullvad mode: account and the location list, shown in place of the layers.

Everything here goes through core/mullvad.py, which runs the Mullvad VPN app's
own CLI.  The panel never blocks the GUI thread: each CLI call runs in a
_Job thread, and the tunnel state arrives from one long-running
``mullvad status --json listen`` (a 2-second poll only if that is missing).
Starred and recent locations, relay latency and the fastest location are this
panel's own additions.  The main window's Connect button drives
connect/disconnect; it listens to ``status_changed``.  Every other Mullvad
setting lives in the settings menu (gui/mullvad_settings.py).
"""
from __future__ import annotations

import subprocess
import time
from functools import lru_cache

from PyQt6.QtCore import QRectF, Qt, QThread, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import (
    QDesktopServices, QFont, QFontDatabase, QGuiApplication, QIcon, QPainter, QPixmap,
)
from PyQt6.QtWidgets import (
    QHBoxLayout, QLabel, QLineEdit, QMenu, QPushButton,
    QTreeWidgetItem, QVBoxLayout, QWidget,
)

from core import mullvad, worldmap
from core.config import cfg
from gui import icons
from gui.i18n import _ as _tr
from gui.location_list import (
    DATA, FIND, HEADING, MS, SUB, LocationTree,
)
from gui.settings_ui import Elided
from gui.themes import current as theme
from gui.widgets import GlassPanel

_EMOJI_FONT = "Noto Color Emoji"
_RECENT_KEPT, _RECENT_SHOWN = 8, 3       # some may be starred, which hides them


@lru_cache(maxsize=None)
def _flag_icon(code: str) -> QIcon | None:
    """The country's flag (regional-indicator emoji drawn with the colour
    emoji font Maze ships), or None when that font is missing."""
    code = (code or "").lower()
    if len(code) != 2 or not code.isalpha() or \
            _EMOJI_FONT not in QFontDatabase.families():
        return None
    flag = "".join(chr(0x1F1E6 + ord(ch) - ord("a")) for ch in code)
    dpr = QGuiApplication.primaryScreen().devicePixelRatio() if QGuiApplication.primaryScreen() else 1.0
    w, h = 22, 18
    pm = QPixmap(int(w * dpr), int(h * dpr))
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    f = QFont(_EMOJI_FONT)
    f.setPixelSize(15)
    p.setFont(f)
    p.drawText(QRectF(0, 0, w, h), Qt.AlignmentFlag.AlignCenter, flag)
    p.end()
    return QIcon(pm)


class _StatusStream(QThread):
    """``mullvad status --json listen``: a status for every change.

    Restarts the stream when it ends (the Mullvad service restarted).  Gives
    up, emitting ``failed``, when the CLI cannot stream at all (an older
    Mullvad); the panel then polls instead."""
    status = pyqtSignal(object)
    failed = pyqtSignal()

    def __init__(self):
        super().__init__()
        self._proc: subprocess.Popen | None = None
        self._stop = False

    def run(self) -> None:
        quick_fails = 0
        while not self._stop:
            started = time.monotonic()
            try:
                self._proc = subprocess.Popen(
                    mullvad.listen_command(), stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
            except OSError:
                self.failed.emit()
                return
            got = False
            for line in self._proc.stdout:
                if self._stop:
                    break
                line = line.strip()
                if line.startswith("{"):
                    got = True
                    st = mullvad.parse_event(line)
                    if st is not None:
                        self.status.emit(st)
            self._proc.wait()
            if self._stop:
                return
            # The daemon is down (or restarting): say so, then retry.
            self.status.emit(mullvad.status())
            if not got and time.monotonic() - started < 2:
                quick_fails += 1
                if quick_fails >= 3 and mullvad.available() \
                        and mullvad.status().state != "unavailable":
                    self.failed.emit()       # the daemon runs; the CLI cannot stream
                    return
            else:
                quick_fails = 0
            for _ in range(30):
                if self._stop:
                    return
                time.sleep(0.1)

    def stop(self) -> None:
        self._stop = True
        p = self._proc
        if p is not None and p.poll() is None:
            p.terminate()


class _Job(QThread):
    """Run one blocking call off the GUI thread."""
    done = pyqtSignal(bool, str, object)     # ok, error message, result

    def __init__(self, fn, *args):
        super().__init__()
        self._fn, self._args = fn, args

    def run(self) -> None:
        try:
            self.done.emit(True, "", self._fn(*self._args))
        except Exception as exc:  # noqa: BLE001 — reported to the user
            self.done.emit(False, str(exc), None)


class JobRunner:
    """Keeps _Job threads alive until they finish and reports failures."""

    def __init__(self, log, busy=None):
        self._log = log
        self._busy_cb = busy or (lambda _b: None)
        self._jobs: set[_Job] = set()

    @property
    def busy(self) -> bool:
        return bool(self._jobs)

    def run(self, fn, on_ok=None, on_err=None) -> None:
        job = _Job(fn)
        self._jobs.add(job)
        self._busy_cb(True)

        def _finish(ok: bool, err: str, result) -> None:
            # `done` is emitted from inside run(): the thread is still alive
            # for a moment after.  Dropping the last reference (or deleting it)
            # before it has returned destroys a running QThread, and Qt aborts
            # the whole app.  Wait for it to end first; it is only returning.
            job.wait()
            self._jobs.discard(job)
            job.deleteLater()
            self._busy_cb(bool(self._jobs))
            if ok:
                if on_ok:
                    on_ok(result)
            elif on_err:
                on_err(err)
            else:
                self._log(f"[ERR] Mullvad: {err}")
        job.done.connect(_finish)
        job.start()


def location_key(country: str = "", city: str = "", host: str = "") -> str:
    """The same form core.mullvad.Settings uses: "se", "se got", a hostname."""
    return host or " ".join(x for x in (country, city) if x)


DOWNLOAD_URL = "https://mullvad.net/download/vpn/linux"
ACCOUNT_URL = "https://mullvad.net/account"
DAEMON_CMD = "sudo systemctl enable --now mullvad-daemon"


class _EmptyState(QWidget):
    """A centred icon, title, text and actions for when the list cannot show:
    Mullvad missing, its service stopped, or no account logged in."""

    def __init__(self, parent=None):
        super().__init__(parent)
        v = QVBoxLayout(self)
        v.setContentsMargins(12, 6, 12, 6)
        v.setSpacing(8)
        v.addStretch()
        self._icon = QLabel()
        self._icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._title = QLabel()
        self._title.setObjectName("emptyTitle")
        self._title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._text = QLabel()
        self._text.setObjectName("emptyText")
        self._text.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._text.setWordWrap(True)
        self._text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        v.addWidget(self._icon)
        v.addWidget(self._title)
        v.addWidget(self._text)
        self._extra = QVBoxLayout()
        self._extra.setSpacing(8)
        v.addSpacing(4)
        v.addLayout(self._extra)
        self._buttons = QHBoxLayout()
        self._buttons.setSpacing(6)
        v.addLayout(self._buttons)
        v.addStretch()
        self._kind = ""

    @property
    def kind(self) -> str:
        return self._kind

    def show_state(self, kind: str, icon: str, title: str, text: str,
                   actions: list, extra: QWidget | None = None) -> None:
        """*actions*: (label, callback, primary) tuples."""
        self._kind = kind
        self._icon.setPixmap(icons.pixmap(icon, 34, theme()["text_muted"], stroke=1.5))
        self._title.setText(title)
        self._text.setText(text)
        for lay in (self._extra, self._buttons):
            while lay.count():
                item = lay.takeAt(0)
                w = item.widget()
                if w is not None and w is not getattr(self, "_kept", None):
                    w.deleteLater()
                elif w is not None:
                    w.setParent(None)
        if extra is not None:
            self._kept = extra
            self._extra.addWidget(extra)
            extra.show()
        self._buttons.addStretch()
        for label, cb, primary in actions:
            b = QPushButton(label)
            b.setObjectName("smallPrimaryBtn" if primary else "ghostBtn")
            b.setFixedHeight(34)
            if primary:
                b.setMinimumWidth(120)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(cb)
            self._buttons.addWidget(b)
        self._buttons.addStretch()


class MullvadPanel(GlassPanel):
    status_changed = pyqtSignal(object)      # mullvad.Status
    busy_changed = pyqtSignal(bool)
    favorites_changed = pyqtSignal()
    locations_changed = pyqtSignal()         # quick_locations() may differ now
    leak_test_requested = pyqtSignal()
    tor_browser_requested = pyqtSignal()
    tor_terminal_requested = pyqtSignal()
    tor_app_requested = pyqtSignal()

    def __init__(self, log=None):
        super().__init__()
        self._log = log or (lambda _m: None)
        self._jobs = JobRunner(self._log, self._on_busy)
        self._status = mullvad.Status()
        self._settings = mullvad.Settings()
        self._relays: list[mullvad.Country] = []
        self._poller: _Job | None = None
        self._stream: _StatusStream | None = None
        self._polling = False                # True once streaming proved impossible
        self._target = "exit"                # which multihop end the list sets
        self._ping: dict[str, float] = {}    # relay hostname → ms
        self._pinged: set[str] = set()       # places measured already
        self._measuring = False              # looking for the fastest location
        self._user_disconnect = 0.0          # when the user last asked to disconnect

        v = QVBoxLayout(self)
        v.setContentsMargins(18, 12, 14, 14)
        v.setSpacing(10)

        hdr = QHBoxLayout()
        hdr.setSpacing(6)
        self._title = QLabel(_tr("MULLVAD VPN"))    # only while there is no list
        self._title.setObjectName("sectionTitle")
        self._loc_lbl = Elided("")
        self._loc_lbl.setObjectName("layerName")
        self._loc_lbl.setVisible(False)
        self._leak_btn = QPushButton(" " + _tr("Leak test"))
        self._leak_btn.setObjectName("ghostBtn")
        self._leak_btn.setIconSize(icons.qsize(14))
        self._leak_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._leak_btn.setToolTip(_tr("Check that your IP address, DNS, IPv6 and UDP "
                                      "all go through Mullvad."))
        self._leak_btn.clicked.connect(self.leak_test_requested.emit)
        self._leak_btn.setEnabled(False)
        hdr.addWidget(self._title, 1)
        hdr.addWidget(self._loc_lbl, 1)
        self._target_btns: dict[str, QPushButton] = {}
        for key, text in (("exit", _tr("Exit")), ("entry", _tr("Entry"))):
            btn = QPushButton(text)
            btn.setObjectName("modeBtn")
            btn.setCheckable(True)
            btn.setVisible(False)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _c, k=key: self._set_target(k))
            hdr.addWidget(btn)
            self._target_btns[key] = btn
        hdr.addWidget(self._leak_btn)
        v.addLayout(hdr)

        # Not installed / service stopped / logged out.
        self._missing = _EmptyState()
        self._missing.setVisible(False)
        v.addWidget(self._missing, 1)

        self._body = QWidget()
        b = QVBoxLayout(self._body)
        b.setContentsMargins(0, 0, 0, 0)
        b.setSpacing(8)
        v.addWidget(self._body, 1)

        # ── account ───────────────────────────────────────────────────────────
        self._acct_lbl = QLabel()
        self._acct_lbl.setObjectName("layerDesc")
        b.addWidget(self._acct_lbl)

        self._login_row = QWidget()
        lr = QHBoxLayout(self._login_row)
        lr.setContentsMargins(0, 0, 0, 0)
        self._acct_edit = QLineEdit()
        self._acct_edit.setPlaceholderText(_tr("Mullvad account number"))
        self._acct_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self._acct_edit.returnPressed.connect(self._login)
        lr.addWidget(self._acct_edit, 1)
        self._login_row.setVisible(False)

        # ── Tor over Mullvad ──────────────────────────────────────────────────
        # The same per-app Tor as in Entropy mode (core/torify): its Tor runs as
        # the user, so here it connects through the Mullvad tunnel — VPN, then Tor.
        tor_row = QHBoxLayout()
        tor_row.setSpacing(2)
        tor_lbl = QLabel(_tr("Tor over Mullvad"))
        tor_lbl.setObjectName("layerDesc")
        tor_row.addWidget(tor_lbl)
        tor_row.addStretch()
        self._tor_btns = []
        for text, icon_name, tip, sig in (
                (_tr("Tor Browser"), "brand-torbrowser",
                 _tr("A fresh browser whose traffic goes through Tor, on top of Mullvad."),
                 self.tor_browser_requested),
                (_tr("Terminal"), "square-terminal",
                 _tr("A terminal whose commands go through Tor, on top of Mullvad."),
                 self.tor_terminal_requested),
                (_tr("Run an app…"), "waypoints",
                 _tr("Run an installed app through Tor, on top of Mullvad."),
                 self.tor_app_requested)):
            # Light text buttons, like "Leak test" above.
            btn = QPushButton(" " + text)
            btn.setObjectName("ghostBtn")
            btn.setIconSize(icons.qsize(14))
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setToolTip(tip)
            btn.setProperty("icon_name", icon_name)
            btn.clicked.connect(sig.emit)
            tor_row.addWidget(btn)
            self._tor_btns.append(btn)
        b.addLayout(tor_row)

        # ── location list ─────────────────────────────────────────────────────
        self._search = QLineEdit()
        self._search.setPlaceholderText(_tr("Search countries, cities and servers…"))
        self._search.setClearButtonEnabled(True)
        self._search.textChanged.connect(self._filter)
        b.addWidget(self._search)

        self._tree = LocationTree()
        # The window height is fixed (set by the Entropy layout), so the list
        # takes whatever room is left and scrolls; a tall minimum pushed its
        # bottom edge out of the panel, where it was cut off.
        self._tree.setMinimumHeight(110)
        self._tree.chosen.connect(self._on_item)
        self._tree.star_clicked.connect(self._on_star)
        self._tree.itemExpanded.connect(self._on_expanded)
        self._tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._tree.customContextMenuRequested.connect(self._context_menu)
        b.addWidget(self._tree, 1)

        # Fallback when the CLI cannot stream its status (older Mullvad).
        self._timer = QTimer(self, interval=2000)
        self._timer.timeout.connect(self.refresh)

    # ── lifecycle ─────────────────────────────────────────────────────────────

    def activate(self) -> None:
        """Shown: follow the tunnel state and load the account, settings and list."""
        muted = theme()["text_muted"]
        self._leak_btn.setIcon(icons.icon("shield-check", muted))
        for btn in self._tor_btns:
            btn.setIcon(icons.icon(btn.property("icon_name"), muted))
        self.refresh()
        self._start_stream()
        self.reload()

    def activate_stream_only(self) -> None:
        """Hidden (Entropy mode), but the window still needs to know whether
        Mullvad holds the network: follow its state without loading the list."""
        self.refresh()
        self._start_stream()

    def deactivate(self) -> None:
        self._timer.stop()
        if self._stream is not None:
            self._stream.stop()
            self._stream.wait(2000)
            self._stream = None

    def _start_stream(self) -> None:
        if self._polling:
            self._timer.start()
            return
        if self._stream is not None or not mullvad.available():
            if not mullvad.available():
                self._timer.start()       # notices an install later
            return
        self._stream = _StatusStream()
        self._stream.status.connect(lambda st: self._on_status(True, "", st))
        self._stream.failed.connect(self._on_stream_failed)
        self._stream.start()

    def _on_stream_failed(self) -> None:
        self._polling = True
        self._stream = None
        self._timer.start()

    def reload(self) -> None:
        if not mullvad.available():
            self._show_missing()
            return
        self._jobs.run(lambda: (mullvad.account(), mullvad.relays(), mullvad.settings()),
                       self._on_loaded, self._show_missing)

    def reload_settings(self) -> None:
        """Settings changed elsewhere (the settings overlay): redraw the list."""
        self._jobs.run(mullvad.settings, self._on_settings)

    def refresh(self) -> None:
        if self._poller is not None and self._poller.isRunning():
            return
        # Polling (no stream) while hidden in the tray: every 20 s, not 2 s.
        win = self.window()
        if self._timer.isActive() and win is not None and not win.isVisible():
            self._idle_ticks = (getattr(self, "_idle_ticks", 0) + 1) % 10
            if self._idle_ticks:
                return
        else:
            self._idle_ticks = 0
        self._poller = _Job(mullvad.status)
        self._poller.done.connect(self._on_status)
        self._poller.start()

    @property
    def status(self) -> "mullvad.Status":
        return self._status

    @property
    def relays(self) -> "list[mullvad.Country]":
        return self._relays

    @property
    def busy(self) -> bool:
        return self._jobs.busy

    # ── connect / disconnect (called by the main window) ──────────────────────

    def connect_vpn(self) -> None:
        self._user_disconnect = 0.0
        self._log("[MULLVAD] Connecting…")
        self._jobs.run(mullvad.connect, lambda _r: self.refresh())

    def disconnect_vpn(self) -> None:
        self._user_disconnect = time.monotonic()
        self._log("[MULLVAD] Disconnecting…")
        self._jobs.run(mullvad.disconnect, lambda _r: self.refresh())

    def release(self, on_done) -> None:
        """Hand the network back (no tunnel, no lockdown);
        on_done(ok, err, saved) where *saved* is what release turned off."""
        self._log("[MULLVAD] Releasing the network for the Entropy layers…")
        self._jobs.run(mullvad.release,
                       lambda saved: (self.refresh(), on_done(True, "", saved or {})),
                       lambda err: (self.refresh(), on_done(False, err, {})))

    def restore(self, saved: dict) -> None:
        """Back in Mullvad mode: switch lockdown/auto-connect on again."""
        on = [k for k, v in saved.items() if v]
        if not on:
            return
        self._log("[MULLVAD] Restoring " + ", ".join(k.replace("_", "-") for k in on) + ".")
        self._jobs.run(lambda: mullvad.restore(saved),
                       lambda _r: (self.reload_settings(), self.refresh()))

    # ── internals ─────────────────────────────────────────────────────────────

    def run_job(self, fn, on_ok=None, on_err=None) -> None:
        """Run a blocking Mullvad call off the GUI thread."""
        self._jobs.run(fn, on_ok, on_err)

    @property
    def settings(self) -> "mullvad.Settings":
        return self._settings

    def user_disconnected_recently(self, seconds: float = 15) -> bool:
        """Did the user ask for the last disconnect (not a drop)?"""
        return time.monotonic() - self._user_disconnect < seconds

    def _on_busy(self, busy: bool) -> None:
        self.busy_changed.emit(busy)

    def _show_list(self, on: bool) -> None:
        """The account and list, or the page that says why they cannot show."""
        self._missing.setVisible(not on)
        self._body.setVisible(on)
        self._leak_btn.setVisible(on)
        self._loc_lbl.setVisible(on)
        self._title.setVisible(not on)
        if not on:
            for btn in self._target_btns.values():
                btn.setVisible(False)

    def _show_missing(self, msg: str = "") -> None:
        """Mullvad cannot be used: not installed, or its service is stopped."""
        if not mullvad.available():
            self._missing.show_state(
                "missing", "download", _tr("Mullvad VPN is not installed"),
                _tr("Install the Mullvad VPN app (the mullvad-vpn package), "
                    "then check again."),
                [(_tr("Get Mullvad VPN"),
                  lambda: QDesktopServices.openUrl(QUrl(DOWNLOAD_URL)), True),
                 (_tr("Check again"), self.reload, False)])
        else:
            self._missing.show_state(
                "stopped", "power", _tr("The Mullvad service is not running"),
                (msg + "\n\n" if msg and "not running" not in msg else "")
                + _tr("Start it in a terminal:") + "\n" + DAEMON_CMD,
                [(_tr("Copy command"),
                  lambda: QGuiApplication.clipboard().setText(DAEMON_CMD), True),
                 (_tr("Check again"), self.reload, False)])
        self._show_list(False)

    def _show_login(self) -> None:
        self._missing.show_state(
            "login", "shield-check", _tr("Log in to Mullvad"),
            _tr("Enter your account number. The Mullvad service keeps it; "
                "Entropy Shield does not store it."),
            [(_tr("Log in"), self._login, True),
             (_tr("Create account"), self._create_account, False),
             (_tr("Buy time"), lambda: QDesktopServices.openUrl(QUrl(ACCOUNT_URL)), False)],
            extra=self._login_row)
        self._show_list(False)
        self._acct_edit.setFocus()

    def _create_account(self) -> None:
        self._jobs.run(mullvad.create_account, lambda _r: (
            self._log("[MULLVAD] New account created; it is logged in. "
                      "Add time to it on mullvad.net."), self.reload()))

    def _on_status(self, ok: bool, _err: str, st) -> None:
        if not ok or st is None:
            return
        self._status = st
        self._leak_btn.setEnabled(st.state == "connected")
        if st.state == "unavailable":
            if self._missing.kind not in ("missing", "stopped") or self._missing.isHidden():
                self._show_missing()
        elif self._missing.kind in ("missing", "stopped") and not self._missing.isHidden():
            self._show_list(True)
            self.reload()
        self.status_changed.emit(st)

    def _on_loaded(self, result) -> None:
        acct, relays, settings = result
        self._relays = relays
        if not acct.logged_in:
            self._settings = settings
            self._show_login()
            return
        self._show_list(True)
        text = _tr("Account active until {date}", date=acct.expiry.split(" ")[0] or "?")
        if acct.device:
            text += f"  ·  {acct.device}"
        self._acct_lbl.setText(text)
        self._on_settings(settings)

    def _on_settings(self, settings: "mullvad.Settings") -> None:
        self._settings = settings
        multihop = bool(settings.multihop)
        if not multihop:
            self._target = "exit"
        for k, btn in self._target_btns.items():
            btn.setVisible(multihop)
            btn.setChecked(k == self._target)
        self._fill_tree()

    def _set_target(self, target: str) -> None:
        self._target = target
        for k, btn in self._target_btns.items():
            btn.setChecked(k == target)
        self._fill_tree()

    def _relay_shown(self, r: "mullvad.Relay") -> bool:
        st = self._settings
        if st.ownership == "owned" and not r.owned:
            return False
        if st.ownership == "rented" and r.owned:
            return False
        return not st.providers or r.provider in st.providers

    def _fill_tree(self) -> None:
        st = self._settings
        current = st.entry if self._target == "entry" else st.location
        where = self._describe(current) or "—"
        self._loc_lbl.set_full(_tr("Entry server: {location}", location=where)
                              if self._target == "entry"
                              else _tr("Location: {location}", location=where))
        tree = self._tree
        open_keys = {it.data(0, DATA) for it in self._items() if it.isExpanded()}
        scroll = tree.verticalScrollBar().value()
        tree.clear()
        favs, recent = self._stored("mullvad_favorites"), self._stored("mullvad_recent")

        def _place(key: str) -> None:
            """A starred or recent location: its city or server, then where."""
            country, city, host = mullvad.location_parts(key)
            if host:
                name, sub = host, self._describe(" ".join(host.split("-")[:2]))
            else:
                name, _sep, sub = self._describe(key).partition(", ")
            tree.add(None, name, ("loc", country, city, host), sub, current=key == current,
                     star=key in favs, flag=_flag_icon(country or host[:2]))

        tree.add(None, _tr("Fastest location"), ("fastest",),
                 _tr("Measuring…") if self._measuring
                 else _tr("Measures nearby cities and picks the lowest latency"), icon="zap")
        if favs:
            tree.heading(_tr("FAVORITES"))
            for key in favs:
                _place(key)
        recent = [k for k in recent if k not in favs][:_RECENT_SHOWN]
        if recent:
            tree.heading(_tr("RECENT"))
            for key in recent:
                _place(key)
        if self._target == "exit" and st.custom_lists:
            tree.heading(_tr("CUSTOM LISTS"))
            for cl in st.custom_lists:
                tree.add(None, cl.name, ("list", cl.name), current=cl.name == current,
                         icon="layers")

        self._all_heading = tree.heading(_tr("ALL COUNTRIES"))
        for c in self._relays:
            cities = []
            for ci in c.cities:
                relays = [r for r in ci.relays if self._relay_shown(r)]
                if relays:
                    cities.append((ci, relays))
            if not cities:
                continue
            top = tree.add(None, c.name, ("loc", c.code, "", ""),
                           _tr("1 city") if len(cities) == 1
                           else _tr("{count} cities", count=len(cities)),
                           current=c.code == current, star=c.code in favs,
                           flag=_flag_icon(c.code), find=c.name)
            for ci, relays in cities:
                key = location_key(c.code, ci.code)
                ct = tree.add(top, ci.name, ("loc", c.code, ci.code, ""),
                              current=key == current, star=key in favs)
                for r in relays:
                    owner = _tr("Mullvad-owned") if r.owned else _tr("rented")
                    tree.add(ct, r.hostname, ("loc", "", "", r.hostname),
                             f"{r.provider}, {owner}", current=r.hostname == current,
                             star=r.hostname in favs)
        for it in self._items():
            if it.data(0, DATA) in open_keys and it.childCount():
                it.setExpanded(True)
        self._show_latency()
        self._filter(self._search.text())
        tree.verticalScrollBar().setValue(scroll)
        self._measure_shown()
        self.locations_changed.emit()

    def _items(self):
        """Every row, parents before children."""
        todo = [self._tree.topLevelItem(i) for i in range(self._tree.topLevelItemCount())]
        while todo:
            it = todo.pop()
            yield it
            todo.extend(it.child(i) for i in range(it.childCount()))

    @staticmethod
    def _stored(name: str) -> list[str]:
        return [k for k in (cfg().get(name) or []) if mullvad.valid_location_key(k)]

    # ── latency ───────────────────────────────────────────────────────────────

    def _relays_of(self, key: str) -> "list[mullvad.Relay]":
        country, city, host = mullvad.location_parts(key)
        return [r for c in self._relays for ci in c.cities for r in ci.relays
                if (r.hostname == host if host
                    else c.code == country and city in ("", ci.code))]

    def _measure_shown(self) -> None:
        """Measure the starred, recent and present locations, a few relays each.
        Not when the user hides Mullvad from the network: pings would show."""
        if self._settings.obfuscation not in ("", "auto", "automatic", "off"):
            return
        todo = []
        for key in (self._stored("mullvad_favorites")
                    + self._stored("mullvad_recent")[:_RECENT_SHOWN]):
            if key not in self._pinged:
                self._pinged.add(key)
                todo += self._relays_of(key)[:3]
        if todo:
            self._jobs.run(lambda: mullvad.ping_many(todo), self._on_pinged, lambda _e: None)

    def _on_expanded(self, item: QTreeWidgetItem) -> None:
        """Opening a country measures its relays once (a few seconds)."""
        if getattr(self, "_filtering", False):
            return                  # opened by the search, not by the user
        data = item.data(0, DATA)
        if not data or data[0] != "loc" or not data[1] or data[2]:
            return
        code = "all " + data[1]
        if code in self._pinged:
            return
        self._pinged.add(code)
        relays = self._relays_of(data[1])
        self._jobs.run(lambda: mullvad.ping_many(relays), self._on_pinged,
                       lambda _e: self._pinged.discard(code))

    def _on_pinged(self, result: dict) -> None:
        self._ping.update(result or {})
        self._show_latency()
        self.locations_changed.emit()

    def _show_latency(self) -> None:
        """Relays show their own time, cities and countries their fastest."""
        if not self._ping:
            return
        best: dict[str, float] = {}
        for c in self._relays:
            for ci in c.cities:
                for r in ci.relays:
                    ms = self._ping.get(r.hostname)
                    if ms is not None:
                        for key in (c.code, location_key(c.code, ci.code), r.hostname):
                            best[key] = min(ms, best.get(key, ms))
        for it in self._items():
            data = it.data(0, DATA)
            if data and data[0] == "loc":
                it.setData(0, MS, best.get(location_key(*data[1:])))

    def _pick_fastest(self) -> None:
        if self._measuring or not self._relays:
            return
        relays = mullvad.nearest_relays(
            [mullvad.Country(c.name, c.code, [
                mullvad.City(ci.name, ci.code, shown) for ci in c.cities
                if (shown := [r for r in ci.relays if self._relay_shown(r)])])
             for c in self._relays], worldmap.home())
        self._set_measuring(True)

        def done(result: dict) -> None:
            self._set_measuring(False)
            self._on_pinged(result)
            if not result:
                self._log("[!] No Mullvad server answered the latency test.")
                return
            host = min(result, key=result.get)
            for c in self._relays:
                for ci in c.cities:
                    if any(r.hostname == host for r in ci.relays):
                        self._log(f"[MULLVAD] Fastest: {ci.name}, {result[host]:.0f} ms.")
                        self._choose(("loc", c.code, ci.code, ""))
                        return
        self._jobs.run(lambda: mullvad.ping_many(relays), done,
                       lambda err: (self._set_measuring(False),
                                    self._log(f"[ERR] Mullvad: {err}")))

    def _set_measuring(self, on: bool) -> None:
        self._measuring = on
        top = self._tree.topLevelItem(0)
        if top is not None and top.data(0, DATA) == ("fastest",):
            top.setData(0, SUB, _tr("Measuring…") if on
                        else _tr("Measures nearby cities and picks the lowest latency"))

    # ── favourites ────────────────────────────────────────────────────────────

    def _on_star(self, item: QTreeWidgetItem) -> None:
        key = location_key(*item.data(0, DATA)[1:])
        self._set_favorite(key, key not in self._stored("mullvad_favorites"))

    def _context_menu(self, pos) -> None:
        item = self._tree.itemAt(pos)
        data = item.data(0, DATA) if item is not None else None
        if not data or data[0] != "loc":
            return
        key = location_key(*data[1:])
        menu = QMenu(self)
        if key in self._stored("mullvad_favorites"):
            act = menu.addAction(_tr("Remove from favorites"))
            act.triggered.connect(lambda: self._set_favorite(key, False))
        else:
            act = menu.addAction(_tr("Add to favorites"))
            act.triggered.connect(lambda: self._set_favorite(key, True))
        if self._stored("mullvad_recent"):
            menu.addAction(_tr("Clear recent locations")).triggered.connect(self._clear_recent)
        menu.exec(self._tree.viewport().mapToGlobal(pos))

    def _clear_recent(self) -> None:
        cfg().set("mullvad_recent", [])
        cfg().save()
        self._fill_tree()

    def _set_favorite(self, key: str, on: bool) -> None:
        favs = [k for k in (cfg().get("mullvad_favorites") or []) if k != key]
        if on:
            favs.append(key)
        cfg().set("mullvad_favorites", favs)
        cfg().save()
        self._fill_tree()
        self.favorites_changed.emit()

    def quick_locations(self, limit: int = 4) -> list[dict]:
        """What the panel widget offers: the starred locations, then recent ones."""
        if not self._relays:
            return []
        keys = list(dict.fromkeys(self._stored("mullvad_favorites")
                                  + self._stored("mullvad_recent")))
        at = self._status.hostname if self._status.state == "connected" else ""
        here = {at, " ".join(at.split("-")[:2]), at.split("-")[0]} if at else set()
        out = []
        for key in keys[:limit]:
            ms = [self._ping[r.hostname] for r in self._relays_of(key)
                  if r.hostname in self._ping]
            out.append({"key": key, "name": self._describe(key).partition(", ")[0],
                        "ms": round(min(ms)) if ms else 0, "current": key in here})
        return out

    def describe(self, key: str) -> str:
        return self._describe(key)

    def _describe(self, key: str) -> str:
        """'se got' → 'Gothenburg, Sweden'; list names and hostnames as they are."""
        parts = key.split()
        for c in self._relays:
            if parts and parts[0] == c.code:
                if len(parts) > 1:
                    for ci in c.cities:
                        if ci.code == parts[1]:
                            return f"{ci.name}, {c.name}"
                return c.name
        return key

    def _filter(self, text: str) -> None:
        text = text.strip().lower()

        def _show_all(item: QTreeWidgetItem) -> None:
            item.setHidden(False)
            for i in range(item.childCount()):
                _show_all(item.child(i))

        def _walk(item: QTreeWidgetItem) -> bool:
            if text in (item.data(0, FIND) or ""):
                _show_all(item)     # a matching country/city shows all under it
                item.setExpanded(False)
                return True
            hit = False
            for i in range(item.childCount()):
                hit = _walk(item.child(i)) or hit
            item.setHidden(not hit)
            item.setExpanded(hit)
            return hit

        tops = [self._tree.topLevelItem(i) for i in range(self._tree.topLevelItemCount())]
        was, self._searching = getattr(self, "_searching", False), bool(text)
        self._filtering = True
        try:
            if not text:
                if was:             # back from a search: everything, folded
                    for top in tops:
                        _show_all(top)
                    self._tree.collapseAll()
                return
            # Only the countries are searched; the groups above repeat them.
            countries = False
            for top in tops:
                if top.data(0, HEADING):
                    countries = top is self._all_heading
                    top.setHidden(True)
                elif countries:
                    _walk(top)
                else:
                    data = top.data(0, DATA)
                    top.setHidden(data[0] != "list" or text not in top.data(0, FIND))
        finally:
            self._filtering = False

    def _on_item(self, item: QTreeWidgetItem) -> None:
        data = item.data(0, DATA)
        if data == ("fastest",):
            self._pick_fastest()
        elif data:
            self._choose(data)

    def _choose(self, data: tuple) -> None:
        entry = self._target == "entry"
        if data[0] == "list":
            name = data[1]
            known = [cl.name for cl in self._settings.custom_lists]
            fn = lambda: mullvad.set_custom_list(name, known)
            label = name
        else:
            _kind, country, city, host = data
            fn = (lambda: mullvad.set_entry_location(country, city, host)) if entry \
                else (lambda: mullvad.set_location(country, city, host))
            label = location_key(country, city, host)
            recent = [k for k in self._stored("mullvad_recent") if k != label]
            cfg().set("mullvad_recent", [label, *recent][:_RECENT_KEPT])
            cfg().save()
        self._log(f"[MULLVAD] {'Entry' if entry else 'Location'} set to {label}.")
        # Moving while connected reconnects; Mullvad does that itself.
        self._jobs.run(fn, lambda _r: (self.reload_settings(), self.refresh()))

    def _login(self) -> None:
        number = self._acct_edit.text()
        if not number.strip():
            self._acct_edit.setFocus()
            return
        self._acct_edit.clear()
        self._jobs.run(lambda: mullvad.login(number), lambda _r: (
            self._log("[MULLVAD] Logged in."), self.reload()))
