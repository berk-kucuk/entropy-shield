"""Building blocks of the settings menu: pages of grouped rows, the menu rows
that open them, and the search over all of them.

Every row a page adds is also an entry of the search, so nothing has to be
listed twice.
"""
from __future__ import annotations

from dataclasses import dataclass

from PyQt6.QtCore import QEvent, QObject, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QAbstractSpinBox, QButtonGroup, QComboBox, QFrame, QHBoxLayout, QLabel,
    QPushButton, QSizePolicy, QSpinBox, QVBoxLayout, QWidget,
)

from gui import icons
from gui.themes import current as theme
from gui.widgets import ToggleSwitch


@dataclass
class Entry:
    """One thing the search can find."""
    page: "Page"
    title: str
    desc: str
    section: str
    label: QLabel
    segment: int


def fold(text: str) -> str:
    """For comparing: no case, and Turkish İ/ı count as i."""
    return " ".join(text.replace("İ", "i").replace("ı", "i").casefold().split())


def find(pages: "list[Page]", query: str, limit: int = 30) -> list[Entry]:
    """Entries that contain every word of *query*, names before descriptions."""
    words = fold(query).split()
    if not words:
        return []
    names, rest = [], []
    for page in pages:
        for e in page.entries:
            if not e.section and any(x.section == e.title for x in page.entries):
                continue                # a heading: its settings are found by it
            title = fold(e.title)
            everything = fold(f"{e.title} {e.section} {e.desc}")
            if all(w in title for w in words):
                names.append(e)
            elif all(w in everything for w in words):
                rest.append(e)
    return (names + rest)[:limit]


class _NoWheel(QObject):
    """Scrolling a page must not change the control under the pointer: every
    change here takes effect at once."""

    def eventFilter(self, _obj, event) -> bool:
        if event.type() == QEvent.Type.Wheel:
            event.ignore()          # goes on to the page, which scrolls
            return True
        return False


_no_wheel = _NoWheel()


def hint(text: str = "") -> QLabel:
    """Small explanatory text that wraps to the page's width."""
    lbl = QLabel(text)
    lbl.setObjectName("settingHint")
    lbl.setWordWrap(True)
    lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    return lbl


def button(text: str, slot, name: str = "fixBtn") -> QPushButton:
    b = QPushButton(text)
    b.setObjectName(name)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    b.clicked.connect(lambda _=False: slot())
    return b


def to_start(label: QLabel, rtl: bool) -> QLabel:
    """Latin names such as "Tor" also start on the right in Arabic and Persian."""
    if rtl:
        label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignAbsolute
                           | Qt.AlignmentFlag.AlignVCenter)
    return label


def spinbox(lo: int = 1, hi: int = 65535, width: int = 100) -> QSpinBox:
    sb = QSpinBox()
    sb.setRange(lo, hi)
    sb.setFixedWidth(width)
    sb.setKeyboardTracking(False)       # a port counts once it is typed out
    return sb


def clear(box) -> None:
    """Empty a layout of its widgets."""
    while box.count():
        w = box.takeAt(0).widget()
        if w:
            w.hide()
            w.deleteLater()


class Card(QFrame):
    """A group of rows with a thin line between them."""

    def __init__(self):
        super().__init__()
        self.setObjectName("settingGroup")
        self._lay = QVBoxLayout(self)
        self._lay.setContentsMargins(0, 2, 0, 2)
        self._lay.setSpacing(0)

    def add(self, w: QWidget) -> None:
        if self._lay.count():
            line = QFrame()
            line.setObjectName("settingLine")
            line.setFixedHeight(1)
            self._lay.addWidget(line)
        self._lay.addWidget(w)


