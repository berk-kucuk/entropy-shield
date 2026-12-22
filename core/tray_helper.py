#!/usr/bin/env python3
"""
tray_helper.py — Entropy Shield system tray helper.
Launched as a subprocess by the main process (root) running as the real user.

Protocol  main → helper : "notify" | "ack_quit" | "connected" | "disconnected" | "blocked" | "connecting"
Protocol  helper → main : "show"   | "toggle" | "connect"  | "disconnect" | "quit"
"""
from __future__ import annotations
import sys
import os
import threading

# This file runs as a script, so sys.path[0] is core/. Put the app's root
# behind it to share the interface strings with the window, in the language
# the window passes as the second argument.
sys.path.insert(1, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from gui import i18n as _i18n  # noqa: E402
from gui.i18n import _ as _tr  # noqa: E402
_i18n.set_language(sys.argv[2] if len(sys.argv) > 2 else "en")

# ── Platform plugin selection ─────────────────────────────────────────────────
if not os.environ.get("QT_QPA_PLATFORM"):
    runtime_dir  = os.environ.get("XDG_RUNTIME_DIR", "")
    wayland_disp = os.environ.get("WAYLAND_DISPLAY", "")

    if not wayland_disp and runtime_dir and os.path.isdir(runtime_dir):
        for _f in os.listdir(runtime_dir):
            if _f.startswith("wayland-") and not _f.endswith(".lock"):
                wayland_disp = _f
                os.environ["WAYLAND_DISPLAY"] = _f
                break

    os.environ["QT_QPA_PLATFORM"] = "wayland" if wayland_disp else "xcb"

sys.stderr.write(
    f"[tray_helper] platform={os.environ.get('QT_QPA_PLATFORM')} "
    f"WAYLAND={os.environ.get('WAYLAND_DISPLAY', '?')} "
    f"DISPLAY={os.environ.get('DISPLAY', '?')} "
    f"DBUS={os.environ.get('DBUS_SESSION_BUS_ADDRESS', '?')}\n"
)
sys.stderr.flush()

from PyQt6.QtWidgets import QApplication, QSystemTrayIcon, QMenu
from PyQt6.QtGui     import QIcon, QAction, QCursor
from PyQt6.QtCore    import QTimer, pyqtSignal, QObject
import json


class _StdinReader(QObject):
    command = pyqtSignal(str)

    def start(self):
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        try:
            for raw in sys.stdin:
                cmd = raw.strip()
                if cmd:
                    self.command.emit(cmd)
        except Exception:
            pass


def _load_icon(path: str) -> QIcon:
    """Build a multi-resolution QIcon from a (possibly landscape) logo file."""
    from PyQt6.QtGui import QPixmap
    from PyQt6.QtCore import Qt as _Qt
    icon = QIcon()
    if path and os.path.exists(path):
        src = QPixmap(path)
        if not src.isNull():
            # Center-crop to square so tray icons look clean
            side = min(src.width(), src.height())
            x    = (src.width()  - side) // 2
            y    = (src.height() - side) // 2
            sq   = src.copy(x, y, side, side)
            for sz in (16, 22, 24, 32, 48, 64, 128, 256):
                icon.addPixmap(sq.scaled(
                    sz, sz,
                    _Qt.AspectRatioMode.IgnoreAspectRatio,
                    _Qt.TransformationMode.SmoothTransformation,
                ))
            return icon
    return QIcon.fromTheme("network-vpn")


def _kde_value(files: tuple[str, ...], group: str, key: str) -> str:
    """A value from the first of KDE's config files that has it, or ""."""
    import configparser
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    for name in files:
        cp = configparser.ConfigParser(strict=False, interpolation=None)
        try:
            cp.read(os.path.join(base, name), encoding="utf-8")
            if cp.has_option(group, key):
                return cp.get(group, key).strip()
        except (configparser.Error, OSError, UnicodeDecodeError):
            continue
    return ""


def _panel_is_dark() -> bool:
    """Is the panel under the tray icon dark?  The icon has no background of
    its own, so it needs the ink that shows there."""
    desktop = os.environ.get("XDG_CURRENT_DESKTOP", "").upper()
    if "GNOME" in desktop:
        return True                     # its top bar is black in both modes
    if "KDE" in desktop:
        # A Plasma style with colours of its own, else the colour scheme's.
        style = _kde_value(("plasmarc", "kdedefaults/plasmarc"), "Theme", "name")
        if style.endswith(("-dark", "-light")):
            return style.endswith("-dark")
        rgb = _kde_value(("kdeglobals", "kdedefaults/kdeglobals"),
                         "Colors:Window", "BackgroundNormal")
        try:
            r, g, b = (int(x) for x in rgb.split(",")[:3])
            return 0.299 * r + 0.587 * g + 0.114 * b < 128
        except ValueError:
            pass
    return QApplication.palette().window().color().lightness() < 128


def _state_icon(logo: str, state: str, dark: bool) -> QIcon | None:
    """logos/tray/<state>-<dark|light>.svg, drawn at every size a panel asks
    for; None when it cannot be drawn."""
    path = os.path.join(os.path.dirname(logo), "tray",
                        f"{state}-{'dark' if dark else 'light'}.svg")
    try:
        from PyQt6.QtSvg import QSvgRenderer
    except ImportError:
        return None
    from PyQt6.QtCore import Qt as _Qt
    from PyQt6.QtGui import QPainter, QPixmap
    svg = QSvgRenderer(path) if os.path.isfile(path) else None
    if svg is None or not svg.isValid():
        return None
    icon = QIcon()
    for sz in (16, 22, 24, 32, 44, 48, 64, 128):
        pm = QPixmap(sz, sz)
        pm.fill(_Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        svg.render(p)
        p.end()
        icon.addPixmap(pm)
    return icon


class TrayHelper(QObject):
    def __init__(self, icon_path: str):
        super().__init__()
        self._state = "disconnected"
        self._icon_path = icon_path

        icon = _state_icon(icon_path, self._state, _panel_is_dark()) or _load_icon(icon_path)

        self._tray = QSystemTrayIcon(icon)
        self._tray.setToolTip(_tr("Entropy Shield — Disconnected"))

        # ── context menu ──────────────────────────────────────────
        self._menu = QMenu()

        # What is connected right now (a disabled line), hidden when nothing.
        self._act_where = QAction("")
        self._act_where.setEnabled(False)
        self._act_where.setVisible(False)
        self._menu.addAction(self._act_where)

        # Keep all actions as instance vars — PyQt6 may GC local QAction refs
        self._act_show = QAction(_tr("Show / Hide"))
        self._act_show.triggered.connect(self._send_show)
        self._menu.addAction(self._act_show)

        self._menu.addSeparator()

        # Dynamic connect/disconnect action — label updated on state change
        self._conn_action = QAction(_tr("Connect"))
        self._conn_action.triggered.connect(self._send_connect_toggle)
        self._menu.addAction(self._conn_action)
        self._reconn_action = QAction(_tr("Reconnect"))
        self._reconn_action.triggered.connect(self._send_reconnect)
        self._reconn_action.setVisible(False)       # only with a connection
        self._menu.addAction(self._reconn_action)

        # Starred Mullvad locations: one click connects there.
        self._loc_menu = QMenu(_tr("Mullvad locations"))
        self._loc_actions: list[QAction] = []
        self._loc_menu_action = self._menu.addMenu(self._loc_menu)
        self._loc_menu_action.setVisible(False)

        # One-click profiles: a mode and its settings.
        self._prof_menu = QMenu(_tr("Profiles"))
        self._prof_actions: list[QAction] = []
        for key, title in (("everyday", _tr("Everyday")), ("private", _tr("Private")),
                           ("maximum", _tr("Maximum"))):
            act = QAction(title)
            act.triggered.connect(lambda _c=False, k=key: self._send_profile(k))
            self._prof_menu.addAction(act)
            self._prof_actions.append(act)
        self._menu.addMenu(self._prof_menu)

        self._act_panic = QAction("☢  " + _tr("Emergency Disconnect"))
        self._act_panic.triggered.connect(self._send_panic)
        self._menu.addAction(self._act_panic)

        self._menu.addSeparator()

        self._act_quit = QAction(_tr("Quit"))
        self._act_quit.triggered.connect(self._send_quit)
        self._menu.addAction(self._act_quit)

        self._tray.setContextMenu(self._menu)
        self._tray.activated.connect(self._activated)
        self._tray.show()

        QTimer.singleShot(1000, self._check)

        self._reader = _StdinReader()
        self._reader.command.connect(self._on_cmd)
        self._reader.start()

    # ── tray checks ───────────────────────────────────────────────

    def _check(self):
        sys.stderr.write(f"[tray_helper] tray visible={self._tray.isVisible()}\n")
        sys.stderr.flush()

    def _activated(self, r):
        sys.stderr.write(f"[tray_helper] activated reason={r}\n")
        sys.stderr.flush()
        R = QSystemTrayIcon.ActivationReason
        if r in (R.Trigger, R.MiddleClick):
            # Left click: open the window, or hide it again when it is open.
            sys.stdout.write("toggle\n")
            sys.stdout.flush()
        elif r == R.Context:
            pass            # the system shows the context menu (setContextMenu)
        elif r != R.DoubleClick:
            # A platform that reports no reason: the menu keeps Quit reachable.
            self._show_menu()

    def _show_menu(self) -> None:
        # QCursor.pos() is the most reliable cross-platform position.
        self._menu.popup(QCursor.pos())

    # ── outgoing messages (helper → main) ─────────────────────────

    def _set_locations(self, payload: str) -> None:
        try:
            items = json.loads(payload)
        except ValueError:
            return
        self._loc_menu.clear()
        self._loc_actions = []
        for item in items[:12] if isinstance(items, list) else []:
            if not (isinstance(item, list) and len(item) == 2
                    and all(isinstance(x, str) for x in item)):
                continue
            key, label = item
            act = QAction(label[:80])
            act.triggered.connect(lambda _c=False, k=key: self._send_location(k))
            self._loc_menu.addAction(act)
            self._loc_actions.append(act)
        self._loc_menu_action.setVisible(bool(self._loc_actions))

    def _send_profile(self, key: str) -> None:
        sys.stdout.write(f"profile:{key}\n")
        sys.stdout.flush()

    def _send_location(self, key: str) -> None:
        # Keys are "se", "se got" or a hostname: no newlines can get in.
        key = key.replace("\n", " ").strip()
        sys.stdout.write(f"location:{key}\n")
        sys.stdout.flush()

    def _send_show(self):
        # "Show / Hide" in the menu: the same toggle as a left click.
        sys.stdout.write("toggle\n")
        sys.stdout.flush()

    def _send_connect_toggle(self):
        if self._state in ("connected", "connecting"):
            sys.stdout.write("disconnect\n")
        else:
            sys.stdout.write("connect\n")
        sys.stdout.flush()

    def _send_reconnect(self):
        sys.stdout.write("reconnect\n")
        sys.stdout.flush()

    def _send_panic(self):
        sys.stdout.write("panic\n")
        sys.stdout.flush()

    def _send_quit(self):
        sys.stdout.write("quit\n")
        sys.stdout.flush()
        # Hide after a short delay so the main process has time to exit first.
        # Calling hide() immediately on Wayland can crash the helper before
        # the main process reads the "quit" message from the pipe.
        QTimer.singleShot(500, self._tray.hide)
        QTimer.singleShot(8000, QApplication.quit)

    # ── incoming messages (main → helper) ─────────────────────────

    def _show_state_icon(self) -> None:
        """The hat and glasses; the lenses say the state: empty, amber while
        connecting, green, or a red no-entry sign while traffic is blocked."""
        self._tray.setIcon(_state_icon(self._icon_path, self._state, _panel_is_dark())
                           or _load_icon(self._icon_path))

    def _on_cmd(self, cmd: str):
        if cmd in ("connected", "connecting", "disconnected", "blocked"):
            self._state = cmd
            self._show_state_icon()
            self._reconn_action.setVisible(cmd in ("connected", "connecting"))
            self._conn_action.setText(_tr("Disconnect") if cmd in ("connected", "connecting")
                                      else _tr("Connect"))
            self._tray.setToolTip({
                "connected": _tr("Entropy Shield — Connected"),
                "connecting": "Entropy Shield — " + _tr("Connecting…"),
                "blocked": _tr("Entropy Shield — Blocked"),
            }.get(cmd) or _tr("Entropy Shield — Disconnected"))

        elif cmd == "notify":
            self._tray.showMessage(
                "Entropy Shield",
                _tr("Running in the background. Click the tray icon to restore."),
                QSystemTrayIcon.MessageIcon.Information, 2500,
            )

        elif cmd.startswith("notify:"):
            parts = cmd[7:].split("|", 2)
            title = parts[0] if parts else "Entropy Shield"
            body  = parts[1] if len(parts) > 1 else ""
            try:
                ms = max(0, min(int(parts[2]), 60000)) if len(parts) > 2 else 3000
            except ValueError:
                ms = 3000
            self._tray.showMessage(
                title, body, QSystemTrayIcon.MessageIcon.Information, ms,
            )

        elif cmd.startswith("where:"):
            text = cmd[6:].strip()[:120]
            self._act_where.setText(text)
            self._act_where.setVisible(bool(text))

        elif cmd.startswith("locations:"):
            self._set_locations(cmd[10:])

        elif cmd.startswith("icon:"):
            self._icon_path = cmd[5:]
            self._show_state_icon()

        elif cmd == "ack_quit":
            self._tray.hide()
            QApplication.quit()


def main():
    icon_path = sys.argv[1] if len(sys.argv) > 1 else ""
    app = QApplication(sys.argv)
    # Set the application name so desktop notifications are titled
    # "Entropy Shield" instead of the helper script's process name.
    app.setApplicationName("Entropy Shield")
    app.setApplicationDisplayName("Entropy Shield")
    app.setDesktopFileName("entropy-shield")
    app.setQuitOnLastWindowClosed(False)

    if not QSystemTrayIcon.isSystemTrayAvailable():
        sys.stderr.write("[tray_helper] WARN: isSystemTrayAvailable=False, continuing\n")
        sys.stderr.flush()

    helper = TrayHelper(icon_path)  # noqa: F841 — kept alive by app event loop
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
