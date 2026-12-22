"""Mullvad's pages of the settings menu (gui/settings_panel.py).

Values are read from Mullvad's settings file (core.mullvad.settings) and every
change goes straight to Mullvad through its CLI, so there is nothing to save:
a switch takes effect when it is flipped, the way it does in Mullvad's app.
"""
from __future__ import annotations

import os

from PyQt6.QtCore import QObject, Qt, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices, QIcon
from PyQt6.QtWidgets import (
    QComboBox, QDialog, QHBoxLayout, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QMessageBox, QPushButton, QVBoxLayout, QWidget,
)

from core import mullvad
from core.config import cfg
from core.torify import apps
from gui.domain_list import DomainList
from gui.i18n import _ as _tr
from gui.mullvad_panel import JobRunner
from gui.settings_ui import Page, button, hint, spinbox
from gui.widgets import ToggleSwitch

ACCOUNT_URL = "https://mullvad.net/account"

_OBFUSCATION = (
    ("auto", _tr("Automatic")), ("off", _tr("Off")),
    ("wireguard-port", _tr("WireGuard port")), ("udp2tcp", "UDP-over-TCP"),
    ("shadowsocks", "Shadowsocks"), ("quic", "QUIC"), ("lwo", "LWO"),
)
_IP_VERSIONS = (("any", _tr("Automatic")), ("ipv4", "IPv4"), ("ipv6", "IPv6"))
_OWNERSHIP = (("any", _tr("Any")), ("owned", _tr("Mullvad-owned only")),
              ("rented", _tr("Rented only")))
_BLOCKERS = (
    ("ads", _tr("Ads")), ("trackers", _tr("Trackers")), ("malware", _tr("Malware")),
    ("gambling", _tr("Gambling")), ("adult_content", _tr("Adult content")),
    ("social_media", _tr("Social media")),
)