class Page(QWidget):
    """One page of settings.  Rows go into the group last started with
    section(); segment() splits a page in two that share its place."""

    def __init__(self, key: str, title: str, icon: str, group: str = ""):
        super().__init__()
        self.key, self.title, self.icon, self.group = key, title, icon, group
        self.entries: list[Entry] = []
        self._lay = QVBoxLayout(self)
        self._lay.setContentsMargins(18, 2, 18, 18)
        self._lay.setSpacing(8)
        self._into = self._lay
        self._card: Card | None = None
        self._section = ""
        self._segments: list[QWidget] = []
        self._seg_bar: QHBoxLayout | None = None
        self.segment_btns = QButtonGroup(self)
        self.segment_btns.setExclusive(True)
        self.segment_btns.idClicked.connect(self.show_segment)

    # ── structure ─────────────────────────────────────────────────────────────

    def segment(self, title: str) -> None:
        if self._seg_bar is None:
            self._seg_bar = QHBoxLayout()
            self._seg_bar.setSpacing(6)
            self._lay.addLayout(self._seg_bar)
        n = len(self._segments)
        b = QPushButton(title)
        b.setObjectName("segmentBtn")
        b.setCheckable(True)
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        self.segment_btns.addButton(b, n)
        self._seg_bar.addWidget(b, 1)
        w = QWidget()
        self._into = QVBoxLayout(w)
        self._into.setContentsMargins(0, 0, 0, 0)
        self._into.setSpacing(8)
        self._segments.append(w)
        self._lay.addWidget(w)
        self._card = None
        self.show_segment(0)

    def show_segment(self, n: int) -> None:
        for i, w in enumerate(self._segments):
            w.setVisible(i == n)
        self.segment_btns.button(n).setChecked(True)

    def section(self, title: str, note: str = "") -> QLabel:
        self._section = title
        lbl = QLabel(title)
        lbl.setObjectName("settingSection")
        self._into.addWidget(lbl)
        self._card = None
        if note:
            self._into.addWidget(hint(note))
        self._entry(title, note, "", lbl)
        return lbl

    def finish(self) -> "Page":
        self._lay.addStretch()
        return self

    def _entry(self, title: str, desc: str, section: str, label: QLabel) -> None:
        self.entries.append(Entry(self, title, desc, section, label,
                                  max(0, len(self._segments) - 1)))

    # ── content ───────────────────────────────────────────────────────────────

    def row(self, title: str, control: QWidget | None, desc: str = "",
            under: QWidget | None = None) -> QLabel:
        """A named setting with its control at the end of the line, or *under*
        it when the control needs the whole width."""
        w = QWidget()
        col = QVBoxLayout(w)
        col.setContentsMargins(14, 10, 12, 10)
        col.setSpacing(8)
        line = QHBoxLayout()
        line.setSpacing(14)
        text = QVBoxLayout()
        text.setSpacing(2)
        name = QLabel(title)
        name.setObjectName("settingName")
        name.setWordWrap(True)
        name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        text.addWidget(name)
        if desc:
            text.addWidget(hint(desc))
        line.addLayout(text, 1)
        if control is not None:
            line.addWidget(control, 0, Qt.AlignmentFlag.AlignVCenter)
        col.addLayout(line)
        if under is not None:
            col.addWidget(under)
        for c in (control, under):
            if isinstance(c, (QComboBox, QAbstractSpinBox)):
                c.installEventFilter(_no_wheel)
        self._put(w)
        self._entry(title, desc, self._section, name)
        return name

    def switch(self, title: str, desc: str = "", checked: bool = False) -> ToggleSwitch:
        sw = ToggleSwitch(checked=checked)
        self.row(title, sw, desc)
        return sw

    def _put(self, w: QWidget) -> None:
        if self._card is None:
            self._card = Card()
            self._into.addWidget(self._card)
        self._card.add(w)

    def free(self, what, align=None) -> None:
        """Something that brings its own frame: a list, a button, a layout."""
        self._card = None
        if isinstance(what, QWidget):
            if align is None:
                self._into.addWidget(what)
            else:
                self._into.addWidget(what, alignment=align)
        else:
            self._into.addLayout(what)


class Elided(QLabel):
    """One line that ends in … when there is no room for all of it."""

    def __init__(self, text: str = ""):
        super().__init__(text)
        self._full = text
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

    def set_full(self, text: str) -> None:
        self._full = text
        self._fit()

    def _fit(self) -> None:
        self.setText(self.fontMetrics().elidedText(
            self._full, Qt.TextElideMode.ElideRight, max(0, self.width())))

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self._fit()


class MenuRow(QPushButton):
    """A line of the menu: icon, name, what is inside, arrow."""

    def __init__(self, icon: str, title: str, desc: str = "", rtl: bool = False):
        super().__init__()
        self.setObjectName("menuRow")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName(title)
        self.setAccessibleDescription(desc)
        h = QHBoxLayout(self)
        h.setContentsMargins(14, 9, 12, 9)
        h.setSpacing(14)
        c = theme()
        if icon:
            pic = QLabel()
            pic.setPixmap(icons.pixmap(icon, 18, c["text"]))
            h.addWidget(pic)
        text = QVBoxLayout()
        text.setSpacing(2)
        name = to_start(Elided(title), rtl)
        name.setObjectName("settingName")
        text.addWidget(name)
        self.desc = to_start(Elided(desc), rtl)
        self.desc.setObjectName("settingHint")
        self.desc.setVisible(bool(desc))
        text.addWidget(self.desc)
        h.addLayout(text, 1)
        arrow = QLabel()
        arrow.setPixmap(icons.pixmap("chevron-left" if rtl else "chevron-right",
                                     16, c["text_muted"]))
        h.addWidget(arrow)
        for w in self.findChildren(QLabel):
            w.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)

    def set_desc(self, text: str) -> None:
        self.desc.set_full(text)
        self.desc.setVisible(bool(text))
        self.setAccessibleDescription(text)

    def sizeHint(self) -> QSize:
        return self.layout().sizeHint()

    def minimumSizeHint(self) -> QSize:
        return self.layout().minimumSize()


class NoticeBar(QFrame):
    """A line at the bottom of the menu, with a button when something can be
    done about it."""
    acted = pyqtSignal()

    def __init__(self):
        super().__init__()
        self.setObjectName("settingNotice")
        h = QHBoxLayout(self)
        h.setContentsMargins(14, 8, 10, 8)
        h.setSpacing(10)
        self._text = QLabel()
        self._text.setObjectName("settingValue")
        self._text.setWordWrap(True)
        h.addWidget(self._text, 1)
        self._btn = button("", self.acted.emit, "fixBtn")
        h.addWidget(self._btn)
        self.hide()

    def say(self, text: str, action: str = "") -> None:
        self._text.setText(text)
        self._btn.setText(action)
        self._btn.setVisible(bool(action))
        self.setVisible(bool(text))


def flash(label: QLabel) -> None:
    """Point out the setting a search led to."""
    def _mark(on: bool) -> None:
        try:
            label.setProperty("match", on)
            label.style().unpolish(label)
            label.style().polish(label)
        except RuntimeError:            # gone in the meantime
            pass
    _mark(True)
    QTimer.singleShot(2500, lambda: _mark(False))
