"""The leak test's results as a card over the window.

Each test is one row: a coloured mark (passed, warning, failed), its name, what
was found and, when there is one, what to do about it.  A warning is a
fingerprinting hint (a local timezone, say), not a leak: it does not count as a
failure.
"""
from __future__ import annotations

from PyQt6.QtCore import QEasingCurve, QPointF, QPropertyAnimation, QRect, QRectF, Qt
from PyQt6.QtGui import QColor, QPainter, QPen
from PyQt6.QtWidgets import (
    QFrame, QGraphicsOpacityEffect, QHBoxLayout, QLabel, QPushButton,
    QScrollArea, QSizePolicy, QVBoxLayout, QWidget,
)

from gui import icons
from gui.i18n import _ as _tr
from gui.themes import current as theme
from gui.widgets import paint_modal_backdrop

_MARGIN = 14
_AMBER = (234, 179, 8)


def verdict(r) -> str:
    """'pass', 'warn' or 'fail' for one TestResult."""
    if r.passed:
        return "pass"
    return "warn" if getattr(r, "warning", False) else "fail"


def summary(results) -> tuple[int, int, int]:
    """(passed, warnings, failed)."""
    v = [verdict(r) for r in results]
    return v.count("pass"), v.count("warn"), v.count("fail")


class _Mark(QWidget):
    """A small round mark: a tick, '!' or a cross."""

    def __init__(self, kind: str, parent=None):
        super().__init__(parent)
        self._kind = kind
        self.setFixedSize(22, 22)

    def paintEvent(self, _e) -> None:
        c = theme()
        rgb = {"pass": c["status_ok"], "warn": _AMBER}.get(self._kind, c["status_bad"])
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(*rgb, 38))
        p.drawEllipse(QRectF(1, 1, 20, 20))
        pen = QPen(QColor(*rgb), 2.0, Qt.PenStyle.SolidLine,
                   Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        if self._kind == "pass":
            p.drawPolyline([QPointF(6.5, 11), QPointF(9.5, 14), QPointF(15.5, 8)])
        elif self._kind == "warn":
            p.drawLine(11, 6, 11, 12)
            p.drawPoint(11, 16)
        else:
            p.drawLine(7, 7, 15, 15)
            p.drawLine(15, 7, 7, 15)


class LeakResultCard(QWidget):
    """Overlay listing the leak test's results.  *rerun* runs the test again."""

    def __init__(self, parent: QWidget, rerun=None):
        super().__init__(parent)
        self._rerun = rerun
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setGeometry(parent.rect())

        self._card = QFrame(self)
        self._card.setObjectName("settingsCard")
        lay = QVBoxLayout(self._card)
        lay.setContentsMargins(20, 16, 16, 16)
        lay.setSpacing(12)

        head = QHBoxLayout()
        tcol = QVBoxLayout()
        tcol.setSpacing(2)
        title = QLabel(_tr("Leak test"))
        title.setObjectName("panelTitle")
        self._summary = QLabel()
        self._summary.setObjectName("statusSub")
        tcol.addWidget(title)
        tcol.addWidget(self._summary)
        self._close_x = QPushButton()
        self._close_x.setObjectName("settingsBtn")
        self._close_x.setIconSize(icons.qsize(16))
        self._close_x.setCursor(Qt.CursorShape.PointingHandCursor)
        self._close_x.clicked.connect(self.close_card)
        head.addLayout(tcol, 1)
        head.addWidget(self._close_x, 0, Qt.AlignmentFlag.AlignTop)
        lay.addLayout(head)

        self._rows = QWidget()
        self._rows_lay = QVBoxLayout(self._rows)
        self._rows_lay.setContentsMargins(0, 0, 4, 0)
        self._rows_lay.setSpacing(12)
        self._area = QScrollArea()
        self._area.setWidgetResizable(True)
        self._area.setWidget(self._rows)
        self._area.setFrameShape(QFrame.Shape.NoFrame)
        self._area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        lay.addWidget(self._area, 1)

        foot = QHBoxLayout()
        foot.addStretch()
        self._again = QPushButton(_tr("Run again"))
        self._again.setObjectName("ghostBtn")
        self._again.setCursor(Qt.CursorShape.PointingHandCursor)
        self._again.clicked.connect(self._on_again)
        self._again.setVisible(rerun is not None)
        done = QPushButton(_tr("Close"))
        done.setObjectName("connectBtn")
        done.setMinimumWidth(110)
        done.setFixedHeight(36)
        done.setCursor(Qt.CursorShape.PointingHandCursor)
        done.clicked.connect(self.close_card)
        foot.addWidget(self._again)
        foot.addWidget(done)
        lay.addLayout(foot)

        self._fx = QGraphicsOpacityEffect(self)
        self.setGraphicsEffect(self._fx)
        self._fade = QPropertyAnimation(self._fx, b"opacity", self)
        self._fade.setDuration(180)
        self._fade.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.hide()

    # ── content ───────────────────────────────────────────────

    def show_results(self, results, fix_for=None) -> None:
        """*fix_for(result)* → (label, callback) for a row that has a fix."""
        self._fix_for = fix_for
        while self._rows_lay.count():
            item = self._rows_lay.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        order = {"fail": 0, "warn": 1, "pass": 2}
        for r in sorted(results, key=lambda r: order[verdict(r)]):
            self._rows_lay.addWidget(self._row(r))
        self._rows_lay.addStretch()
        ok, warn, bad = summary(results)
        parts = [_tr("{n} passed", n=ok)]
        if warn:
            parts.append(_tr("{n} warning", n=warn) if warn == 1 else _tr("{n} warnings", n=warn))
        if bad:
            parts.append(_tr("{n} failed", n=bad))
        self._summary.setText("  ·  ".join(parts))
        self.open()

    def _row(self, r) -> QWidget:
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(12)
        h.addWidget(_Mark(verdict(r)), 0, Qt.AlignmentFlag.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(2)
        name = QLabel(_tr(r.name))
        name.setObjectName("leakName")
        msg = QLabel(r.message.replace("  ✓", "").replace(" ✓", ""))
        msg.setObjectName("leakMsg")
        msg.setWordWrap(True)
        msg.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        col.addWidget(name)
        col.addWidget(msg)
        if r.detail:
            d = QLabel(_tr(r.detail))
            d.setObjectName("leakDetail")
            d.setWordWrap(True)
            col.addWidget(d)
        fix = getattr(self, "_fix_for", None)
        fix = fix(r) if (fix is not None and verdict(r) != "pass") else None
        if fix:
            label, action = fix
            b = QPushButton(label)
            b.setObjectName("fixBtn")
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

            def run(_c=False, a=action) -> None:
                self.close_card()
                a()
            b.clicked.connect(run)
            col.addSpacing(4)
            col.addWidget(b, 0, Qt.AlignmentFlag.AlignLeft)
        h.addLayout(col, 1)
        w.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        return w

    # ── overlay ───────────────────────────────────────────────

    def _card_rect(self) -> QRect:
        """As tall as the rows need, within the window; the rows scroll
        beyond that."""
        m = _MARGIN
        w = self.width() - 2 * m
        self._card.setFixedWidth(w)
        inner = max(100, w - 36)              # the card's side margins
        rows = self._rows
        rows_h = rows.heightForWidth(inner)
        if rows_h <= 0:
            rows_h = rows.sizeHint().height()
        self._area.setFixedHeight(0)
        self._card.layout().activate()
        chrome = self._card.sizeHint().height()
        area_h = max(60, min(rows_h + 14, self.height() - 2 * m - chrome))
        self._area.setFixedHeight(area_h)
        h = chrome + area_h
        return QRect(m, (self.height() - h) // 2, w, h)

    def open(self) -> None:
        self.setGeometry(self.parent().rect())
        self._close_x.setIcon(icons.icon("x", theme()["text_muted"]))
        self._card.setGeometry(self._card_rect())
        self.show()
        self.raise_()
        self._fade.stop()
        self._fade.setStartValue(0.0)
        self._fade.setEndValue(1.0)
        self._fade.start()

    def close_card(self) -> None:
        self.hide()

    def _on_again(self) -> None:
        self.hide()
        if self._rerun is not None:
            self._rerun()

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        if self.isVisible():
            self._card.setGeometry(self._card_rect())

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        paint_modal_backdrop(p, self)

    def mousePressEvent(self, e) -> None:
        if not self._card.geometry().contains(e.pos()):
            self.close_card()

    def keyPressEvent(self, e) -> None:
        if e.key() == Qt.Key.Key_Escape:
            self.close_card()
        else:
            super().keyPressEvent(e)
