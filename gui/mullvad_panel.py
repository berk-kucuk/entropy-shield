"""Mullvad mode: account and the location list, shown in place of the layers.

Everything here goes through core/mullvad.py, which runs the Mullvad VPN app's
own CLI.  The panel never blocks the GUI thread: each CLI call runs in a
_Job thread, and the tunnel state arrives from one long-running
``mullvad status --json listen`` (a 2-second poll only if that is missing).
Starred locations and relay latency are this panel's own additions.  The main window's Connect button drives connect/disconnect; it
listens to ``status_changed``.  Every other Mullvad setting lives in
gui/mullvad_settings.py, opened from the panel's header.
"""
from __future__ import annotations

import subprocess
import time

from functools import lru_cache

from PyQt6.QtCore import QRectF, QSize, Qt, QThread, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import (
    QColor, QDesktopServices, QFont, QFontDatabase, QGuiApplication, QIcon, QPainter, QPixmap,
)
from PyQt6.QtWidgets import (
    QHBoxLayout, QLabel, QLineEdit, QMenu, QPushButton, QSizePolicy, QTreeWidget,
    QTreeWidgetItem, QVBoxLayout, QWidget,
)

from core import mullvad
from core.config import cfg
from gui import icons
from gui.i18n import _ as _tr
from gui.themes import current as theme
from gui.widgets import GlassPanel

_ROLE = Qt.ItemDataRole.UserRole
_BASE = Qt.ItemDataRole.UserRole + 1        # the item's text without latency

_EMOJI_FONT = "Noto Color Emoji"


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


def latency_tier(ms: float) -> str:
    """'fast' under 50 ms, 'ok' under 150 ms, else 'slow'."""
    return "fast" if ms < 50 else "ok" if ms < 150 else "slow"


