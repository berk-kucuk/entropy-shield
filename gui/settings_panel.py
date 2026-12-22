"""The settings menu: one card with every setting of the app, Mullvad's included.

The first page lists the pages in groups and searches all of them.  A change
takes effect when it is made: Mullvad's go to Mullvad through its CLI
(gui/mullvad_settings.py), the others are written to the config here.
"""
from __future__ import annotations

import re

from PyQt6.QtCore import QEasingCurve, QPropertyAnimation, QRect, Qt, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices, QKeySequence, QPainter, QShortcut
from PyQt6.QtWidgets import (
    QComboBox, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
    QMessageBox, QPushButton, QScrollArea, QStackedWidget, QTextEdit, QVBoxLayout, QWidget,
)

from core import history, mullvad, networks
from core.config import cfg
from core.daemon_client import DaemonClient, DaemonError
import core.autostart as autostart
from gui import i18n, icons
from gui.domain_list import DomainList
from gui.i18n import _ as _tr
from gui.mullvad_settings import MullvadPages
from gui.settings_ui import (
    Card, MenuRow, NoticeBar, Page, button, clear, find, fold, flash, hint, spinbox, to_start,
)
from gui.themes import current as theme
from gui.widgets import paint_modal_backdrop


def _daemon_status() -> tuple[str, str]:
    """Return (short state, explanation) for the root privileged daemon.

    Privileged operations go through a root systemd daemon over a
    group-restricted Unix socket — a read-only indicator, nothing to toggle.
    """
    try:
        client = DaemonClient.connect(timeout=2.0)
        client.close()
        return ("●  " + _tr("Running"),
                _tr("Privileged operations run in the root entropy-shield service "
                "over a group-restricted socket — no pkexec or sudoers entry."))
    except DaemonError as exc:
        if "group" in str(exc):
            return ("●  " + _tr("No access"),
                    _tr("The service is running, but your user is not in the "
                    "'entropy-shield' group yet. Log out and back in after installing."))
        return ("●  " + _tr("Not running"),
                _tr("Start it with: sudo systemctl enable --now entropy-shield"))


_ROUTE_ACTIONS = [
    ("tor",    _tr("Through Tor")),
    ("direct", _tr("Direct — bypass Tor")),
    ("block",  _tr("Block all traffic")),
]
_USER_RE = re.compile(r"^(?:[0-9]{1,10}|[A-Za-z0-9_][A-Za-z0-9_.-]{0,31})$")


def _local_users() -> list[tuple[str, int]]:
    """Login accounts on this machine (uid ≥ 1000, real shell), for the picker."""
    import pwd
    out = []
    for pw in pwd.getpwall():
        if 1000 <= pw.pw_uid < 60000 and not pw.pw_shell.endswith(("nologin", "false")):
            out.append((pw.pw_name, pw.pw_uid))
    return sorted(out, key=lambda x: x[1])


_MARGIN = 14   # equal margin on all four sides of the settings card
_TRANSPORTS = ("obfs4", "meek-azure", "manual")
_PORTS = {("tor", "trans_port"), ("tor", "dns_port"), ("tor", "socks_port"),
          ("tor", "control_port"), ("dnscrypt", "port"), ("i2p", "http_port"),
          ("i2p", "socks_port"), ("onion_server", "local_port")}


# ──────────────────────────────────────────────────────────────
#  SettingsPanel
# ──────────────────────────────────────────────────────────────

