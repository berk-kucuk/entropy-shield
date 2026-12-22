from __future__ import annotations
import sys
import os
import math
import json
import select
import shutil
import subprocess
import datetime
import html
import time
import re
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PyQt6.QtWidgets import (
    QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QFrame,
    QPushButton, QLabel, QTextEdit, QSizePolicy, QMenu, QWidgetAction,
)
from PyQt6.QtCore import (
    Qt, QThread, pyqtSignal, QTimer, QPoint, QPointF, QRectF, QProcess, QUrl,
)
from PyQt6.QtGui import (
    QTextCursor, QPainter, QColor, QPen, QIcon, QPixmap, QImage, QFont,
    QPainterPath, QRadialGradient, QLinearGradient, QGuiApplication,
    QDesktopServices,
)

import gui.themes as themes
from gui import icons
from gui.i18n import _ as _tr, current as _current_language
from gui.themes import current as theme, build_qss
from gui.widgets import (
    GlassPanel, LayerRow, Spinner, NetSpeedGraph, set_backdrop,
    window_radius, grain,
)
from gui.settings_panel import SettingsPanel
from gui.settings_ui import Elided, to_start
from gui.status_card import DustEmblem, StatusCard
from gui.torify_panel import RunAppDialog, TorifyPanel
from gui.mullvad_panel import JobRunner, MullvadPanel
from core.torify import apps as torify_apps
from core import mullvad, worldmap, history, networks, profiles, remote
from gui.overlays import Onboarding, ProblemBanner
from gui.leak_card import LeakResultCard, summary as leak_summary
from core.config import cfg, cfg_port
from core.updater import VERSION
import core.browser as browser
import core.autostart as autostart

from core.daemon_client import DaemonClient, DaemonError

_LOGOS_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "logos"
)
_TRAY_HELPER = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "core", "tray_helper.py",
)

def _make_window_icon(path: str) -> "QIcon":
    """Return a multi-resolution square QIcon suitable for window/taskbar use."""
    icon = QIcon()
    if path and os.path.exists(path):
        src = QPixmap(path)
        if not src.isNull():
            side = min(src.width(), src.height())
            x    = (src.width()  - side) // 2
            y    = (src.height() - side) // 2
            sq   = src.copy(x, y, side, side)
            for sz in (16, 24, 32, 48, 64, 128, 256, 512):
                # Small sizes have a heavier drawing of their own.
                own = QPixmap(os.path.join(os.path.dirname(path), "icons",
                                           f"entropy-shield-{sz}.png"))
                icon.addPixmap(own if not own.isNull() else sq.scaled(
                    sz, sz,
                    Qt.AspectRatioMode.IgnoreAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                ))
            return icon
    return QIcon()


def _logo_for_theme(theme_name: str = "") -> str:
    """The app logo (OLED is the only theme)."""
    path = os.path.join(_LOGOS_DIR, "oled.png")
    return path if os.path.exists(path) else ""


_GLOW_FALLBACK = {
    "off":        (115, 115, 115),
    "connecting": (170, 170, 170),
    "on":         (245, 245, 245),
    "error":      (255, 255, 255),
}
_SERVICE_MAP = {
    # Tor is a managed subprocess — checked separately via TorManager.is_running().
    "dnscrypt": "dnscrypt-proxy",
    "i2p":      "i2pd",
}
_CORNER_R = 22


def _glow_color(state: str) -> tuple[int, int, int]:
    return theme().get("glow", _GLOW_FALLBACK).get(state, _GLOW_FALLBACK["off"])


def _hex_to_rgb(hex_str: str) -> tuple[int, int, int]:
    h = hex_str.lstrip("#")
    if len(h) == 6:
        return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    return (80, 80, 80)


# ── background worker ─────────────────────────────────────────

class _Worker(QThread):
    log  = pyqtSignal(str)
    done = pyqtSignal(bool, str)

    def __init__(self, action: str, layers: dict,
                 runner_proc: "DaemonClient | None" = None):
        super().__init__()
        self._action      = action
        self._layers      = layers
        self._runner      = runner_proc
        self.new_runner: "DaemonClient | None" = None  # set on connect success

    def run(self) -> None:
        try:
            if self._action == "connect":
                self._do_connect()
            else:
                self._do_disconnect()
            self.done.emit(True, self._action)
        except Exception as exc:
            self.done.emit(False, str(exc))

    # ── connect ───────────────────────────────────────────────

    def _do_connect(self) -> None:
        try:
            proc = DaemonClient.connect()
        except DaemonError as exc:
            raise RuntimeError(str(exc))

        # Wait for the daemon to confirm the session is ready.
        while True:
            raw = proc.stdout.readline()
            if not raw:
                proc.close()
                raise RuntimeError(
                    "Privileged daemon closed the connection during startup.")
            line = raw.decode(errors="replace").rstrip()
            if line:
                self.log.emit(line)   # show HEAL and startup messages in the GUI
            if line == "[RUNNER] started":
                break
            if "[ERR]" in line:
                proc.close()
                raise RuntimeError(line)

        self.new_runner = proc

        # Send connect command
        proc.stdin.write(f"connect {json.dumps(self._layers)}\n".encode())
        proc.stdin.flush()

        # Read log lines until connected
        while True:
            raw = proc.stdout.readline()
            if not raw:
                raise RuntimeError(
                    "Privileged process terminated unexpectedly during connection.")
            line = raw.decode(errors="replace").rstrip()
            if line:
                self.log.emit(line)
            if "[OK] All selected layers are active." in line:
                return
            if "[ERR]" in line:
                # Runner stays alive; GUI will show error and leave runner running
                # so a future disconnect can clean up properly.
                raise RuntimeError(line)

    # ── disconnect ────────────────────────────────────────────

    def _do_disconnect(self) -> None:
        proc = self._runner
        if proc is None or proc.poll() is not None:
            return
        with proc.lock:
            try:
                proc.stdin.write(b"disconnect\n")
                proc.stdin.flush()
            except OSError:
                proc.close()
                return
            while True:
                try:
                    raw = proc.stdout.readline()
                except OSError:
                    break
                if not raw:
                    break
                line = raw.decode(errors="replace").rstrip()
                if line:
                    self.log.emit(line)
                if "[OK] All layers disconnected." in line:
                    break
        # Closing the socket ends the daemon-side session and is itself a safe
        # disconnect (the daemon rolls back on EOF).
        proc.close()


# ── Panic worker ─────────────────────────────────────────────

class _PanicWorker(QThread):
    done = pyqtSignal(str)

    def __init__(self, runner_proc: "DaemonClient | None"):
        super().__init__()
        self._runner = runner_proc

    def run(self) -> None:
        from core.panic import user_space_panic
        msgs: list[str] = []
        user_space_panic(log_fn=msgs.append)

        if self._runner and self._runner.poll() is None:
            try:
                # Wait for an in-flight circuit query rather than racing it —
                # but never forever: panic must not hang on a stuck worker.
                got = self._runner.lock.acquire(timeout=10)
                try:
                    self._runner.stdin.write(b"panic\n")
                    self._runner.stdin.flush()
                    while True:
                        raw = self._runner.stdout.readline()
                        if not raw:
                            break
                        line = raw.decode(errors="replace").rstrip()
                        if line:
                            msgs.append(line)
                        if "[PANIC] Connection closed." in line:
                            break
                finally:
                    if got:
                        self._runner.lock.release()
            except Exception as exc:
                msgs.append(f"[PANIC] Error: {exc}")
            finally:
                self._runner.close()
        else:
            # Runner not running — cannot remove firewall rules without root.
            # The next runner launch (on reconnect) runs _startup_heal() which
            # removes stale nftables tables automatically.
            msgs.append(
                "[PANIC] WARNING: Privileged process unavailable — "
                "firewall rules may still be active. "
                "Click CONNECT to trigger automatic cleanup on next startup."
            )

        self.done.emit("\n".join(msgs))


# ── Health check worker ──────────────────────────────────────

class _HealthCheckWorker(QThread):
    dropped = pyqtSignal(str, str)  # (service_name, reason_detail)

    def __init__(self, active_layers: list, runner_alive: bool):
        super().__init__()
        self._active_layers = active_layers
        self._runner_alive  = runner_alive

    @staticmethod
    def _is_active(service: str) -> str:
        """Return the raw systemctl is-active output for *service*."""
        r = subprocess.run(
            ["systemctl", "is-active", service],
            capture_output=True, text=True,
        )
        return r.stdout.strip()

    @staticmethod
    def _last_log(service: str) -> str:
        """Return the last few journal lines for *service* (best-effort)."""
        try:
            r = subprocess.run(
                ["journalctl", "-u", service, "-n", "5", "--no-pager",
                 "--output=short"],
                capture_output=True, text=True, timeout=3,
            )
            return r.stdout.strip()
        except Exception:
            return ""

    @staticmethod
    def _tor_socks_alive(port: int) -> bool:
        """Return True if Tor's SocksPort is accepting TCP connections."""
        import socket as _sock
        try:
            s = _sock.create_connection(("127.0.0.1", port), timeout=2)
            s.close()
            return True
        except OSError:
            return False

    def run(self) -> None:
        import time
        if not self._runner_alive:
            self.dropped.emit("__runner__", "Runner process exited.")
            return

        # Tor runs as a managed subprocess (not a systemd service) so we
        # detect crashes by probing its SocksPort directly.
        if "tor" in self._active_layers:
            from core.config import cfg_port as _cfg_port
            socks_port = _cfg_port("tor", "socks_port")
            if not self._tor_socks_alive(socks_port):
                time.sleep(3)
                if not self._tor_socks_alive(socks_port):
                    self.dropped.emit(
                        "tor",
                        f"Tor SocksPort :{socks_port} is unreachable — process may have crashed.",
                    )
                    return

        for layer, service in _SERVICE_MAP.items():
            if layer not in self._active_layers:
                continue
            state = self._is_active(service)
            if state == "active":
                continue
            # Not active — wait 3 s and recheck to filter out transient states
            # (e.g. "activating", "reloading") that resolve on their own.
            time.sleep(3)
            state = self._is_active(service)
            if state != "active":
                detail = self._last_log(service)
                self.dropped.emit(service, detail)
                return


# ── Circuit info worker ───────────────────────────────────────

class _CircuitInfoWorker(QThread):
    result = pyqtSignal(dict)

    def __init__(self, runner_proc: "DaemonClient"):
        super().__init__()
        self._runner = runner_proc

    def run(self) -> None:
        import json as _json
        try:
            if self._runner.poll() is not None:
                self.result.emit({})
                return
            # Non-blocking: if another exchange (disconnect, panic, new
            # circuit) holds the socket, skip this refresh tick.
            if not self._runner.lock.acquire(blocking=False):
                self.result.emit({})
                return
            try:
                self._runner.stdin.write(b"circuit_info\n")
                self._runner.stdin.flush()
                # The daemon may push unsolicited log lines (e.g. a Tor
                # warning) at any time; skip them instead of taking one as the
                # reply and leaving the real reply for the next command.
                for _ in range(50):
                    raw = self._runner.stdout.readline()
                    if not raw:
                        break
                    line = raw.decode(errors="replace").rstrip()
                    if line.startswith("[CIRCUIT] "):
                        try:
                            self.result.emit(_json.loads(line[10:]))
                            return
                        except Exception:
                            break
            finally:
                self._runner.lock.release()
        except Exception:
            pass
        self.result.emit({})


# ── Leak test worker ──────────────────────────────────────────

class _LeakTestWorker(QThread):
    progress = pyqtSignal(str)
    done     = pyqtSignal(list)

    def __init__(self, socks_port: int, dns_port: int, tests=None):
        super().__init__()
        self._socks = socks_port
        self._dns   = dns_port
        self._tests = tests          # Mullvad mode passes its own

    def run(self) -> None:
        from core.leak_test import LeakTester
        tester  = LeakTester(self._socks, self._dns)
        results = []
        tests = self._tests or [
            tester.test_tor_exit,
            tester.test_dns_leak,
            tester.test_ipv6_leak,
            tester.test_webrtc_udp,
            tester.test_timezone,
            tester.test_hostname,
        ]
        for fn in tests:
            self.progress.emit(f"[LEAK TEST] Running: {fn.__name__.replace('test_', '').upper()}…")
            r = fn()
            results.append(r)
        self.done.emit(results)


# ── Update check worker ───────────────────────────────────────

class _UpdateCheckWorker(QThread):
    result = pyqtSignal(bool, str)

    def __init__(self, socks_port: int):
        super().__init__()
        self._socks = socks_port

    def run(self) -> None:
        from core.updater import check_for_update
        try:
            available, latest = check_for_update(self._socks)
            self.result.emit(available, latest)
        except Exception:
            self.result.emit(False, "")


# ── New circuit worker ────────────────────────────────────────

class _NewCircuitWorker(QThread):
    result = pyqtSignal(str)

    def __init__(self, runner_proc: "DaemonClient"):
        super().__init__()
        self._runner = runner_proc

    def run(self) -> None:
        try:
            if self._runner is None or self._runner.poll() is not None:
                raise RuntimeError("Privileged process is not running.")
            with self._runner.lock:
                self._runner.stdin.write(b"new_circuit\n")
                self._runner.stdin.flush()
                # Skip unsolicited log lines; the reply is one of these two.
                for _ in range(50):
                    raw = self._runner.stdout.readline()
                    if not raw:
                        break
                    line = raw.decode(errors="replace").rstrip()
                    if (line.startswith("[TOR] New Tor circuit requested")
                            or line.startswith("[ERR]")):
                        self.result.emit(line)
                        return
            self.result.emit("[TOR] No response from circuit.")
        except Exception as e:
            self.result.emit(f"[TOR] Circuit renewal failed: {e}")


# ── IP check worker ───────────────────────────────────────────

class _IpCheckWorker(QThread):
    result = pyqtSignal(str)

    def __init__(self, socks_port: int):
        super().__init__()
        self._port = socks_port

    def run(self) -> None:
        import json
        try:
            r = subprocess.run(
                ["curl", "-s", "--max-time", "12",
                 "--socks5-hostname", f"127.0.0.1:{self._port}",
                 "https://check.torproject.org/api/ip"],
                capture_output=True, text=True, timeout=18,
            )
            if r.returncode == 0:
                data   = json.loads(r.stdout)
                ip     = data.get("IP", "?")
                is_tor = data.get("IsTor", False)
                mark   = "✓ via Tor" if is_tor else "✗ NOT via Tor"
                self.result.emit(f"[IP CHECK] {ip}  {mark}")
            else:
                self.result.emit(
                    f"[IP CHECK] Failed: {r.stderr.strip() or 'curl error'}")
        except FileNotFoundError:
            self.result.emit("[IP CHECK] curl not found — install curl.")
        except Exception as e:
            self.result.emit(f"[IP CHECK] Error: {e}")


# ── glow frame ────────────────────────────────────────────────

def _qc(rgb, a: float = 255) -> QColor:
    return QColor(rgb[0], rgb[1], rgb[2], max(0, min(255, int(a))))


