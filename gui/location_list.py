"""The Mullvad location list: rounded groups (favourites, recent, countries)
with a flag, a second line, the latency in one column, and a star to click."""
from __future__ import annotations

from PyQt6.QtCore import QEvent, QModelIndex, QRectF, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import (
    QStyle, QStyledItemDelegate, QToolTip, QTreeWidget, QTreeWidgetItem,
)

from gui import icons
from gui.i18n import _ as _tr
from gui.themes import current as theme

_U = Qt.ItemDataRole.UserRole
DATA = _U                   # what a click selects; None on a heading
SUB = _U + 1                # second line
MS = _U + 2                 # latency in ms
CURRENT = _U + 3            # the location in use
STAR = _U + 4               # True/False: starred or not; None: cannot be
FLAG = _U + 5               # QIcon
ICON = _U + 6               # icon name, for rows without a flag
HEADING = _U + 7
FIND = _U + 8               # lower-case text the search looks in

_ROW, _ROW_CITY, _ROW_RELAY, _HEAD = 42, 36, 30, 28
_ACT = 26                   # width of the star and of the arrow


def latency_tier(ms: float) -> str:
    """'fast' under 50 ms, 'ok' under 150 ms, else 'slow'."""
    return "fast" if ms < 50 else "ok" if ms < 150 else "slow"


_TIER_RGB = {"fast": (74, 222, 128), "ok": (234, 179, 8), "slow": (163, 163, 163)}


