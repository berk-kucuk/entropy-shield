"""Mullvad mode: account and the location list, shown in place of the layers.

Everything here goes through core/mullvad.py, which runs the Mullvad VPN app's
own CLI.  The panel never blocks the GUI thread: each CLI call runs in a
_Job thread, and the tunnel state is polled every two seconds while the panel
is shown.  The main window's Connect button drives connect/disconnect; it
listens to ``status_changed``.  Every other Mullvad setting lives in
gui/mullvad_settings.py, opened from the panel's header.
"""
from __future__ import annotations

from PyQt6.QtCore import Qt, QThread, QTimer, pyqtSignal
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QHBoxLayout, QLabel, QLineEdit, QPushButton, QSizePolicy, QTreeWidget,
    QTreeWidgetItem, QVBoxLayout, QWidget,
)

from core import mullvad
from gui import icons
from gui.i18n import _ as _tr
from gui.themes import current as theme
from gui.widgets import GlassPanel

_ROLE = Qt.ItemDataRole.UserRole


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


class MullvadPanel(GlassPanel):
    status_changed = pyqtSignal(object)      # mullvad.Status
    busy_changed = pyqtSignal(bool)
    settings_requested = pyqtSignal()

    def __init__(self, log=None):
        super().__init__()
        self._log = log or (lambda _m: None)
        self._jobs = JobRunner(self._log, self._on_busy)
        self._status = mullvad.Status()
        self._settings = mullvad.Settings()
        self._relays: list[mullvad.Country] = []
        self._poller: _Job | None = None
        self._target = "exit"                # which multihop end the list sets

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
        hdr.addWidget(title)
        hdr.addStretch()
        hdr.addWidget(self._settings_btn)
        v.addLayout(hdr)

        # Not installed / daemon not running.
        self._missing = QLabel()
        self._missing.setObjectName("layerDesc")
        self._missing.setWordWrap(True)
        self._missing.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._missing.setVisible(False)
        v.addWidget(self._missing)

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
        login_btn = QPushButton(_tr("Log in"))
        login_btn.setObjectName("toolBtn")
        login_btn.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        login_btn.clicked.connect(self._login)
        lr.addWidget(self._acct_edit, 1)
        lr.addWidget(login_btn)
        b.addWidget(self._login_row)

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
        self._tree.setAnimated(True)
        # The window height is fixed (set by the Entropy layout), so the list
        # takes whatever room is left and scrolls; a tall minimum pushed its
        # bottom edge out of the panel, where it was cut off.
        self._tree.setMinimumHeight(110)
        self._tree.itemClicked.connect(self._on_item)
        b.addWidget(self._tree, 1)

        self._timer = QTimer(self, interval=2000)
        self._timer.timeout.connect(self.refresh)

    # ── lifecycle ─────────────────────────────────────────────────────────────

    def activate(self) -> None:
        """Shown: start polling and load the account, settings and relay list."""
        self._settings_btn.setIcon(icons.icon("settings", theme()["text_muted"]))
        self._timer.start()
        self.refresh()
        self.reload()

    def deactivate(self) -> None:
        self._timer.stop()

    def reload(self) -> None:
        if not mullvad.available():
            self._show_missing(_tr("Mullvad VPN is not installed. Install the "
                                   "mullvad-vpn package first."))
            return
        self._jobs.run(lambda: (mullvad.account(), mullvad.relays(), mullvad.settings()),
                       self._on_loaded, self._show_missing)

    def reload_settings(self) -> None:
        """Settings changed elsewhere (the settings overlay): redraw the list."""
        self._jobs.run(mullvad.settings, self._on_settings)

    def refresh(self) -> None:
        if self._poller is not None and self._poller.isRunning():
            return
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
        lockdown = bool(self._settings.lockdown)
        self._log("[MULLVAD] Connecting…")
        self._jobs.run(lambda: mullvad.connect(lockdown), lambda _r: self.refresh())

    def disconnect_vpn(self) -> None:
        self._log("[MULLVAD] Disconnecting…")
        self._jobs.run(mullvad.disconnect, lambda _r: self.refresh())

    def release(self, on_done) -> None:
        """Hand the network back (no tunnel, no lockdown); on_done(ok, err)."""
        self._log("[MULLVAD] Releasing the network for the Entropy layers…")
        self._jobs.run(mullvad.release,
                       lambda _r: (self.refresh(), on_done(True, "")),
                       lambda err: (self.refresh(), on_done(False, err)))

    # ── internals ─────────────────────────────────────────────────────────────

    def _on_busy(self, busy: bool) -> None:
        self.busy_changed.emit(busy)

    def _show_missing(self, msg: str) -> None:
        self._missing.setText(msg)
        self._missing.setVisible(True)
        self._body.setVisible(False)

    def _on_status(self, ok: bool, _err: str, st) -> None:
        if not ok or st is None:
            return
        self._status = st
        if st.state == "unavailable":
            self._show_missing(_tr("The Mullvad service is not running. Start it with: "
                                   "sudo systemctl enable --now mullvad-daemon")
                               if mullvad.available() else
                               _tr("Mullvad VPN is not installed. Install the "
                                   "mullvad-vpn package first."))
        elif self._body.isHidden() and not self._missing.isHidden():
            self._missing.setVisible(False)
            self._body.setVisible(True)
            self.reload()
        self.status_changed.emit(st)

    def _on_loaded(self, result) -> None:
        acct, relays, settings = result
        self._missing.setVisible(False)
        self._body.setVisible(True)
        if acct.logged_in:
            text = _tr("Account active until {date}", date=acct.expiry.split(" ")[0] or "?")
            if acct.device:
                text += f"  ·  {acct.device}"
            self._acct_lbl.setText(text)
        else:
            self._acct_lbl.setText(_tr("Not logged in to Mullvad"))
        self._login_row.setVisible(not acct.logged_in)
        self._relays = relays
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
            it = QTreeWidgetItem(parent, [text])
            it.setData(0, _ROLE, data)
            if key and key == current:
                it.setFont(0, bold)
                it.setText(0, f"✓  {text}")
            return it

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
            for ci, relays in cities:
                ct = _item(ci_item, ci.name, ("loc", c.code, ci.code, ""),
                           location_key(c.code, ci.code))
                for r in relays:
                    owner = _tr("Mullvad-owned") if r.owned else _tr("rented")
                    _item(ct, f"{r.hostname}   ·   {r.provider}, {owner}",
                          ("loc", "", "", r.hostname), r.hostname)
        self._filter(self._search.text())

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

        for i in range(self._tree.topLevelItemCount()):
            top = self._tree.topLevelItem(i)
            _walk(top)
            if not text and top.data(0, _ROLE) is None:
                top.setExpanded(True)       # the custom-lists group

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
        self._acct_edit.clear()
        self._jobs.run(lambda: mullvad.login(number), lambda _r: (
            self._log("[MULLVAD] Logged in."), self.reload()))
