"""Cards that sit over the window: the first-run guide and the problem banner."""
from __future__ import annotations

from PyQt6.QtCore import (
    QEasingCurve, QPoint, QPropertyAnimation, QRect, QRectF, QSize, Qt, QUrl,
    pyqtSignal,
)
from PyQt6.QtGui import QColor, QDesktopServices, QPainter
from PyQt6.QtWidgets import (
    QFrame, QGraphicsOpacityEffect, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QSizePolicy, QStackedWidget, QVBoxLayout, QWidget,
)

from core import mullvad
from gui import icons
from gui.i18n import _ as _tr
from gui.themes import current as theme
from gui.widgets import ToggleSwitch, paint_modal_backdrop

_MARGIN = 14


def _label(text: str, name: str, wrap: bool = False) -> QLabel:
    lbl = QLabel(text)
    lbl.setObjectName(name)
    if wrap:
        lbl.setWordWrap(True)
        lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    return lbl


class _Dots(QWidget):
    """Step indicator: the current step is a short bar, the others dots."""

    def __init__(self, n: int, parent=None):
        super().__init__(parent)
        self._n, self._i = n, 0
        self.setFixedSize(16 * n + 10, 10)

    def set_index(self, i: int) -> None:
        self._i = i
        self.update()

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        x = 0.0
        for k in range(self._n):
            w = 18.0 if k == self._i else 6.0
            p.setBrush(QColor(255, 255, 255, 230 if k == self._i else 60))
            p.drawRoundedRect(QRectF(x, 2, w, 6), 3, 3)
            x += w + 6