class _Delegate(QStyledItemDelegate):
    def __init__(self, tree: "LocationTree"):
        super().__init__(tree)
        self._tree = tree

    @staticmethod
    def depth(index: QModelIndex) -> int:
        n = 0
        while index.parent().isValid():
            index = index.parent()
            n += 1
        return n

    def sizeHint(self, _opt, index) -> QSize:
        if index.data(HEADING):
            return QSize(100, _HEAD)
        return QSize(100, (_ROW, _ROW_CITY, _ROW_RELAY)[min(2, self.depth(index))])

    def paint(self, p: QPainter, opt, index) -> None:
        c = theme()
        tree = self._tree
        rtl = tree.isRightToLeft()
        full = QRectF(1, opt.rect.top(), tree.viewport().width() - 2, opt.rect.height())
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        # Sides are worked out here; Qt must not mirror them a second time.
        p.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        font = QFont(opt.font)
        if index.data(HEADING):
            font.setPixelSize(11)
            font.setBold(True)
            font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 1.0)
            p.setFont(font)
            p.setPen(QColor(c["text_dim"]))
            p.drawText(full.adjusted(3, 0, -3, -6), Qt.AlignmentFlag.AlignBottom
                       | (Qt.AlignmentFlag.AlignRight if rtl else Qt.AlignmentFlag.AlignLeft),
                       index.data())
            p.restore()
            return

        # The group's rounded box, drawn a row at a time.
        above, below = tree.indexAbove(index), tree.indexBelow(index)
        first = not above.isValid() or bool(above.data(HEADING))
        last = not below.isValid() or bool(below.data(HEADING))
        rad = 11.0
        box = QPainterPath()
        box.addRoundedRect(full.adjusted(0.5, 0.5 if first else -30,
                                         -0.5, -0.5 if last else 30), rad, rad)
        p.setClipRect(full)
        current = bool(index.data(CURRENT))
        ok = c["status_ok"]
        p.fillPath(box, QColor(255, 255, 255, 9))
        if current:
            p.fillPath(box, QColor(*ok[:3], 34))
        hover = tree.hovered == index
        if hover or opt.state & QStyle.StateFlag.State_HasFocus:
            p.fillPath(box, QColor(255, 255, 255, 14))
        p.setPen(QPen(QColor(255, 255, 255, 28), 1))
        p.drawPath(box)
        if not first:
            p.setPen(QPen(QColor(255, 255, 255, 18), 1))
            p.drawLine(full.topLeft(), full.topRight())

        def place(x: float, w: float) -> QRectF:
            """From the row's start, whichever side that is."""
            return QRectF(full.right() - x - w if rtl else full.left() + x,
                          full.top(), w, full.height())

        W, depth = full.width(), self.depth(index)
        x = 12.0 + (0 if depth == 0 else 35 + (depth - 1) * 16)
        if depth == 0:
            slot = place(x, 24)
            flag, name = index.data(FLAG), index.data(ICON)
            if flag is not None:
                r = QRectF(0, 0, 22, 18)
                r.moveCenter(slot.center())
                flag.paint(p, r.toRect())
            elif name:
                r = QRectF(0, 0, 17, 17)
                r.moveCenter(slot.center())
                icons.draw(p, name, r, QColor(c["text"]))
            x += 35

        # From the end: arrow, star, latency — in fixed columns.
        end = W - 8
        if index.model().hasChildren(index):
            r = QRectF(0, 0, 15, 15)
            r.moveCenter(place(end - _ACT, _ACT).center())
            shut = "chevron-left" if rtl else "chevron-right"
            icons.draw(p, "chevron-down" if tree.isExpanded(index) else shut, r,
                       QColor(c["text_dim"]))
        end -= _ACT
        starred = index.data(STAR)
        if starred is not None:
            if starred or hover or current:
                r = QRectF(0, 0, 15, 15)
                r.moveCenter(place(end - _ACT, _ACT).center())
                icons.draw(p, "star-filled" if starred else "star", r,
                           QColor(c["text"] if starred or tree.on_star else c["text_dim"]))
        end -= _ACT
        ms = index.data(MS)
        if ms is not None:
            font.setPixelSize(12)
            p.setFont(font)
            p.setPen(QColor(*_TIER_RGB[latency_tier(ms)]))
            p.drawText(place(end - 60, 56), Qt.AlignmentFlag.AlignVCenter
                       | (Qt.AlignmentFlag.AlignLeft if rtl else Qt.AlignmentFlag.AlignRight),
                       f"{ms:.0f} ms")
            end -= 60

        side = (Qt.AlignmentFlag.AlignRight if rtl else Qt.AlignmentFlag.AlignLeft)
        sub = index.data(SUB) or ""
        body = place(x, max(20, end - x - 6))
        font.setPixelSize(12 if depth == 2 else 13)
        font.setWeight(QFont.Weight.DemiBold if depth == 0 or current else QFont.Weight.Normal)

        def line(rect: QRectF, text: str, color: str) -> None:
            p.setFont(font)
            p.setPen(QColor(color))
            p.drawText(rect, side | Qt.AlignmentFlag.AlignVCenter | Qt.TextFlag.TextSingleLine,
                       QFontMetrics(font).elidedText(text, Qt.TextElideMode.ElideRight,
                                                     int(rect.width())))
        if sub and depth < 2:
            mid = body.center().y()
            line(QRectF(body.left(), mid - 16, body.width(), 17), index.data(), c["text"])
            font.setPixelSize(11)
            font.setWeight(QFont.Weight.Normal)
            line(QRectF(body.left(), mid, body.width(), 15), sub, c["text_muted"])
        elif sub:
            wide = QFontMetrics(font).horizontalAdvance(index.data()) + 12
            line(body, index.data(), c["text"])
            rest = body.adjusted(0, 0, -wide, 0) if rtl else body.adjusted(wide, 0, 0, 0)
            font.setPixelSize(11)
            font.setWeight(QFont.Weight.Normal)
            line(rest, sub, c["text_dim"])
        else:
            line(body, index.data(), c["text"])
        p.restore()


