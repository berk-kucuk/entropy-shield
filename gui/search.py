"""Search box for a tabbed settings panel.

Typing marks every setting whose name or description contains the text,
shows how many each tab has, opens the first tab with a match and scrolls the
first match into view.  Nothing is hidden: the panel keeps its layout.
"""
from __future__ import annotations

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import QLabel, QLineEdit, QScrollArea, QTabWidget

from gui import icons
from gui.i18n import _ as _tr
from gui.themes import current as theme

_SEARCHED = ("layerName", "settingLabel", "settingSection", "settingHint")


def _fold(text: str) -> str:
    return " ".join(text.casefold().split())


class SettingsSearch(QLineEdit):
    def __init__(self, tabs: QTabWidget | None = None, parent=None):
        super().__init__(parent)
        self._tabs = None
        self._titles: list[str] = []
        if tabs is not None:
            self.attach(tabs)
        self.setObjectName("searchField")
        self.setPlaceholderText(_tr("Search settings"))
        self.setClearButtonEnabled(True)
        self.setFixedHeight(32)
        self.addAction(icons.icon("search", theme()["text_muted"]),
                       QLineEdit.ActionPosition.LeadingPosition)
        self._timer = QTimer(self, singleShot=True, interval=120)
        self._timer.timeout.connect(self._apply)
        self.textChanged.connect(lambda _t: self._timer.start())

    def attach(self, tabs: QTabWidget) -> None:
        self._tabs = tabs
        self._titles = [tabs.tabText(i) for i in range(tabs.count())]

    def _labels(self, i: int) -> list[QLabel]:
        page = self._tabs.widget(i)
        return [lbl for lbl in page.findChildren(QLabel)
                if lbl.objectName() in _SEARCHED and lbl.text()]

    def _apply(self) -> None:
        if self._tabs is None:
            return
        q = _fold(self.text())
        first = None
        for i in range(self._tabs.count()):
            hits = 0
            for lbl in self._labels(i):
                hit = bool(q) and len(q) >= 2 and q in _fold(lbl.text())
                if bool(lbl.property("match")) != hit:
                    lbl.setProperty("match", hit)
                    lbl.style().unpolish(lbl)
                    lbl.style().polish(lbl)
                if hit:
                    hits += 1
                    if first is None:
                        first = (i, lbl)
            self._tabs.setTabText(i, f"{self._titles[i]}  {hits}" if hits else self._titles[i])
        if first is not None:
            i, lbl = first
            self._tabs.setCurrentIndex(i)
            area = self._tabs.widget(i)
            if isinstance(area, QScrollArea):
                QTimer.singleShot(0, lambda a=area, w=lbl: a.ensureWidgetVisible(w, 0, 60))

    def reset(self) -> None:
        self.clear()
        self._apply()