def _proc_name(pid: int) -> str:
    try:
        with open(f"/proc/{pid}/comm", encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return "?"


class _AppPicker(QDialog):
    """Pick an installed app to start outside the Mullvad tunnel (or Tor)."""

    def __init__(self, parent=None, tor: bool = False):
        super().__init__(parent)
        self.setObjectName("torifyDialog")
        self.setWindowTitle(_tr("Launch an app outside Tor…").rstrip("….") if tor
                            else _tr("Launch an app outside the tunnel"))
        self.resize(440, 520)
        self.argv: list[str] = []
        self.path = ""                     # the picked app's .desktop file
        v = QVBoxLayout(self)
        v.setContentsMargins(18, 16, 18, 16)
        v.setSpacing(10)
        title = QLabel(_tr("APPS OUTSIDE TOR") if tor
                       else _tr("LAUNCH OUTSIDE THE TUNNEL"))
        title.setObjectName("sectionTitle")
        v.addWidget(title)
        note = QLabel(_tr("The app connects directly, without Tor. Close it first if it "
                          "is already open. Flatpak and Snap apps are not supported.") if tor
                      else _tr("The app's traffic skips Mullvad and goes out over your "
                               "normal connection."))
        note.setObjectName("sectionHint")
        note.setWordWrap(True)
        v.addWidget(note)
        self._search = QLineEdit()
        self._search.setPlaceholderText(_tr("Search apps…"))
        self._search.textChanged.connect(self._filter)
        v.addWidget(self._search)
        self._list = QListWidget()
        self._list.setObjectName("appList")
        self._list.itemDoubleClicked.connect(lambda _i: self._pick())
        v.addWidget(self._list, 1)
        for app in apps.installed_apps():
            item = QListWidgetItem(app.name)
            icon = QIcon.fromTheme(app.icon) if app.icon and "/" not in app.icon \
                else QIcon(app.icon) if app.icon else QIcon()
            item.setIcon(icon)
            item.setData(Qt.ItemDataRole.UserRole, app.path)
            self._list.addItem(item)
        if self._list.count():
            self._list.setCurrentRow(0)
        row = QHBoxLayout()
        row.addStretch()
        cancel = QPushButton(_tr("Cancel"))
        cancel.setObjectName("closeBtn")
        cancel.clicked.connect(self.reject)
        go = QPushButton(_tr("Launch"))
        go.setObjectName("saveBtn")
        go.clicked.connect(self._pick)
        row.addWidget(cancel)
        row.addWidget(go)
        v.addLayout(row)

    def _filter(self, text: str) -> None:
        text = text.strip().lower()
        for i in range(self._list.count()):
            it = self._list.item(i)
            it.setHidden(bool(text) and text not in it.text().lower())

    def _pick(self) -> None:
        from core.torify.launcher import LaunchError, parse_desktop
        item = self._list.currentItem()
        if item is None or item.isHidden():
            return
        try:
            self.path = item.data(Qt.ItemDataRole.UserRole)
            _name, self.argv = parse_desktop(self.path)
        except LaunchError:
            return
        self.accept()


class MullvadPages(QObject):
    changed = pyqtSignal()        # a setting the location list depends on changed

    def __init__(self, panel: QWidget, log, relays_fn, split_fn):
        super().__init__(panel)
        self._panel = panel
        self._log = log
        self._relays_fn = relays_fn          # the panel's relay list (for providers)
        self._split_fn = split_fn            # "split_reload"/"split_status" → state
        self._jobs = JobRunner(log)
        self._st = mullvad.Settings()
        self._toggles: dict[str, ToggleSwitch] = {}
        self._blockers: dict[str, ToggleSwitch] = {}
        self._devices: list[str] = []
        self._this_device = ""
        self._acct_number = ""
        self._loading = False
        self._own_relays: list = []
        self._open = ""                      # the page on screen
        self._split_timer = QTimer(self, interval=3000)
        self._split_timer.timeout.connect(self._load_split)

    # ── called by the settings menu ───────────────────────────────────────────

    def build(self) -> list[Page]:
        return [self._page_vpn(), self._page_dns(), self._page_connection(),
                self._page_account()]

    def enter(self, key: str) -> None:
        """One of the pages is shown: read what it needs from Mullvad."""
        self._open = key
        if not mullvad.available():
            return
        if key == "split":
            wanted = cfg().get("split_tunnel", "mullvad_domains")
            if wanted != self._domains.domains():
                self._domains.set_domains(wanted)
            self._show_auto_apps()
            self._ask_split("split_status")
            self._load_split()
            self._split_timer.start()
        else:
            self.reload()

    def leave(self) -> None:
        self._open = ""
        self._split_timer.stop()

    # ── building blocks ───────────────────────────────────────────────────────

    def _flag(self, p: Page, key: str, title: str, desc: str = "") -> None:
        sw = p.switch(title, desc)
        sw.toggled.connect(lambda v: self._set_flag(key, v))
        self._toggles[key] = sw

    def _choice(self, p: Page, title: str, options, fn, relist: bool = False) -> QComboBox:
        combo = QComboBox()
        for key, text in options:
            combo.addItem(text, key)
        combo.setFixedWidth(190)
        combo.activated.connect(
            lambda _i: self._set_value(fn, combo.currentData(), relist=relist))
        p.row(title, combo)
        return combo

    @staticmethod
    def _list() -> QListWidget:
        lst = QListWidget()
        lst.setObjectName("appList")
        lst.hide()                      # until there is something in it
        return lst

    @staticmethod
    def _fit(lst: QListWidget, most: int = 6) -> None:
        """As tall as its lines, up to *most*; an empty box says nothing."""
        n = lst.count()
        lst.setVisible(n > 0)
        if n:
            lst.setFixedHeight(min(n, most) * max(28, lst.sizeHintForRow(0)) + 12)

    @staticmethod
    def _line(*widgets) -> QWidget:
        """Widgets side by side; the first takes the spare room."""
        box = QWidget()
        h = QHBoxLayout(box)
        h.setContentsMargins(0, 0, 0, 0)
        for i, w in enumerate(widgets):
            h.addWidget(w, 0 if i else 1)
        return box

    # ── pages ─────────────────────────────────────────────────────────────────

    def _page_vpn(self) -> Page:
        p = Page("vpn", _tr("VPN"), "shield-check", "mullvad")
        p.section(_tr("CONNECTION"))
        self._flag(p, "auto_connect", _tr("Auto-connect"),
                   _tr("Connect automatically when the Mullvad service starts."))
        self._flag(p, "lockdown", _tr("Lockdown mode"),
                   _tr("No internet at all while Mullvad is disconnected"))
        always = p.switch(_tr("Kill switch"),
                          _tr("Always on: Mullvad blocks traffic while the tunnel "
                              "reconnects or fails."), checked=True)
        always.setEnabled(False)
        self._flag(p, "allow_lan", _tr("Local network sharing"),
                   _tr("Reach printers and other devices on your local network "
                       "while connected."))

        p.section(_tr("PRIVACY"))
        self._flag(p, "daita", "DAITA",
                   _tr("Defence against AI-guided traffic analysis: hides traffic "
                       "patterns with padding and cover traffic."))
        self._flag(p, "daita_direct_only", _tr("DAITA: direct only"),
                   _tr("Only connect to servers that support DAITA, without "
                       "routing through a second one."))
        self._flag(p, "multihop", _tr("Multihop"),
                   _tr("Route traffic through an entry and an exit server. Pick "
                       "both in the location list."))
        self._flag(p, "quantum", _tr("Quantum-resistant tunnel"),
                   _tr("Protect the tunnel's key exchange against future "
                       "quantum computers."))
        self._flag(p, "ipv6", _tr("IPv6 in the tunnel"),
                   _tr("Send IPv6 traffic through the tunnel as well."))
        return p

    def _page_dns(self) -> Page:
        p = Page("dns", "DNS", "globe-lock", "mullvad")
        p.section(_tr("DNS CONTENT BLOCKERS"),
                  _tr("Mullvad's DNS can block these domain lists. "
                      "They do not apply with a custom DNS server."))
        for key, title in _BLOCKERS:
            sw = p.switch(title)
            sw.toggled.connect(lambda _v: self._apply_blockers())
            self._blockers[key] = sw

        p.section(_tr("CUSTOM DNS SERVER"))
        self._custom_dns = ToggleSwitch(checked=False)
        self._custom_dns.toggled.connect(self._on_custom_dns)
        self._dns_edit = QLineEdit()
        self._dns_edit.setPlaceholderText("194.242.2.2, 2a07:e340::2")
        self._dns_edit.returnPressed.connect(self._apply_custom_dns)
        p.row(_tr("Use a custom DNS server"), self._custom_dns,
              _tr("Your own resolvers instead of Mullvad's. Separate several with commas."),
              under=self._line(self._dns_edit,
                               button(_tr("Apply"), self._apply_custom_dns)))
        return p

    def _page_connection(self) -> Page:
        p = Page("connection", _tr("Connection"), "globe", "mullvad")
        p.section(_tr("ANTI-CENSORSHIP"),
                  _tr("Disguise WireGuard traffic on networks that "
                      "block VPNs. Automatic tries the methods in turn."))
        self._obf = self._choice(p, _tr("Method"), _OBFUSCATION, mullvad.set_obfuscation)

        p.section(_tr("TUNNEL"))
        self._ipver = self._choice(p, _tr("IP version"), _IP_VERSIONS, mullvad.set_ip_version)
        self._mtu = spinbox(1279, 1420, 130)
        self._mtu.setSpecialValueText(_tr("Default"))
        self._mtu.editingFinished.connect(self._apply_mtu)
        p.row("MTU", self._mtu, _tr("Lower it only if sites stall or load partly. "
                                    "1280–1420; Default lets Mullvad choose."))

        p.section(_tr("SERVER FILTERS"))
        self._own = self._choice(p, _tr("Ownership"), _OWNERSHIP, mullvad.set_ownership,
                                 relist=True)
        self._prov = self._list()
        self._prov_apply = button(_tr("Apply"), self._apply_providers)
        self._prov_apply.hide()
        p.row(_tr("Hosting providers"), self._prov_apply,
              _tr("None ticked: any provider."), under=self._prov)
        return p

    def build_split(self, p: Page) -> None:
        """Mullvad's half of the split tunneling page."""
        p.section(_tr("DOMAINS OUTSIDE THE TUNNEL"),
                  _tr("These domains and their subdomains use your normal "
                      "connection and see your real IP address. Other "
                      "sites on the same servers do too."))
        p.free(hint(_tr("Turn off DNS over HTTPS in your browser, or some "
                        "subdomains may not be recognised.")))
        self._domains = DomainList()
        self._domains.changed.connect(self._save_domains)
        p.free(self._domains)

        p.section(_tr("SPLIT TUNNELING"),
                  _tr("Apps launched from here skip the tunnel and use "
                      "your normal connection, while everything else "
                      "stays in Mullvad."))
        p.free(button(_tr("Launch an app outside the tunnel…"), self._launch_excluded,
                      "toolBtn"))
        self._split_list = self._list()
        self._return_btn = button(_tr("Return to the tunnel"), self._unexclude)
        p.row(_tr("Running outside the tunnel"),
              self._return_btn, under=self._split_list)

        p.section(_tr("START OUTSIDE THE TUNNEL"),
                  _tr("These apps start outside the tunnel each time "
                      "Entropy Shield opens in Mullvad mode. An app that "
                      "is already running is not moved."))
        self._auto_list = self._list()
        p.free(self._auto_list)
        spare = QWidget()
        self._auto_remove = button(_tr("Remove"), self._remove_auto_app)
        p.free(self._line(spare, self._auto_remove,
                          button(_tr("Add an app…"), self._add_auto_app)))

    def _page_account(self) -> Page:
        p = Page("account", _tr("Account"), "user", "mullvad")
        p.section(_tr("ACCOUNT"))
        self._acct = QLabel()
        self._acct.setObjectName("settingValue")
        self._acct.setWordWrap(True)
        p.free(self._acct)
        self._number = QLabel()
        self._number.setObjectName("settingLabel")
        self._number.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._show_num = QPushButton(_tr("Show"))
        self._show_num.setObjectName("ghostBtn")
        self._show_num.setCheckable(True)
        self._show_num.toggled.connect(lambda _v: self._render_number())
        p.free(self._line(self._number, self._show_num))
        btns = QHBoxLayout()
        self._logout_btn = button(_tr("Log out"), self._logout)
        self._create_btn = button(_tr("Create account"), self._create)
        btns.addWidget(button(_tr("Add time on mullvad.net"),
                              lambda: QDesktopServices.openUrl(QUrl(ACCOUNT_URL))))
        btns.addWidget(self._logout_btn)
        btns.addWidget(self._create_btn)
        btns.addStretch()
        p.free(btns)

        p.section(_tr("REDEEM A VOUCHER"))
        self._voucher = QLineEdit()
        self._voucher.setPlaceholderText("XXXX-XXXX-XXXX-XXXX")
        p.free(self._line(self._voucher, button(_tr("Redeem"), self._redeem)))

        p.section(_tr("DEVICES"), _tr("An account can be used on up to five devices."))
        self._dev_list = self._list()
        p.free(self._dev_list)
        self._revoke_btn = button(_tr("Remove device"), self._revoke)
        p.free(self._revoke_btn, Qt.AlignmentFlag.AlignRight)

        p.section(_tr("APP"))
        self._version = QLabel()
        self._version.setObjectName("settingLabel")
        p.free(self._version)
        self._flag(p, "beta", _tr("Beta program"),
                   _tr("Get notified about Mullvad beta versions."))
        p.free(button(_tr("Reset Mullvad settings…"), self._reset), Qt.AlignmentFlag.AlignLeft)
        return p

    def _save_domains(self) -> None:
        cfg().set("split_tunnel", "mullvad_domains", self._domains.domains())
        cfg().save()
        self._ask_split("split_reload")
        # Addresses are looked up right after; show them when they are in.
        QTimer.singleShot(3000, lambda: self._ask_split("split_status"))

    def _ask_split(self, command: str) -> None:
        if command == "split_status" and not self._domains.domains():
            return

        def _show(state: dict) -> None:
            on = state.get("mode") == "mullvad" or state.get("error")
            self._domains.show_state(state if on else {})
        self._jobs.run(lambda: self._split_fn(command), _show,
                       lambda err: self._domains.show_state({"error": err}))

    def _show_auto_apps(self) -> None:
        from core.torify.launcher import LaunchError, parse_desktop
        self._auto_list.clear()
        for path in cfg().get("mullvad_autostart_apps") or []:
            try:
                name, _argv = parse_desktop(path)
            except (LaunchError, OSError):
                name = os.path.basename(path) + "  (" + _tr("missing") + ")"
            it = QListWidgetItem(name)
            it.setData(Qt.ItemDataRole.UserRole, path)
            self._auto_list.addItem(it)
        self._fit(self._auto_list)
        self._auto_remove.setVisible(self._auto_list.count() > 0)

    def _add_auto_app(self) -> None:
        dlg = _AppPicker(self._panel.window())
        if not (dlg.exec() and dlg.path):
            return
        apps_ = list(cfg().get("mullvad_autostart_apps") or [])
        if dlg.path not in apps_:
            apps_.append(dlg.path)
            cfg().set("mullvad_autostart_apps", apps_)
            cfg().save()
        self._show_auto_apps()

    def _remove_auto_app(self) -> None:
        it = self._auto_list.currentItem()
        if it is None:
            return
        path = it.data(Qt.ItemDataRole.UserRole)
        cfg().set("mullvad_autostart_apps",
                  [p for p in cfg().get("mullvad_autostart_apps") or [] if p != path])
        cfg().save()
        self._show_auto_apps()

    # ── loading ───────────────────────────────────────────────────────────────

    def reload(self) -> None:
        self._jobs.run(lambda: (mullvad.settings(), mullvad.account(), mullvad.version()),
                       self._populate)
        if self._open == "connection" and not self._relays():
            # The location list loads in Mullvad mode only.
            self._jobs.run(mullvad.relays, self._keep_relays, lambda _e: None)
        self._jobs.run(mullvad.devices, self._show_devices, lambda _e: self._show_devices([]))

    def _relays(self) -> list:
        return self._relays_fn() or self._own_relays

    def _keep_relays(self, relays: list) -> None:
        self._own_relays = relays
        self._show_providers()

    def _show_providers(self) -> None:
        self._prov.clear()
        for name in mullvad.providers(self._relays()):
            it = QListWidgetItem(name)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Checked if name in self._st.providers
                             else Qt.CheckState.Unchecked)
            self._prov.addItem(it)
        self._fit(self._prov)
        # Without the list, applying it would clear the filter.
        self._prov_apply.setVisible(self._prov.count() > 0)

    def _populate(self, result) -> None:
        st, acct, ver = result
        self._st = st
        self._loading = True
        try:
            for key, sw in self._toggles.items():
                val = getattr(st, key, None)
                sw.setChecked(bool(val), silent=True)
                sw.setEnabled(val is not None)
            for key, sw in self._blockers.items():
                sw.setChecked(bool(st.blockers.get(key)), silent=True)
                sw.setEnabled(not st.custom_dns)
            self._custom_dns.setChecked(bool(st.custom_dns), silent=True)
            if not self._dns_edit.hasFocus():
                self._dns_edit.setText(", ".join(st.dns_servers))
            self._dns_edit.setEnabled(bool(st.custom_dns))
            self._select(self._obf, st.obfuscation)
            self._select(self._ipver, st.ip_version)
            self._select(self._own, st.ownership)
            self._mtu.setValue(st.mtu or self._mtu.minimum())
            self._show_providers()
        finally:
            self._loading = False
        self._this_device = acct.device
        self._show_devices(self._devices)       # mark "this device" once known
        if acct.logged_in:
            self._acct.setText(_tr("Active until {date}",
                                   date=acct.expiry.split(" ")[0] or "?") + "\n"
                               + _tr("This device: {name}", name=acct.device or "?"))
        else:
            self._acct.setText(_tr("Not logged in to Mullvad"))
        self._acct_number = acct.number
        self._render_number()
        self._logout_btn.setVisible(acct.logged_in)
        self._create_btn.setVisible(not acct.logged_in)
        self._version.setText(_tr("Mullvad VPN {version}", version=ver or "?"))

    def _render_number(self) -> None:
        n = self._acct_number
        if not n:
            self._number.setText("")
            self._show_num.setVisible(False)
            return
        self._show_num.setVisible(True)
        shown = self._show_num.isChecked()
        groups = [n[i:i + 4] for i in range(0, len(n), 4)]
        if not shown:
            groups = ["••••"] * (len(groups) - 1) + groups[-1:]
        self._number.setText(_tr("Account number: {number}", number=" ".join(groups)))
        self._show_num.setText(_tr("Hide") if shown else _tr("Show"))

    @staticmethod
    def _select(combo: QComboBox, key: str) -> None:
        i = combo.findData(key)
        combo.setCurrentIndex(max(0, i))

    def _show_devices(self, names: list) -> None:
        self._devices = list(names)
        self._dev_list.clear()
        for n in self._devices:
            text = f"{n}   ({_tr('this device')})" if n == self._this_device else n
            it = QListWidgetItem(text)
            it.setData(Qt.ItemDataRole.UserRole, n)
            self._dev_list.addItem(it)
        self._fit(self._dev_list)
        self._revoke_btn.setVisible(self._dev_list.count() > 0)

    def _load_split(self) -> None:
        self._jobs.run(mullvad.excluded_pids, self._show_split, lambda _e: None)

    def _show_split(self, pids: list) -> None:
        sel = self._split_list.currentItem()
        keep = sel.data(Qt.ItemDataRole.UserRole) if sel else None
        self._split_list.clear()
        for pid in pids:
            it = QListWidgetItem(f"{_proc_name(pid)}   ·   PID {pid}")
            it.setData(Qt.ItemDataRole.UserRole, pid)
            self._split_list.addItem(it)
            if pid == keep:
                self._split_list.setCurrentItem(it)
        self._fit(self._split_list)
        self._return_btn.setVisible(self._split_list.count() > 0)

    # ── changes ───────────────────────────────────────────────────────────────

    def _after(self, relist: bool = False):
        def _done(_r=None) -> None:
            self.reload()
            if relist:
                self.changed.emit()
        return _done

    def _set_flag(self, key: str, on: bool) -> None:
        self._log(f"[MULLVAD] {key.replace('_', ' ')}: {'on' if on else 'off'}.")
        self._jobs.run(lambda: mullvad.set_flag(key, on),
                       self._after(relist=key == "multihop"),
                       lambda err: (self._log(f"[ERR] Mullvad: {err}"), self.reload()))

    def _set_value(self, fn, value, relist: bool = False) -> None:
        if self._loading:
            return
        self._jobs.run(lambda: fn(value), self._after(relist),
                       lambda err: (self._log(f"[ERR] Mullvad: {err}"), self.reload()))

    def _apply_blockers(self) -> None:
        chosen = {k: sw.isChecked() for k, sw in self._blockers.items()}
        self._set_value(mullvad.set_dns_blockers, chosen)

    def _on_custom_dns(self, on: bool) -> None:
        self._dns_edit.setEnabled(on)
        if on:
            self._dns_edit.setFocus()
            if self._dns_edit.text().strip():
                self._apply_custom_dns()
        else:
            self._apply_blockers()      # back to Mullvad's DNS with the blockers

    def _apply_custom_dns(self) -> None:
        servers = [s for s in self._dns_edit.text().replace(" ", ",").split(",") if s]
        self._set_value(mullvad.set_custom_dns, servers)

    def _apply_mtu(self) -> None:
        v = self._mtu.value()
        mtu = None if v == self._mtu.minimum() else v
        if mtu != self._st.mtu:
            self._set_value(mullvad.set_mtu, mtu)

    def _apply_providers(self) -> None:
        names = [self._prov.item(i).text() for i in range(self._prov.count())
                 if self._prov.item(i).checkState() == Qt.CheckState.Checked]
        known = mullvad.providers(self._relays())
        self._jobs.run(lambda: mullvad.set_providers(names, known), self._after(relist=True))

    def _launch_excluded(self) -> None:
        dlg = _AppPicker(self._panel.window())
        if dlg.exec() and dlg.argv:
            argv = dlg.argv
            self._jobs.run(lambda: mullvad.launch_excluded(argv), lambda _r: (
                self._log(f"[MULLVAD] Started {os.path.basename(argv[0])} outside the tunnel."),
                QTimer.singleShot(1500, self._load_split)))

    def _unexclude(self) -> None:
        it = self._split_list.currentItem()
        if it is None:
            return
        pid = it.data(Qt.ItemDataRole.UserRole)
        self._jobs.run(lambda: mullvad.unexclude(pid), lambda _r: self._load_split())

    def _confirm(self, title: str, text: str) -> bool:
        box = QMessageBox(QMessageBox.Icon.Question, title, text,
                          QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                          self._panel.window())
        box.setDefaultButton(QMessageBox.StandardButton.Cancel)
        return box.exec() == QMessageBox.StandardButton.Yes

    def _revoke(self) -> None:
        it = self._dev_list.currentItem()
        if it is None:
            return
        name = it.data(Qt.ItemDataRole.UserRole)
        if name == self._this_device:
            self._log("[!] To remove this device, log out instead.")
            return
        if not self._confirm(_tr("Remove device"),
                             _tr("Remove {name} from your Mullvad account? It will "
                                 "be logged out.", name=name)):
            return
        known = list(self._devices)
        self._jobs.run(lambda: mullvad.revoke_device(name, known), lambda _r: (
            self._log(f"[MULLVAD] Removed device {name}."), self.reload()))

    def _redeem(self) -> None:
        code = self._voucher.text()
        self._voucher.clear()
        self._jobs.run(lambda: mullvad.redeem(code), lambda _r: (
            self._log("[MULLVAD] Voucher redeemed."), self.reload(), self.changed.emit()))

    def _logout(self) -> None:
        if not self._confirm(_tr("Log out"), _tr("Log out of Mullvad on this device?")):
            return
        self._jobs.run(mullvad.logout, lambda _r: (
            self._log("[MULLVAD] Logged out."), self.reload(), self.changed.emit()))

    def _create(self) -> None:
        if not self._confirm(_tr("Create account"),
                             _tr("Create a new Mullvad account and log in to it? "
                                 "Write the new account number down: it is the only "
                                 "way to log in.")):
            return
        self._jobs.run(mullvad.create_account, lambda _r: (
            self._log("[MULLVAD] New account created; see Settings → Account."),
            self.reload(), self.changed.emit()))

    def _reset(self) -> None:
        if not self._confirm(_tr("Reset Mullvad settings"),
                             _tr("Reset every Mullvad setting to its default? You "
                                 "stay logged in.")):
            return
        self._jobs.run(mullvad.reset_settings, lambda _r: (
            self._log("[MULLVAD] Settings reset to defaults."),
            self.reload(), self.changed.emit()))