class LocationTree(QTreeWidget):
    chosen = pyqtSignal(object)                 # the item to connect to
    star_clicked = pyqtSignal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("locationTree")
        self.setHeaderHidden(True)
        self.setRootIsDecorated(False)
        self.setIndentation(0)                  # the delegate indents
        self.setMouseTracking(True)
        self.setVerticalScrollMode(QTreeWidget.ScrollMode.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setExpandsOnDoubleClick(False)
        self.setItemDelegate(_Delegate(self))
        self.hovered = QModelIndex()
        self.on_star = False

    # ── building ──────────────────────────────────────────────

    def heading(self, text: str) -> QTreeWidgetItem:
        it = QTreeWidgetItem(self, [text])
        it.setData(0, HEADING, True)
        it.setFlags(Qt.ItemFlag.ItemIsEnabled)
        return it

    def add(self, parent, name: str, data: tuple, sub: str = "", *, current=False,
            star: bool | None = None, flag=None, icon: str = "", find: str = ""
            ) -> QTreeWidgetItem:
        it = QTreeWidgetItem(parent if parent is not None else self, [name])
        it.setData(0, DATA, data)
        it.setData(0, FIND, (find or f"{name} {sub}").lower())
        for role, value in ((SUB, sub), (CURRENT, current), (STAR, star),
                            (FLAG, flag), (ICON, icon)):
            if value not in (None, "") and not (role == CURRENT and not value):
                it.setData(0, role, value)
        return it

    # ── pointer and keys ──────────────────────────────────────

    def _zone(self, pos, index: QModelIndex) -> str:
        """'arrow', 'star' or 'row': what is under the pointer."""
        w = self.viewport().width()
        from_end = pos.x() if self.isRightToLeft() else w - pos.x()
        if from_end <= 9 + _ACT and self.model().hasChildren(index):
            return "arrow"
        if 9 + _ACT < from_end <= 9 + 2 * _ACT and index.data(STAR) is not None:
            return "star"
        return "row"

    def mousePressEvent(self, e) -> None:
        # Presses do not select or expand by themselves; the release acts.
        self._pressed = self.indexAt(e.pos()) if e.button() == Qt.MouseButton.LeftButton \
            else QModelIndex()
        e.accept()

    def mouseDoubleClickEvent(self, e) -> None:
        self.mousePressEvent(e)

    def mouseReleaseEvent(self, e) -> None:
        index = self.indexAt(e.pos())
        pressed, self._pressed = getattr(self, "_pressed", QModelIndex()), QModelIndex()
        if e.button() != Qt.MouseButton.LeftButton or not index.isValid() \
                or index != pressed or index.data(HEADING):
            return
        item = self.itemFromIndex(index)
        self.setCurrentItem(item)
        zone = self._zone(e.pos(), index)
        if zone == "arrow":
            item.setExpanded(not item.isExpanded())
        elif zone == "star":
            self.star_clicked.emit(item)
        else:
            self.chosen.emit(item)

    def mouseMoveEvent(self, e) -> None:
        index = self.indexAt(e.pos())
        on_star = index.isValid() and self._zone(e.pos(), index) == "star"
        self.viewport().setCursor(
            Qt.CursorShape.PointingHandCursor
            if index.isValid() and not index.data(HEADING) else Qt.CursorShape.ArrowCursor)
        if index != self.hovered or on_star != self.on_star:
            self.hovered, self.on_star = index, on_star
            self.viewport().update()

    def leaveEvent(self, e) -> None:
        super().leaveEvent(e)
        self.hovered, self.on_star = QModelIndex(), False
        self.viewport().update()

    def clear(self) -> None:
        self.hovered = self._pressed = QModelIndex()
        super().clear()

    def keyPressEvent(self, e) -> None:
        item = self.currentItem()
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and item is not None:
            self.chosen.emit(item)
        else:
            super().keyPressEvent(e)

    def viewportEvent(self, e) -> bool:
        if e.type() == QEvent.Type.ToolTip:
            index = self.indexAt(e.pos())
            if index.isValid() and self._zone(e.pos(), index) == "star":
                QToolTip.showText(e.globalPos(), _tr("Remove from favorites")
                                  if index.data(STAR) else _tr("Add to favorites"), self)
            else:
                QToolTip.hideText()
            return True
        return super().viewportEvent(e)
