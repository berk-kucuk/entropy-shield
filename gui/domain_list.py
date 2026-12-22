"""The list of domains that go outside the tunnel, used in both modes."""
from __future__ import annotations

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton, QSizePolicy, QVBoxLayout, QWidget,
)

from core import split
from gui import icons
from gui.i18n import _ as _tr
from gui.themes import current as theme


class DomainList(QWidget):
    changed = pyqtSignal()          # the user added or removed a domain

    def __init__(self, parent=None):
        super().__init__(parent)
        self._domains: list[str] = []
        self._state: dict = {}
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        row = QHBoxLayout()
        self._edit = QLineEdit()
        self._edit.setPlaceholderText("example.com")
        self._edit.returnPressed.connect(self._add)
        add = QPushButton(_tr("Add"))
        add.setObjectName("closeBtn")
        add.clicked.connect(self._add)
        row.addWidget(self._edit, 1)
        row.addWidget(add)
        lay.addLayout(row)
        self._note = QLabel()
        self._note.setObjectName("formError")
        self._note.setWordWrap(True)
        self._note.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._note.hide()
        lay.addWidget(self._note)
        self._rows = QVBoxLayout()
        self._rows.setSpacing(6)
        lay.addLayout(self._rows)
        self._render()

    def domains(self) -> list[str]:
        return list(self._domains)

    def set_domains(self, domains: list[str]) -> None:
        self._domains = list(domains)
        self._state = {}
        self._edit.clear()
        self._say("")
        self._render()

    def show_state(self, state: dict) -> None:
        """What the daemon reports: {"error", "domains": {domain: addresses}};
        {} when the rules are not in use now."""
        self._state = state
        error = state.get("error")
        self._say(_tr("Domain rules are not active: {error}", error=error)
                  if error and self._domains else "")
        self._render()

    def _say(self, text: str) -> None:
        self._note.setText(text)
        self._note.setVisible(bool(text))

    def _add(self) -> None:
        text = self._edit.text()
        if not text.strip():
            return
        d = split.clean_domain(text)
        if d is None:
            self._say(_tr("Enter a domain, for example example.com."))
            return
        parent = split.match(d, set(self._domains))
        if parent:
            self._say(_tr("Already covered by {domain}.", domain=parent))
            return
        self._domains = split.clean_domains([*self._domains, d])
        self._edit.clear()
        self._say("")
        self._render()
        self.changed.emit()

    def _remove(self, domain: str) -> None:
        self._domains = [d for d in self._domains if d != domain]
        self._render()
        self.changed.emit()

    def _render(self) -> None:
        while self._rows.count():
            w = self._rows.takeAt(0).widget()
            if w:
                w.hide()
                w.deleteLater()
        if not self._domains:
            empty = QLabel(_tr("No domains yet."))
            empty.setObjectName("settingHint")
            self._rows.addWidget(empty)
            return
        counts = {} if self._state.get("error") else self._state.get("domains") or {}
        for d in self._domains:
            row = QFrame()
            row.setObjectName("ruleRow")
            h = QHBoxLayout(row)
            h.setContentsMargins(12, 6, 8, 6)
            h.setSpacing(10)
            name = QLabel(d)
            name.setObjectName("ruleName")
            name.setTextFormat(Qt.TextFormat.PlainText)
            h.addWidget(name, 1)
            if d in counts:
                n = counts[d]
                info = QLabel(_tr("Addresses: {n}", n=n) if n
                              else _tr("Waiting for an address"))
                info.setObjectName("settingHint")
                h.addWidget(info)
            rm = QPushButton()
            rm.setObjectName("iconBtn")
            rm.setIcon(icons.icon("x", theme()["text_muted"]))
            rm.setIconSize(icons.qsize(14))
            rm.setToolTip(_tr("Remove"))
            rm.setCursor(Qt.CursorShape.PointingHandCursor)
            rm.clicked.connect(lambda _=False, x=d: self._remove(x))
            h.addWidget(rm)
            self._rows.addWidget(row)