class _GlowFrame(QWidget):
    """
    Central widget — the window's backdrop.  Paints:
      1. The theme's base gradient.
      2. A slowly drifting aurora (three soft colour fields) plus a status tint.
      3. A hairline window border with a status-coloured glow.
    It also keeps a heavily down-sampled copy of 1-2 (``frost()``) that the
    GlassPanels draw scaled up — a real, in-window frosted-glass blur that does
    not depend on the desktop compositor.
    """
    _GLOW_W     = 6
    _FPS        = 10    # the drift is slow and soft; more only costs CPU
    _FROST_DOWN = 4     # backdrop is re-rendered at 1/4 size …
    _FROST      = 8     # … shrunk to 1/8 and blurred there (see _blur)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("glowFrame")
        self._rgb        = _glow_color("off")
        self._alpha      = 0.45
        self._glow_state = "off"

        self._blob_phase  = 0.0
        self._blob_phase2 = math.pi

        self._frost: QImage | None = None
        self._frost_key = None

        self._blob_timer = QTimer(self)
        self._blob_timer.timeout.connect(self._blob_tick)
        self._blob_timer.start(1000 // self._FPS)

    # Animate only while visible — the app spends most of its life in the tray.
    def showEvent(self, e) -> None:
        super().showEvent(e)
        self._blob_timer.start(1000 // self._FPS)

    def hideEvent(self, e) -> None:
        super().hideEvent(e)
        self._blob_timer.stop()

    def _blob_tick(self) -> None:
        step = 2 * math.pi / (14 * self._FPS)      # one aurora cycle ≈ 14 s
        self._blob_phase  = (self._blob_phase  + step) % (2 * math.pi)
        self._blob_phase2 = (self._blob_phase2 + step) % (2 * math.pi)
        self.update()

    def set_color(self, rgb: tuple[int, int, int], alpha: float,
                  state: str = "") -> None:
        self._rgb        = rgb
        self._alpha      = alpha
        self._glow_state = state
        self.update()

    def frost(self) -> tuple["QImage | None", float]:
        return self._frost, float(self._FROST)

    def _window_radius(self) -> float:
        return window_radius()

    # ── backdrop ──────────────────────────────────────────────

    def _paint_backdrop(self, p: QPainter, w: float, h: float) -> None:
        c  = theme()
        ph = self._blob_phase
        full = QRectF(0, 0, w, h)

        base = QLinearGradient(0, 0, w * 0.3, h)
        base.setColorAt(0.0, _qc(c["bg_rgb"]))
        base.setColorAt(1.0, _qc(c["bg2_rgb"]))
        p.fillRect(full, base)

        # aurora: three soft colour fields drifting on slow Lissajous paths
        spots = (
            (0.16 + 0.10 * math.sin(ph),          0.10 + 0.06 * math.cos(ph * 0.8),  0.70),
            (0.88 + 0.07 * math.cos(ph * 0.9),    0.42 + 0.10 * math.sin(ph * 0.7),  0.62),
            (0.28 + 0.12 * math.sin(ph * 0.6 + 1), 0.88 + 0.05 * math.cos(ph),       0.72),
        )
        span = max(w, h)
        for (rgb, a), (fx, fy, fr) in zip(c["aurora"], spots):
            g = QRadialGradient(fx * w, fy * h, fr * span * 0.62)
            g.setColorAt(0.0, _qc(rgb, a))
            g.setColorAt(0.45, _qc(rgb, a * 0.38))
            g.setColorAt(1.0, _qc(rgb, 0))
            p.fillRect(full, g)

    def _refresh_frost(self, w: int, h: int) -> None:
        key = (round(self._blob_phase, 4), w, h, theme()["name"],
               self._glow_state, round(self._alpha, 2))
        if key == self._frost_key and self._frost is not None:
            return
        d = self._FROST_DOWN
        small = QImage(max(1, w // d), max(1, h // d), QImage.Format.Format_RGBA64_Premultiplied)
        small.fill(Qt.GlobalColor.transparent)
        sp = QPainter(small)
        sp.setRenderHint(QPainter.RenderHint.Antialiasing)
        sp.scale(1 / d, 1 / d)
        self._paint_backdrop(sp, float(w), float(h))
        sp.end()
        f = self._FROST
        self._frost = self._blur(small.scaled(max(1, w // f), max(1, h // f),
                                              Qt.AspectRatioMode.IgnoreAspectRatio,
                                              Qt.TransformationMode.SmoothTransformation))
        self._frost_key = key

    @staticmethod
    def _blur(img: QImage) -> QImage:
        """Smooth blur of a small image: blend it with copies of itself shifted
        by 1, 2, 4 and 8 px each way (a cascaded, binomial-like kernel).

        Previously the blur was only a 1/16 image scaled back up, and bilinear
        upscaling by 16 left visible 16 px blocks in every glass panel.  A
        properly blurred 1/8 image scales up without them.
        """
        for d in (1, 2, 4, 8):
            for dx, dy in ((d, 0), (0, d)):
                src = img.copy()
                p = QPainter(img)
                p.setOpacity(1 / 2)
                p.drawImage(dx, dy, src)
                p.setOpacity(1 / 3)
                p.drawImage(-dx, -dy, src)
                p.end()
        return img

    def paintEvent(self, _e) -> None:
        c = theme()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect())
        r = self._window_radius()

        # Children (GlassPanels) paint after us in this same pass and read it.
        self._refresh_frost(self.width(), self.height())

        path = QPainterPath()
        path.addRoundedRect(rect, r, r)
        p.setClipPath(path)
        self._paint_backdrop(p, rect.width(), rect.height())
        p.drawTiledPixmap(rect, grain())
        p.setClipping(False)

        # neutral hairline window border
        gb = c["glass_border"]
        p.setPen(QPen(_qc(gb, min(255, gb[3] * 2)), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(rect.adjusted(0.6, 0.6, -0.6, -0.6), r, r)


# ── draggable title bar ───────────────────────────────────────

class _TitleBar(QWidget):
    """
    Custom title bar.
    • Drag: tries startSystemMove() for Wayland; falls back to manual QPoint
      tracking for X11 — safe on all platforms.
    • ✕ button minimises to tray (does NOT quit).
    """

    _LOGO_SIZE = 32
    _TOTAL_H   = 52

    def __init__(self, win: "MainWindow"):
        super().__init__(win)
        self._win      = win
        self._drag_pos: QPoint | None = None

        self.setObjectName("appHeader")
        self.setFixedHeight(self._TOTAL_H)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(4, 0, 0, 0)
        lay.setSpacing(10)

        self._logo_lbl = QLabel()
        self._logo_lbl.setObjectName("logoLbl")
        self._logo_lbl.setFixedSize(self._LOGO_SIZE, self._LOGO_SIZE)
        self._logo_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._logo_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._set_logo_pixmap(_logo_for_theme(theme()["name"]))
        lay.addWidget(self._logo_lbl)

        title = QLabel("Entropy Shield")
        title.setObjectName("appTitle")
        title.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        lay.addWidget(title)
        lay.addWidget(maze_linux_tag(_tr("for Maze Linux")), alignment=Qt.AlignmentFlag.AlignVCenter)
        lay.addStretch()

        btn_panic = QPushButton(" " + _tr("Panic"))
        btn_panic.setIconSize(icons.qsize(15))
        self._btn_panic = btn_panic
        btn_panic.setObjectName("panicBtn")
        btn_panic.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_panic.setToolTip(_tr("Emergency disconnect — tears down every layer immediately"))
        btn_panic.clicked.connect(win._on_panic)
        lay.addWidget(btn_panic)
        lay.addSpacing(2)

        self._icon_btns = []
        for name, tip, slot, role in (
            ("settings", _tr("Settings"),         lambda _=False: win._open_settings(), ""),
            ("minus",    _tr("Minimize"),         win.showMinimized,  ""),
            ("x",        _tr("Minimize to tray"), win.close,          "close"),
        ):
            b = QPushButton()
            b.setIconSize(icons.qsize(16))
            self._icon_btns.append((b, name))
            b.setObjectName("iconBtn")
            b.setProperty("role", role)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setToolTip(tip)
            b.clicked.connect(slot)
            lay.addWidget(b)

    def refresh_icons(self) -> None:
        c = theme()
        self._btn_panic.setIcon(icons.icon("siren", c["red"]))
        for b, name in self._icon_btns:
            b.setIcon(icons.icon(name, c["text_muted"]))

    def _set_logo_pixmap(self, path: str) -> None:
        if path:
            src = QPixmap(path)
            if not src.isNull():
                dpr = self.devicePixelRatioF() or 1.0
                pix = src.scaled(int(self._LOGO_SIZE * dpr), int(self._LOGO_SIZE * dpr),
                                 Qt.AspectRatioMode.KeepAspectRatio,
                                 Qt.TransformationMode.SmoothTransformation)
                pix.setDevicePixelRatio(dpr)
                self._logo_lbl.setPixmap(pix)
                return
        self._logo_lbl.clear()

    def update_logo(self, theme_name: str) -> None:
        self._set_logo_pixmap(_logo_for_theme(theme_name))

    # ── drag handling ─────────────────────────────────────────

    def mousePressEvent(self, e) -> None:
        if e.button() == Qt.MouseButton.LeftButton:
            handle = self._win.windowHandle()
            if handle:
                try:
                    handle.startSystemMove()
                    e.accept()
                    return
                except Exception:
                    pass
            self._drag_pos = e.globalPosition().toPoint() - self._win.pos()
        e.accept()

    def mouseMoveEvent(self, e) -> None:
        if (e.buttons() & Qt.MouseButton.LeftButton) and self._drag_pos is not None:
            self._win.move(e.globalPosition().toPoint() - self._drag_pos)
        e.accept()

    def mouseReleaseEvent(self, e) -> None:
        self._drag_pos = None
        e.accept()

    def mouseDoubleClickEvent(self, e) -> None:
        if e.button() == Qt.MouseButton.LeftButton:
            if self._win.isMaximized():
                self._win.showNormal()
            else:
                self._win.showMaximized()
        e.accept()


class _ConnectButton(QPushButton):
    """The primary action; hosts the progress spinner inside its left edge."""

    def __init__(self, text: str):
        super().__init__(text)
        self.spinner = Spinner(18, self)

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        s = self.spinner
        s.move(18, (self.height() - s.height()) // 2)


_LAYER_NAMES = {"tor": "Tor", "dnscrypt": "DNSCrypt", "i2p": "I2P",
                "onion_server": _tr("Onion Server")}


def _layer_label(layers) -> str:
    return "  ·  ".join(_LAYER_NAMES.get(l, l) for l in layers)


def _title_case(text: str) -> str:
    """'CONNECTING...' → 'Connecting...'; already mixed-case text is kept."""
    return " ".join(w.capitalize() if w.isupper() else w for w in text.split(" "))


# ── main window ───────────────────────────────────────────────

class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Entropy Shield")

        # FramelessWindowHint → remove OS title bar
        # WA_TranslucentBackground → OS-level transparency for true rounded corners
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

        _logo = _logo_for_theme(cfg().get("theme"))
        if _logo:
            self.setWindowIcon(_make_window_icon(_logo))

        # Fit smaller screens (1366×768 laptops): the log panel absorbs the
        # difference and can be collapsed.
        self.setMinimumSize(520, 700)
        avail = QGuiApplication.primaryScreen().availableGeometry() \
            if QGuiApplication.primaryScreen() else None
        h = min(820, avail.height() - 40) if avail else 800
        self.resize(560, max(700, h))

        self._connected      = False
        self._worker:          _Worker | None            = None
        self._ip_worker:       _IpCheckWorker | None     = None
        self._nc_worker:       _NewCircuitWorker | None  = None
        self._panic_worker:    _PanicWorker | None       = None
        self._leak_worker:     _LeakTestWorker | None    = None
        self._update_worker:   _UpdateCheckWorker | None = None
        self._circuit_worker:  _CircuitInfoWorker | None = None
        self._health_worker:   _HealthCheckWorker | None = None
        self._runner_proc:     "DaemonClient | None"     = None
        self._active_layers:   list[str]                 = []

        # Connection metadata for richer status display
        self._connect_time:    datetime.datetime | None  = None
        self._exit_country:    str                       = ""
        self._circuit_count:   int                       = 0
        self._reconnect_attempts: int                    = 0
        self._tray_proc: subprocess.Popen | None = None
        self._tray_username: str = ""
        self._quitting: bool = False
        self._reconnect_layers: dict | None = None  # set when a layer toggle triggers reconnect
        # "entropy" (Tor/DNSCrypt/I2P/Onion) or "mullvad" (the Mullvad VPN app's
        # daemon holds the network).  The two never run at the same time.
        self._mode: str = cfg().get("mode")
        self._mode_switching: bool = False
        self._after_disconnect = None          # run once the Entropy layers are down
        self._entropy_since: float | None = None
        self._mullvad_since: float | None = None
        self._runner_dead = False

        # Debounce timer: merges rapid card toggles into one reconnect
        self._layer_change_timer = QTimer(self)
        self._layer_change_timer.setSingleShot(True)
        self._layer_change_timer.setInterval(400)
        self._layer_change_timer.timeout.connect(self._apply_layer_change)

        self._glow_state  = "off"
        self._glow_rgb    = _glow_color("off")
        self._glow_alpha  = 0.45
        self._pulse_phase = 0.0
        self._pulse_timer = QTimer(self)
        self._pulse_timer.timeout.connect(self._pulse_step)

        self._health_timer = QTimer(self)
        self._health_timer.setInterval(10_000)
        self._health_timer.timeout.connect(self._check_service_health)

        # Reconnect countdown timer (fires every second when reconnecting)
        self._reconnect_timer = QTimer(self)
        self._reconnect_timer.setInterval(1_000)
        self._reconnect_timer.timeout.connect(self._reconnect_tick)
        # Mullvad blocked by an error: connect again until it works.
        self._mullvad_retry = QTimer(self, interval=1_000)
        self._mullvad_retry.timeout.connect(self._mullvad_retry_tick)
        self._mullvad_retry_left = 0
        self._mullvad_retries = 0
        self._reconnect_countdown: int = 0

        # Status subtitle update timer (connection duration + circuit info)
        self._status_timer = QTimer(self)
        self._status_timer.setInterval(5_000)
        self._status_timer.timeout.connect(self._refresh_status_sub)

        # Circuit info refresh (every 30s when connected via Tor)
        self._circuit_timer = QTimer(self)
        self._circuit_timer.setInterval(30_000)
        self._circuit_timer.timeout.connect(self._refresh_circuit_info)

        # Auto circuit renewal (interval set from config on connect)
        self._auto_circuit_timer = QTimer(self)
        self._auto_circuit_timer.timeout.connect(self._on_auto_circuit_renewal)
        self._nc_is_auto: bool = False

        self._apply_theme()
        self._build_ui()
        self._fit_height()

        self._split_jobs = JobRunner(self._append_log)
        self._settings = SettingsPanel(
            self._glow_frame, self._append_log, lambda: self._mullvad.relays,
            self._split_request)
        self._settings.saved.connect(self._on_settings_saved)
        self._settings.domains_opened.connect(lambda: self._ask_split("split_status"))
        self._settings.reconnect_requested.connect(self._reconnect_entropy)
        self._settings.direct_app_requested.connect(self._on_direct_app)
        self._settings.mullvad_changed.connect(self._mullvad.reload)
        self._leak_card = LeakResultCard(self._glow_frame, rerun=self._rerun_leak_test)
        self._mullvad.favorites_changed.connect(self._tray_update_menu)
        self._mullvad.locations_changed.connect(self._write_remote_state)
        self._problem = ProblemBanner(self._glow_frame)
        self._onboarding = Onboarding(self._glow_frame, self._mode)
        self._onboarding.finished.connect(self._on_onboarding_done)
        self._settings.guide_requested.connect(self._open_onboarding)
        self._hist_open = None
        self._remote_sent = None
        self._remote_since = None
        self._rotate_timer = QTimer(self)
        self._rotate_timer.timeout.connect(self._rotate_mullvad)
        self._net_proc: QProcess | None = None
        self._net_state = ""
        self._nets_now: list = []
        self._net_check_timer = QTimer(self, singleShot=True, interval=1500)
        self._net_check_timer.timeout.connect(self._check_network)
        self._remote = remote.Server(self.run_remote_command, self)

        self._build_tray()
        self._append_log(f"[>] Entropy Shield v{VERSION} ready.")

        # Warn early (before the user even clicks Connect) if the privileged
        # daemon is unreachable — most commonly because the user has not logged
        # out/in since install, so their 'entropy-shield' group membership is
        # not active yet.  Deferred so the window paints first.
        QTimer.singleShot(600, self._check_daemon_ready)

        # The update check runs once per app session, through Tor, right after
        # the first successful Tor connect (see _on_worker_done) — never at
        # startup over the clearnet, where it told GitHub and anyone on the
        # path that this IP runs Entropy Shield.
        self._update_checked = False

        if cfg().get("autostart"):
            if autostart.enable():
                self._append_log("[>] Autostart enabled.")
        else:
            autostart.disable()

        if cfg().get("auto_connect"):
            QTimer.singleShot(1600, self._auto_connect)
        QTimer.singleShot(3000, self._start_excluded_apps)
        QTimer.singleShot(2500, self._start_network_watch)
        if not cfg().get("onboarded"):
            QTimer.singleShot(500, self._open_onboarding)

    def _check_daemon_ready(self) -> None:
        """Surface a clear warning if the privileged daemon can't be reached.

        Runs once shortly after launch so the user is told *why* Connect would
        fail (re-login needed, or daemon not started) instead of only finding
        out when they click Connect.
        """
        try:
            client = DaemonClient.connect(timeout=2.0)
            client.close()
            if hasattr(self, "_problem"):
                self._problem.clear("daemon")
            return  # daemon reachable — all good, stay quiet
        except DaemonError as exc:
            msg = str(exc)

        if self._mode == "mullvad":
            # Mullvad mode needs no Entropy daemon; keep its status on screen.
            self._append_log(f"[!] {msg}")
            return
        if "group" in msg:
            self._append_log(
                "[!] Privileged daemon unreachable — you are not in the "
                "'entropy-shield' group yet. Log out and back in (or reboot), "
                "then reopen Entropy Shield. Connect will fail until then.")
            self._set_status("error", "RE-LOGIN NEEDED",
                             _tr("Not in 'entropy-shield' group yet"))
            self._problem.show_problem(
                "daemon", _tr("Log out and back in once"),
                _tr("Entropy Shield was just installed, and your account joins its "
                    "group at the next login. Until then the Entropy layers cannot start."),
                [(_tr("Check again"), self._check_daemon_ready, False)])
        else:
            self._append_log(
                "[!] Privileged daemon is not running. Start it with:  "
                "sudo systemctl enable --now entropy-shield")
            self._set_status("error", "DAEMON OFFLINE",
                             _tr("Privileged backend unreachable"))
            self._problem.show_problem(
                "daemon", _tr("The Entropy Shield service is not running"),
                _tr("Start it in a terminal:") + "  sudo systemctl enable --now entropy-shield",
                [(_tr("Copy command"), lambda: QGuiApplication.clipboard().setText(
                    "sudo systemctl enable --now entropy-shield"), True),
                 (_tr("Check again"), self._check_daemon_ready, False)])

    # ── glow ──────────────────────────────────────────────────

    def _set_glow(self, state: str) -> None:
        self._glow_state = state
        self._glow_rgb   = _glow_color(state)
        if state == "connecting":
            self._pulse_phase = 0.0
            self._pulse_timer.start(66)
        else:
            self._pulse_timer.stop()
            self._glow_alpha = 0.85 if state == "on" else 0.45
            self._glow_frame.set_color(self._glow_rgb, self._glow_alpha, state)

    def _pulse_step(self) -> None:
        self._pulse_phase = (self._pulse_phase + 0.165) % (2 * math.pi)
        t = (math.sin(self._pulse_phase) + 1) / 2
        self._glow_alpha = 0.25 + 0.65 * t
        self._glow_frame.set_color(
            self._glow_rgb, self._glow_alpha, self._glow_state)

    # ── theme ─────────────────────────────────────────────────

    def _notify(self, title: str, body: str, ms: int = 3500) -> None:
        """A desktop notification: through the tray helper, or notify-send when
        there is no tray.  Off when the user turned notifications off."""
        if not cfg().get("notifications"):
            return
        # One line each, and no "|": that separates the fields for the tray.
        title, body = (" ".join(str(t).replace("|", "/").split()) for t in (title, body))
        if self._tray_proc and self._tray_proc.poll() is None:
            self._tray_send(f"notify:{title}|{body}|{ms}")
            return
        exe = shutil.which("notify-send")
        if exe:
            try:
                subprocess.Popen([exe, "-a", "Entropy Shield", "-t", str(ms), "--",
                                  title, body], stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except OSError:
                pass

    def _apply_theme(self) -> None:
        themes.set_theme(cfg().get("theme"))
        self.setStyleSheet(build_qss(theme()))

    # ── split tunneling ───────────────────────────────────────────────────────

    def _split_request(self, command: str) -> dict:
        """Ask the daemon, through the open session if there is one.  Blocks:
        call it from a job."""
        from core.daemon_client import split_request
        return split_request(command, self._runner_proc)

    def _ask_split(self, command: str) -> None:
        """Entropy layers' domain list: show its state, or apply a new list."""
        if self._runner_proc is None:
            return                      # not connected: read at the next connect

        def _done(state: dict) -> None:
            self._settings.show_split_state(state)
            if command == "split_reload":
                self._append_log("[SPLIT] Domain list updated." if not state.get("error")
                                 else f"[ERR] Split tunneling: {state['error']}")
        self._split_jobs.run(
            lambda: self._split_request(command), _done,
            lambda err: self._append_log(f"[ERR] Split tunneling: {err}"))

    def _on_direct_app(self) -> None:
        """Start an app outside Tor (core.direct)."""
        from core import direct
        from gui.mullvad_settings import _AppPicker
        dlg = _AppPicker(self, tor=True)
        if not (dlg.exec() and dlg.path):
            return

        def _reload() -> None:
            # Not connected: nothing to do, connecting reads it.
            if self._runner_proc is not None:
                state = self._split_request("split_reload")
                if state.get("error"):
                    raise RuntimeError(state["error"])
        self._split_jobs.run(
            lambda: direct.launch(dlg.path, _reload),
            lambda name: self._append_log(f"[SPLIT] Started {name} outside Tor."),
            lambda err: self._append_log(f"[ERR] Could not start the app outside Tor: {err}"))

    # What a running layer reads only when it connects, by the layer.
    _READ_AT_CONNECT = {"tor": "tor", "bridges": "tor", "per_app_routing": "tor",
                        "dnscrypt": "dnscrypt", "doh_block": "dnscrypt", "i2p": "i2p",
                        "onion_server": "onion_server", "mac_randomize": ""}

    def _on_settings_saved(self, changed: set) -> None:
        """Settings were written; *changed* holds their config paths."""
        roots = {path[0] for path in changed}
        if "trusted_networks" in roots:
            self._net_state = ""             # re-apply the network rules
            self._net_check_timer.start()
        if roots & {"mullvad_rotate_minutes", "history_enabled", "trusted_networks"}:
            self._tray_refresh()
        if ("split_tunnel", "entropy_domains") in changed:
            self._ask_split("split_reload")
        if self._connected:
            for root in roots & self._READ_AT_CONNECT.keys():
                layer = self._READ_AT_CONNECT[root]
                if not layer or layer in self._active_layers:
                    self._settings.set_reconnect(True)

        # Reconfigure auto circuit renewal if currently connected via Tor
        if "circuit_renewal_minutes" in roots and self._connected \
                and "tor" in self._active_layers:
            renewal = cfg().get("circuit_renewal_minutes")
            if renewal > 0:
                self._auto_circuit_timer.setInterval(renewal * 60_000)
                self._auto_circuit_timer.start()
            else:
                self._auto_circuit_timer.stop()

    # ── build UI ──────────────────────────────────────────────

    def _build_ui(self) -> None:
        self._glow_frame = _GlowFrame()
        self.setCentralWidget(self._glow_frame)
        set_backdrop(self._glow_frame)

        content = QVBoxLayout(self._glow_frame)
        content.setContentsMargins(16, 8, 16, 16)
        content.setSpacing(12)
        self._content = content

        self._title_bar = _TitleBar(self)
        content.addWidget(self._title_bar)
        content.addWidget(self._build_mode_row())
        content.addWidget(self._build_status_area())
        self._cards_panel = self._build_cards()
        content.addWidget(self._cards_panel)
        self._mullvad = MullvadPanel(self._append_log)
        self._mullvad.status_changed.connect(self._on_mullvad_status)
        self._mullvad.busy_changed.connect(self._on_mullvad_busy)
        self._mullvad.leak_test_requested.connect(self._on_mullvad_leak_test)
        self._mullvad.tor_browser_requested.connect(self._on_open_tor_browser)
        self._mullvad.tor_terminal_requested.connect(self._on_open_proxy_terminal)
        self._mullvad.tor_app_requested.connect(self._on_run_app)
        content.addWidget(self._mullvad)
        self._browser_panel = self._build_browser_row()
        content.addWidget(self._browser_panel)
        self._torify_panel = TorifyPanel(self._append_log)
        content.addWidget(self._torify_panel)
        content.addWidget(self._build_log(), stretch=1)
        content.addStretch(0)   # takes the space when the log is collapsed
        self._refresh_icons()
        self._show_mode(self._mode)
        self._toggle_log()      # the log starts folded into a one-line preview
        for b in self._glow_frame.findChildren(QPushButton):
            b.setFocusPolicy(Qt.FocusPolicy.TabFocus)

    def _build_status_area(self) -> QWidget:
        card = StatusCard()
        self._hero = card
        col = QVBoxLayout(card)
        col.setContentsMargins(16, 14, 16, 14)
        col.setSpacing(8)

        top = QHBoxLayout()
        top.setSpacing(12)
        self._status_ring = DustEmblem(88)
        top.addWidget(self._status_ring, 0, Qt.AlignmentFlag.AlignVCenter)

        self._status_lbl = QLabel(_tr("Disconnected"))
        self._status_lbl.setObjectName("statusTitle")
        self._status_lbl.setProperty("state", "off")
        self._status_sub = QLabel(_tr("Select layers and connect"))
        self._status_sub.setObjectName("statusSub")
        self._status_sub.setWordWrap(True)
        for lbl in (self._status_lbl, self._status_sub):
            to_start(lbl, self.isRightToLeft())
        self._ip_btn = QPushButton()
        self._ip_btn.setObjectName("statusIp")
        self._ip_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._ip_btn.setToolTip(_tr("Copy the IP address"))
        # Against the reading direction, so the icon comes after the text.
        self._ip_btn.setLayoutDirection(
            Qt.LayoutDirection.LeftToRight if self.isRightToLeft()
            else Qt.LayoutDirection.RightToLeft)
        self._ip_btn.setIconSize(icons.qsize(12))
        self._ip_btn.clicked.connect(self._copy_ip)
        self._ip_btn.setVisible(False)
        # The server and the protections in force, in one quiet line.
        self._facts_lbl = Elided("")
        self._facts_lbl.setObjectName("statusFacts")
        self._facts_lbl.setVisible(False)

        text = QVBoxLayout()
        text.setSpacing(2)
        text.addStretch()
        text.addWidget(self._status_lbl)
        text.addWidget(self._status_sub)
        text.addWidget(self._ip_btn, 0, Qt.AlignmentFlag.AlignRight)   # its own right
        text.addWidget(self._facts_lbl)
        text.addStretch()
        top.addLayout(text, stretch=1)
        # Room for the map, which the card draws behind this row.
        top.addSpacing(StatusCard.MAP_W - 60)
        col.addLayout(top)

        # How long it has been up and the traffic.  Its room is kept while
        # disconnected, so the card does not change height.
        self._live_box = QWidget()
        self._live_box.setFixedHeight(20)
        live = QHBoxLayout(self._live_box)
        live.setContentsMargins(2, 0, 0, 0)
        live.setSpacing(16)
        self._uptime_lbl = QLabel()
        self._uptime_lbl.setObjectName("statusUptime")
        self._speed_lbls = (QLabel(), QLabel())
        live.addWidget(self._uptime_lbl)
        for lbl in self._speed_lbls:
            lbl.setObjectName("statusSpeed")
            live.addWidget(lbl)
        live.addStretch()
        col.addWidget(self._live_box)
        self._rates = (0.0, 0.0)             # bytes/s down, up
        self._uptime_since: float | None = None
        self._uptime_timer = QTimer(self)
        self._uptime_timer.timeout.connect(self._update_uptime)

        # Measures the traffic; never shown itself.
        self._speed_bar = NetSpeedGraph(card)
        self._speed_bar.sample.connect(self._on_traffic)
        col.addWidget(self._build_connect_row())

        # Tools that only mean something while connected appear under the
        # button then, instead of sitting greyed out the rest of the time.
        self._conn_tools = QWidget()
        ct = QHBoxLayout(self._conn_tools)
        ct.setContentsMargins(0, 2, 0, 0)
        ct.setSpacing(6)
        self._conn_tools_layout = ct
        self._conn_tools.setVisible(False)
        col.addWidget(self._conn_tools)
        return card

    # ── mode: Entropy layers | Mullvad VPN ────────────────────

    def _build_mode_row(self) -> QWidget:
        panel = GlassPanel()
        row = QHBoxLayout(panel)
        row.setContentsMargins(6, 6, 6, 6)
        row.setSpacing(6)
        self._mode_btns: dict[str, QPushButton] = {}
        for mode, text, tip in (
            ("entropy", _tr("Entropy layers"),
             _tr("Tor, DNSCrypt, I2P and the onion server.")),
            ("mullvad", _tr("Mullvad VPN"),
             _tr("Use the Mullvad VPN app instead. The Entropy layers are\n"
                 "off while Mullvad is in use: both would change the\n"
                 "firewall and DNS.")),
        ):
            b = QPushButton(text)
            b.setObjectName("modeBtn")
            b.setCheckable(True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setToolTip(tip)
            b.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            b.clicked.connect(lambda _c, m=mode: self._on_mode_clicked(m))
            row.addWidget(b)
            self._mode_btns[mode] = b
        self._mullvad_tip = self._mode_btns["mullvad"].toolTip()
        prof = QPushButton()
        prof.setObjectName("modeIconBtn")
        prof.setToolTip(_tr("Profiles"))
        prof.setCursor(Qt.CursorShape.PointingHandCursor)
        prof.setFixedWidth(40)
        prof.setIconSize(icons.qsize(16))
        prof.clicked.connect(self._show_profile_menu)
        self._profile_btn = prof
        row.addWidget(prof)
        return panel

    def _show_mode(self, mode: str) -> None:
        """Show one mode's controls.  Does not touch the network: whatever
        is connected stays connected until Connect is pressed in the other
        mode."""
        if mode == "mullvad" and not mullvad.available():
            mode = "entropy"      # locked; the saved choice waits for the app
        self._mode = mode
        self._sync_mullvad_lock()
        self._mullvad_shown = None
        mullvad_on = mode == "mullvad"
        for m, b in self._mode_btns.items():
            b.setChecked(m == mode)
        self._cards_panel.setVisible(not mullvad_on)
        self._browser_panel.setVisible(not mullvad_on)
        self._mullvad.setVisible(mullvad_on)
        if mullvad_on:
            self._mullvad.activate()
            self._on_mullvad_status(self._mullvad.status)
        else:
            # Keep following Mullvad's state: the card says when its tunnel
            # is still up, and Connect has to take it down first.
            self._mullvad.activate_stream_only()
            self._render_entropy_state()
        if hasattr(self, "_log_panel"):
            self._apply_stretch()
        self._refit()

    def _sync_mullvad_lock(self) -> None:
        """A lock on the Mullvad mode while its app is not installed."""
        locked = not mullvad.available()
        was, self._mullvad_locked = getattr(self, "_mullvad_locked", None), locked
        b = self._mode_btns["mullvad"]
        if locked:
            b.setIcon(icons.icon("lock", theme()["text_dim"]))
        if locked == was:
            return
        if not locked:
            b.setIcon(QIcon())
        b.setToolTip(_tr("Mullvad VPN is not installed") if locked
                     else self._mullvad_tip)
        b.setProperty("locked", locked)
        b.style().unpolish(b)
        b.style().polish(b)
        if was and not locked:
            self._problem.clear("mullvad-missing")
            self._append_log("[OK] Mullvad VPN is installed; its mode is unlocked.")
            self._mullvad.deactivate()          # from polling to its live state
            self._show_mode(cfg().get("mode") if not self._connected else self._mode)

    def _show_mullvad_missing(self) -> None:
        def again() -> None:
            self._sync_mullvad_lock()
            if self._mullvad_locked:
                self._show_mullvad_missing()
        self._problem.show_problem(
            "mullvad-missing", _tr("Mullvad VPN is not installed"),
            _tr("Install the Mullvad VPN app (the mullvad-vpn package), "
                "then check again."),
            [(_tr("Get Mullvad VPN"), lambda: QDesktopServices.openUrl(
                QUrl("https://mullvad.net/download/vpn/linux")), True),
             (_tr("Check again"), again, False)])

    def _render_entropy_state(self) -> None:
        """The status card and button in Entropy mode, from the real state."""
        if self._worker is not None or self._mode != "entropy":
            return                  # a connect/disconnect owns the card
        self._connect_btn.setEnabled(True)
        if self._connected:
            self._connect_btn.setChecked(True)
            self._connect_btn.setText(_tr("Disconnect"))
            self._set_glow("on")
            self._uptime_since = self._entropy_since
            self._set_status("on", "PROTECTED", _layer_label(self._active_layers))
            self._set_facts([_tr("Kill switch")] if cfg().get("kill_switch") else [])
        else:
            self._connect_btn.setChecked(False)
            self._connect_btn.setText(_tr("Connect"))
            st = self._mullvad.status
            if st.state == "connected":
                where = ", ".join(x for x in (st.city, st.country) if x)
                self._set_glow("on")
                self._uptime_since = self._mullvad_since
                self._set_status("on", "PROTECTED", _tr(
                    "Mullvad VPN is still on ({location}). Connect switches "
                    "to the Entropy layers.", location=where or "?"))
                self._set_facts([st.hostname] if st.hostname else [])
            elif st.tunnel_up or st.state == "error" or st.locked_down:
                self._set_glow("error")
                self._set_status("error", "BLOCKED", _tr(
                    "Mullvad is blocking traffic. Connect switches to the "
                    "Entropy layers."))
            else:
                self._set_glow("off")
                self._set_status("off", "DISCONNECTED", _tr("Select layers and connect"))
        self._tray_refresh()

    def _tray_refresh(self) -> None:
        """Tray lenses from what is really running, whichever mode is shown."""
        self._sync_reconnect()
        self._tray_update_menu()
        st = self._mullvad.status
        if self._connected or st.state == "connected":
            overall = "connected"
        elif st.state == "connecting" or getattr(self._worker, "_action", "") == "connect":
            overall = "connecting"
        elif self._runner_dead or st.state == "error" or st.locked_down:
            overall = "blocked"
        else:
            overall = "disconnected"
        self._tray_send(overall)
        if hasattr(self, "_remote"):
            self._after_state_change(overall)

    def _on_mode_clicked(self, mode: str) -> None:
        # The buttons are checkable; keep the display on the current mode until
        # the switch has really happened.
        for m, b in self._mode_btns.items():
            b.setChecked(m == self._mode)
        if mode == self._mode or self._mode_switching:
            return
        if mode == "mullvad":
            self._sync_mullvad_lock()
            if self._mullvad_locked:
                self._show_mullvad_missing()
                return
        if self._worker is not None or self._mullvad.busy:
            self._append_log("[!] Wait for the current connection step to finish.")
            return
        if mode == "mullvad" and not self._connected:
            # Lockdown and auto-connect were switched off for the Entropy
            # layers; with nothing of theirs running they can come back now.
            self._mullvad.restore(self._take_mullvad_restore())
        self._finish_mode_switch(mode)

    def _take_mullvad_restore(self) -> dict:
        saved = {k: cfg().get("mullvad_restore", k) is True
                 for k in ("lockdown", "auto_connect")}
        for key in saved:
            cfg().set("mullvad_restore", key, False)
        return saved

    def _release_mullvad_then(self, then) -> None:
        """Take Mullvad off the network (tunnel and lockdown) and run *then*:
        Tor and DNSCrypt cannot start on top of Mullvad's firewall."""
        if not mullvad.available():
            then()
            return
        self._mode_switching = True
        self._set_mode_buttons_enabled(False)
        self._connect_btn.setEnabled(False)
        self._spinner.start()
        self._set_glow("connecting")
        self._set_status("connecting", "CONNECTING...", _tr("Turning Mullvad VPN off…"))

        def done(ok: bool, err: str, saved: dict) -> None:
            self._mode_switching = False
            self._set_mode_buttons_enabled(True)
            self._spinner.stop()
            self._connect_btn.setEnabled(True)
            if not ok:
                self._append_log(f"[ERR] Mullvad: {err}")
                self._connect_btn.setChecked(False)
                self._render_entropy_state()
                return
            # Remember what was on, to switch it back on in Mullvad mode.
            for key in ("lockdown", "auto_connect"):
                if saved.get(key):
                    cfg().set("mullvad_restore", key, True)
            self._append_log("[OK] Mullvad disconnected; starting the Entropy layers.")
            then()
        self._mullvad.release(done)

    def _finish_mode_switch(self, mode: str) -> None:
        cfg().set("mode", mode)
        cfg().save()
        self._show_mode(mode)
        self._start_excluded_apps()

    def _set_mode_buttons_enabled(self, enabled: bool) -> None:
        for b in self._mode_btns.values():
            b.setEnabled(enabled)

    def _mullvad_toggle(self) -> None:
        if self._mullvad.busy or self._mode_switching:
            self._connect_btn.setChecked(not self._connect_btn.isChecked())
            return
        if self._mullvad.status.tunnel_up:
            self._mullvad.disconnect_vpn()
        elif self._connected:
            # The Entropy layers are still on: stop them, then connect Mullvad.
            self._append_log("[>] Stopping the Entropy layers to connect Mullvad…")
            self._after_disconnect = self._connect_mullvad_after_entropy
            self._start_worker("disconnect", {})
        else:
            self._mullvad.connect_vpn()

    def _connect_mullvad_after_entropy(self) -> None:
        self._mullvad.restore(self._take_mullvad_restore())
        self._mullvad.connect_vpn()

    def _on_mullvad_busy(self, busy: bool) -> None:
        self._sync_reconnect()
        if self._mode != "mullvad":
            return
        if busy:
            self._spinner.start()
        else:
            self._spinner.stop()

    # Seconds before each automatic attempt; the last one repeats.
    _MULLVAD_RETRY = (1, 3, 5, 10, 20, 30)

    def _follow_mullvad_error(self, st) -> None:
        """Mullvad stopped on an error although the user wants it connected:
        its error state only ends by itself when the network comes back, so ask
        it to connect again.  A plain disconnect (here, in the Mullvad app or
        its CLI) is somebody's wish and is left alone."""
        if st.state == "error" and self._mode == "mullvad" and not self._connected \
                and cfg().get("auto_reconnect", "enabled") \
                and st.error != "auth failed" \
                and not self._mullvad.user_disconnected_recently():
            if not self._mullvad_retry.isActive():
                step = min(self._mullvad_retries, len(self._MULLVAD_RETRY) - 1)
                self._mullvad_retry_left = self._MULLVAD_RETRY[step]
                self._mullvad_retry.start()
            return
        self._mullvad_retry.stop()
        # "disconnecting" is also a step on the way from connecting to error.
        if st.state in ("connected", "disconnected", "unavailable"):
            self._mullvad_retries = 0

    def _mullvad_retry_tick(self) -> None:
        if self._mullvad.status.state != "error" or self._mode != "mullvad" \
                or self._connected:
            self._mullvad_retry.stop()
            return
        self._mullvad_retry_left -= 1
        if self._mullvad_retry_left > 0:
            self._set_status("error", "BLOCKED", _tr(
                "Reconnecting in {seconds}s…", seconds=self._mullvad_retry_left))
            return
        if self._mullvad.busy or self._worker is not None:
            return                      # the next second
        self._mullvad_retries += 1
        # Armed for the next attempt: a failure may not report a new state.
        step = min(self._mullvad_retries, len(self._MULLVAD_RETRY) - 1)
        self._mullvad_retry_left = self._MULLVAD_RETRY[step]
        self._mullvad.connect_vpn()

    def _on_mullvad_status(self, st) -> None:
        if (st.state == "unavailable") != self._mullvad_locked:
            self._sync_mullvad_lock()
        self._follow_mullvad_error(st)
        if st.state == "connected":
            if self._mullvad_since is None:
                self._mullvad_since = time.monotonic()
        else:
            self._mullvad_since = None
        if self._mode != "mullvad":
            # Entropy mode shows whether Mullvad still holds the network.
            key = (st.state, st.locked_down, st.city, st.hostname)
            if key != getattr(self, "_mullvad_bg_key", None):
                self._mullvad_bg_key = key
                self._render_entropy_state()
            return
        self._mullvad_bg_key = None
        where = ", ".join(x for x in (st.city, st.country) if x)
        if st.state == "connected":
            sub = where or _tr("Mullvad VPN")
            state, title, btn = "on", "PROTECTED", _tr("Disconnect")
        elif st.state in ("connecting", "disconnecting"):
            state, title, btn = "connecting", "CONNECTING...", _tr("Disconnect")
            sub = _tr("Mullvad is setting up the tunnel…")
        elif st.state == "error":
            # Not a tunnel to disconnect: the button connects, as it says.
            state, title, btn = "error", "BLOCKED", _tr("Connect")
            sub = st.error or _tr("Mullvad reported an error; traffic is blocked.")
        elif st.state == "unavailable":
            state, title, btn = "off", "DISCONNECTED", _tr("Connect")
            sub = _tr("Mullvad VPN is not available")
        elif st.locked_down:
            state, title, btn = "error", "BLOCKED", _tr("Connect")
            sub = _tr("Lockdown mode: no internet until Mullvad connects")
        else:
            state, title, btn = "off", "DISCONNECTED", _tr("Connect")
            sub = _tr("Mullvad is disconnected")
        if self._connected and not st.tunnel_up and st.state != "error":
            # The Entropy layers are still running from Entropy mode.
            state, title, btn = "on", "PROTECTED", _tr("Connect")
            sub = _tr("The Entropy layers are still on ({layers}). Connect "
                      "switches to Mullvad.", layers=_layer_label(self._active_layers))
        # The log's last line is what the folded Activity bar shows: say when
        # Mullvad actually connects, drops or blocks, not only "Connecting…".
        key = (st.state, st.locked_down, where, st.ip)
        if key != getattr(self, "_mullvad_logged", None):
            prev = getattr(self, "_mullvad_logged", None)
            self._mullvad_logged = key
            was = prev[0] if prev else None
            if st.state == "connected":
                self._append_log(f"[OK] Mullvad connected: {where or '?'}"
                                 + (f" ({st.ip})" if st.ip else ""))
                if prev is not None and (was != "connected" or prev[2] != where):
                    self._notify(_tr("Connected"), _tr("Mullvad · {location}",
                                                       location=where or "?"))
            elif st.state == "error":
                self._append_log(f"[ERR] Mullvad: {st.error or 'error, traffic blocked'}")
                # A first failure is retried a second later; speak up only when
                # that did not help (or nothing retries).
                if self._mullvad_retries == 1 or not self._mullvad_retry.isActive():
                    self._notify(_tr("Mullvad error"),
                                 st.error or _tr("Traffic is blocked."), 6000)
                    self._problem.show_problem(
                        "mullvad", _tr("Mullvad cannot connect"),
                        _tr("Your traffic is blocked until it connects, so nothing "
                            "leaks. Mullvad says: {reason}",
                            reason=st.error or "?"),
                        [(_tr("Try again"), lambda: self._mullvad.run_job(mullvad.reconnect), True),
                         (_tr("Disconnect"), self._mullvad.disconnect_vpn, False),
                         (_tr("Mullvad settings"), lambda: self._open_settings("connection"), False)])
            elif st.state == "disconnected" and prev is not None:
                self._append_log("[MULLVAD] Disconnected — lockdown mode is blocking traffic."
                                 if st.locked_down else "[MULLVAD] Disconnected.")
                if was in ("connected", "connecting", "error") \
                        and not self._mullvad.user_disconnected_recently():
                    self._notify(_tr("Mullvad disconnected"),
                                 _tr("Lockdown mode is blocking all traffic.")
                                 if st.locked_down else
                                 _tr("Your traffic is no longer protected."), 6000)
        self._connect_btn.setChecked(st.tunnel_up)
        self._connect_btn.setText(btn)
        self._connect_btn.setEnabled(st.state != "unavailable")
        if (state, title, sub) != getattr(self, "_mullvad_shown", None):
            self._mullvad_shown = (state, title, sub)
            self._set_glow(state)
            self._uptime_since = (self._mullvad_since if st.state == "connected"
                                  else self._entropy_since if state == "on" else None)
            self._set_status(state, title, sub)
        self._tray_refresh()
        if st.state == "connected":
            s = self._mullvad.settings
            self._set_facts(
                ([st.hostname] if st.hostname else [])
                + [name for name, on in ((_tr("Multihop"), s.multihop),
                                         ("DAITA", s.daita),
                                         (_tr("Quantum-resistant"), s.quantum),
                                         (_tr("Lockdown"), s.lockdown)) if on],
                ip=st.ip)

    def _build_cards(self) -> QWidget:
        panel = GlassPanel()
        col = QVBoxLayout(panel)
        col.setContentsMargins(10, 12, 10, 8)
        col.setSpacing(0)

        hdr = QHBoxLayout()
        hdr.setContentsMargins(8, 0, 8, 6)
        title = QLabel(_tr("PRIVACY LAYERS"))
        title.setObjectName("sectionTitle")
        hint = QLabel(_tr("Choose layers, then connect"))
        hint.setObjectName("sectionHint")
        hdr.addWidget(title)
        hdr.addStretch()
        hdr.addWidget(hint)
        col.addLayout(hdr)

        self._card_tor   = LayerRow("tor")
        self._card_dns   = LayerRow("dnscrypt")
        self._card_i2p   = LayerRow("i2p")
        self._card_onion = LayerRow("onion_server", checked=False)
        cards = (self._card_tor, self._card_dns, self._card_i2p, self._card_onion)
        for i, card in enumerate(cards):
            if i:
                div = QFrame()
                div.setObjectName("layerDivider")
                div.setFixedHeight(1)
                wrap = QHBoxLayout()
                wrap.setContentsMargins(58, 0, 8, 0)
                wrap.addWidget(div)
                col.addLayout(wrap)
            card.settings_clicked.connect(self._open_settings_tab)
            col.addWidget(card)
        self._card_tor.toggled.connect(self._on_tor_toggled)
        self._card_onion.toggled.connect(self._on_onion_toggled)
        for card in cards:
            card.toggled.connect(self._on_layer_toggled)
        return panel

    def _build_connect_row(self) -> QWidget:
        self._connect_btn = _ConnectButton(_tr("Connect"))
        self._connect_btn.setObjectName("connectBtn")
        self._connect_btn.setCheckable(True)
        self._connect_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._connect_btn.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._connect_btn.clicked.connect(self._on_connect_clicked)
        self._spinner = self._connect_btn.spinner
        # Beside Disconnect, only while there is a connection to renew.
        self._reconnect_btn = QPushButton(" " + _tr("Reconnect"))
        self._reconnect_btn.setObjectName("reconnectBtn")
        self._reconnect_btn.setProperty("icon_name", "rotate-cw")
        self._reconnect_btn.setIconSize(icons.qsize(16))
        self._reconnect_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._reconnect_btn.clicked.connect(self._reconnect_now)
        self._reconnect_btn.setVisible(False)
        row = QWidget()
        lay = QHBoxLayout(row)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        lay.addWidget(self._connect_btn, 1)
        lay.addWidget(self._reconnect_btn)
        return row

    def _sync_reconnect(self) -> None:
        """Show Reconnect while the button beside it means "disconnect"."""
        b = self._reconnect_btn
        idle = self._worker is None and self._reconnect_layers is None
        b.setEnabled(idle and not self._mode_switching and not self._mullvad.busy)
        if idle:
            b.setVisible(self._connect_btn.isChecked()
                         and (self._connected or self._mullvad.status.tunnel_up))

    def _reconnect_now(self) -> None:
        """Drop the connection and make it again, whichever mode it is: another
        Mullvad server of the chosen location, or the same Entropy layers."""
        if self._worker is not None or self._mode_switching or self._mullvad.busy:
            return
        if self._connected:
            self._append_log("[>] Reconnecting…")
            self._reconnect_entropy()
        elif self._mullvad.status.tunnel_up:
            self._append_log("[MULLVAD] Reconnecting…")
            self._mullvad.run_job(mullvad.reconnect, lambda _r: self._mullvad.refresh())
        else:
            self._tray_connect()        # nothing (or an error) to renew: connect

    def _tool_button(self, text: str, tip: str, slot, icon: str,
                     enabled: bool = False) -> QPushButton:
        b = QPushButton("  " + text)
        b.setProperty("icon_name", icon)
        b.setIconSize(icons.qsize(17))
        b.setObjectName("toolBtn")
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        b.setEnabled(enabled)
        b.setToolTip(tip)
        b.clicked.connect(slot)
        b.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        return b

    def _build_browser_row(self) -> QWidget:
        panel = GlassPanel()
        grid = QGridLayout(panel)
        grid.setContentsMargins(12, 12, 12, 12)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(8)

        self._tor_browser_btn = self._tool_button(
            _tr("Tor Browser"),
            _tr("A fresh browser that can only reach the internet through Tor —\n"
            "works without connecting, and has no network if Tor stops.\n"
            "Firefox, LibreWolf, Chromium, Brave."), self._on_open_tor_browser,
            "brand-torbrowser", enabled=True)
        self._i2p_browser_btn = self._tool_button(
            _tr("I2P Browser"),
            _tr("Isolated browser profile routed through I2P.\n"
            "Supports Firefox, Chromium, Brave."), self._on_open_i2p_browser, "globe")
        self._proxy_terminal_btn = self._tool_button(
            _tr("Terminal"),
            _tr("A terminal in which every command reaches the internet only\n"
            "through Tor (curl, git, ssh, …). .onion addresses work.\n"
            "Works without connecting."),
            self._on_open_proxy_terminal, "square-terminal", enabled=True)
        self._ip_check_btn = self._tool_button(
            _tr("IP Check"), _tr("Show your public IP as seen through Tor (needs curl)."),
            self._on_ip_check, "map-pin")
        self._new_circuit_btn = self._tool_button(
            _tr("New Circuit"),
            _tr("Request a new Tor identity (SIGNAL NEWNYM): new exit node,\n"
            "fresh stream isolation."), self._on_new_circuit, "refresh-cw")
        self._leak_test_btn = self._tool_button(
            _tr("Leak Test"),
            _tr("Run DNS, IPv6, WebRTC/UDP, timezone and hostname leak tests."),
            self._on_leak_test, "shield-check")

        self._run_app_btn = self._tool_button(
            _tr("Run an app…"),
            _tr("Pick an installed app. It runs with no network of its own:\n"
            "everything goes through Tor, on a circuit of its own, or nowhere."),
            self._on_run_app, "waypoints", enabled=True)
        self._tool_btns = (self._tor_browser_btn, self._i2p_browser_btn,
                           self._proxy_terminal_btn, self._ip_check_btn,
                           self._new_circuit_btn, self._leak_test_btn,
                           self._run_app_btn)
        for i, b in enumerate((self._tor_browser_btn, self._proxy_terminal_btn,
                               self._run_app_btn)):
            grid.addWidget(b, 0, i)
        for b in (self._ip_check_btn, self._new_circuit_btn,
                  self._leak_test_btn, self._i2p_browser_btn):
            b.setObjectName("chipBtn")
            b.setIconSize(icons.qsize(15))
            self._conn_tools_layout.addWidget(b)
        return panel

    def _build_log(self) -> QWidget:
        panel = GlassPanel()
        self._log_panel = panel
        col = QVBoxLayout(panel)
        col.setContentsMargins(16, 10, 10, 12)
        col.setSpacing(6)

        hdr = QHBoxLayout()
        hdr.setSpacing(8)
        lbl = QLabel(_tr("ACTIVITY"))
        lbl.setObjectName("sectionTitle")
        self._log_count = QLabel("0")
        self._log_count.setObjectName("countBadge")
        # Colour of the last line's kind (error, warning, success), shown
        # while the log is folded.
        self._log_dot = QLabel()
        self._log_dot.setObjectName("logDot")
        self._log_dot.setFixedSize(8, 8)
        self._log_dot.hide()
        self._log_preview = QLabel("")
        self._log_preview.setObjectName("logPreview")
        self._log_preview.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._log_preview.hide()

        exp_btn = QPushButton(" " + _tr("Export"))
        exp_btn.setIconSize(icons.qsize(14))
        self._log_export = exp_btn
        exp_btn.setObjectName("ghostBtn")
        exp_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        exp_btn.setToolTip(_tr("Save the activity log to a file in your home folder."))
        exp_btn.clicked.connect(self._export_log)

        self._log_errors_only = QPushButton(_tr("Problems only"))
        self._log_errors_only.setObjectName("ghostBtn")
        self._log_errors_only.setCheckable(True)
        self._log_errors_only.setCursor(Qt.CursorShape.PointingHandCursor)
        self._log_errors_only.setToolTip(_tr("Show only errors and warnings."))
        self._log_errors_only.toggled.connect(lambda _on: self._rerender_log())

        self._log_toggle = QPushButton(" " + _tr("Hide"))
        self._log_toggle.setIconSize(icons.qsize(14))
        self._log_toggle.setObjectName("ghostBtn")
        self._log_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self._log_toggle.clicked.connect(self._toggle_log)

        hdr.addWidget(lbl)
        hdr.addWidget(self._log_count)
        hdr.addSpacing(2)
        hdr.addWidget(self._log_dot, 0, Qt.AlignmentFlag.AlignVCenter)
        hdr.addWidget(self._log_preview, stretch=1)
        hdr.addStretch()
        hdr.addWidget(self._log_errors_only)
        hdr.addWidget(exp_btn)
        hdr.addWidget(self._log_toggle)

        self._log_widget = QTextEdit()
        self._log_widget.setObjectName("log")
        self._log_widget.setReadOnly(True)
        self._log_widget.setMinimumHeight(80)
        self._log_lines = 0
        self._log_last = ""
        self._log_entries: list[tuple[str, str]] = []

        col.addLayout(hdr)
        col.addWidget(self._log_widget, stretch=1)
        return panel

    def _refresh_icons(self) -> None:
        """(Re)tint every icon for the current theme."""
        c = theme()
        self._title_bar.refresh_icons()
        for b in self._tool_btns:
            b.setIcon(icons.icon(b.property("icon_name"), c["text"], disabled=c["text_dim"]))
        self._reconnect_btn.setIcon(icons.icon("rotate-cw", c["text"], disabled=c["text_dim"]))
        self._log_export.setIcon(icons.icon("download", c["text_muted"]))
        if hasattr(self, "_profile_btn"):
            self._profile_btn.setIcon(icons.icon("layers", c["text_muted"]))
        open_ = not self._log_widget.isHidden()
        self._log_toggle.setIcon(icons.icon(
            "chevron-down" if open_ else "chevron-right", c["text_muted"]))

    def _entropy_height(self, fresh: bool = False) -> int:
        """Height the content needs in the Entropy layout, whichever mode is
        on screen: the Mullvad mode reuses it, so the window never changes
        size between modes.

        Measured once (by briefly laying the Entropy panels out; no event loop
        runs in between, so nothing is painted) and then reused: right after a
        mode switch the status card still holds the other mode's text, which
        made the measurement too tall.  *fresh* re-measures, for when the
        Entropy layout itself changes (the connection tools appear)."""
        cached = getattr(self, "_entropy_h_cache", None)
        if cached and not fresh:
            return cached
        h = self._measure_entropy_height()
        if getattr(self, "_fitted_once", False):     # sizes are final once shown
            self._entropy_h_cache = h
        return h

    def _measure_entropy_height(self) -> int:
        mullvad = getattr(self, "_mullvad", None)       # not built yet on the first call
        if mullvad is None or mullvad.isHidden():
            return self._glow_frame.sizeHint().height()
        mullvad.setVisible(False)
        self._cards_panel.setVisible(True)
        self._browser_panel.setVisible(True)
        try:
            return self._glow_frame.sizeHint().height()
        finally:
            self._cards_panel.setVisible(False)
            self._browser_panel.setVisible(False)
            mullvad.setVisible(True)

    def _fit_height(self, fresh: bool = False) -> None:
        """Size the window to the Entropy layout (the log folded), within the screen."""
        scr = QGuiApplication.primaryScreen()
        top = scr.availableGeometry().height() - 40 if scr else 900
        want = self._entropy_height(fresh)
        self.resize(self.width(), max(self.minimumHeight(), min(want, top)))

    def showEvent(self, e) -> None:
        super().showEvent(e)
        # Fonts and the stylesheet are final only once the window is shown;
        # sizes measured during construction come out too tall.  Only on the
        # first show: a restore from the tray keeps the height the user chose.
        if not getattr(self, "_fitted_once", False):
            self._fitted_once = True
            self._refit(fresh=True)

    def _refit(self, fresh: bool = False) -> None:
        """Re-fit the height after panels appear or disappear (mode switch,
        connection tools), once the layout has settled.  Leaves the window
        alone while the log is open: then the user chose a taller window."""
        log = getattr(self, "_log_widget", None)
        if log is not None and log.isHidden():
            QTimer.singleShot(0, lambda: self._fit_height(fresh))

    def _apply_stretch(self) -> None:
        """Give the window's spare height to the open log, else to the Mullvad
        location list, else to the empty space at the bottom."""
        log_open = not self._log_widget.isHidden()
        mullvad = self._mode == "mullvad" and not log_open
        c = self._content
        c.setStretch(c.indexOf(self._log_panel), 1 if log_open else 0)
        c.setStretch(c.indexOf(self._mullvad), 1 if mullvad else 0)
        c.setStretch(c.count() - 1, 0 if (log_open or mullvad) else 1)

    def _toggle_log(self) -> None:
        show = self._log_widget.isHidden()
        if self.isVisible():
            # Opening the log grows the window instead of squeezing it in.
            scr = QGuiApplication.primaryScreen()
            top = scr.availableGeometry().height() - 40 if scr else 900
            delta = 240 if show else -240
            self.resize(self.width(), max(self.minimumHeight(),
                                          min(top, self.height() + delta)))
        self._log_widget.setVisible(show)
        self._log_preview.setVisible(not show)
        self._log_errors_only.setVisible(show)
        self._update_log_dot()
        self._log_toggle.setText(" " + _tr("Hide") if show else " " + _tr("Show"))
        self._refresh_icons()
        self._apply_stretch()
        self._update_log_preview()

    def _update_log_preview(self) -> None:
        fm = self._log_preview.fontMetrics()
        w = max(40, self._log_preview.width())
        self._log_preview.setText(
            fm.elidedText(self._log_last, Qt.TextElideMode.ElideRight, w))

    # ── settings ──────────────────────────────────────────────

    def _open_settings(self, page: str = "") -> None:
        self._settings.open(page)

    def _open_settings_tab(self, tag: str) -> None:
        self._open_settings({"onion_server": "onion"}.get(tag, tag))

    def _on_tor_toggled(self, _tag: str, checked: bool) -> None:
        if not checked and self._card_onion.is_checked:
            self._card_onion._toggle.setChecked(False, silent=True)

    def _on_onion_toggled(self, _tag: str, checked: bool) -> None:
        if checked and not self._card_tor.is_checked:
            self._card_tor._toggle.setChecked(True, silent=True)

    def _on_layer_toggled(self, _tag: str, _checked: bool) -> None:
        """Called whenever any service card is toggled. Triggers reconnect if connected."""
        if not self._connected or self._worker is not None:
            return
        self._layer_change_timer.start()  # debounce: wait 400ms before acting

    def _apply_layer_change(self) -> None:
        """Reconnect with the current card selection after a layer toggle while connected."""
        if not self._connected or self._worker is not None:
            return
        layers = {
            "use_tor":          self._card_tor.is_checked,
            "use_dnscrypt":     self._card_dns.is_checked,
            "use_i2p":          self._card_i2p.is_checked,
            "use_onion_server": self._card_onion.is_checked,
        }
        new_active = sorted(k.replace("use_", "") for k, v in layers.items() if v)
        if new_active == sorted(self._active_layers):
            return  # no actual change (e.g. dependency auto-toggle)
        if not any(layers.values()):
            self._append_log("[>] All layers disabled — disconnecting…")
            self._start_worker("disconnect", {})
            return
        self._reconnect_layers = layers
        added   = [l for l in new_active if l not in self._active_layers]
        removed = [l for l in self._active_layers if l not in new_active]
        parts   = []
        if added:   parts.append("+" + ", ".join(l.upper() for l in added))
        if removed: parts.append("−" + ", ".join(l.upper() for l in removed))
        self._append_log(f"[>] Layer change ({', '.join(parts)}) — reconnecting…")
        self._start_worker("disconnect", {})

    # ── status ────────────────────────────────────────────────

    def _set_status(self, state: str, title: str, sub: str) -> None:
        self._status_ring.set_state(state)
        self._hero.set_state(state)
        self._update_places()
        if state == "on":
            if self._uptime_since is None:
                self._uptime_since = time.monotonic()
            self._uptime_timer.start(1000)
        else:
            self._uptime_since = None
            self._uptime_timer.stop()
            self._set_facts([])
        self._update_uptime()
        if hasattr(self, "_conn_tools"):
            # Only for the Entropy layers' own connection: "Protected" in
            # Entropy mode can also mean Mullvad is still on.
            tools = state == "on" and self._mode == "entropy" and self._connected
            if tools == self._conn_tools.isHidden():
                self._conn_tools.setVisible(tools)
                self._refit(fresh=True)
            self._i2p_browser_btn.setVisible("i2p" in self._active_layers)
        # Titles arrive as English capitals ('CONNECTING...'); the catalogue
        # holds the title-cased form, so every language gets its own casing.
        self._status_lbl.setText(_tr(_title_case(title)))
        self._status_lbl.setProperty("state", state)
        self._status_lbl.style().unpolish(self._status_lbl)
        self._status_lbl.style().polish(self._status_lbl)
        self._status_sub.setText(sub)

    def _set_facts(self, items: list[str], ip: str = "") -> None:
        """The quiet lines under the place: the exit IP, then the server and
        the protections in force."""
        text = "  ·  ".join(items)
        self._facts_lbl.set_full(text)
        self._facts_lbl.setToolTip(text)
        self._facts_lbl.setVisible(bool(text))
        if ip != self._ip_btn.property("ip"):
            self._ip_btn.setProperty("ip", ip)
            self._show_ip()
        self._ip_btn.setVisible(bool(ip))

    def _show_ip(self) -> None:
        self._ip_btn.setText((self._ip_btn.property("ip") or "") + " ")
        self._ip_btn.setIcon(icons.icon("copy", theme()["text_muted"]))

    def _copy_ip(self) -> None:
        ip = self._ip_btn.property("ip")
        if ip:
            QGuiApplication.clipboard().setText(ip)
            self._ip_btn.setText(_tr("Copied") + " ")
            self._ip_btn.setIcon(icons.icon("check", QColor(*theme()["status_ok"]).name()))
            QTimer.singleShot(1400, self._show_ip)

    def _update_uptime(self) -> None:
        on = self._uptime_since is not None
        self._uptime_lbl.setVisible(on)
        for lbl in self._speed_lbls:
            lbl.setVisible(on)
        if not on:
            return
        secs = int(time.monotonic() - self._uptime_since)
        h, m, sec = secs // 3600, secs // 60 % 60, secs % 60
        self._uptime_lbl.setText(f"{h}:{m:02d}:{sec:02d}" if h else f"{m:02d}:{sec:02d}")
        for lbl, arrow, rate in zip(self._speed_lbls, "↓↑", self._rates):
            lbl.setText(f"{arrow} {NetSpeedGraph._fmt(rate)}")

    # ── connect / disconnect ───────────────────────────────────

    def _on_connect_clicked(self) -> None:
        if self._mode == "mullvad":
            self._mullvad_toggle()
            return
        if self._connected:
            self._start_worker("disconnect", {})
        else:
            layers = {
                "use_tor":          self._card_tor.is_checked,
                "use_dnscrypt":     self._card_dns.is_checked,
                "use_i2p":          self._card_i2p.is_checked,
                "use_onion_server": self._card_onion.is_checked,
            }
            if not any(layers.values()):
                self._append_log("[!] Select at least one privacy layer.")
                self._connect_btn.setChecked(False)
                return
            self._active_layers = [
                k.replace("use_", "") for k, v in layers.items() if v
            ]
            self._release_mullvad_then(lambda: self._start_worker("connect", layers))

    def _start_worker(self, action: str, layers: dict) -> None:
        self._settings.set_reconnect(False)      # connecting reads every setting
        self._connect_btn.setEnabled(False)
        self._connect_btn.setText(
            _tr("Connecting…") if action == "connect" else _tr("Disconnecting…"))
        self._spinner.start()
        self._set_cards_enabled(False)
        self._set_glow("connecting")
        if action == "connect":
            self._set_status("connecting", "CONNECTING...",
                             _tr("Routing through selected layers…"))
            for card in self._active_cards():
                card.set_status("connecting")

        runner = self._runner_proc if action == "disconnect" else None
        self._worker = _Worker(action, layers, runner)
        self._worker.log.connect(self._append_log)
        self._worker.done.connect(self._on_worker_done)
        self._worker.start()
        self._sync_reconnect()
        if action == "connect":
            self._tray_send("connecting")

    def _on_worker_done(self, success: bool, info: str) -> None:
        self._spinner.stop()
        self._connect_btn.setEnabled(True)
        self._set_cards_enabled(True)
        w, self._worker = self._worker, None
        QTimer.singleShot(0, self._sync_reconnect)      # after what follows

        # Capture runner reference BEFORE deleteLater
        if success and info == "connect" and w is not None:
            self._runner_proc = getattr(w, "new_runner", None)
        elif info in ("disconnect",) or not success:
            if info == "disconnect" or not success:
                # A failed connect still leaves an open daemon session (the
                # daemon keeps it alive so the rollback can finish).  Close it
                # explicitly instead of dropping the last reference and relying
                # on the garbage collector to release root-held state.
                stale = self._runner_proc or (
                    getattr(w, "new_runner", None) if w is not None else None)
                if stale is not None:
                    try:
                        stale.close()
                    except Exception:
                        pass
                self._runner_proc = None

        if w is not None:
            w.wait()        # finished_ is sent from inside run(): let it return
            w.deleteLater()

        if self._quitting:
            self._do_quit()
            return

        if success and info == "connect":
            self._connected = True
            self._connect_btn.setChecked(True)
            self._connect_btn.setText(_tr("Disconnect"))
            self._set_glow("on")
            self._runner_dead = False
            self._entropy_since = time.monotonic()
            self._uptime_since = self._entropy_since
            layers_str = _layer_label(self._active_layers)
            self._set_status("on", "PROTECTED", layers_str)
            self._set_facts([_tr("Kill switch")] if cfg().get("kill_switch") else [])
            for card in self._active_cards():
                card.set_status("active")
            tor_on = "tor" in self._active_layers
            self._i2p_browser_btn.setEnabled("i2p" in self._active_layers)
            self._ip_check_btn.setEnabled(tor_on)
            self._new_circuit_btn.setEnabled(tor_on)
            self._leak_test_btn.setEnabled(True)
            self._tray_refresh()
            layers_label = "  ·  ".join(l.upper() for l in self._active_layers)
            self._notify(_tr("Connected"), layers_label)
            self._connect_time    = datetime.datetime.now()
            self._reconnect_attempts = 0
            if tor_on and not self._update_checked:
                self._update_checked = True
                QTimer.singleShot(5000, self._run_update_check)
            self._exit_country    = ""
            self._circuit_count   = 0
            if cfg().get("kill_switch"):
                self._health_timer.start()
            self._status_timer.start()
            if tor_on:
                self._circuit_timer.start()
                QTimer.singleShot(3000, self._refresh_circuit_info)
                renewal = cfg().get("circuit_renewal_minutes")
                if renewal > 0:
                    self._auto_circuit_timer.setInterval(renewal * 60_000)
                    self._auto_circuit_timer.start()

        elif success and info == "disconnect":
            self._connected = False
            self._health_timer.stop()
            self._status_timer.stop()
            self._circuit_timer.stop()
            self._auto_circuit_timer.stop()
            self._connect_time  = None
            self._exit_country  = ""
            self._circuit_count = 0

            # Layer-change reconnect: skip the "disconnected" UI and go straight
            # back to connecting with the new layer set.
            if self._reconnect_layers is not None:
                layers = self._reconnect_layers
                self._reconnect_layers = None
                self._active_layers = [
                    k.replace("use_", "") for k, v in layers.items() if v]
                self._set_glow("connecting")
                self._set_status("connecting", "RECONNECTING…", _tr("Applying layer changes…"))
                self._connect_btn.setText(_tr("Connecting…"))
                self._connect_btn.setChecked(True)
                QTimer.singleShot(200, lambda: self._start_worker("connect", layers))
                return

            self._active_layers = []
            self._entropy_since = None
            for card in (self._card_tor, self._card_dns,
                         self._card_i2p, self._card_onion):
                card.set_status("")
            after, self._after_disconnect = self._after_disconnect, None
            if self._mode == "mullvad":
                self._mullvad_shown = None
                self._on_mullvad_status(self._mullvad.status)
            else:
                self._render_entropy_state()
            self._i2p_browser_btn.setEnabled(False)
            self._ip_check_btn.setEnabled(False)
            self._new_circuit_btn.setEnabled(False)
            self._leak_test_btn.setEnabled(False)
            self._tray_refresh()
            if after is not None:
                after()

        else:
            self._connected = False
            self._active_layers = []
            self._connect_btn.setChecked(False)
            self._connect_btn.setText(_tr("Connect"))
            self._set_glow("error")
            short = info[:70] if len(info) > 70 else info
            self._set_status("error", "ERROR", short)
            self._show_connect_problem(info)
            for card in (self._card_tor, self._card_dns,
                         self._card_i2p, self._card_onion):
                card.set_status("error" if card.is_checked else "")
            self._i2p_browser_btn.setEnabled(False)
            self._ip_check_btn.setEnabled(False)
            self._new_circuit_btn.setEnabled(False)
            self._leak_test_btn.setEnabled(False)
            self._health_timer.stop()
            self._status_timer.stop()
            self._circuit_timer.stop()
            self._auto_circuit_timer.stop()
            self._connect_time   = None
            self._exit_country   = ""
            self._circuit_count  = 0
            self._tray_send("disconnected")
            self._append_log(info if info.startswith("[ERR]") else f"[ERR] {info}")

    # ── kill switch ───────────────────────────────────────────

    def _check_service_health(self) -> None:
        if not self._connected or self._worker is not None:
            return
        if self._health_worker and self._health_worker.isRunning():
            return

        runner_alive = (
            self._runner_proc is not None and self._runner_proc.poll() is None
        )
        self._health_worker = _HealthCheckWorker(
            list(self._active_layers), runner_alive
        )
        self._health_worker.dropped.connect(self._on_health_dropped)
        self._health_worker.start()

    def _on_health_dropped(self, service: str, detail: str) -> None:
        self._health_timer.stop()
        if service == "__runner__":
            self._append_log(
                "[!] KILL SWITCH: Privileged runner exited unexpectedly. "
                "Firewall rules may still be active — reconnect or reboot to clear.")
            self._runner_proc = None
            self._connected = False
            self._active_layers = []
            self._connect_btn.setChecked(False)
            self._connect_btn.setText(_tr("Connect"))
            self._set_glow("error")
            self._set_status("error", "ERROR", _tr("Runner died — reconnect to restore"))
            for card in (self._card_tor, self._card_dns,
                         self._card_i2p, self._card_onion):
                card.set_status("")
            self._i2p_browser_btn.setEnabled(False)
            self._ip_check_btn.setEnabled(False)
            self._new_circuit_btn.setEnabled(False)
            self._leak_test_btn.setEnabled(False)
            self._status_timer.stop()
            self._circuit_timer.stop()
            self._auto_circuit_timer.stop()
            # The runner died with its firewall rules possibly still in place.
            self._runner_dead = True
            self._tray_send("blocked")
        else:
            self._append_log(
                f"[!] KILL SWITCH: {service} dropped — emergency disconnect triggered.")
            if detail:
                for ln in detail.splitlines()[-5:]:
                    if ln.strip():
                        self._append_log(f"[!] {ln.strip()}")
            self._notify(_tr("Kill Switch"),
                         _tr("{service} dropped — emergency disconnect", service=service), 5000)
            self._start_worker("disconnect", {})
            self._maybe_schedule_reconnect()

    def _maybe_schedule_reconnect(self) -> None:
        """Schedule auto-reconnect if the feature is enabled."""
        ar = cfg().get("auto_reconnect")
        if not ar.get("enabled", True):
            return
        max_attempts = ar.get("max_attempts", 3)
        if self._reconnect_attempts >= max_attempts:
            self._append_log(
                f"[!] Auto-reconnect: max attempts ({max_attempts}) reached. "
                "Reconnect manually.")
            return
        delay = ar.get("delay_seconds", 15)
        self._reconnect_countdown = delay
        self._reconnect_attempts += 1
        self._append_log(
            f"[>] Auto-reconnect in {delay}s "
            f"(attempt {self._reconnect_attempts}/{max_attempts})…")
        self._reconnect_timer.start()

    def _reconnect_tick(self) -> None:
        self._reconnect_countdown -= 1
        if self._reconnect_countdown <= 0:
            # If disconnect worker is still running, wait a couple more seconds
            # before attempting reconnect so we start from a clean state.
            if self._worker is not None:
                self._reconnect_countdown = 2
                return
            self._reconnect_timer.stop()
            if not self._connected:
                self._append_log("[>] Auto-reconnect: connecting…")
                self._auto_connect()
        else:
            self._set_status(
                "connecting",
                "AUTO-RECONNECT",
                _tr("Reconnecting in {seconds}s…", seconds=self._reconnect_countdown),
            )

    # ── auto-connect ──────────────────────────────────────────

    def _auto_connect(self) -> None:
        if self._mullvad_locked and cfg().get("mode") == "mullvad":
            self._show_mullvad_missing()        # not Tor in its place
            return
        if self._mode == "mullvad":
            self._append_log("[>] Auto-connecting Mullvad…")
            self._mullvad.connect_vpn()
            return
        if self._connected or self._worker is not None:
            return
        layers = {
            "use_tor":          self._card_tor.is_checked,
            "use_dnscrypt":     self._card_dns.is_checked,
            "use_i2p":          self._card_i2p.is_checked,
            "use_onion_server": self._card_onion.is_checked,
        }
        if not any(layers.values()):
            return
        self._active_layers = [k.replace("use_", "") for k, v in layers.items() if v]
        self._append_log("[>] Auto-connecting…")
        self._start_worker("connect", layers)

    # ── IP check ──────────────────────────────────────────────

    def _on_ip_check(self) -> None:
        if self._ip_worker and self._ip_worker.isRunning():
            return
        self._ip_check_btn.setEnabled(False)
        self._append_log("[IP CHECK] Checking via Tor… (up to 12 s)")
        self._ip_worker = _IpCheckWorker(cfg_port("tor", "socks_port"))
        self._ip_worker.result.connect(self._on_ip_result)
        self._ip_worker.start()

    def _on_ip_result(self, msg: str) -> None:
        self._append_log(msg)
        if self._connected and "tor" in self._active_layers:
            self._ip_check_btn.setEnabled(True)

    # ── richer status ─────────────────────────────────────────

    def _refresh_status_sub(self) -> None:
        """Update status subtitle with exit country and circuit count."""
        if not self._connected or not self._connect_time:
            return
        parts = [_layer_label(self._active_layers)]

        info_parts = []
        if "tor" in self._active_layers:
            if self._exit_country:
                info_parts.append(_tr("Exit {country}", country=self._exit_country))
            if self._circuit_count:
                info_parts.append(_tr("Circuits: {count}", count=self._circuit_count))
        if info_parts:
            parts.extend(info_parts)

        self._status_sub.setText("  ·  ".join(parts))

    def _refresh_circuit_info(self) -> None:
        # Skip if any worker is active — avoids stdout race during connect/disconnect.
        # Also skip if new_circuit is in progress: both workers read the same stdout
        # pipe and interleaved reads would corrupt both responses.
        if not self._connected or not self._runner_proc or self._worker is not None:
            return
        if self._circuit_worker and self._circuit_worker.isRunning():
            return
        if self._nc_worker and self._nc_worker.isRunning():
            return
        self._circuit_worker = _CircuitInfoWorker(self._runner_proc)
        self._circuit_worker.result.connect(self._on_circuit_info)
        self._circuit_worker.start()

    def _on_circuit_info(self, info: dict) -> None:
        if not info:
            return
        self._circuit_count = info.get("circuit_count", 0)
        cc = info.get("exit_country", "")
        if cc and cc != self._exit_country:
            self._exit_country = cc
            self._update_places()
            if self._connected:
                self._append_log(f"[TOR] Exit country: {cc}")
        self._refresh_status_sub()

    # ── panic ─────────────────────────────────────────────────

    def _on_panic(self) -> None:
        if self._mode == "mullvad":
            self._append_log("[PANIC] Disconnecting Mullvad…")
            self._mullvad.disconnect_vpn()
            return
        if self._panic_worker and self._panic_worker.isRunning():
            return
        self._append_log("[PANIC] Emergency disconnect triggered!")
        self._set_glow("error")
        self._set_status("error", "PANIC", _tr("Emergency disconnect…"))
        self._panic_worker = _PanicWorker(self._runner_proc)
        self._panic_worker.done.connect(self._on_panic_done)
        self._panic_worker.start()

    def _on_panic_done(self, msg: str) -> None:
        for line in msg.splitlines():
            if line.strip():
                self._append_log(line)
        # Stop any running workers / UI elements
        self._spinner.stop()
        self._set_cards_enabled(True)
        if self._worker is not None:
            try:
                self._worker.terminate()
            except Exception:
                pass
            self._worker = None
        # Reset all state
        self._connected      = False
        self._active_layers  = []
        self._runner_proc    = None
        self._connect_time   = None
        self._exit_country   = ""
        self._circuit_count  = 0
        self._connect_btn.setChecked(False)
        self._connect_btn.setText(_tr("Connect"))
        self._connect_btn.setEnabled(True)
        self._set_glow("off")
        self._set_status("off", "DISCONNECTED", _tr("Select layers and connect"))
        for card in (self._card_tor, self._card_dns,
                     self._card_i2p, self._card_onion):
            card.set_status("")
        self._i2p_browser_btn.setEnabled(False)
        self._ip_check_btn.setEnabled(False)
        self._new_circuit_btn.setEnabled(False)
        self._leak_test_btn.setEnabled(False)
        self._health_timer.stop()
        self._status_timer.stop()
        self._circuit_timer.stop()
        self._auto_circuit_timer.stop()
        self._reconnect_timer.stop()
        self._tray_send("disconnected")
        self._append_log("[PANIC] Emergency cleanup complete.")

    # ── leak test ─────────────────────────────────────────────

    def _on_leak_test(self) -> None:
        if self._leak_worker and self._leak_worker.isRunning():
            return
        self._leak_test_btn.setEnabled(False)
        self._append_log("[LEAK TEST] Starting tests…")
        socks = cfg_port("tor", "socks_port") if "tor" in self._active_layers else 9050
        dns   = cfg_port("tor", "dns_port")   if "tor" in self._active_layers else 5300
        self._leak_worker = _LeakTestWorker(socks, dns)
        self._leak_worker.progress.connect(self._append_log)
        self._leak_worker.done.connect(self._on_leak_done)
        self._leak_worker.start()

    def _on_mullvad_leak_test(self) -> None:
        if self._leak_worker and self._leak_worker.isRunning():
            return
        from core.mullvad_leak import MullvadLeakTester
        st = self._mullvad.settings
        tester = MullvadLeakTester(custom_dns=st.custom_dns, tunnel_ipv6=st.ipv6)
        self._append_log("[LEAK TEST] Starting Mullvad tests…")
        self._leak_worker = _LeakTestWorker(0, 0, tester.tests())
        self._leak_worker.progress.connect(self._append_log)
        self._leak_worker.done.connect(self._on_leak_done)
        self._leak_worker.start()

    def _start_excluded_apps(self) -> None:
        """Mullvad mode: start the apps the user chose to run outside the tunnel.
        Once per Entropy Shield start."""
        if self._mode != "mullvad" or getattr(self, "_excluded_started", False):
            return
        self._excluded_started = True
        from core import mullvad as _mv
        for path in cfg().get("mullvad_autostart_apps") or []:
            def _go(p=path):
                return _mv.launch_excluded_desktop(p)
            self._mullvad.run_job(
                _go, lambda name: self._append_log(
                    f"[MULLVAD] Started {name} outside the tunnel."),
                lambda err, p=path: self._append_log(
                    f"[ERR] Mullvad: could not start {os.path.basename(p)}: {err}"))

    def _on_leak_done(self, results: list) -> None:
        ok, warn, bad = leak_summary(results)
        total = len(results)
        self._append_log(f"[LEAK TEST] ── Results: {ok}/{total} passed"
                         + (f", {warn} warning(s)" if warn else "") + " ──")
        for r in results:
            mark = "✓" if r.passed else ("!" if getattr(r, "warning", False) else "✗")
            self._append_log(f"[LEAK TEST]  {mark}  {r.name}: {r.message}")
            if r.detail:
                self._append_log(f"[LEAK TEST]      {r.detail}")
        if bad:
            self._append_log(f"[LEAK TEST] WARNING: {bad} test(s) failed!")
        else:
            self._append_log("[LEAK TEST] No leaks detected.")
        if self._connected:
            self._leak_test_btn.setEnabled(True)
        if self.isVisible():
            self._leak_card.show_results(results, self._leak_fix_for)
        else:
            self._notify(_tr("Leak test"),
                         _tr("No leaks detected.") if not bad else
                         _tr("{failed} of {total} tests failed. See Activity.",
                             failed=bad, total=total), 5000)

    def _rerun_leak_test(self) -> None:
        if self._mode == "mullvad":
            self._on_mullvad_leak_test()
        elif self._connected:
            self._on_leak_test()

    # ── update check ──────────────────────────────────────────

    def _run_update_check(self) -> None:
        if not cfg().get("update_check"):
            return
        if not (self._connected and "tor" in self._active_layers):
            return
        if self._update_worker and self._update_worker.isRunning():
            return
        self._update_worker = _UpdateCheckWorker(cfg_port("tor", "socks_port"))
        self._update_worker.result.connect(self._on_update_result)
        self._update_worker.start()

    def _on_update_result(self, available: bool, latest: str) -> None:
        if available:
            self._append_log(
                f"[UPDATE] New version available: v{latest}  "
                "(github.com/berk-kucuk/entropy-shield)"
            )

    # ── new circuit ───────────────────────────────────────────

    def _on_auto_circuit_renewal(self) -> None:
        self._on_new_circuit(auto=True)

    def _on_new_circuit(self, auto: bool = False) -> None:
        if self._nc_worker and self._nc_worker.isRunning():
            return
        # Also block if circuit_info is in flight — both read the same stdout pipe.
        if self._circuit_worker and self._circuit_worker.isRunning():
            return
        if not self._runner_proc or self._runner_proc.poll() is not None:
            self._append_log("[!] Privileged process is not running — cannot renew circuit.")
            return
        self._nc_is_auto = auto
        self._new_circuit_btn.setEnabled(False)
        self._append_log("[TOR] Requesting new circuit…")
        self._nc_worker = _NewCircuitWorker(self._runner_proc)
        self._nc_worker.result.connect(self._on_nc_result)
        self._nc_worker.start()

    def _on_nc_result(self, msg: str) -> None:
        self._append_log(msg)
        if self._nc_is_auto and "[ERR]" not in msg.upper():
            self._notify(_tr("New Circuit"), _tr("Tor identity rotated — new IP active"))
        if self._connected and "tor" in self._active_layers:
            self._new_circuit_btn.setEnabled(True)

    # ── log export ────────────────────────────────────────────

    def _export_log(self) -> None:
        ts   = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        path = Path.home() / f"entropy-shield-log-{ts}.txt"
        try:
            # The log holds the .onion address, exit country and timing —
            # owner-only, not the umask's usual world-readable 0644.
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(self._log_widget.toPlainText())
            self._append_log(f"[>] Log exported → {path}")
        except Exception as e:
            self._append_log(f"[!] Export failed: {e}")

    # ── browsers ──────────────────────────────────────────────

    def _on_open_tor_browser(self) -> None:
        cmd = torify_apps.browser_command()
        if cmd is None:
            self._append_log("[BROWSER] No supported browser found "
                             "(Firefox, LibreWolf, Chromium, Brave).")
            return
        self._tor_browser_btn.setEnabled(False)
        torify_apps.spawn(["--name", "Tor Browser", "--", *cmd])
        self._append_log("[BROWSER] Opening a fresh browser that can only reach "
                         "the internet through Tor…")
        QTimer.singleShot(3000, lambda: self._tor_browser_btn.setEnabled(True))

    def _on_run_app(self) -> None:
        RunAppDialog(self).exec()
        QTimer.singleShot(4000, self._torify_panel.refresh)

    def _on_open_i2p_browser(self) -> None:
        self._i2p_browser_btn.setEnabled(False)
        try:
            browser.launch_i2p(
                cfg_port("i2p", "http_port"),
                cfg_port("i2p", "socks_port"),
                self._append_log,
            )
        except Exception as exc:
            self._append_log(f"[BROWSER] {exc}")
        finally:
            QTimer.singleShot(3000, lambda: self._i2p_browser_btn.setEnabled(
                self._connected and "i2p" in self._active_layers))

    def _on_open_proxy_terminal(self) -> None:
        cmd = torify_apps.terminal_command()
        if cmd is None:
            self._append_log("[TERMINAL] No suitable terminal found (Konsole, "
                             "Alacritty, kitty, foot or xterm).")
            return
        self._proxy_terminal_btn.setEnabled(False)
        torify_apps.spawn(["--name", "Tor Terminal", "--", *cmd])
        self._append_log("[TERMINAL] Opening a terminal whose commands reach the "
                         "internet only through Tor…")
        QTimer.singleShot(3000, lambda: self._proxy_terminal_btn.setEnabled(True))

    # ── helpers ───────────────────────────────────────────────

    def _active_cards(self) -> list[LayerRow]:
        return [c for c in (self._card_tor, self._card_dns,
                             self._card_i2p, self._card_onion)
                if c.is_checked]

    def _set_cards_enabled(self, enabled: bool) -> None:
        for card in (self._card_tor, self._card_dns,
                     self._card_i2p, self._card_onion):
            card.set_enabled_ui(enabled)

    _LOG_TAG = re.compile(r"^(\[[A-Z0-9 _>!-]+\])(.*)$", re.DOTALL)

    def _append_log(self, msg: str) -> None:
        ts = datetime.datetime.now().strftime("%H:%M:%S")
        self._log_entries.append((ts, msg))
        if not self._log_errors_only.isChecked() or self._log_level(msg) in ("err", "warn"):
            self._log_widget.append(self._format_log(ts, msg))
            self._log_widget.moveCursor(QTextCursor.MoveOperation.End)

        self._log_lines += 1
        self._log_count.setText(str(self._log_lines))
        self._log_last = msg.replace("\n", " ")
        self._log_last_level = self._log_level(msg)
        if self._log_preview.isVisible():
            self._update_log_preview()
        self._update_log_dot()

    @staticmethod
    def _log_level(msg: str) -> str:
        """'err', 'warn', 'ok' or 'info' for one log line."""
        upper = msg.upper()
        if any(k in upper for k in ("[ERR]", "ERROR", "FAILED", "✗", "[PANIC]",
                                    "KILL SWITCH")):
            return "err"
        if "[!]" in upper or "WARNING" in upper:
            return "warn"
        if "[OK]" in upper or "✓" in msg:
            return "ok"
        return "info"

    def _update_log_dot(self) -> None:
        level = getattr(self, "_log_last_level", "info")
        folded = self._log_widget.isHidden()
        self._log_dot.setVisible(folded and bool(self._log_entries))
        if self._log_dot.property("level") != level:
            self._log_dot.setProperty("level", level)
            self._log_dot.style().unpolish(self._log_dot)
            self._log_dot.style().polish(self._log_dot)

    def _rerender_log(self) -> None:
        """Redraw every line: after a theme change, or the problems filter."""
        only = self._log_errors_only.isChecked()
        self._log_widget.setHtml("<br>".join(
            self._format_log(ts, m) for ts, m in self._log_entries
            if not only or self._log_level(m) in ("err", "warn")))
        self._log_widget.moveCursor(QTextCursor.MoveOperation.End)

    def _format_log(self, ts: str, msg: str) -> str:
        c = theme()
        # Monochrome: problems are bright and bold, successes bright, the rest grey.
        upper = msg.upper()
        weight = "400"
        if any(k in upper for k in ("[ERR]", "[!]", "ERROR", "FAILED", "✗",
                                    "WARNING", "KILL SWITCH", "[PANIC]")):
            body, weight = c["text"], "700"
        elif "[OK]" in upper or "✓" in msg:
            body = c["text"]
        else:
            body = c["log_fg"]

        tag, rest = "", msg
        m = self._LOG_TAG.match(msg)
        if m:
            tag, rest = m.group(1), m.group(2)

        esc = lambda t: html.escape(t).replace("\n", "<br>")
        return (f'<span style="color:{c["text_dim"]}">{ts}</span>&nbsp;&nbsp;'
                + (f'<span style="color:{c["text_muted"]};font-weight:600">{esc(tag)}</span>'
                   if tag else "")
                + f'<span style="color:{body};font-weight:{weight};white-space:pre-wrap">{esc(rest)}</span>')

    # ── system tray ───────────────────────────────────────────

    def _build_tray(self) -> None:
        tray_logo = _logo_for_theme(cfg().get("theme"))
        try:
            self._tray_proc = subprocess.Popen(
                [sys.executable, _TRAY_HELPER, tray_logo, _current_language()],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
        except Exception as exc:
            self._append_log(f"[!] Tray launch failed: {exc}")
            return

        # The helper logs to stderr on every tray click, and Qt adds its own
        # warnings.  Read the pipe continuously (keeping the tail for the
        # diagnostics below) — left unread it fills up after ~64 KB and the
        # helper blocks on write(), freezing the tray icon.
        import collections, threading
        self._tray_err_tail: "collections.deque[str]" = collections.deque(maxlen=40)

        def _drain_tray_stderr(pipe, tail) -> None:
            try:
                for raw in pipe:
                    tail.append(raw.decode(errors="replace").rstrip())
            except (OSError, ValueError):
                pass
        threading.Thread(target=_drain_tray_stderr,
                         args=(self._tray_proc.stderr, self._tray_err_tail),
                         daemon=True).start()

        self._tray_username = os.environ.get("USER", "")
        self._tray_poll = QTimer(self)
        self._tray_poll.timeout.connect(self._poll_tray)
        self._tray_poll.start(100)
        QTimer.singleShot(600, self._check_tray_startup)

    def _check_tray_startup(self) -> None:
        if not self._tray_proc:
            return
        if self._tray_proc.poll() is not None:
            err = "\n".join(self._tray_err_tail).strip()
            self._append_log(f"[!] Tray exited early: {err or '(no output)'}")
            self._tray_proc = None
            self._tray_poll.stop()
        else:
            self._append_log(f"[>] Tray started ({self._tray_username}).")
            self._tray_state = None
            self._tray_menu_sent = None
            self._tray_refresh()

    def _poll_tray(self) -> None:
        if not self._tray_proc:
            return

        # Always drain stdout before checking if the proc is dead.
        # On Wayland the tray helper can crash immediately after writing
        # "quit", so the message may sit in the pipe buffer while poll()
        # already reports the process as gone.
        try:
            ready, _, _ = select.select([self._tray_proc.stdout], [], [], 0)
            if ready:
                line = self._tray_proc.stdout.readline().decode(
                    errors="replace").strip()
                if   line == "show":       self._tray_show()
                elif line == "toggle":     self._tray_toggle()
                elif line == "connect":    self._tray_connect()
                elif line == "disconnect": self._tray_disconnect()
                elif line == "reconnect":  self._reconnect_now()
                elif line == "panic":      self._on_panic()
                elif line == "quit":       self._tray_quit()
                elif line.startswith("location:"):
                    self._tray_location(line[9:].strip())
                elif line.startswith("profile:"):
                    self.apply_profile(line[8:].strip())
        except Exception:
            pass

        if not self._tray_proc:
            return

        if self._tray_proc.poll() is not None:
            err = "\n".join(self._tray_err_tail).strip()
            if err:
                self._append_log(f"[!] Tray: {err}")
            self._tray_proc = None
            self._tray_poll.stop()
            if self._quitting:
                import os as _os
                _os._exit(0)

    def _tray_send(self, cmd: str) -> None:
        if cmd in ("connected", "disconnected", "blocked", "connecting"):
            if cmd == getattr(self, "_tray_state", None):
                return              # status events repeat; the icon is already right
            self._tray_state = cmd
        if self._tray_proc and self._tray_proc.poll() is None:
            try:
                self._tray_proc.stdin.write((cmd + "\n").encode())
                self._tray_proc.stdin.flush()
            except Exception:
                pass

    def _do_quit(self) -> None:
        import os as _os
        if self._hist_open is not None:
            history.finish()
        remote.clear_state()
        self._tray_send("ack_quit")
        if self._tray_proc:
            try:
                self._tray_proc.wait(timeout=1)
            except Exception:
                try:
                    self._tray_proc.kill()
                except Exception:
                    pass
            self._tray_proc = None
        _os._exit(0)

    def _tray_show(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def _tray_toggle(self) -> None:
        """Left click on the tray icon: hide the open window, else bring it up."""
        if self.isVisible() and not self.isMinimized():
            self.hide()
        else:
            self._tray_show()

    def _tray_connect(self) -> None:
        if self._mode == "mullvad":
            if not self._mullvad.status.tunnel_up and self._worker is None:
                self._mullvad_toggle()          # stops the Entropy layers first
            return
        if self._connected or self._worker is not None:
            return
        layers = {
            "use_tor":          self._card_tor.is_checked,
            "use_dnscrypt":     self._card_dns.is_checked,
            "use_i2p":          self._card_i2p.is_checked,
            "use_onion_server": self._card_onion.is_checked,
        }
        if not any(layers.values()):
            self._append_log("[!] Tray connect: no layers selected.")
            return
        self._active_layers = [k.replace("use_", "") for k, v in layers.items() if v]
        self._release_mullvad_then(lambda: self._start_worker("connect", layers))

    def _tray_disconnect(self) -> None:
        """Disconnect whatever is running, whichever mode is on screen."""
        if self._connected and self._worker is None:
            self._start_worker("disconnect", {})
        st = self._mullvad.status
        if (st.tunnel_up or st.state == "error") and not self._mullvad.busy:
            self._mullvad.disconnect_vpn()

    def _tray_location(self, key: str) -> None:
        """A favourite picked in the tray menu: Mullvad mode, that location,
        connected (the Entropy layers are stopped first)."""
        if not mullvad.valid_location_key(key) or self._worker is not None:
            return
        if not mullvad.available():
            self._append_log("[!] Mullvad VPN is not installed.")
            return
        if self._mode != "mullvad":
            self._finish_mode_switch("mullvad")
        country, city, host = mullvad.location_parts(key)
        self._append_log(f"[MULLVAD] Location set to {key} (tray).")

        def connect_after(_r=None) -> None:
            self._mullvad.reload_settings()
            if not self._mullvad.status.tunnel_up:
                self._mullvad_toggle()
        self._mullvad.run_job(lambda: mullvad.set_location(country, city, host),
                              connect_after)

    # ── world map on the status card ───────────────────────────

    def _update_places(self) -> None:
        home = worldmap.home()
        exit_ = entry = None
        name = ""
        st = self._mullvad.status if hasattr(self, "_mullvad") else None
        if self._connected:
            cc = getattr(self, "_exit_country", "")
            exit_ = worldmap.country_place(cc) if cc else None
            name = cc.upper()
        elif st is not None and st.tunnel_up:
            name = st.city or st.country
            if st.longitude is not None and st.latitude is not None:
                exit_ = (st.longitude, st.latitude)
            else:
                exit_ = worldmap.relay_place(st.hostname)
            if st.entry_hostname:
                entry = worldmap.relay_place(st.entry_hostname)
        self._hero.set_places(home, exit_, entry, home_name=_tr("You"), exit_name=name)

    # ── what changed: history, rotation, panel widget ──────────

    def _protection(self) -> tuple[str, str] | None:
        """(mode, place) of what protects the machine now, or None."""
        st = self._mullvad.status
        if self._connected:
            return ("entropy", _layer_label(self._active_layers).replace("  ·  ", " · "))
        if st.state == "connected":
            return ("mullvad", ", ".join(x for x in (st.city, st.country) if x))
        return None

    def _after_state_change(self, overall: str) -> None:
        prot = self._protection()
        st = self._mullvad.status

        if cfg().get("history_enabled"):
            if prot and (self._hist_open is None or self._hist_open[0] != prot[0]):
                history.begin(*prot)
                self._hist_open = prot
            elif prot and self._hist_open != prot:
                history.update_where(prot[1])
                self._hist_open = prot
            elif not prot and self._hist_open is not None:
                history.finish()
                self._hist_open = None
        elif self._hist_open is not None:
            history.finish()
            self._hist_open = None

        mins = cfg().get("mullvad_rotate_minutes")
        want = mins > 0 and st.state == "connected"
        if want and (not self._rotate_timer.isActive()
                     or self._rotate_timer.interval() != mins * 60_000):
            self._rotate_timer.start(mins * 60_000)
        elif not want and self._rotate_timer.isActive():
            self._rotate_timer.stop()

        if prot:
            self._problem.clear("connect")
        if st.state != "error":
            self._problem.clear("mullvad")

        state = overall
        if self._worker is not None or st.state == "connecting":
            state = "connecting"
        since = None
        mono = self._entropy_since if self._connected else self._mullvad_since
        if prot and mono is not None:
            since = time.time() - (time.monotonic() - mono)
        sent = (state, self._mode, prot[1] if prot else "", int(since or 0) // 5,
                self._current_profile())
        if sent != self._remote_sent:
            self._remote_sent = sent
            self._remote_since = since
            self._write_remote_state()

    def _write_remote_state(self) -> None:
        """Write the panel widget's state: on a change, and every 2 s while
        protected so its traffic line moves."""
        sent = self._remote_sent
        if sent is None:
            return
        st = self._mullvad.status
        ip = st.ip if (st.state == "connected" and not self._connected) else ""
        down, up = self._rates if sent[0] == "connected" else (0, 0)
        self._remote_written = time.monotonic()
        remote.write_state(sent[0], self._mode, sent[2], self._remote_since, sent[4],
                           self._widget_strings(), ip=ip, down=down, up=up,
                           locations=self._mullvad.quick_locations())

    @staticmethod
    def _widget_strings() -> dict:
        return {
            "protected": _tr("Protected"), "unprotected": _tr("Not protected"),
            "connecting": _tr("Connecting…"), "blocked": _tr("Traffic blocked"),
            "connect": _tr("Connect"), "disconnect": _tr("Disconnect"),
            "reconnect": _tr("Reconnect"),
            "open": _tr("Open Entropy Shield"), "profiles": _tr("Profiles"),
            "everyday": _tr("Everyday"), "private": _tr("Private"),
            "maximum": _tr("Maximum"), "mullvad": _tr("Mullvad VPN"),
            "location": _tr("Location"),
            "entropy": _tr("Entropy layers"), "off": _tr("Off"),
            "uptime": _tr("Connected for"), "traffic": _tr("Traffic"),
            "start": _tr("Start Entropy Shield"),
            "not_running": _tr("Entropy Shield is not running"),
        }

    def _on_traffic(self, down: float, up: float) -> None:
        self._rates = (down, up)
        if (self._remote_sent and self._remote_sent[0] == "connected"
                and time.monotonic() - getattr(self, "_remote_written", 0) >= 2.0):
            self._write_remote_state()

    def _rotate_mullvad(self) -> None:
        if self._mullvad.status.state != "connected" or self._mullvad.busy:
            return
        self._append_log("[MULLVAD] Picking a new server (timer)…")
        self._mullvad.run_job(mullvad.reconnect, lambda _r: self._mullvad.refresh())

    # ── profiles ───────────────────────────────────────────────

    def _layers_selected(self) -> dict:
        return {
            "use_tor":          self._card_tor.is_checked,
            "use_dnscrypt":     self._card_dns.is_checked,
            "use_i2p":          self._card_i2p.is_checked,
            "use_onion_server": self._card_onion.is_checked,
        }

    def _current_profile(self) -> str:
        s = self._mullvad.settings
        flags = {k: getattr(s, k, None) for k in ("multihop", "daita", "quantum", "lockdown")}
        return profiles.matching(self._mode, self._layers_selected(), flags)

    def _show_profile_menu(self) -> None:
        menu = QMenu(self)
        menu.setObjectName("profileMenu")
        current = self._current_profile()
        for p in profiles.PROFILES:
            item = QPushButton()
            item.setObjectName("profileItem")
            item.setCheckable(True)
            item.setChecked(p.key == current)
            item.setCursor(Qt.CursorShape.PointingHandCursor)
            lay = QVBoxLayout(item)
            lay.setContentsMargins(12, 8, 12, 8)
            lay.setSpacing(1)
            head = QLabel(("✓  " if p.key == current else "") + _tr(p.title))
            head.setObjectName("profileTitle")
            sub = QLabel(_tr(p.summary))
            sub.setObjectName("profileText")
            sub.setWordWrap(True)
            sub.setFixedWidth(250)
            for w in (head, sub):
                w.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                lay.addWidget(w)
            # A button does not size itself from a layout: give it the layout's size.
            item.setFixedSize(276, lay.sizeHint().height())
            act = QWidgetAction(menu)
            act.setDefaultWidget(item)
            item.clicked.connect(lambda _c=False, k=p.key: (menu.close(), self.apply_profile(k)))
            menu.addAction(act)
        btn = self._profile_btn
        menu.exec(btn.mapToGlobal(QPoint(btn.width() - menu.sizeHint().width(), btn.height() + 6)))

    def apply_profile(self, key: str) -> None:
        p = profiles.get(key)
        if p is None:
            return
        if self._worker is not None or self._mullvad.busy or self._mode_switching:
            self._append_log("[!] Wait for the current connection step to finish.")
            return
        self._append_log(f"[>] Profile: {p.title}.")
        if p.mode == "entropy":
            for k, card in (("use_tor", self._card_tor), ("use_dnscrypt", self._card_dns),
                            ("use_i2p", self._card_i2p), ("use_onion_server", self._card_onion)):
                card._toggle.setChecked(bool(p.layers.get(k, False)), silent=True)
            if self._mode != "entropy":
                self._finish_mode_switch("entropy")
            layers = self._layers_selected()
            want = {k.replace("use_", "") for k, v in layers.items() if v}
            if self._connected:
                if set(self._active_layers) != want:
                    self._reconnect_layers = layers
                    self._start_worker("disconnect", {})
            else:
                self._on_connect_clicked()
            return
        if not mullvad.available():
            self._problem.show_problem(
                "mullvad-missing", _tr("Mullvad VPN is not installed"),
                _tr("This profile uses Mullvad VPN. Install the Mullvad VPN app "
                    "(the mullvad-vpn package), then try again."),
                [(_tr("Get Mullvad VPN"), lambda: QDesktopServices.openUrl(
                    QUrl("https://mullvad.net/download/vpn/linux")), True)])
            return
        if self._mode != "mullvad":
            self._finish_mode_switch("mullvad")
        flags = dict(p.mullvad)

        def set_all() -> None:
            for k, v in flags.items():
                mullvad.set_flag(k, v)

        def done(_r=None) -> None:
            self._mullvad.reload_settings()
            if not self._mullvad.status.tunnel_up:
                self._mullvad_toggle()
        self._mullvad.run_job(set_all, done)

    # ── trusted networks ───────────────────────────────────────

    def _start_network_watch(self) -> None:
        if not networks.available() or self._net_proc is not None:
            return
        proc = QProcess(self)
        proc.setProgram(networks.MONITOR_CMD[0])
        proc.setArguments(networks.MONITOR_CMD[1:])
        proc.setStandardErrorFile(QProcess.nullDevice())
        proc.readyReadStandardOutput.connect(
            lambda: (proc.readAllStandardOutput(), self._net_check_timer.start()))
        proc.start()
        self._net_proc = proc
        self._net_check_timer.start()

    def _check_network(self) -> None:
        proc = QProcess(self)
        proc.setStandardErrorFile(QProcess.nullDevice())

        def done(*_a) -> None:
            raw = bytes(proc.readAllStandardOutput()).decode(errors="replace")
            proc.deleteLater()
            self._on_networks(networks.parse_active(raw))
        proc.finished.connect(done)
        proc.start(networks.ACTIVE_CMD[0], networks.ACTIVE_CMD[1:])

    def _on_networks(self, nets: list) -> None:
        self._nets_now = nets
        tn = cfg().get("trusted_networks")
        verdict = networks.verdict(nets, tn.get("networks", []))
        prev, self._net_state = self._net_state, verdict
        if verdict == prev or not tn.get("enabled"):
            return
        names = ", ".join(n.name for n in nets)
        busy = self._worker is not None or self._mullvad.busy or self._mode_switching
        if verdict == "untrusted":
            if busy or self._protection() or self._mullvad.status.tunnel_up:
                return
            action = tn.get("action", "mullvad")
            if action == "mullvad" and not mullvad.available():
                action = "entropy"
            self._append_log(f"[>] Untrusted network ({names}): connecting "
                             f"{'Mullvad' if action == 'mullvad' else 'the Entropy layers'}…")
            self._notify(_tr("Untrusted network"),
                         _tr("{network}: connecting to protect you.", network=names))
            if action == "mullvad":
                if self._mode != "mullvad":
                    self._finish_mode_switch("mullvad")
                self._mullvad_toggle()
            else:
                if self._mode != "entropy":
                    self._finish_mode_switch("entropy")
                self._on_connect_clicked()
        elif verdict == "trusted" and tn.get("disconnect_on_trusted") and not busy:
            if self._protection() or self._mullvad.status.tunnel_up:
                self._append_log(f"[>] Trusted network ({names}): disconnecting.")
                self._notify(_tr("Trusted network"),
                             _tr("{network}: protection turned off.", network=names))
                self._tray_disconnect()

    # ── leak test fixes ────────────────────────────────────────

    @staticmethod
    def _launch(argv: list[str]) -> None:
        try:
            subprocess.Popen(argv, start_new_session=True, close_fds=True,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
        except OSError:
            pass

    def _reconnect_entropy(self) -> None:
        if self._connected and self._worker is None:
            self._reconnect_layers = self._layers_selected()
            self._start_worker("disconnect", {})

    def _leak_fix_for(self, r):
        name = r.name
        if name == "Timezone":
            if shutil.which("mullvad-browser"):
                return (_tr("Open Mullvad Browser"), lambda: self._launch(["mullvad-browser"]))
            return (_tr("Open Tor Browser"), self._on_open_tor_browser)
        if name == "Hostname":
            if shutil.which("maze-cloak"):
                return (_tr("Open Maze Cloak"), lambda: self._launch(["maze-cloak"]))
            return None
        if self._mode == "mullvad":
            if name == "DNS Leak":
                return (_tr("Open DNS settings"), lambda: self._open_settings("dns"))
            return (_tr("Reconnect"), lambda: self._mullvad.run_job(mullvad.reconnect))
        return (_tr("Reconnect"), self._reconnect_entropy)

    # ── problems, in plain words ───────────────────────────────

    def _show_connect_problem(self, info: str) -> None:
        low = info.lower()
        if "group" in low or "permission" in low:
            text = _tr("Your account is not in the entropy-shield group yet. Log out "
                       "and back in once, then try again.")
        elif "daemon" in low or "socket" in low or "not running" in low:
            text = _tr("The Entropy Shield service is not running. Start it with: "
                       "sudo systemctl enable --now entropy-shield")
        elif "tor" in low and ("timeout" in low or "timed out" in low or "bootstrap" in low):
            text = _tr("Tor could not reach its network. A firewall or censorship may "
                       "be blocking it: turn on bridges in Settings → Tor.")
        else:
            text = info[:220]
        self._problem.show_problem(
            "connect", _tr("Could not connect"), text,
            [(_tr("Try again"), self._retry_connect, True),
             (_tr("Settings"), lambda: self._open_settings("tor"), False),
             (_tr("Show details"), self._show_log_open, False)])

    def _retry_connect(self) -> None:
        if not self._connected and self._worker is None:
            self._on_connect_clicked()

    def _show_log_open(self) -> None:
        if self._log_widget.isHidden():
            self._toggle_log()

    # ── first-run guide ────────────────────────────────────────

    def _open_onboarding(self) -> None:
        self._onboarding._mode = self._mode
        self._onboarding.setGeometry(self._glow_frame.rect())
        self._onboarding.open()

    def _on_onboarding_done(self, mode: str, layers: dict, connect: bool) -> None:
        cfg().set("onboarded", True)
        cfg().save()
        if mode == "entropy":
            for k, card in (("use_tor", self._card_tor), ("use_dnscrypt", self._card_dns),
                            ("use_i2p", self._card_i2p)):
                card._toggle.setChecked(bool(layers.get(k)), silent=True)
        if mode != self._mode and self._worker is None and not self._mullvad.busy:
            self._finish_mode_switch(mode)
        if connect and mode == "mullvad" and self._mullvad_locked:
            self._show_mullvad_missing()        # not Tor in its place
        elif connect:
            QTimer.singleShot(200, self._tray_connect)

    # ── commands from outside (panel widget, command line) ─────

    def run_remote_command(self, cmd: str) -> None:
        if cmd == "show":
            self._tray_show()
        elif cmd == "hide":
            self.hide()
        elif cmd == "toggle":
            if self._protection() or self._mullvad.status.tunnel_up:
                self._tray_disconnect()
            else:
                self._tray_connect()
        elif cmd == "connect":
            self._tray_connect()
        elif cmd == "disconnect":
            self._tray_disconnect()
        elif cmd == "reconnect":
            self._reconnect_now()
        elif cmd.startswith("profile:"):
            self.apply_profile(cmd[8:])
        elif cmd.startswith("location:"):
            self._tray_location(cmd[9:])

    def _tray_update_menu(self) -> None:
        """Tray menu: where Mullvad is connected, and the starred locations."""
        st = self._mullvad.status
        where = ", ".join(x for x in (st.city, st.country) if x)
        if st.state == "connected":
            line = _tr("Mullvad · {location}", location=where or "?")
        elif self._connected:
            line = _layer_label(self._active_layers)
        else:
            line = ""
        favs = [k for k in (cfg().get("mullvad_favorites") or [])
                if mullvad.valid_location_key(k)] if mullvad.available() else []
        items = [[k, self._mullvad.describe(k) or k] for k in favs[:12]]
        payload = (line, json.dumps(items, ensure_ascii=False))
        if payload == getattr(self, "_tray_menu_sent", None):
            return
        self._tray_menu_sent = payload
        self._tray_send("where:" + line.replace("\n", " "))
        self._tray_send("locations:" + payload[1])

    def _tray_quit(self) -> None:
        self._quitting = True
        if self._connected and self._worker is None:
            self._start_worker("disconnect", {})
        elif self._worker is None:
            self._do_quit()

    # ── window events ─────────────────────────────────────────

    def closeEvent(self, event) -> None:
        if self._quitting:
            event.accept()
            return
        # ✕ button → hide to tray (never quit from window close)
        event.ignore()
        if self._tray_proc and self._tray_proc.poll() is None:
            self.hide()
            self._tray_send("notify")
        else:
            self.showMinimized()

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        if hasattr(self, "_settings") and hasattr(self, "_glow_frame"):
            self._settings.setGeometry(self._glow_frame.rect())
        if hasattr(self, "_leak_card"):
            self._leak_card.setGeometry(self._glow_frame.rect())
        if hasattr(self, "_onboarding"):
            self._onboarding.setGeometry(self._glow_frame.rect())
        if hasattr(self, "_problem"):
            self._problem.reposition()


def maze_linux_tag(text: str):
    """The small "for Maze Linux" chip beside the app name (styled by QSS)."""
    tag = QLabel(text)
    tag.setObjectName("mazeLinuxTag")
    tag.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    tag.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
    return tag
