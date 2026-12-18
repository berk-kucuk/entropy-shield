"""Every Mullvad setting, in the same slide-in card as Entropy Shield's own.

Values are read from Mullvad's settings file (core.mullvad.settings) and every
change goes straight to Mullvad through its CLI, so there is nothing to save:
a switch takes effect when it is flipped, the way it does in Mullvad's app.
"""
from __future__ import annotations

import os

from PyQt6.QtCore import QEasingCurve, QPropertyAnimation, QRect, QRectF, Qt, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QColor, QDesktopServices, QIcon, QPainter
from PyQt6.QtWidgets import (
    QComboBox, QDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QMessageBox, QPushButton, QScrollArea, QSizePolicy,
    QSpinBox, QTabWidget, QVBoxLayout, QWidget,
)

from core import mullvad
from core.config import cfg
from core.torify import apps
from gui import icons
from gui.i18n import _ as _tr
from gui.mullvad_panel import JobRunner
from gui.themes import current as theme
from gui.widgets import ToggleSwitch, paint_modal_backdrop

_MARGIN = 14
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
    """Pick an installed app to start outside the Mullvad tunnel."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("torifyDialog")
        self.setWindowTitle(_tr("Launch an app outside the tunnel"))
        self.resize(440, 520)
        self.argv: list[str] = []
        self.path = ""                     # the picked app's .desktop file
        v = QVBoxLayout(self)
        v.setContentsMargins(18, 16, 18, 16)
        v.setSpacing(10)
        title = QLabel(_tr("LAUNCH OUTSIDE THE TUNNEL"))
        title.setObjectName("sectionTitle")
        v.addWidget(title)
        note = QLabel(_tr("The app's traffic skips Mullvad and goes out over your "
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


class MullvadSettings(QWidget):
    changed = pyqtSignal()        # a setting the location list depends on changed

    def __init__(self, parent: QWidget, log, relays_fn):
        super().__init__(parent)
        self._log = log
        self._relays_fn = relays_fn          # the panel's relay list (for providers)
        self._jobs = JobRunner(log)
        self._st = mullvad.Settings()
        self._toggles: dict[str, ToggleSwitch] = {}
        self._blockers: dict[str, ToggleSwitch] = {}
        self._devices: list[str] = []
        self._this_device = ""
        self._loading = False

        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setGeometry(parent.rect())
        self._card = QFrame(self)
        self._card.setObjectName("settingsCard")
        lay = QVBoxLayout(self._card)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self._build_header())
        self._tabs = QTabWidget()
        self._tabs.addTab(self._scroll(self._tab_vpn()), _tr("VPN"))
        self._tabs.addTab(self._scroll(self._tab_dns()), "DNS")
        self._tabs.addTab(self._scroll(self._tab_network()), _tr("Connection"))
        self._tabs.addTab(self._scroll(self._tab_split()), _tr("Split tunneling"))
        self._tabs.addTab(self._scroll(self._tab_account()), _tr("Account"))
        self._search.attach(self._tabs)
        lay.addWidget(self._tabs, 1)

        self._anim = QPropertyAnimation(self._card, b"geometry")
        self._anim.setDuration(300)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._split_timer = QTimer(self, interval=3000)
        self._split_timer.timeout.connect(self._load_split)
        self.hide()

    # ── overlay ───────────────────────────────────────────────────────────────

    def _card_rect(self) -> QRect:
        m = _MARGIN
        return QRect(m, m, self.width() - 2 * m, self.height() - 2 * m)

    def open(self) -> None:
        self.setGeometry(self.parent().rect())
        dest = self._card_rect()
        self._card.setGeometry(self.width(), dest.y(), dest.width(), dest.height())
        self._close_x.setIcon(icons.icon("x", theme()["text_muted"]))
        self._search.reset()
        self.reload()
        self._split_timer.start()
        self.show()
        self.raise_()
        self._anim.setStartValue(self._card.geometry())
        self._anim.setEndValue(dest)
        self._anim.start()

    def close_panel(self) -> None:
        self._split_timer.stop()
        dest = self._card_rect()
        self._anim.stop()
        self._anim.setStartValue(self._card.geometry())
        self._anim.setEndValue(QRect(self.width(), dest.y(), dest.width(), dest.height()))
        try:
            self._anim.finished.disconnect(self._closed)
        except (TypeError, RuntimeError):
            pass
        self._anim.finished.connect(self._closed)
        self._anim.start()

    def _closed(self) -> None:
        self._anim.finished.disconnect(self._closed)
        self.hide()

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        paint_modal_backdrop(p, self)

    def mousePressEvent(self, e) -> None:
        if not self._card.geometry().contains(e.pos()):
            self.close_panel()

    def _build_header(self) -> QWidget:
        w = QWidget()
        w.setFixedHeight(68)
        h = QHBoxLayout(w)
        h.setContentsMargins(20, 0, 16, 0)
        title = QLabel(_tr("Mullvad settings"))
        title.setObjectName("panelTitle")
        close = QPushButton()
        close.setObjectName("settingsBtn")
        close.setIconSize(icons.qsize(16))
        close.setCursor(Qt.CursorShape.PointingHandCursor)
        close.clicked.connect(self.close_panel)
        self._close_x = close
        from gui.search import SettingsSearch
        self._search = SettingsSearch()
        self._search.setFixedWidth(190)
        h.addWidget(title)
        h.addStretch()
        h.addWidget(self._search)
        h.addSpacing(6)
        h.addWidget(close)
        return w

    # ── building blocks ───────────────────────────────────────────────────────

    @staticmethod
    def _scroll(inner: QWidget) -> QScrollArea:
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setWidget(inner)
        area.setFrameShape(QFrame.Shape.NoFrame)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        return area

    @staticmethod
    def _page() -> tuple[QWidget, QVBoxLayout]:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(20, 14, 20, 18)
        lay.setSpacing(12)
        return w, lay

    @staticmethod
    def _section(text: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setObjectName("settingSection")
        return lbl

    @staticmethod
    def _hint(text: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setObjectName("settingHint")
        lbl.setWordWrap(True)
        lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        return lbl

    def _switch_row(self, title: str, desc: str, on_toggle) -> tuple[QHBoxLayout, ToggleSwitch]:
        row = QHBoxLayout()
        row.setSpacing(12)
        text = QVBoxLayout()
        text.setSpacing(2)
        name = QLabel(title)
        name.setObjectName("layerName")
        text.addWidget(name)
        if desc:
            text.addWidget(self._hint(desc))
        row.addLayout(text, 1)
        sw = ToggleSwitch(checked=False)
        sw.toggled.connect(lambda v: None if self._loading else on_toggle(v))
        row.addWidget(sw, alignment=Qt.AlignmentFlag.AlignTop)
        return row, sw

    def _flag(self, lay: QVBoxLayout, key: str, title: str, desc: str = "") -> None:
        row, sw = self._switch_row(title, desc, lambda v: self._set_flag(key, v))
        self._toggles[key] = sw
        lay.addLayout(row)

    @staticmethod
    def _field_row(label: str, widget: QWidget) -> QHBoxLayout:
        row = QHBoxLayout()
        lbl = QLabel(label)
        lbl.setObjectName("settingLabel")
        row.addWidget(lbl, 1)
        row.addWidget(widget)
        return row

    # ── tabs ──────────────────────────────────────────────────────────────────

    def _tab_vpn(self) -> QWidget:
        w, lay = self._page()
        lay.addWidget(self._section(_tr("CONNECTION")))
        self._flag(lay, "auto_connect", _tr("Auto-connect"),
                   _tr("Connect automatically when the Mullvad service starts."))
        self._flag(lay, "lockdown", _tr("Lockdown mode"),
                   _tr("No internet at all while Mullvad is disconnected"))
        row, _sw = self._switch_row(
            _tr("Kill switch"),
            _tr("Always on: Mullvad blocks traffic while the tunnel reconnects "
                "or fails."), lambda _v: None)
        _sw.setChecked(True, silent=True)
        _sw.setEnabled(False)
        lay.addLayout(row)
        self._flag(lay, "allow_lan", _tr("Local network sharing"),
                   _tr("Reach printers and other devices on your local network "
                       "while connected."))

        lay.addWidget(self._section(_tr("PRIVACY")))
        self._flag(lay, "daita", "DAITA",
                   _tr("Defence against AI-guided traffic analysis: hides traffic "
                       "patterns with padding and cover traffic."))
        self._flag(lay, "daita_direct_only", _tr("DAITA: direct only"),
                   _tr("Only connect to servers that support DAITA, without "
                       "routing through a second one."))
        self._flag(lay, "multihop", _tr("Multihop"),
                   _tr("Route traffic through an entry and an exit server. Pick "
                       "both in the location list."))
        self._flag(lay, "quantum", _tr("Quantum-resistant tunnel"),
                   _tr("Protect the tunnel's key exchange against future "
                       "quantum computers."))
        self._flag(lay, "ipv6", _tr("IPv6 in the tunnel"),
                   _tr("Send IPv6 traffic through the tunnel as well."))
        lay.addStretch()
        return w

    def _tab_dns(self) -> QWidget:
        w, lay = self._page()
        lay.addWidget(self._section(_tr("DNS CONTENT BLOCKERS")))
        lay.addWidget(self._hint(_tr("Mullvad's DNS can block these domain lists. "
                                     "They do not apply with a custom DNS server.")))
        for key, title in _BLOCKERS:
            row, sw = self._switch_row(title, "", lambda _v: self._apply_blockers())
            self._blockers[key] = sw
            lay.addLayout(row)

        lay.addWidget(self._section(_tr("CUSTOM DNS SERVER")))
        row, self._custom_dns = self._switch_row(
            _tr("Use a custom DNS server"),
            _tr("Your own resolvers instead of Mullvad's. Separate several with commas."),
            self._on_custom_dns)
        lay.addLayout(row)
        dns_row = QHBoxLayout()
        self._dns_edit = QLineEdit()
        self._dns_edit.setPlaceholderText("194.242.2.2, 2a07:e340::2")
        self._dns_edit.returnPressed.connect(self._apply_custom_dns)
        apply = QPushButton(_tr("Apply"))
        apply.setObjectName("closeBtn")
        apply.clicked.connect(self._apply_custom_dns)
        dns_row.addWidget(self._dns_edit, 1)
        dns_row.addWidget(apply)
        lay.addLayout(dns_row)
        lay.addStretch()
        return w

    def _tab_network(self) -> QWidget:
        w, lay = self._page()
        lay.addWidget(self._section(_tr("ANTI-CENSORSHIP")))
        lay.addWidget(self._hint(_tr("Disguise WireGuard traffic on networks that "
                                     "block VPNs. Automatic tries the methods in turn.")))
        self._obf = QComboBox()
        for key, text in _OBFUSCATION:
            self._obf.addItem(text, key)
        self._obf.activated.connect(lambda _i: self._set_value(
            mullvad.set_obfuscation, self._obf.currentData()))
        lay.addLayout(self._field_row(_tr("Method"), self._obf))

        lay.addWidget(self._section(_tr("TUNNEL")))
        self._ipver = QComboBox()
        for key, text in _IP_VERSIONS:
            self._ipver.addItem(text, key)
        self._ipver.activated.connect(lambda _i: self._set_value(
            mullvad.set_ip_version, self._ipver.currentData()))
        lay.addLayout(self._field_row(_tr("IP version"), self._ipver))
        self._mtu = QSpinBox()
        self._mtu.setRange(1279, 1420)
        self._mtu.setSpecialValueText(_tr("Default"))
        self._mtu.setFixedWidth(130)
        self._mtu.editingFinished.connect(self._apply_mtu)
        lay.addLayout(self._field_row("MTU", self._mtu))
        lay.addWidget(self._hint(_tr("Lower it only if sites stall or load partly. "
                                     "1280–1420; Default lets Mullvad choose.")))

        lay.addWidget(self._section(_tr("SERVER FILTERS")))
        self._own = QComboBox()
        for key, text in _OWNERSHIP:
            self._own.addItem(text, key)
        self._own.activated.connect(lambda _i: self._set_value(
            mullvad.set_ownership, self._own.currentData(), relist=True))
        lay.addLayout(self._field_row(_tr("Ownership"), self._own))
        lbl = QLabel(_tr("Hosting providers"))
        lbl.setObjectName("settingLabel")
        lay.addWidget(lbl)
        self._prov = QListWidget()
        self._prov.setObjectName("appList")
        self._prov.setMinimumHeight(170)
        lay.addWidget(self._prov)
        prov_row = QHBoxLayout()
        prov_row.addWidget(self._hint(_tr("None ticked: any provider.")), 1)
        apply = QPushButton(_tr("Apply"))
        apply.setObjectName("closeBtn")
        apply.clicked.connect(self._apply_providers)
        prov_row.addWidget(apply)
        lay.addLayout(prov_row)
        lay.addStretch()
        return w

    def _tab_split(self) -> QWidget:
        w, lay = self._page()
        lay.addWidget(self._section(_tr("SPLIT TUNNELING")))
        lay.addWidget(self._hint(_tr("Apps launched from here skip the tunnel and use "
                                     "your normal connection, while everything else "
                                     "stays in Mullvad.")))
        launch = QPushButton(_tr("Launch an app outside the tunnel…"))
        launch.setObjectName("toolBtn")
        launch.clicked.connect(self._launch_excluded)
        lay.addWidget(launch)
        lbl = QLabel(_tr("Running outside the tunnel"))
        lbl.setObjectName("settingLabel")
        lay.addWidget(lbl)
        self._split_list = QListWidget()
        self._split_list.setObjectName("appList")
        self._split_list.setMinimumHeight(180)
        lay.addWidget(self._split_list)
        stop = QPushButton(_tr("Return to the tunnel"))
        stop.setObjectName("closeBtn")
        stop.clicked.connect(self._unexclude)
        lay.addWidget(stop, alignment=Qt.AlignmentFlag.AlignRight)

        lay.addWidget(self._section(_tr("START OUTSIDE THE TUNNEL")))
        lay.addWidget(self._hint(_tr("These apps start outside the tunnel each time "
                                     "Entropy Shield opens in Mullvad mode. An app that "
                                     "is already running is not moved.")))
        self._auto_list = QListWidget()
        self._auto_list.setObjectName("appList")
        self._auto_list.setMinimumHeight(110)
        lay.addWidget(self._auto_list)
        row = QHBoxLayout()
        row.addStretch()
        rm = QPushButton(_tr("Remove"))
        rm.setObjectName("closeBtn")
        rm.clicked.connect(self._remove_auto_app)
        add = QPushButton(_tr("Add an app…"))
        add.setObjectName("toolBtn")
        add.clicked.connect(self._add_auto_app)
        row.addWidget(rm)
        row.addWidget(add)
        lay.addLayout(row)
        self._show_auto_apps()
        lay.addStretch()
        return w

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

    def _add_auto_app(self) -> None:
        dlg = _AppPicker(self.window())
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

    def _tab_account(self) -> QWidget:
        w, lay = self._page()
        lay.addWidget(self._section(_tr("ACCOUNT")))
        self._acct = QLabel()
        self._acct.setObjectName("settingValue")
        self._acct.setWordWrap(True)
        lay.addWidget(self._acct)
        num_row = QHBoxLayout()
        self._number = QLabel()
        self._number.setObjectName("settingLabel")
        self._number.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._show_num = QPushButton(_tr("Show"))
        self._show_num.setObjectName("ghostBtn")
        self._show_num.setCheckable(True)
        self._show_num.toggled.connect(lambda _v: self._render_number())
        num_row.addWidget(self._number, 1)
        num_row.addWidget(self._show_num)
        lay.addLayout(num_row)
        self._acct_number = ""
        btns = QHBoxLayout()
        buy = QPushButton(_tr("Add time on mullvad.net"))
        buy.setObjectName("closeBtn")
        buy.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(ACCOUNT_URL)))
        self._logout_btn = QPushButton(_tr("Log out"))
        self._logout_btn.setObjectName("closeBtn")
        self._logout_btn.clicked.connect(self._logout)
        self._create_btn = QPushButton(_tr("Create account"))
        self._create_btn.setObjectName("closeBtn")
        self._create_btn.clicked.connect(self._create)
        btns.addWidget(buy)
        btns.addWidget(self._logout_btn)
        btns.addWidget(self._create_btn)
        lay.addLayout(btns)

        lay.addWidget(self._section(_tr("REDEEM A VOUCHER")))
        vrow = QHBoxLayout()
        self._voucher = QLineEdit()
        self._voucher.setPlaceholderText("XXXX-XXXX-XXXX-XXXX")
        redeem = QPushButton(_tr("Redeem"))
        redeem.setObjectName("closeBtn")
        redeem.clicked.connect(self._redeem)
        vrow.addWidget(self._voucher, 1)
        vrow.addWidget(redeem)
        lay.addLayout(vrow)

        lay.addWidget(self._section(_tr("DEVICES")))
        lay.addWidget(self._hint(_tr("An account can be used on up to five devices.")))
        self._dev_list = QListWidget()
        self._dev_list.setObjectName("appList")
        self._dev_list.setMinimumHeight(150)
        lay.addWidget(self._dev_list)
        revoke = QPushButton(_tr("Remove device"))
        revoke.setObjectName("closeBtn")
        revoke.clicked.connect(self._revoke)
        lay.addWidget(revoke, alignment=Qt.AlignmentFlag.AlignRight)

        lay.addWidget(self._section(_tr("APP")))
        self._version = QLabel()
        self._version.setObjectName("settingLabel")
        lay.addWidget(self._version)
        self._flag(lay, "beta", _tr("Beta program"),
                   _tr("Get notified about Mullvad beta versions."))
        reset = QPushButton(_tr("Reset Mullvad settings…"))
        reset.setObjectName("closeBtn")
        reset.clicked.connect(self._reset)
        lay.addWidget(reset, alignment=Qt.AlignmentFlag.AlignLeft)
        lay.addStretch()
        return w

    # ── loading ───────────────────────────────────────────────────────────────

    def reload(self) -> None:
        self._jobs.run(lambda: (mullvad.settings(), mullvad.account(), mullvad.version()),
                       self._populate)
        self._jobs.run(mullvad.devices, self._show_devices, lambda _e: self._show_devices([]))
        self._load_split()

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
            self._dns_edit.setText(", ".join(st.dns_servers))
            self._dns_edit.setEnabled(bool(st.custom_dns))
            self._select(self._obf, st.obfuscation)
            self._select(self._ipver, st.ip_version)
            self._select(self._own, st.ownership)
            self._mtu.setValue(st.mtu or self._mtu.minimum())
            self._prov.clear()
            for name in mullvad.providers(self._relays_fn()):
                it = QListWidgetItem(name)
                it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                it.setCheckState(Qt.CheckState.Checked if name in st.providers
                                 else Qt.CheckState.Unchecked)
                self._prov.addItem(it)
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

    def _load_split(self) -> None:
        if not self.isVisible() and self._split_list.count():
            return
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
        known = mullvad.providers(self._relays_fn())
        self._jobs.run(lambda: mullvad.set_providers(names, known), self._after(relist=True))

    def _launch_excluded(self) -> None:
        dlg = _AppPicker(self.window())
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
                          self.window())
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
            self._log("[MULLVAD] New account created; see the Account tab."),
            self.reload(), self.changed.emit()))

    def _reset(self) -> None:
        if not self._confirm(_tr("Reset Mullvad settings"),
                             _tr("Reset every Mullvad setting to its default? You "
                                 "stay logged in.")):
            return
        self._jobs.run(mullvad.reset_settings, lambda _r: (
            self._log("[MULLVAD] Settings reset to defaults."),
            self.reload(), self.changed.emit()))