class _Choice(QPushButton):
    """A large selectable card: icon, title and one line of description."""

    def __init__(self, icon: str, title: str, text: str, parent=None):
        super().__init__(parent)
        self.setObjectName("choiceCard")
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(86)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._icon_name = icon
        h = QHBoxLayout(self)
        h.setContentsMargins(16, 14, 16, 14)
        h.setSpacing(14)
        self._icon = QLabel()
        self._icon.setFixedSize(36, 36)
        self._icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._icon.setObjectName("choiceIcon")
        h.addWidget(self._icon, 0, Qt.AlignmentFlag.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(3)
        col.addWidget(_label(title, "choiceTitle"))
        col.addWidget(_label(text, "choiceText", wrap=True))
        h.addLayout(col, 1)
        for w in (self._icon,):
            w.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        for i in range(col.count()):
            col.itemAt(i).widget().setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.toggled.connect(lambda _c: self.refresh_icon())
        self.refresh_icon()

    def refresh_icon(self) -> None:
        col = "#ffffff" if self.isChecked() else theme()["text_muted"]
        self._icon.setPixmap(icons.icon(self._icon_name, col).pixmap(icons.qsize(20)))

    def sizeHint(self) -> QSize:
        return QSize(200, max(86, self.layout().sizeHint().height()))


class Onboarding(QWidget):
    """Three short steps on first start: pick a mode, get it ready, and a few
    tips.  finished(mode, layers, connect_now)."""

    finished = pyqtSignal(str, dict, bool)

    def __init__(self, parent: QWidget, mode: str = "entropy"):
        super().__init__(parent)
        self._mode = mode
        from gui.mullvad_panel import JobRunner
        self._jobs = JobRunner(lambda _m: None)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self._card = QFrame(self)
        self._card.setObjectName("settingsCard")
        lay = QVBoxLayout(self._card)
        lay.setContentsMargins(22, 18, 22, 18)
        lay.setSpacing(14)

        top = QHBoxLayout()
        self._dots = _Dots(3)
        top.addWidget(self._dots, 0, Qt.AlignmentFlag.AlignVCenter)
        top.addStretch()
        skip = QPushButton(_tr("Skip"))
        skip.setObjectName("ghostBtn")
        skip.setCursor(Qt.CursorShape.PointingHandCursor)
        skip.clicked.connect(lambda: self._finish(False))
        top.addWidget(skip)
        lay.addLayout(top)

        self._stack = QStackedWidget()
        self._stack.addWidget(self._page_mode())
        self._stack.addWidget(self._page_ready())
        self._stack.addWidget(self._page_tips())
        lay.addWidget(self._stack, 1)

        foot = QHBoxLayout()
        self._back = QPushButton(_tr("Back"))
        self._back.setObjectName("ghostBtn")
        self._back.setCursor(Qt.CursorShape.PointingHandCursor)
        self._back.clicked.connect(lambda: self._go(self._stack.currentIndex() - 1))
        self._later = QPushButton(_tr("Later"))
        self._later.setObjectName("ghostBtn")
        self._later.setCursor(Qt.CursorShape.PointingHandCursor)
        self._later.clicked.connect(lambda: self._finish(False))
        self._next = QPushButton(_tr("Continue"))
        self._next.setObjectName("smallPrimaryBtn")
        self._next.setFixedHeight(36)
        self._next.setMinimumWidth(130)
        self._next.setCursor(Qt.CursorShape.PointingHandCursor)
        self._next.clicked.connect(self._on_next)
        foot.addWidget(self._back)
        foot.addStretch()
        foot.addWidget(self._later)
        foot.addWidget(self._next)
        lay.addLayout(foot)

        self._fx = QGraphicsOpacityEffect(self)
        self.setGraphicsEffect(self._fx)
        self._fade = QPropertyAnimation(self._fx, b"opacity", self)
        self._fade.setDuration(220)
        self._fade.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.hide()

    # ── pages ─────────────────────────────────────────────────────────────────

    def _page_mode(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 6, 0, 0)
        v.setSpacing(10)
        v.addWidget(_label(_tr("Welcome to Entropy Shield"), "onbTitle"))
        v.addWidget(_label(_tr("How should your connection be protected? You can "
                               "switch at any time."), "onbText", wrap=True))
        v.addSpacing(6)
        self._pick_entropy = _Choice(
            "layers", _tr("Entropy layers"),
            _tr("Tor, DNSCrypt and I2P. Free, the most anonymous, slower."))
        self._pick_mullvad = _Choice(
            "shield-check", _tr("Mullvad VPN"),
            _tr("Fast and simple, for every day. Needs a Mullvad account."))
        for b, m in ((self._pick_entropy, "entropy"), (self._pick_mullvad, "mullvad")):
            b.clicked.connect(lambda _c, mode=m: self._pick(mode))
            v.addWidget(b)
        v.addStretch()
        return w

    def _page_ready(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 6, 0, 0)
        v.setSpacing(10)
        self._ready_title = _label("", "onbTitle")
        self._ready_text = _label("", "onbText", wrap=True)
        v.addWidget(self._ready_title)
        v.addWidget(self._ready_text)
        v.addSpacing(4)

        # Entropy: which layers.
        self._layers_box = QWidget()
        lv = QVBoxLayout(self._layers_box)
        lv.setContentsMargins(0, 0, 0, 0)
        lv.setSpacing(12)
        self._layer_sw: dict[str, ToggleSwitch] = {}
        for key, title, text in (
            ("use_tor", "Tor", _tr("Hides who you are and where you are. "
                                   "Every connection leaves through Tor.")),
            ("use_dnscrypt", "DNSCrypt", _tr("Encrypts the names of the sites you "
                                             "visit, so the network cannot read them.")),
            ("use_i2p", "I2P", _tr("Opens the I2P network's sites. Leave it off "
                                   "unless you need it.")),
        ):
            row = QHBoxLayout()
            row.setSpacing(12)
            col = QVBoxLayout()
            col.setSpacing(2)
            col.addWidget(_label(title, "layerName"))
            col.addWidget(_label(text, "settingHint", wrap=True))
            row.addLayout(col, 1)
            sw = ToggleSwitch(checked=key != "use_i2p")
            row.addWidget(sw, 0, Qt.AlignmentFlag.AlignTop)
            self._layer_sw[key] = sw
            lv.addLayout(row)
        v.addWidget(self._layers_box)

        # Mullvad: installed, logged in.
        self._mv_box = QWidget()
        mv = QVBoxLayout(self._mv_box)
        mv.setContentsMargins(0, 0, 0, 0)
        mv.setSpacing(10)
        self._mv_state = _label("", "onbState", wrap=True)
        mv.addWidget(self._mv_state)
        self._mv_login = QWidget()
        ml = QHBoxLayout(self._mv_login)
        ml.setContentsMargins(0, 0, 0, 0)
        ml.setSpacing(8)
        self._mv_number = QLineEdit()
        self._mv_number.setPlaceholderText(_tr("Account number"))
        self._mv_number.setEchoMode(QLineEdit.EchoMode.Password)
        self._mv_number.setMaxLength(19)
        self._mv_number.setFixedHeight(36)
        self._mv_go = QPushButton(_tr("Log in"))
        self._mv_go.setObjectName("smallPrimaryBtn")
        self._mv_go.setFixedHeight(36)
        self._mv_go.setCursor(Qt.CursorShape.PointingHandCursor)
        self._mv_go.clicked.connect(self._mv_do_login)
        self._mv_number.returnPressed.connect(self._mv_do_login)
        ml.addWidget(self._mv_number, 1)
        ml.addWidget(self._mv_go)
        mv.addWidget(self._mv_login)
        self._mv_get = QPushButton(_tr("Get Mullvad VPN"))
        self._mv_get.setObjectName("fixBtn")
        self._mv_get.setCursor(Qt.CursorShape.PointingHandCursor)
        self._mv_get.clicked.connect(lambda: QDesktopServices.openUrl(
            QUrl("https://mullvad.net/download/vpn/linux")))
        mv.addWidget(self._mv_get, 0, Qt.AlignmentFlag.AlignLeft)
        v.addWidget(self._mv_box)
        v.addStretch()
        return w

    def _page_tips(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 6, 0, 0)
        v.setSpacing(10)
        v.addWidget(_label(_tr("You are all set"), "onbTitle"))
        v.addWidget(_label(_tr("A few things worth knowing:"), "onbText", wrap=True))
        v.addSpacing(4)
        self._tip_icons = []
        for icon, title, text in (
            ("power", _tr("The tray icon"),
             _tr("Click it to open or hide this window. Its glasses turn green "
                 "when you are protected.")),
            ("layers", _tr("Profiles"),
             _tr("Everyday, Private or Maximum: one click sets the mode and "
                 "its settings.")),
            ("wifi", _tr("Trusted networks"),
             _tr("Connect by itself on any Wi-Fi you have not marked as "
                 "trusted. In Settings → Automation.")),
            ("shield-check", _tr("Leak test"),
             _tr("Checks that nothing gets past the protection, and offers a "
                 "fix when something does.")),
        ):
            row = QHBoxLayout()
            row.setSpacing(12)
            ic = QLabel()
            ic.setFixedSize(30, 30)
            ic.setObjectName("tipIcon")
            ic.setAlignment(Qt.AlignmentFlag.AlignCenter)
            ic.setProperty("icon_name", icon)
            self._tip_icons.append(ic)
            row.addWidget(ic, 0, Qt.AlignmentFlag.AlignTop)
            col = QVBoxLayout()
            col.setSpacing(1)
            col.addWidget(_label(title, "layerName"))
            col.addWidget(_label(text, "settingHint", wrap=True))
            row.addLayout(col, 1)
            v.addLayout(row)
        v.addStretch()
        return w

    # ── flow ──────────────────────────────────────────────────────────────────

    def _pick(self, mode: str) -> None:
        self._mode = mode
        self._pick_entropy.setChecked(mode == "entropy")
        self._pick_mullvad.setChecked(mode == "mullvad")

    def _go(self, i: int) -> None:
        i = max(0, min(2, i))
        if i == 1:
            self._prepare_ready()
        self._stack.setCurrentIndex(i)
        self._dots.set_index(i)
        self._back.setVisible(i > 0)
        self._later.setVisible(i == 2)
        self._next.setText(_tr("Connect now") if i == 2 else _tr("Continue"))
        self._place()

    def _on_next(self) -> None:
        i = self._stack.currentIndex()
        if i < 2:
            self._go(i + 1)
        else:
            self._finish(True)

    def _prepare_ready(self) -> None:
        entropy = self._mode == "entropy"
        self._layers_box.setVisible(entropy)
        self._mv_box.setVisible(not entropy)
        if entropy:
            self._ready_title.setText(_tr("Choose your layers"))
            self._ready_text.setText(_tr("Tor and DNSCrypt together suit most "
                                         "people. You can change this later."))
        else:
            self._ready_title.setText(_tr("Your Mullvad account"))
            self._ready_text.setText(_tr("Entropy Shield drives the Mullvad VPN app "
                                         "installed on this computer."))
            self._mv_refresh()

    def _mv_refresh(self) -> None:
        self._mv_login.hide()
        self._mv_get.hide()
        if not mullvad.available():
            self._mv_state.setText(_tr("The Mullvad VPN app is not installed yet. "
                                       "Install it, then come back here."))
            self._mv_get.show()
            return
        self._mv_state.setText("…")
        self._jobs.run(mullvad.account, self._mv_show,
                       lambda _e: self._mv_state.setText(
                           _tr("The Mullvad service is not running")))

    def _mv_show(self, acct) -> None:
        if acct.logged_in:
            self._mv_state.setText("✓  " + _tr("Logged in. Your account is ready."))
        else:
            self._mv_state.setText(_tr("Log in with your 16-digit account number."))
            self._mv_login.show()

    def _mv_do_login(self) -> None:
        number = self._mv_number.text().replace(" ", "")
        if not number:
            return
        self._mv_go.setEnabled(False)

        def ok(_r) -> None:
            self._mv_go.setEnabled(True)
            self._mv_number.clear()
            self._mv_refresh()

        def bad(err: str) -> None:
            self._mv_go.setEnabled(True)
            self._mv_state.setText(err)
        self._jobs.run(lambda: mullvad.login(number), ok, bad)

    def _finish(self, connect: bool) -> None:
        layers = {k: sw.isChecked() for k, sw in self._layer_sw.items()}
        layers["use_onion_server"] = False
        self.hide()
        self.finished.emit(self._mode, layers, connect)

    # ── overlay ───────────────────────────────────────────────────────────────

    def open(self) -> None:
        self.setGeometry(self.parent().rect())
        for ic in self._tip_icons:
            ic.setPixmap(icons.icon(ic.property("icon_name"), "#ffffff")
                         .pixmap(icons.qsize(16)))
        self._pick(self._mode)
        self._go(0)
        self.show()
        self.raise_()
        self._fade.stop()
        self._fade.setStartValue(0.0)
        self._fade.setEndValue(1.0)
        self._fade.start()

    def _place(self) -> None:
        m = _MARGIN
        w = self.width() - 2 * m
        self._card.setFixedWidth(w)
        self._card.layout().activate()
        # One height for every step, so the buttons do not jump about.
        h = min(self.height() - 2 * m, max(460, self._card.sizeHint().height()))
        self._card.setGeometry(QRect(m, (self.height() - h) // 2, w, h))

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        if self.isVisible():
            self._place()

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        paint_modal_backdrop(p, self)


class ProblemBanner(QFrame):
    """A banner over the bottom of the window: what went wrong, in plain
    words, and the buttons that fix it.  It hides itself when dismissed or
    when the problem goes away (clear())."""

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setObjectName("problemBanner")
        self._key = ""
        h = QHBoxLayout(self)
        h.setContentsMargins(14, 12, 10, 12)
        h.setSpacing(12)
        self._icon = QLabel()
        self._icon.setFixedSize(20, 20)
        h.addWidget(self._icon, 0, Qt.AlignmentFlag.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(2)
        self._title = _label("", "problemTitle")
        self._text = _label("", "problemText", wrap=True)
        col.addWidget(self._title)
        col.addWidget(self._text)
        self._buttons = QHBoxLayout()
        self._buttons.setSpacing(6)
        self._buttons.setContentsMargins(0, 6, 0, 0)
        col.addLayout(self._buttons)
        h.addLayout(col, 1)
        self._x = QPushButton()
        self._x.setObjectName("settingsBtn")
        self._x.setFixedSize(26, 26)
        self._x.setIconSize(icons.qsize(14))
        self._x.setCursor(Qt.CursorShape.PointingHandCursor)
        self._x.clicked.connect(self.clear)
        h.addWidget(self._x, 0, Qt.AlignmentFlag.AlignTop)
        self._anim = QPropertyAnimation(self, b"pos", self)
        self._anim.setDuration(260)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.hide()

    @property
    def key(self) -> str:
        return self._key if self.isVisible() else ""

    def show_problem(self, key: str, title: str, text: str, actions=()) -> None:
        """*actions*: (label, callback, primary) tuples; at most three."""
        self._key = key
        self._title.setText(title)
        self._text.setText(text)
        while self._buttons.count():
            item = self._buttons.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        for label, cb, primary in list(actions)[:3]:
            b = QPushButton(label)
            b.setObjectName("smallPrimaryBtn" if primary else "fixBtn")
            b.setFixedHeight(28)
            b.setCursor(Qt.CursorShape.PointingHandCursor)

            def run(_c=False, f=cb) -> None:
                self.clear()
                f()
            b.clicked.connect(run)
            self._buttons.addWidget(b)
        self._buttons.addStretch()
        self._icon.setPixmap(icons.icon("triangle-alert", "#f87171").pixmap(icons.qsize(18)))
        self._x.setIcon(icons.icon("x", theme()["text_muted"]))
        was = self.isVisible()
        self._place(animate=not was)
        self.show()
        self.raise_()

    def clear(self, key: str = "") -> None:
        """Hide; with *key*, only if that problem is the one shown."""
        if key and key != self._key:
            return
        self._key = ""
        self.hide()

    def _place(self, animate: bool = False) -> None:
        par = self.parentWidget()
        m = _MARGIN + 6
        w = par.width() - 2 * m
        self.setFixedWidth(w)
        self.layout().activate()
        hgt = self.heightForWidth(w) if self.hasHeightForWidth() else self.sizeHint().height()
        hgt = max(hgt, self.sizeHint().height())
        self.setFixedHeight(hgt)
        end = QPoint(m, par.height() - hgt - m)
        if animate:
            self._anim.stop()
            self._anim.setStartValue(QPoint(m, par.height()))
            self._anim.setEndValue(end)
            self._anim.start()
        else:
            self.move(end)

    def reposition(self) -> None:
        if self.isVisible():
            self._place()