@lru_cache(maxsize=None)
def _dot_icon(tier: str) -> QIcon:
    rgb = {"fast": (34, 197, 94), "ok": (234, 179, 8)}.get(tier, (239, 68, 68))
    dpr = QGuiApplication.primaryScreen().devicePixelRatio() if QGuiApplication.primaryScreen() else 1.0
    pm = QPixmap(int(14 * dpr), int(14 * dpr))
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(*rgb))
    p.drawEllipse(QRectF(4, 4, 6, 6))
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
                    self.status.emit(mullvad.parse_status(line))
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
    settings_requested = pyqtSignal()
    favorites_changed = pyqtSignal()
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
        self._pinged: set[str] = set()       # country codes measured already
        self._user_disconnect = 0.0          # when the user last asked to disconnect

        v = QVBoxLayout(self)
        v.setContentsMargins(18, 12, 14, 14)
        v.setSpacing(10)

        hdr = QHBoxLayout()
        title = QLabel(_tr("MULLVAD VPN"))
        title.setObjectName("sectionTitle")
        self._settings_btn = QPushButton(" " + _tr("Mullvad settings"))
        self._settings_btn.setObjectName("ghostBtn")
        self._settings_btn.setIconSize(icons.qsize(14))
        self._settings_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._settings_btn.clicked.connect(self.settings_requested.emit)
        self._leak_btn = QPushButton(" " + _tr("Leak test"))
        self._leak_btn.setObjectName("ghostBtn")
        self._leak_btn.setIconSize(icons.qsize(14))
        self._leak_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._leak_btn.setToolTip(_tr("Check that your IP address, DNS, IPv6 and UDP "
                                      "all go through Mullvad."))
        self._leak_btn.clicked.connect(self.leak_test_requested.emit)
        self._leak_btn.setEnabled(False)
        hdr.addWidget(title)
        hdr.addStretch()
        hdr.addWidget(self._leak_btn)
        hdr.addWidget(self._settings_btn)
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
            # Light text buttons, like "Leak test" / "Mullvad settings" above.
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
        loc_hdr = QHBoxLayout()
        loc_hdr.setSpacing(6)
        self._loc_lbl = QLabel()
        self._loc_lbl.setObjectName("layerName")
        loc_hdr.addWidget(self._loc_lbl, 1)
        self._target_btns: dict[str, QPushButton] = {}
        for key, text in (("exit", _tr("Exit")), ("entry", _tr("Entry"))):
            btn = QPushButton(text)
            btn.setObjectName("modeBtn")
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _c, k=key: self._set_target(k))
            loc_hdr.addWidget(btn)
            self._target_btns[key] = btn
        b.addLayout(loc_hdr)

        self._search = QLineEdit()
        self._search.setPlaceholderText(_tr("Search countries, cities and servers…"))
        self._search.setClearButtonEnabled(True)
        self._search.textChanged.connect(self._filter)
        b.addWidget(self._search)

        self._tree = QTreeWidget()
        self._tree.setObjectName("locationTree")
        self._tree.setHeaderHidden(True)
        self._tree.setRootIsDecorated(True)
        self._tree.setUniformRowHeights(True)
        self._tree.setIconSize(QSize(22, 18))
        self._tree.setAnimated(True)
        # The window height is fixed (set by the Entropy layout), so the list
        # takes whatever room is left and scrolls; a tall minimum pushed its
        # bottom edge out of the panel, where it was cut off.
        self._tree.setMinimumHeight(110)
        self._tree.itemClicked.connect(self._on_item)
        self._tree.itemExpanded.connect(self._on_expanded)
        self._tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._tree.customContextMenuRequested.connect(self._context_menu)
        self._tree.setToolTip(_tr("Right-click a location to star it. Latency is "
                                  "measured when you open a country."))
        b.addWidget(self._tree, 1)

        # Fallback when the CLI cannot stream its status (older Mullvad).
        self._timer = QTimer(self, interval=2000)
        self._timer.timeout.connect(self.refresh)

    # ── lifecycle ─────────────────────────────────────────────────────────────

    def activate(self) -> None:
        """Shown: follow the tunnel state and load the account, settings and list."""
        muted = theme()["text_muted"]
        self._settings_btn.setIcon(icons.icon("settings", muted))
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
        self._missing.setVisible(True)
        self._body.setVisible(False)
        self._leak_btn.setVisible(False)
        self._settings_btn.setVisible(False)

    def _show_login(self) -> None:
        self._missing.show_state(
            "login", "shield-check", _tr("Log in to Mullvad"),
            _tr("Enter your account number. The Mullvad service keeps it; "
                "Entropy Shield does not store it."),
            [(_tr("Log in"), self._login, True),
             (_tr("Create account"), self._create_account, False),
             (_tr("Buy time"), lambda: QDesktopServices.openUrl(QUrl(ACCOUNT_URL)), False)],
            extra=self._login_row)
        self._missing.setVisible(True)
        self._body.setVisible(False)
        self._leak_btn.setVisible(False)
        self._settings_btn.setVisible(True)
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
            self._missing.setVisible(False)
            self._body.setVisible(True)
            self.reload()
        self.status_changed.emit(st)

    def _on_loaded(self, result) -> None:
        acct, relays, settings = result
        self._relays = relays
        if not acct.logged_in:
            self._settings = settings
            self._show_login()
            return
        self._missing.setVisible(False)
        self._body.setVisible(True)
        self._leak_btn.setVisible(True)
        self._settings_btn.setVisible(True)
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
        self._loc_lbl.setText(_tr("Entry server: {location}", location=where)
                              if self._target == "entry"
                              else _tr("Location: {location}", location=where))
        self._tree.clear()
        bold = QFont(self._tree.font())
        bold.setBold(True)

        def _item(parent, text: str, data: tuple, key: str):
            if key and key == current:
                text = f"✓  {text}"
            it = QTreeWidgetItem(parent, [text])
            it.setData(0, _ROLE, data)
            it.setData(0, _BASE, text)
            if key and key == current:
                it.setFont(0, bold)
            return it

        favs = [k for k in (cfg().get("mullvad_favorites") or [])
                if mullvad.valid_location_key(k)]
        if favs:
            group = QTreeWidgetItem(self._tree, [_tr("Favorites")])
            group.setFlags(Qt.ItemFlag.ItemIsEnabled)
            for key in favs:
                country, city, host = mullvad.location_parts(key)
                fav = _item(group, f"★  {self._describe(key)}", ("loc", country, city, host), key)
                flag = _flag_icon(country)
                if flag is not None and not host:
                    fav.setIcon(0, flag)
            group.setExpanded(True)

        if self._target == "exit" and st.custom_lists:
            group = QTreeWidgetItem(self._tree, [_tr("Custom lists")])
            group.setFlags(Qt.ItemFlag.ItemIsEnabled)
            for cl in st.custom_lists:
                _item(group, cl.name, ("list", cl.name), cl.name)
            group.setExpanded(True)

        for c in self._relays:
            cities = []
            for ci in c.cities:
                relays = [r for r in ci.relays if self._relay_shown(r)]
                if relays:
                    cities.append((ci, relays))
            if not cities:
                continue
            ci_item = _item(self._tree, c.name, ("loc", c.code, "", ""), c.code)
            flag = _flag_icon(c.code)
            if flag is not None:
                ci_item.setIcon(0, flag)
            for ci, relays in cities:
                ct = _item(ci_item, ci.name, ("loc", c.code, ci.code, ""),
                           location_key(c.code, ci.code))
                for r in relays:
                    owner = _tr("Mullvad-owned") if r.owned else _tr("rented")
                    _item(ct, f"{r.hostname}   ·   {r.provider}, {owner}",
                          ("loc", "", "", r.hostname), r.hostname)
        self._show_latency()
        self._filter(self._search.text())

    # ── latency ───────────────────────────────────────────────────────────────

    def _on_expanded(self, item: QTreeWidgetItem) -> None:
        """Opening a country measures its relays once (a few seconds)."""
        if getattr(self, "_filtering", False):
            return                  # opened by the search, not by the user
        data = item.data(0, _ROLE)
        if not data or data[0] != "loc" or not data[1] or data[2]:
            return
        code = data[1]
        if code in self._pinged:
            return
        self._pinged.add(code)
        relays = [r for c in self._relays if c.code == code
                  for ci in c.cities for r in ci.relays]
        self._jobs.run(lambda: mullvad.ping_many(relays), self._on_pinged,
                       lambda _e: self._pinged.discard(code))

    def _on_pinged(self, result: dict) -> None:
        self._ping.update(result or {})
        self._show_latency()

    def _show_latency(self) -> None:
        if not self._ping:
            return

        def _walk(item: QTreeWidgetItem) -> float | None:
            best = None
            for i in range(item.childCount()):
                ms = _walk(item.child(i))
                if ms is not None and (best is None or ms < best):
                    best = ms
            data = item.data(0, _ROLE)
            if data and data[0] == "loc" and data[3]:
                best = self._ping.get(data[3])
            base = item.data(0, _BASE)
            # Cities show their fastest relay, relays their own time.
            if base is not None and data and data[0] == "loc" and (data[2] or data[3]):
                item.setText(0, f"{base}   ·   {best:.0f} ms" if best is not None else base)
                item.setIcon(0, _dot_icon(latency_tier(best)) if best is not None else QIcon())
            return best

        for i in range(self._tree.topLevelItemCount()):
            _walk(self._tree.topLevelItem(i))

    # ── favourites ────────────────────────────────────────────────────────────

    def _context_menu(self, pos) -> None:
        item = self._tree.itemAt(pos)
        data = item.data(0, _ROLE) if item is not None else None
        if not data or data[0] != "loc":
            return
        key = location_key(data[1], data[2], data[3])
        favs = list(cfg().get("mullvad_favorites") or [])
        menu = QMenu(self)
        if key in favs:
            act = menu.addAction(_tr("Remove from favorites"))
            act.triggered.connect(lambda: self._set_favorite(key, False))
        else:
            act = menu.addAction(_tr("Add to favorites"))
            act.triggered.connect(lambda: self._set_favorite(key, True))
        menu.exec(self._tree.viewport().mapToGlobal(pos))

    def _set_favorite(self, key: str, on: bool) -> None:
        favs = [k for k in (cfg().get("mullvad_favorites") or []) if k != key]
        if on:
            favs.append(key)
        cfg().set("mullvad_favorites", favs)
        cfg().save()
        self._fill_tree()
        self.favorites_changed.emit()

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
            own = bool(text) and text in item.text(0).lower()
            if not text or own:
                _show_all(item)     # a matching country/city shows all under it
                if text:
                    item.setExpanded(False)
                return True
            hit = False
            for i in range(item.childCount()):
                hit = _walk(item.child(i)) or hit
            item.setHidden(not hit)
            item.setExpanded(hit)
            return hit

        self._filtering = True
        try:
            for i in range(self._tree.topLevelItemCount()):
                top = self._tree.topLevelItem(i)
                _walk(top)
                if not text and top.data(0, _ROLE) is None:
                    top.setExpanded(True)       # the favourites / custom-lists groups
        finally:
            self._filtering = False

    def _on_item(self, item: QTreeWidgetItem, _col: int) -> None:
        data = item.data(0, _ROLE)
        if not data:
            return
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