class SettingsPanel(QWidget):
    saved = pyqtSignal(object)          # the config paths that changed
    guide_requested = pyqtSignal()
    direct_app_requested = pyqtSignal()
    domains_opened = pyqtSignal()       # wants show_split_state()
    reconnect_requested = pyqtSignal()
    mullvad_changed = pyqtSignal()      # the location list depends on it

    _ROTATE = (0, 15, 30, 60, 120, 360, 1440)

    def __init__(self, parent: QWidget, log=print, relays_fn=lambda: [],
                 split_fn=lambda _c: {}):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setGeometry(parent.rect())
        # path → (read the control, fill the control); see _bind()
        self._fields: dict[tuple, tuple] = {}
        self._base: dict[tuple, object] = {}    # what the controls last held
        self._loading = False
        self._reconnect = False
        self._routing_rules: list[dict] = []
        self._trusted: list[dict] = []
        self._active_nets: list = []
        self._save_timer = QTimer(self, singleShot=True)
        self._save_timer.timeout.connect(self._commit)

        self._card = QFrame(self)
        self._card.setObjectName("settingsCard")
        self._card.setGeometry(self.width(), 0, self.width(), self.height())
        lay = QVBoxLayout(self._card)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self._build_header())

        self._mullvad = MullvadPages(self, log, relays_fn, split_fn)
        self._mullvad.changed.connect(self.mullvad_changed.emit)
        self.pages: dict[str, Page] = {}
        for page in self._build_pages():
            self.pages[page.key] = page.finish()
        self._stack = QStackedWidget()
        self._areas = {k: self._scrollable(p) for k, p in self.pages.items()}
        self._home = self._scrollable(self._build_home())
        self._stack.addWidget(self._home)
        for area in self._areas.values():
            self._stack.addWidget(area)
        lay.addWidget(self._stack, 1)
        self._notice = NoticeBar()
        self._notice.acted.connect(self._on_reconnect)
        lay.addWidget(self._notice)
        for b in self._card.findChildren(QPushButton):
            b.setFocusPolicy(Qt.FocusPolicy.TabFocus)

        esc = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        esc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        esc.activated.connect(self._on_escape)

        self._anim = QPropertyAnimation(self._card, b"geometry")
        self._anim.setDuration(300)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.hide()

    # ── opening, closing, moving between pages ────────────────

    def _card_rect(self) -> QRect:
        m = _MARGIN
        return QRect(m, m, self.width() - 2 * m, self.height() - 2 * m)

    def open(self, page: str = "") -> None:
        """Slide in on the menu, or straight on a page."""
        self.setGeometry(self.parent().rect())
        self._stop_anim()
        dest = self._card_rect()
        if not self.isVisible():
            self._card.setGeometry(self.width(), dest.y(), dest.width(), dest.height())
            self._populate()
            self._search.clear()
            self._home.verticalScrollBar().setValue(0)
        self.show()
        self.raise_()
        self.setFocus()
        self._go(page)
        self._anim.setStartValue(self._card.geometry())
        self._anim.setEndValue(dest)
        self._anim.start()

    def close_panel(self) -> None:
        self._flush()
        self._mullvad.leave()
        self._stop_anim()
        dest = self._card_rect()
        self._anim.setStartValue(self._card.geometry())
        self._anim.setEndValue(QRect(self.width(), dest.y(), dest.width(), dest.height()))
        self._anim.finished.connect(self.hide)
        self._anim.start()

    def _stop_anim(self) -> None:
        self._anim.stop()
        try:
            self._anim.finished.disconnect()
        except (TypeError, RuntimeError):
            pass

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        if self.isVisible() and self._anim.state() != QPropertyAnimation.State.Running:
            self._card.setGeometry(self._card_rect())

    def _go(self, key: str = "") -> None:
        """Show a page, or the menu for ""."""
        self._flush()
        self._mullvad.leave()
        page = self.pages.get(key)
        self._back.setVisible(page is not None)
        if page is None:
            self._title.setText(_tr("Settings"))
            self._stack.setCurrentWidget(self._home)
            return
        self._title.setText(f"Mullvad · {page.title}" if page.group == "mullvad"
                            else page.title)
        self._stack.setCurrentWidget(self._areas[key])
        self._areas[key].verticalScrollBar().setValue(0)
        if key == "general":
            self._refresh_service()
        elif key == "automation":
            self._refresh_here()
        elif key == "split":
            if self._domains.domains():
                self.domains_opened.emit()
        if page.group == "mullvad" or key == "split":
            self._mullvad.enter(key)

    def _on_escape(self) -> None:
        if self._stack.currentWidget() is not self._home:
            self._go()
        elif self._search.text():
            self._search.clear()
        else:
            self.close_panel()

    def _build_header(self) -> QWidget:
        w = QWidget()
        w.setFixedHeight(62)
        lay = QHBoxLayout(w)
        lay.setContentsMargins(18, 0, 16, 0)
        lay.setSpacing(10)
        muted = theme()["text_muted"]
        self._rtl = i18n.is_rtl(i18n.current())
        self._back = button("", self._go, "settingsBtn")
        self._back.setIcon(icons.icon("chevron-right" if self._rtl else "chevron-left", muted))
        self._back.setIconSize(icons.qsize(16))
        self._back.setToolTip(_tr("Back"))
        self._back.setAccessibleName(_tr("Back"))
        self._title = QLabel(_tr("Settings"))
        self._title.setObjectName("panelTitle")
        to_start(self._title, self._rtl)
        close = button("", self.close_panel, "settingsBtn")
        close.setIcon(icons.icon("x", muted))
        close.setIconSize(icons.qsize(16))
        close.setAccessibleName(_tr("Close"))
        lay.addWidget(self._back)
        lay.addWidget(self._title, 1)
        lay.addWidget(close)
        return w

    @staticmethod
    def _scrollable(inner: QWidget) -> QScrollArea:
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setWidget(inner)
        area.setFrameShape(QFrame.Shape.NoFrame)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        return area

    # ── the menu ──────────────────────────────────────────────

    def _build_home(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(18, 2, 18, 18)
        lay.setSpacing(8)
        self._search = QLineEdit()
        self._search.setObjectName("searchField")
        self._search.setPlaceholderText(_tr("Search settings"))
        self._search.setClearButtonEnabled(True)
        self._search.setFixedHeight(36)
        self._search.addAction(icons.icon("search", theme()["text_muted"]),
                               QLineEdit.ActionPosition.LeadingPosition)
        self._search.textChanged.connect(self._on_search)
        lay.addWidget(self._search)

        self._menu = QWidget()
        menu = QVBoxLayout(self._menu)
        menu.setContentsMargins(0, 0, 0, 0)
        menu.setSpacing(8)
        inside = {
            "general": (_tr("Language"), _tr("Notifications"), _tr("Update Check")),
            "automation": (_tr("Start on Login"), _tr("Auto-Connect"), _tr("Trusted networks")),
            "split": (_tr("Domains and apps that connect directly"),),
            "account": (_tr("Time left, devices and vouchers"),),
            "vpn": (_tr("Lockdown mode"), "DAITA", _tr("Multihop")),
            "dns": (_tr("Ads"), _tr("Trackers"), _tr("Use a custom DNS server")),
            "connection": (_tr("Change Mullvad server"), _tr("IP version"), "MTU"),
            "protection": (_tr("Kill Switch"), _tr("Auto-Reconnect"), _tr("MAC Randomize")),
            "tor": (_tr("Exit Nodes"), _tr("Use Bridges"), _tr("SOCKS Port")),
            "dnscrypt": (_tr("Require DNSSEC"), _tr("Block DoH"), _tr("Listen Port")),
            "i2p": (_tr("HTTP Proxy Port"), _tr("SOCKS Port")),
            "onion": (_tr("Serve Directory"), _tr("Onion Port")),
        }
        self._rows: dict[str, MenuRow] = {}
        self._groups: dict[str, list[QWidget]] = {}
        for group, title in (("app", ""), ("mullvad", _tr("MULLVAD VPN")),
                             ("entropy", _tr("ENTROPY LAYERS"))):
            parts: list[QWidget] = []
            if title:
                lbl = QLabel(title)
                lbl.setObjectName("settingSection")
                to_start(lbl, self._rtl)
                parts.append(lbl)
            card = Card()
            for page in self.pages.values():
                if page.group != group:
                    continue
                row = MenuRow(page.icon, page.title, " · ".join(inside.get(page.key, ())),
                              self._rtl)
                row.clicked.connect(lambda _=False, k=page.key: self._go(k))
                card.add(row)
                self._rows[page.key] = row
            parts.append(card)
            for p in parts:
                menu.addWidget(p)
            self._groups[group] = parts
        menu.addWidget(hint(_tr("Changes are saved as you make them.")))
        lay.addWidget(self._menu)
        self._results = QVBoxLayout()
        self._results.setSpacing(8)
        lay.addLayout(self._results)
        lay.addStretch()
        return w

    def _on_search(self, text: str) -> None:
        clear(self._results)
        text = text.strip()
        self._menu.setVisible(not text)
        if not text:
            return
        pages = [p for p in self.pages.values()
                 if p.group != "mullvad" or self._has_mullvad]
        found = [e for e in find(pages, text)
                 if not (e.page.key == "split" and e.segment == 0 and not self._has_mullvad)]
        words = fold(text).split()
        named = [p for p in pages if all(w in fold(p.title) for w in words)]
        if not found and not named:
            self._results.addWidget(hint(_tr("No settings found.")))
            return
        card = Card()
        for p in named:
            row = MenuRow(p.icon, p.title, "Mullvad VPN" if p.group == "mullvad" else "",
                          self._rtl)
            row.clicked.connect(lambda _=False, k=p.key: self._go(k))
            card.add(row)
        for e in found:
            where = f"Mullvad · {e.page.title}" if e.page.group == "mullvad" else e.page.title
            row = MenuRow(e.page.icon, e.title, where, self._rtl)
            row.clicked.connect(lambda _=False, x=e: self._reveal(x))
            card.add(row)
        self._results.addWidget(card)

    def _reveal(self, e) -> None:
        self._go(e.page.key)
        if e.page.segment_btns.buttons():
            e.page.show_segment(e.segment)
        area = self._areas[e.page.key]
        QTimer.singleShot(0, lambda: area.ensureWidgetVisible(e.label, 0, 90))
        flash(e.label)

    # ── the pages ─────────────────────────────────────────────

    def _build_pages(self) -> list[Page]:
        vpn, dns, connection, account = self._mullvad.build()
        self._add_rotation(connection)
        return [self._page_general(), self._page_automation(), self._page_split(),
                self._page_history(), account, vpn, dns, connection,
                self._page_protection(), self._page_tor(), self._page_dnscrypt(),
                self._page_i2p(), self._page_onion()]

    def _page_general(self) -> Page:
        p = Page("general", _tr("General"), "sliders-horizontal", "app")
        p.section(_tr("APPEARANCE"))
        lang = QComboBox()
        lang.addItem(_tr("System default"), i18n.SYSTEM)
        for code, native in i18n.LANGUAGES:
            lang.addItem(native, code)
        lang.setMaxVisibleItems(len(i18n.LANGUAGES) + 1)
        lang.setFixedWidth(170)
        p.row(_tr("Language"), lang,
              _tr("A new language applies the next time Entropy Shield opens."))
        self._bind_combo(("language",), lang)
        report = button(_tr("Report a translation issue"),
                        lambda: QDesktopServices.openUrl(QUrl(i18n.issue_url())), "ghostBtn")
        report.setToolTip(_tr("Opens GitHub in your default browser, not through Tor."))
        p.free(report, Qt.AlignmentFlag.AlignLeft)

        p.section(_tr("BEHAVIOUR"))
        self._bind_switch(("notifications",), p.switch(_tr("Notifications")))
        self._bind_switch(("update_check",), p.switch(
            _tr("Update Check"),
            _tr("Once per session, through Tor, after the first Tor connect.")))

        p.section(_tr("PRIVILEGE"))
        self._service_state = QLabel()
        self._service_state.setObjectName("settingValue")
        box = QWidget()
        h = QHBoxLayout(box)
        h.setContentsMargins(0, 0, 0, 0)
        h.addWidget(self._service_state)
        h.addWidget(button(_tr("Re-check"), self._refresh_service, "ghostBtn"))
        self._service_detail = hint()
        p.row(_tr("Service"), box, under=self._service_detail)

        p.section(_tr("WELCOME GUIDE"))
        p.free(button(_tr("Show the welcome guide again"),
                      lambda: (self.close_panel(), self.guide_requested.emit())),
               Qt.AlignmentFlag.AlignLeft)
        return p

    def _page_automation(self) -> Page:
        p = Page("automation", _tr("Automation"), "wifi", "app")
        p.section(_tr("BEHAVIOUR"))
        self._bind_switch(("autostart",), p.switch(_tr("Start on Login")),
                          load=autostart.is_enabled)
        self._bind_switch(("auto_connect",), p.switch(_tr("Auto-Connect")))

        p.section(_tr("TRUSTED NETWORKS"), _tr(
            "On a network you have not marked as trusted (a café's Wi-Fi, say), "
            "Entropy Shield connects by itself. Networks are told apart by "
            "their NetworkManager profile."))
        self._bind_switch(("trusted_networks", "enabled"),
                          p.switch(_tr("Protect on untrusted networks")))
        action = QComboBox()
        action.addItem(_tr("Mullvad VPN"), "mullvad")
        action.addItem(_tr("Entropy layers"), "entropy")
        action.setFixedWidth(170)
        p.row(_tr("Connect with"), action)
        self._bind_combo(("trusted_networks", "action"), action)
        self._bind_switch(("trusted_networks", "disconnect_on_trusted"),
                          p.switch(_tr("Disconnect on trusted networks")))
        self._here = hint()
        self._trust_here_btn = button(_tr("Trust this network"), self._trust_current)
        p.row(_tr("Now on"), self._trust_here_btn, under=self._here)
        self._trusted_box = QVBoxLayout()
        self._trusted_box.setSpacing(6)
        p.free(self._trusted_box)
        self._bind(("trusted_networks", "networks"),
                   lambda: [dict(t) for t in self._trusted], self._set_trusted)
        return p

    def _page_split(self) -> Page:
        p = Page("split", _tr("Split tunneling"), "waypoints", "app")
        p.segment(_tr("Mullvad VPN"))
        self._mullvad.build_split(p)
        p.segment("Tor")
        p.section(_tr("DOMAINS OUTSIDE TOR"), _tr(
            "These domains and their subdomains connect directly while Tor is on: they "
            "see your real IP address, and your internet provider sees the visit. Other "
            "sites on the same servers are affected too."))
        p.free(hint(_tr("Turn off DNS over HTTPS in your browser, or some subdomains may "
                        "not be recognised.")))
        self._domains = DomainList()
        self._domains.changed.connect(self._touch)
        p.free(self._domains)
        self._bind(("split_tunnel", "entropy_domains"),
                   self._domains.domains, self._domains.set_domains)

        p.section(_tr("APPS OUTSIDE TOR"), _tr(
            "The app connects directly, without Tor. Close it first if it is already "
            "open. Flatpak and Snap apps are not supported."))
        p.free(button(_tr("Launch an app outside Tor…"), self.direct_app_requested.emit,
                      "toolBtn"))

        p.section(_tr("PER-APP ROUTING"), _tr(
            "Rules match the Linux user an app runs as. Give an app its own "
            "user (for example: sudo -u steam steam) to route it separately. "
            "Rules apply while Tor is connected."))
        self._bind_switch(("per_app_routing", "enabled"), p.switch(_tr("Enable rules")))
        self._rules_box = QVBoxLayout()
        self._rules_box.setSpacing(6)
        p.free(self._rules_box)
        self._bind(("per_app_routing", "rules"),
                   lambda: [dict(r) for r in self._routing_rules], self._set_rules)
        p.section(_tr("ADD A RULE"))
        p.free(self._rule_form())
        return p

    def _rule_form(self) -> QFrame:
        form = QFrame()
        form.setObjectName("formCard")
        g = QGridLayout(form)
        g.setContentsMargins(14, 14, 14, 14)
        g.setHorizontalSpacing(12)
        g.setVerticalSpacing(10)

        self._rule_name = QLineEdit()
        self._rule_name.setPlaceholderText(_tr("App name, e.g. Steam"))
        self._rule_user = QComboBox()
        self._rule_user.setEditable(True)
        self._rule_user.lineEdit().setPlaceholderText(_tr("username or UID"))
        for name, uid in _local_users():
            self._rule_user.addItem(f"{name}  (uid {uid})", name)
        self._rule_user.setCurrentIndex(-1)
        self._rule_action = QComboBox()
        for key, label in _ROUTE_ACTIONS:
            self._rule_action.addItem(label, key)
        self._rule_error = QLabel("")
        self._rule_error.setObjectName("formError")
        self._rule_error.setWordWrap(True)
        self._rule_error.hide()

        for i, (text, w) in enumerate(((_tr("App"), self._rule_name),
                                       (_tr("Runs as"), self._rule_user),
                                       (_tr("Traffic"), self._rule_action))):
            lbl = QLabel(text)
            lbl.setObjectName("settingLabel")
            g.addWidget(lbl, i, 0)
            g.addWidget(w, i, 1)
        g.addWidget(self._rule_error, 3, 0, 1, 2)
        g.addWidget(button(_tr("Add rule"), self._add_routing_rule), 4, 1,
                    alignment=Qt.AlignmentFlag.AlignRight)
        g.setColumnStretch(1, 1)
        return form

    def _page_history(self) -> Page:
        p = Page("history", _tr("Connection history"), "history", "app")
        self._bind_switch(("history_enabled",), p.switch(
            _tr("Keep connection history"),
            _tr("Only when and where you were connected, kept on this computer. "
                "Nothing about what you did online.")))
        self._history_sum = QLabel()
        self._history_sum.setObjectName("settingValue")
        self._history_sum.setWordWrap(True)
        p.free(self._history_sum)
        self._history_box = QVBoxLayout()
        self._history_box.setSpacing(4)
        p.free(self._history_box)
        p.free(button(_tr("Clear history"), self._clear_history), Qt.AlignmentFlag.AlignLeft)
        return p

    def _add_rotation(self, p: Page) -> None:
        """Entropy Shield's own addition to Mullvad's connection settings."""
        p.section(_tr("NEW IP ADDRESS ON A TIMER"))
        combo = QComboBox()
        for m in self._ROTATE:
            combo.addItem(self._every(m), m)
        combo.setFixedWidth(170)
        p.row(_tr("Change Mullvad server"), combo,
              _tr("Mullvad picks another server in the same location, so websites see "
                  "a new IP address."))

        def _fill(minutes: int) -> None:
            if combo.findData(minutes) < 0:         # set by hand in the config
                combo.addItem(self._every(minutes), minutes)
            combo.setCurrentIndex(combo.findData(minutes))
        self._bind(("mullvad_rotate_minutes",), lambda: int(combo.currentData() or 0), _fill)
        combo.currentIndexChanged.connect(self._touch)

    @staticmethod
    def _every(minutes: int) -> str:
        if not minutes:
            return _tr("Never")
        if minutes == 60:
            return _tr("Every hour")
        if minutes > 60 and minutes % 60 == 0:
            return _tr("Every {n} hours", n=minutes // 60)
        return _tr("Every {n} minutes", n=minutes)

    def _page_protection(self) -> Page:
        p = Page("protection", _tr("Protection"), "shield-check", "entropy")
        p.section(_tr("BEHAVIOUR"))
        self._bind_switch(("kill_switch",), p.switch(
            _tr("Kill Switch"),
            _tr("If a privacy service drops, disconnect everything at once.")))
        self._bind_switch(("auto_reconnect", "enabled"), p.switch(
            _tr("Auto-Reconnect"),
            _tr("After a kill-switch event, reconnect after the delay.")))
        delay = spinbox(5, 120)
        delay.setSuffix(" s")
        self._bind_spin(("auto_reconnect", "delay_seconds"), p, _tr("Reconnect Delay"),
                        delay)
        p.section(_tr("PRIVACY"))
        self._bind_switch(("mac_randomize",), p.switch(
            _tr("MAC Randomize"),
            _tr("Random interface MAC on connect, restored on disconnect.")))
        return p

    def _page_tor(self) -> Page:
        p = Page("tor", "Tor", icons.LAYER_ICONS["tor"], "entropy")
        p.section(_tr("EXIT POLICY"))
        exits = QLineEdit()
        exits.setPlaceholderText("{de},{nl},{ch}")
        exits.setFixedWidth(190)
        p.row(_tr("Exit Nodes"), exits)
        self._bind(("tor", "exit_nodes"), lambda: exits.text().strip(), exits.setText)
        exits.textChanged.connect(self._typed)
        self._bind_switch(("tor", "strict_nodes"), p.switch(_tr("Strict Nodes")))
        self._bind_spin(("circuit_renewal_minutes",), p, _tr("Circuit Renewal (min)"),
                        spinbox(0, 120),
                        _tr("Request a new Tor identity every N minutes (0 = off)."))

        p.section(_tr("BRIDGES (Censorship Circumvention)"))
        self._bind_switch(("bridges", "enabled"), p.switch(_tr("Use Bridges")))
        transport = QComboBox()
        for t in _TRANSPORTS:
            transport.addItem(t, t)
        transport.setFixedWidth(130)
        p.row(_tr("Transport"), transport)
        self._bind_combo(("bridges", "transport"), transport)
        lines = QTextEdit()
        lines.setAcceptRichText(False)
        lines.setPlaceholderText(
            "Bridge obfs4 IP:PORT FINGERPRINT cert=... iat-mode=0\n"
            "(one bridge per line, from bridges.torproject.org)")
        lines.setFixedHeight(84)
        lines.setObjectName("bridgeLines")
        p.row(_tr("Bridge Lines"), None, under=lines)
        self._bind(("bridges", "lines"),
                   lambda: [ln.strip() for ln in lines.toPlainText().splitlines() if ln.strip()],
                   lambda v: lines.setPlainText("\n".join(v)))
        lines.textChanged.connect(self._typed)

        p.section(_tr("ADVANCED"))
        for key, title in (("trans_port", _tr("Trans Port")), ("dns_port", _tr("DNS Port")),
                           ("socks_port", _tr("SOCKS Port")),
                           ("control_port", _tr("Control Port"))):
            self._bind_spin(("tor", key), p, title, spinbox())
        return p

    def _page_dnscrypt(self) -> Page:
        p = Page("dnscrypt", "DNSCrypt", icons.LAYER_ICONS["dnscrypt"], "entropy")
        p.section(_tr("SERVER FILTERS"))
        for key, title in (("require_dnssec", _tr("Require DNSSEC")),
                           ("require_nolog", _tr("No-Log Only")),
                           ("require_nofilter", _tr("No-Filter Only"))):
            self._bind_switch(("dnscrypt", key), p.switch(title))
        p.section(_tr("PRIVACY"))
        self._bind_switch(("doh_block",), p.switch(
            _tr("Block DoH"),
            _tr("In DNSCrypt-only mode, block DNS-over-HTTPS/TLS/QUIC so apps cannot "
                "bypass dnscrypt-proxy.")))
        p.section(_tr("ADVANCED"))
        self._bind_spin(("dnscrypt", "port"), p, _tr("Listen Port"), spinbox())
        return p

    def _page_i2p(self) -> Page:
        p = Page("i2p", "I2P", icons.LAYER_ICONS["i2p"], "entropy")
        p.section(_tr("BANDWIDTH"))
        self._bind_spin(("i2p", "max_bandwidth"), p, _tr("Max KB/s  (0=∞)"), spinbox(0))
        p.section(_tr("ADVANCED"))
        self._bind_spin(("i2p", "http_port"), p, _tr("HTTP Proxy Port"), spinbox())
        self._bind_spin(("i2p", "socks_port"), p, _tr("SOCKS Port"), spinbox())
        return p

    def _page_onion(self) -> Page:
        p = Page("onion", _tr("Onion Server"), icons.LAYER_ICONS["onion_server"], "entropy")
        p.section(_tr("ONION HTTP SERVER"), _tr(
            "Serves a folder over a built-in HTTP server and publishes it as a "
            "Tor onion service. Turning this on also turns on Tor."))
        self._onion_serve_dir = QLineEdit()
        self._onion_serve_dir.setPlaceholderText(_tr("Default: your Public folder (~/Public)"))
        box = QWidget()
        h = QHBoxLayout(box)
        h.setContentsMargins(0, 0, 0, 0)
        h.addWidget(self._onion_serve_dir, 1)
        h.addWidget(button(_tr("Browse"), self._browse_serve_dir))
        p.row(_tr("Serve Directory"), None,
              _tr("Leave the folder blank to share your Public folder. Your home "
                  "folder itself is never shared — it holds keys and passwords."), under=box)
        self._bind(("onion_server", "serve_dir"),
                   lambda: self._onion_serve_dir.text().strip(), self._onion_serve_dir.setText)
        self._onion_serve_dir.textChanged.connect(self._typed)
        self._bind_spin(("onion_server", "hs_port"), p, _tr("Onion Port"), spinbox())
        self._bind_spin(("onion_server", "local_port"), p, _tr("Local HTTP Port"), spinbox())
        p.free(hint(_tr("Your .onion address appears in the activity log after connecting.")))
        return p

    # ── reading and writing the config ────────────────────────

    def _bind(self, path: tuple, read, fill, load=None) -> None:
        """Tie a control to a config value: *read* and *fill* the control,
        *load* the value from elsewhere than the config."""
        self._fields[path] = (read, fill, load or (lambda: cfg().get(*path)))

    def _bind_switch(self, path: tuple, sw, load=None) -> None:
        self._bind(path, sw.isChecked, lambda v: sw.setChecked(bool(v), silent=True), load)
        sw.toggled.connect(self._touch)

    def _bind_combo(self, path: tuple, combo: QComboBox) -> None:
        self._bind(path, combo.currentData,
                   lambda v: combo.setCurrentIndex(max(0, combo.findData(v))))
        combo.currentIndexChanged.connect(self._touch)

    def _bind_spin(self, path: tuple, page: Page, title: str, sb, desc: str = "") -> None:
        page.row(title, sb, desc)
        self._bind(path, sb.value, sb.setValue)
        sb.valueChanged.connect(self._touch)

    def _populate(self) -> None:
        self._has_mullvad = mullvad.available()
        for w in self._groups["mullvad"]:
            w.setVisible(self._has_mullvad)
        split = self.pages["split"]
        for b in split.segment_btns.buttons():
            b.setVisible(self._has_mullvad)
        tor = cfg().get("mode") != "mullvad" or not self._has_mullvad
        split.show_segment(1 if tor else 0)

        self._loading = True
        try:
            for read, fill, load in self._fields.values():
                fill(load())
        finally:
            self._loading = False
        self._base = {path: f[0]() for path, f in self._fields.items()}
        self._rule_error.hide()
        self._render_history()
        self._show_notice()

    def _touch(self, *_a) -> None:
        """A control changed: save it."""
        if not self._loading:
            self._save_timer.start(150)

    def _typed(self, *_a) -> None:
        """Text is being typed: save once that pauses."""
        if not self._loading:
            self._save_timer.start(900)

    def _flush(self) -> None:
        """Save what is still being typed before the page goes away."""
        w = self.focusWidget()
        if w is not None and w is not self and self.isVisible():
            w.clearFocus()              # a spin box takes its text over now
        if self._save_timer.isActive():
            self._save_timer.stop()
            self._commit()

    def _commit(self) -> None:
        """Write the controls that changed since they were filled, and only
        those: the rest of the config may have changed elsewhere."""
        now = {path: f[0]() for path, f in self._fields.items()}
        changed = {p for p, v in now.items() if v != self._base.get(p)}
        conflict = self._port_conflict({p: now[p] for p in _PORTS}) if changed & _PORTS else ""
        if conflict:
            changed -= _PORTS           # tried again with the next change
        self._show_notice(conflict)
        if not changed:
            return
        for path in changed:
            cfg().set(*path, now[path])
            self._base[path] = now[path]
        cfg().save()
        if ("autostart",) in changed:
            (autostart.enable if now[("autostart",)] else autostart.disable)()
        self.saved.emit(changed)

    @staticmethod
    def _port_conflict(ports: dict[tuple, int]) -> str:
        """What is wrong when two services are given the same port, or ""."""
        names = {
            ("tor", "trans_port"): "Tor TransPort", ("tor", "dns_port"): "Tor DNSPort",
            ("tor", "socks_port"): "Tor SOCKSPort", ("tor", "control_port"): "Tor ControlPort",
            ("dnscrypt", "port"): "DNSCrypt Port", ("i2p", "http_port"): "I2P HTTP Port",
            ("i2p", "socks_port"): "I2P SOCKS Port",
            ("onion_server", "local_port"): "Onion HTTP Port",
        }
        seen: dict[int, str] = {}
        for path, name in names.items():
            port = ports[path]
            if port in seen:
                return _tr("Port conflict: {first} and {second} both use port {port}.",
                           first=name, second=seen[port], port=port)
            seen[port] = name
        return ""

    def set_reconnect(self, needed: bool) -> None:
        """Whether a change waits for the running layers to reconnect."""
        self._reconnect = needed
        self._show_notice()

    def _show_notice(self, problem: str = "") -> None:
        if problem:
            self._notice.say(problem)
        elif self._reconnect:
            self._notice.say(_tr("Some changes apply after you reconnect."), _tr("Reconnect"))
        else:
            self._notice.say("")

    def _on_reconnect(self) -> None:
        self._flush()
        self.set_reconnect(False)
        self.reconnect_requested.emit()

    def _refresh_service(self) -> None:
        state, detail = _daemon_status()
        self._service_state.setText(state)
        self._service_detail.setText(detail)

    def _set_rules(self, rules: list) -> None:
        self._routing_rules = [dict(r) for r in rules]
        self._render_rules()

    def _set_trusted(self, nets: list) -> None:
        self._trusted = [dict(t) for t in nets]
        self._render_trusted()

    # ── lists ─────────────────────────────────────────────────

    def show_split_state(self, state: dict) -> None:
        self._domains.show_state(state if state.get("mode") == "entropy"
                                 or state.get("error") else {})

    def _rule_user_value(self) -> str:
        cb = self._rule_user
        text = cb.currentText().strip()
        i = cb.findText(text)
        return cb.itemData(i) if i >= 0 and cb.itemData(i) else text

    def _add_routing_rule(self) -> None:
        who = self._rule_user_value()
        if not _USER_RE.match(who):
            self._rule_error.setText(
                _tr("Choose a user from the list, or type a username / numeric UID."))
            self._rule_error.show()
            return
        self._rule_error.hide()
        name = self._rule_name.text().strip() or who
        action = self._rule_action.currentData()
        # one rule per user — a newer rule replaces the old one
        self._routing_rules = [r for r in self._routing_rules if r["uid_or_user"] != who]
        self._routing_rules.append({"name": name[:64], "uid_or_user": who, "action": action})
        self._touch()
        self._rule_name.clear()
        self._rule_user.setCurrentIndex(-1)
        self._rule_user.clearEditText()
        self._render_rules()

    def _remove_routing_rule(self, who: str) -> None:
        self._routing_rules = [r for r in self._routing_rules if r["uid_or_user"] != who]
        self._touch()
        self._render_rules()

    def _render_rules(self) -> None:
        clear(self._rules_box)
        if not self._routing_rules:
            self._rules_box.addWidget(hint(
                _tr("No rules yet — every app follows the active privacy layers.")))
            return
        labels = dict(_ROUTE_ACTIONS)
        for rule in self._routing_rules:
            row = QFrame()
            row.setObjectName("ruleRow")
            h = QHBoxLayout(row)
            h.setContentsMargins(12, 8, 8, 8)
            h.setSpacing(10)
            text = QVBoxLayout()
            text.setSpacing(2)
            name = QLabel(rule["name"])
            name.setObjectName("ruleName")
            sub = QLabel(f"{rule['uid_or_user']}  ·  {labels.get(rule['action'], rule['action'])}")
            sub.setObjectName("settingHint")
            text.addWidget(name)
            text.addWidget(sub)
            h.addLayout(text, stretch=1)
            rm = QPushButton()
            rm.setObjectName("iconBtn")
            rm.setIcon(icons.icon("x", theme()["text_muted"]))
            rm.setIconSize(icons.qsize(14))
            rm.setToolTip(_tr("Remove rule"))
            rm.setCursor(Qt.CursorShape.PointingHandCursor)
            rm.clicked.connect(lambda _=False, who=rule["uid_or_user"]: self._remove_routing_rule(who))
            h.addWidget(rm, alignment=Qt.AlignmentFlag.AlignVCenter)
            self._rules_box.addWidget(row)

    def _browse_serve_dir(self) -> None:
        current = self._onion_serve_dir.text().strip() or ""
        path = QFileDialog.getExistingDirectory(
            self, _tr("Select directory to serve"), current or "")
        if path:
            self._onion_serve_dir.setText(path)

    def _render_trusted(self) -> None:
        clear(self._trusted_box)
        if not self._trusted:
            self._trusted_box.addWidget(hint(_tr("No trusted networks yet.")))
            return
        for net in self._trusted:
            row = QFrame()
            row.setObjectName("ruleRow")
            h = QHBoxLayout(row)
            h.setContentsMargins(12, 6, 8, 6)
            h.setSpacing(10)
            ic = QLabel()
            ic.setPixmap(icons.icon("wifi", theme()["text_muted"]).pixmap(icons.qsize(14)))
            h.addWidget(ic)
            name = QLabel(net.get("name") or net["uuid"][:8])
            name.setObjectName("ruleName")
            h.addWidget(name, 1)
            rm = QPushButton()
            rm.setObjectName("iconBtn")
            rm.setIcon(icons.icon("x", theme()["text_muted"]))
            rm.setIconSize(icons.qsize(14))
            rm.setToolTip(_tr("Stop trusting this network"))
            rm.setCursor(Qt.CursorShape.PointingHandCursor)
            rm.clicked.connect(lambda _=False, u=net["uuid"]: self._untrust(u))
            h.addWidget(rm)
            self._trusted_box.addWidget(row)

    def _refresh_here(self) -> None:
        self._active_nets = networks.active()
        if not self._active_nets:
            self._here.setText(_tr("No network"))
            self._trust_here_btn.setEnabled(False)
            return
        known = {t["uuid"] for t in self._trusted}
        self._here.setText(", ".join(n.name for n in self._active_nets))
        self._trust_here_btn.setEnabled(any(n.uuid not in known for n in self._active_nets))

    def _trust_current(self) -> None:
        known = {t["uuid"] for t in self._trusted}
        for n in self._active_nets:
            if n.uuid not in known:
                self._trusted.append({"uuid": n.uuid, "name": n.name})
        self._render_trusted()
        self._refresh_here()
        self._touch()

    def _untrust(self, uuid: str) -> None:
        self._trusted = [t for t in self._trusted if t["uuid"] != uuid]
        self._render_trusted()
        self._refresh_here()
        self._touch()

    @staticmethod
    def _duration(secs: int) -> str:
        h, m = secs // 3600, secs // 60 % 60
        if h:
            return _tr("{h} h {m} min", h=h, m=m)
        return _tr("{m} min", m=max(1, m) if secs else 0)

    def _render_history(self) -> None:
        import datetime
        clear(self._history_box)
        sessions = history.load()
        now = datetime.datetime.now()
        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        week = midnight - 6 * 86400
        total = _tr(
            "Protected today: {today}  ·  last 7 days: {week}",
            today=self._duration(history.total_seconds(sessions, midnight)),
            week=self._duration(history.total_seconds(sessions, week)))
        self._history_sum.setText(total)
        self._rows["history"].set_desc(total)
        if not sessions:
            self._history_box.addWidget(hint(_tr("No connections recorded yet.")))
            return
        for s in reversed(sessions[-25:]):
            row = QFrame()
            row.setObjectName("historyRow")
            h = QHBoxLayout(row)
            h.setContentsMargins(10, 5, 10, 5)
            h.setSpacing(10)
            when = datetime.datetime.fromtimestamp(s.start)
            day = when.strftime("%d.%m  %H:%M")
            t = QLabel(day)
            t.setObjectName("historyWhen")
            t.setFixedWidth(92)
            mode = _tr("Mullvad") if s.mode == "mullvad" else _tr("Entropy")
            where = QLabel(f"{mode}  ·  {s.where}" if s.where else mode)
            where.setObjectName("historyWhere")
            dur = QLabel(_tr("now") if not s.end else self._duration(s.seconds))
            dur.setObjectName("historyDur")
            h.addWidget(t)
            h.addWidget(where, 1)
            h.addWidget(dur)
            self._history_box.addWidget(row)

    def _clear_history(self) -> None:
        box = QMessageBox(self)
        box.setWindowTitle(_tr("Clear history"))
        box.setText(_tr("Delete the whole connection history? This cannot be undone."))
        box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        if box.exec() == QMessageBox.StandardButton.Yes:
            history.clear()
            self._render_history()

    # ── paint ─────────────────────────────────────────────────

    def paintEvent(self, _e) -> None:
        # Frosted modal: the blurred window backdrop, dimmed, behind the card.
        p = QPainter(self)
        paint_modal_backdrop(p, self)

    def mousePressEvent(self, e) -> None:
        if not self._card.geometry().contains(e.pos()):
            self.close_panel()
