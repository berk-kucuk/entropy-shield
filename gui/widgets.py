from __future__ import annotations
import math
import time
from collections import deque
from PyQt6.QtWidgets import (
    QWidget, QFrame, QVBoxLayout, QHBoxLayout,
    QPushButton, QLabel, QSizePolicy,
)
from PyQt6.QtCore import (
    Qt, QTimer, QPropertyAnimation, QEasingCurve,
    pyqtProperty, pyqtSignal, QRectF, QPointF, QSize, QPoint,
)
from PyQt6.QtGui import (
    QPainter, QColor, QPen, QFont, QLinearGradient, QPainterPath,
    QConicalGradient, QImage, QPixmap, QRadialGradient, QBrush,
)

from gui.themes import current as theme
from gui import icons
from gui.i18n import _ as _tr


def _qc(rgb, a: int = 255) -> QColor:
    return QColor(rgb[0], rgb[1], rgb[2], max(0, min(255, int(a))))


# ──────────────────────────────────────────────────────────────
#  Frosted glass
# ──────────────────────────────────────────────────────────────
#
# The window background (_GlowFrame in main_window) renders, alongside the
# full-resolution backdrop, a heavily down-sampled copy of it every frame.
# Drawing a region of that tiny image scaled back up with smooth filtering is
# a cheap, convincing Gaussian-like blur: each GlassPanel shows exactly the
# blurred patch of aurora/effects that lies behind it, so the glass "moves"
# with the animated background like real frosted glass.

_backdrop = None   # widget with .frost() -> (QImage | None, scale)


def set_backdrop(provider) -> None:
    global _backdrop
    _backdrop = provider


_GRAIN: "QPixmap | None" = None


def grain() -> "QPixmap":
    """A tile of faint black/white noise drawn over the glass and backdrop.

    The dark gradients behind the glass change by one brightness level every
    few dozen pixels, and those flat steps read as blocks.  A little noise
    dithers them away (the grain of real frosted glass).
    """
    global _GRAIN
    if _GRAIN is None:
        import os
        n = 128
        raw = os.urandom(n * n)
        buf = bytearray(n * n * 4)
        for i, v in enumerate(raw):
            c = 255 if v & 1 else 0
            buf[4 * i:4 * i + 4] = bytes((c, c, c, (v >> 1) % 9))   # BGRA, alpha 0..8
        img = QImage(bytes(buf), n, n, n * 4, QImage.Format.Format_ARGB32)
        _GRAIN = QPixmap.fromImage(img.copy())
    return _GRAIN


def window_radius() -> float:
    """Corner radius of the frameless main window (and of anything covering it)."""
    c = theme()
    return float(c["radius"] + 6)


def paint_modal_backdrop(p: QPainter, widget: QWidget) -> None:
    """Frosted, dimmed backdrop for an overlay that covers the whole window.

    Clipped to the window's rounded shape: a plain fillRect painted the
    corners outside it, so they showed as dark squares.
    """
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    r = window_radius()
    path = QPainterPath()
    path.addRoundedRect(QRectF(widget.rect()), r, r)
    p.setClipPath(path)
    paint_frost(p, widget, QRectF(widget.rect()))
    p.fillPath(path, QColor(0, 0, 0, 120) if theme()["dark"] else QColor(0, 0, 0, 70))


def paint_frost(p: QPainter, widget: QWidget, target: QRectF) -> None:
    """Paint the blurred backdrop behind *widget* into *target* (widget coords)."""
    if _backdrop is None:
        return
    img, scale = _backdrop.frost()
    if img is None or img.isNull():
        return
    origin = widget.mapTo(_backdrop, QPoint(0, 0))
    src = QRectF((origin.x() + target.x()) / scale, (origin.y() + target.y()) / scale,
                 target.width() / scale, target.height() / scale)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    p.drawImage(target, img, src)


class GlassPanel(QFrame):
    """A frosted-glass surface: blurred backdrop + tint + sheen + hairline."""

    def __init__(self, parent=None, radius: int | None = None, strong: bool = False):
        super().__init__(parent)
        self._radius = radius
        self._strong = strong
        self.setObjectName("glassPanel")

    def paintEvent(self, _e) -> None:
        c = theme()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = float(self._radius if self._radius is not None else c["radius"])
        rect = QRectF(self.rect())
        path = QPainterPath()
        path.addRoundedRect(rect, r, r)

        p.save()
        p.setClipPath(path)
        paint_frost(p, self, rect)
        # tint
        fill = c["glass_strong"] if self._strong else c["glass"]
        p.fillRect(rect, _qc(fill, fill[3]))
        # sheen: light falling from the top edge
        sheen = QLinearGradient(0, 0, 0, rect.height() * 0.55)
        hi = c["glass_hi"]
        sheen.setColorAt(0.0, QColor(255, 255, 255, hi))
        sheen.setColorAt(1.0, QColor(255, 255, 255, 0))
        p.fillRect(rect, sheen)
        p.drawTiledPixmap(rect, grain())
        p.restore()

        # hairline border + brighter top edge
        bw = float(c["bw"])
        gb = c["glass_border"]
        p.setBrush(Qt.BrushStyle.NoBrush)
        edge = QLinearGradient(0, 0, 0, rect.height())
        edge.setColorAt(0.0, _qc(gb, min(255, gb[3] * 2.2)))
        edge.setColorAt(0.35, _qc(gb, gb[3]))
        edge.setColorAt(1.0, _qc(gb, gb[3] * 0.7))
        p.setPen(QPen(edge, bw))
        half = bw / 2
        p.drawRoundedRect(rect.adjusted(half, half, -half, -half), r - half, r - half)


# ──────────────────────────────────────────────────────────────
#  ToggleSwitch
# ──────────────────────────────────────────────────────────────

class ToggleSwitch(QWidget):
    toggled = pyqtSignal(bool)

    def __init__(self, checked: bool = True, parent=None):
        super().__init__(parent)
        self.setFixedSize(42, 24)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._checked = checked
        self._pos: float = 1.0 if checked else 0.0
        self._anim = QPropertyAnimation(self, b"handlePos")
        self._anim.setDuration(180)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)

    def _get_pos(self) -> float:
        return self._pos

    def _set_pos(self, v: float) -> None:
        self._pos = v
        self.update()

    handlePos = pyqtProperty(float, _get_pos, _set_pos)

    def isChecked(self) -> bool:
        return self._checked

    def setChecked(self, v: bool, silent: bool = False) -> None:
        if v == self._checked:
            return
        self._checked = v
        self._anim.stop()
        self._anim.setStartValue(self._pos)
        self._anim.setEndValue(1.0 if v else 0.0)
        self._anim.start()
        if not silent:
            self.toggled.emit(v)

    def mousePressEvent(self, _e) -> None:
        if self.isEnabled():
            self.setChecked(not self._checked)

    def changeEvent(self, e) -> None:
        super().changeEvent(e)
        self.update()

    def paintEvent(self, _e) -> None:
        c = theme()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not self.isEnabled():
            p.setOpacity(0.45)
        t = self._pos
        w, h = float(self.width()), float(self.height())
        tr = h / 2

        # track: off colour fades into the accent gradient
        off = QColor(255, 255, 255, 34) if c["dark"] else QColor(0, 0, 0, 38)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(off)
        p.drawRoundedRect(QRectF(0, 0, w, h), tr, tr)
        if t > 0:
            g = QLinearGradient(0, 0, w, h)
            g.setColorAt(0.0, _qc(c["accent"], 255 * t))
            g.setColorAt(1.0, _qc(c["accent2"], 255 * t))
            p.setBrush(g)
            p.drawRoundedRect(QRectF(0, 0, w, h), tr, tr)

        # knob with a soft shadow
        d = h - 6
        x = 3 + t * (w - d - 6)
        kr = d / 2
        p.setBrush(QColor(0, 0, 0, 50))
        p.drawRoundedRect(QRectF(x, 4, d, d), kr, kr)
        # knob: white when off, the accent's contrast colour when on (so a
        # white track on the dark themes keeps a visible, black knob)
        on = QColor(c["on_accent"])
        k = QColor(int(255 + (on.red() - 255) * t), int(255 + (on.green() - 255) * t),
                   int(255 + (on.blue() - 255) * t), 250)
        p.setBrush(k)
        p.drawRoundedRect(QRectF(x, 3, d, d), kr, kr)


# ──────────────────────────────────────────────────────────────
#  Spinner
# ──────────────────────────────────────────────────────────────

class Spinner(QWidget):
    def __init__(self, size: int = 20, parent=None):
        super().__init__(parent)
        self.setFixedSize(size, size)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._angle = 0
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._step)
        self.hide()

    def start(self) -> None:
        self._angle = 0
        self.show()
        self._timer.start(16)

    def stop(self) -> None:
        self._timer.stop()
        self.hide()

    def _step(self) -> None:
        self._angle = (self._angle + 8) % 360
        self.update()

    def paintEvent(self, _e) -> None:
        c = theme()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = self.width() / 2 - 2
        p.translate(self.width() / 2, self.height() / 2)
        p.setPen(QPen(QColor(255, 255, 255, 40) if c["dark"] else QColor(0, 0, 0, 40), 2))
        p.drawEllipse(QRectF(-r, -r, r * 2, r * 2))
        p.rotate(self._angle)
        g = QConicalGradient(0, 0, 0)
        g.setColorAt(0.0, _qc(c["amber_rgb"]))
        g.setColorAt(0.75, _qc(c["amber_rgb"], 0))
        p.setPen(QPen(g, 2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawArc(QRectF(-r, -r, r * 2, r * 2), 0, 270 * 16)


# ──────────────────────────────────────────────────────────────
#  DustEmblem — the animated state indicator in the hero panel
# ──────────────────────────────────────────────────────────────

def _smooth(x: float) -> float:
    x = 0.0 if x < 0 else 1.0 if x > 1 else x
    return x * x * (3 - 2 * x)


def _shield_path(W: float) -> QPainterPath:
    """A shield in a W x W box."""
    def P(x, y):
        return QPointF(x * W, y * W)
    path = QPainterPath(P(0.5, 0.08))
    path.lineTo(P(0.83, 0.20))
    path.lineTo(P(0.83, 0.47))
    path.cubicTo(P(0.83, 0.70), P(0.67, 0.85), P(0.5, 0.93))
    path.cubicTo(P(0.33, 0.85), P(0.17, 0.70), P(0.17, 0.47))
    path.lineTo(P(0.17, 0.20))
    path.closeSubpath()
    return path


def _along(points, n: int, W: float, rnd) -> list:
    """n points spread along a polyline (unit coordinates), slightly scattered."""
    segs = list(zip(points, points[1:]))
    lens = [math.hypot(bx - ax, by - ay) for (ax, ay), (bx, by) in segs]
    total = sum(lens)
    out = []
    for i in range(n):
        d = (i + rnd()) / n * total
        for ((ax, ay), (bx, by)), ln in zip(segs, lens):
            if d <= ln or ln == lens[-1]:
                f = d / ln if ln else 0
                out.append(QPointF((ax + (bx - ax) * f) * W + (rnd() - 0.5) * 2.2,
                                   (ay + (by - ay) * f) * W + (rnd() - 0.5) * 2.2))
                break
            d -= ln
    return out


class DustEmblem(QWidget):
    """A cloud of dust that shows the connection state.

    * off        – grey dust drifting loosely.
    * connecting – the dust swirls inwards, as if being pulled together.
    * on         – it settles into a green shield with a tick, breathing gently.
    * error      – a red shield with '!', trembling.

    Moves between states smoothly (each grain starts from where it was).
    Animates only while on screen; *frame* fires each step so the hero
    panel can move its own dust in time."""

    frame = pyqtSignal(float)

    _N_EDGE, _N_FILL, _N_GLYPH = 96, 54, 42

    def __init__(self, size: int = 104, parent=None):
        super().__init__(parent)
        self.setFixedSize(size, size)
        self._state = "off"
        self._t0 = time.monotonic()
        self._t = 0.0
        self._since = -10.0
        self._rgb_from = (150, 150, 150)
        self._rgb_to = (150, 150, 150)
        self._build()
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._step)

    # ── particles ─────────────────────────────────────────────

    def _build(self) -> None:
        import random
        rnd = random.Random(7).random
        W = float(self.width())
        path = _shield_path(W)
        edge = [path.pointAtPercent((i + rnd() * 0.6) / self._N_EDGE)
                for i in range(self._N_EDGE)]
        edge = [QPointF(p.x() + (rnd() - 0.5) * 1.6, p.y() + (rnd() - 0.5) * 1.6) for p in edge]
        fill = []
        while len(fill) < self._N_FILL:
            p = QPointF(W * (0.17 + 0.66 * rnd()), W * (0.08 + 0.85 * rnd()))
            if path.contains(p):
                fill.append(p)
        tick = _along([(0.33, 0.50), (0.45, 0.62), (0.68, 0.37)], self._N_GLYPH, W, rnd)
        bang = _along([(0.5, 0.27), (0.5, 0.56)], self._N_GLYPH - 10, W, rnd) + [
            QPointF(W * 0.5 + (rnd() - 0.5) * 4, W * 0.68 + (rnd() - 0.5) * 4)
            for _ in range(10)]
        self._grains = []
        roles = ["edge"] * self._N_EDGE + ["fill"] * self._N_FILL + ["glyph"] * self._N_GLYPH
        shape = edge + fill
        for i, role in enumerate(roles):
            g = {
                "role": role,
                "shape": shape[i] if role != "glyph" else None,
                "tick": tick[i - len(shape)] if role == "glyph" else None,
                "bang": bang[i - len(shape)] if role == "glyph" else None,
                "orbit": 0.12 + 0.36 * math.sqrt(rnd()),     # free cloud radius (× W)
                "ang": rnd() * 2 * math.pi,
                "spin": (0.08 + 0.18 * rnd()) * (1 if rnd() > 0.3 else -1),
                "ph": rnd() * 6.283, "ph2": rnd() * 6.283,
                "size": 0.55 + 1.05 * rnd() ** 2,
                "delay": rnd() * 0.45,
                "from": None,
            }
            self._grains.append(g)
        for g in self._grains:
            g["from"] = self._target(g, "off", 0.0)

    def _target(self, g, state: str, t: float) -> QPointF:
        W = float(self.width())
        c = W / 2
        if state in ("on", "error"):
            if g["role"] == "glyph":
                base = g["tick"] if state == "on" else g["bang"]
            else:
                base = g["shape"]
            amp = 0.55 if state == "on" else 1.3
            spd = 1.4 if state == "on" else 9.0
            return QPointF(base.x() + amp * math.sin(t * spd + g["ph"]),
                           base.y() + amp * math.cos(t * spd * 0.9 + g["ph2"]))
        if state == "connecting":
            r = W * g["orbit"] * (0.55 + 0.12 * math.sin(t * 2.4 + g["ph"]))
            a = g["ang"] + t * (1.1 + abs(g["spin"]) * 4.0)
            return QPointF(c + r * math.cos(a), c + r * math.sin(a) * 0.92)
        # off: a loose cloud, drifting
        r = W * g["orbit"]
        a = g["ang"] + t * g["spin"] * 0.5
        wx = 2.6 * math.sin(t * 0.37 + g["ph"]) + 1.4 * math.sin(t * 0.91 + g["ph2"])
        wy = 2.6 * math.cos(t * 0.29 + g["ph2"]) + 1.4 * math.sin(t * 0.73 + g["ph"])
        return QPointF(c + r * math.cos(a) + wx, c + r * math.sin(a) + wy)

    def _pos(self, g) -> QPointF:
        t = self._t
        p = _smooth((t - self._since - g["delay"]) / 0.9)
        to = self._target(g, self._state, t)
        if p >= 1.0:
            return to
        fr = g["from"]
        return QPointF(fr.x() + (to.x() - fr.x()) * p, fr.y() + (to.y() - fr.y()) * p)

    # ── state ─────────────────────────────────────────────────

    @property
    def state(self) -> str:
        return self._state

    def phase(self) -> float:
        return self._t

    def set_state(self, state: str) -> None:
        if state == self._state:
            return
        self._t = time.monotonic() - self._t0
        for g in self._grains:
            g["from"] = self._pos(g)           # start from where each grain is
        self._rgb_from = self._rgb_now()
        self._state = state
        self._since = self._t
        self._rgb_to = self._rgb()
        self._restart()
        self.update()

    def set_pulse(self, _t: float) -> None:      # old StatusRing API
        pass

    def _restart(self) -> None:
        if self.isVisible():
            self._timer.start(25 if self._state != "off" else 33)

    def showEvent(self, e) -> None:
        super().showEvent(e)
        self._restart()

    def hideEvent(self, e) -> None:
        super().hideEvent(e)
        self._timer.stop()

    def _step(self) -> None:
        win = self.window()
        if win is not None and not win.isVisible():
            self._timer.stop()
            return
        self._t = time.monotonic() - self._t0
        self.update()
        self.frame.emit(self._t)

    # ── painting ──────────────────────────────────────────────

    def _rgb(self) -> tuple:
        c = theme()
        return tuple({"on": c["status_ok"], "error": c["status_bad"],
                      "connecting": (232, 232, 232)}.get(self._state, (150, 150, 150)))

    def _rgb_now(self) -> tuple:
        f = _smooth((self._t - self._since) / 0.6)
        return tuple(int(a + (b - a) * f) for a, b in zip(self._rgb_from, self._rgb_to))

    def _alpha(self, g) -> float:
        st, role = self._state, g["role"]
        if st == "off":
            a = 0.46 if role != "fill" else 0.34
        elif st == "connecting":
            a = 0.55
        elif role == "glyph":
            a = 1.0
        elif role == "edge":
            a = 0.85
        else:
            a = 0.38
        tw = 0.75 + 0.25 * math.sin(self._t * 1.7 + g["ph"] * 3)
        return a * tw

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        W = float(self.width())
        rgb = self._rgb_now()
        settle = _smooth((self._t - self._since) / 1.2)
        glow = {"on": 70, "error": 60, "connecting": 22}.get(self._state, 0)
        if glow:
            k = settle if self._state in ("on", "error") else 1.0
            g = QRadialGradient(QPointF(W / 2, W / 2), W * 0.5)
            g.setColorAt(0.0, _qc(rgb, glow * k))
            g.setColorAt(1.0, _qc(rgb, 0))
            p.fillRect(self.rect(), g)
        p.setPen(Qt.PenStyle.NoPen)
        for g in self._grains:
            if self._state == "off" and g["role"] == "glyph" and g["orbit"] > 0.4:
                continue
            pt = self._pos(g)
            a = self._alpha(g)
            r = g["size"] * (1.15 if g["role"] == "glyph" and self._state in ("on", "error") else 1.0)
            p.setBrush(_qc(rgb, int(255 * a)))
            p.drawEllipse(pt, r, r)


class DustHero(GlassPanel):
    """The status card: a glass panel with fine dust floating up through its
    upper part, a dotted world map behind it with the route to the exit, and
    the traffic of the last minute along its lower edge."""

    _MOTES = 64
    _TRAFFIC = 60

    def __init__(self, parent=None):
        super().__init__(parent)
        self._emblem: DustEmblem | None = None
        import random
        rnd = random.Random(11).random
        self._motes = [(rnd(), rnd(), 0.5 + 1.3 * rnd() ** 2, rnd() * 6.283,
                        0.6 + 0.8 * rnd(), rnd()) for _ in range(self._MOTES)]
        self._map_pix: QPixmap | None = None
        self._map_key = None
        self._home = None             # (lon, lat)
        self._exit = None
        self._entry = None
        self._traffic: deque[float] = deque(maxlen=self._TRAFFIC)
        self._traffic_on = False
        self._rate = (0.0, 0.0)

    def attach(self, emblem: DustEmblem) -> None:
        self._emblem = emblem
        emblem.frame.connect(self._on_frame)

    # ── data ──────────────────────────────────────────────────────────────────

    def set_places(self, home=None, exit=None, entry=None) -> None:
        """(lon, lat) pairs or None.  The route is drawn home → entry → exit."""
        self._home, self._exit, self._entry = home, exit, entry
        self.update()

    def set_traffic_active(self, on: bool) -> None:
        if on != self._traffic_on:
            self._traffic_on = on
            self._traffic.clear()
            self.update()

    def add_traffic(self, down: float, up: float) -> None:
        if self._traffic_on:
            self._traffic.append(max(0.0, down) + max(0.0, up))
            self._rate = (down, up)

    # ── geometry ──────────────────────────────────────────────────────────────

    def _field_rect(self) -> QRectF:
        e = self._emblem
        h = (e.geometry().bottom() + 14) if e is not None else self.height() * 0.4
        return QRectF(0, 0, self.width(), min(self.height(), h))

    def _map_rect(self) -> QRectF:
        from core import worldmap
        f = self._field_rect()
        h = f.height() - 14
        w = h * 360.0 / (worldmap.LAT_TOP - worldmap.LAT_BOTTOM)
        w = min(w, f.width() * 0.72)
        h = w * (worldmap.LAT_TOP - worldmap.LAT_BOTTOM) / 360.0
        return QRectF(f.right() - w - 12, f.top() + (f.height() - h) / 2, w, h)

    def _on_frame(self, _t: float) -> None:
        self.update(self._field_rect().toAlignedRect())

    def _map_pixmap(self, rect: QRectF) -> QPixmap:
        """The land dots, drawn once per size; fades out towards the text."""
        from core import worldmap
        dpr = self.devicePixelRatioF()
        key = (int(rect.width()), int(rect.height()), dpr)
        if self._map_pix is not None and self._map_key == key:
            return self._map_pix
        pix = QPixmap(int(rect.width() * dpr) + 2, int(rect.height() * dpr) + 2)
        pix.setDevicePixelRatio(dpr)
        pix.fill(Qt.GlobalColor.transparent)
        p = QPainter(pix)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        W, H = rect.width(), rect.height()
        r = max(0.55, min(1.05, W / 360.0 * 3.0 * 0.30))
        for lon, lat in worldmap.land_dots(3.0):
            x, y = worldmap.project(lon, lat)
            fade = min(1.0, 0.25 + 1.1 * x)          # dimmer on the left
            p.setBrush(QColor(255, 255, 255, int(56 * fade)))
            p.drawEllipse(QPointF(x * W, y * H), r, r)
        p.end()
        self._map_pix, self._map_key = pix, key
        return pix

    @staticmethod
    def _route(a: QPointF, b: QPointF) -> QPainterPath:
        path = QPainterPath(a)
        mid = (a + b) / 2
        d = math.hypot(b.x() - a.x(), b.y() - a.y())
        ctrl = QPointF(mid.x(), mid.y() - max(6.0, d * 0.32))
        path.quadTo(ctrl, b)
        return path

    # ── painting ──────────────────────────────────────────────────────────────

    def paintEvent(self, e) -> None:
        super().paintEvent(e)
        em = self._emblem
        if em is None:
            return
        from core import worldmap
        c = theme()
        st = em.state
        t = em.phase()
        field = self._field_rect()
        r = float(c["radius"])
        clip = QPainterPath()
        clip.addRoundedRect(QRectF(self.rect()), r, r)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setClipPath(clip)
        p.setClipRect(field, Qt.ClipOperation.IntersectClip)
        p.setPen(Qt.PenStyle.NoPen)
        rgb = em._rgb_now() if st in ("on", "error") else (255, 255, 255)

        # World map, then the route and its places.
        mr = self._map_rect()
        if mr.width() > 60:
            p.drawPixmap(mr.topLeft(), self._map_pixmap(mr))

            def at(ll):
                x, y = worldmap.project(*ll)
                return QPointF(mr.left() + x * mr.width(), mr.top() + y * mr.height())

            home = at(self._home) if self._home else None
            stops = [at(ll) for ll in (self._entry, self._exit) if ll]
            if home is not None:
                p.setBrush(QColor(255, 255, 255, 40))
                p.drawEllipse(home, 4.0, 4.0)
                p.setBrush(QColor(255, 255, 255, 190))
                p.drawEllipse(home, 1.8, 1.8)
            if stops and st in ("on", "connecting"):
                route_rgb = rgb if st == "on" else (255, 255, 255)
                pts = ([home] if home is not None else []) + stops
                for a, b in zip(pts, pts[1:]):
                    path = self._route(a, b)
                    p.setBrush(Qt.BrushStyle.NoBrush)
                    p.setPen(QPen(_qc(route_rgb, 70 if st == "on" else 40), 1.0))
                    p.drawPath(path)
                    p.setPen(Qt.PenStyle.NoPen)
                    # Dust travelling along the route.
                    speed = 0.35 if st == "on" else 0.8
                    for k in range(5):
                        u = (t * speed + k / 5.0) % 1.0
                        pt = path.pointAtPercent(u)
                        a_ = int(200 * math.sin(math.pi * u))
                        p.setBrush(_qc(route_rgb, a_))
                        p.drawEllipse(pt, 1.3, 1.3)
                end = stops[-1]
                pulse = (t * 0.7) % 1.0
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(QPen(_qc(route_rgb, int(150 * (1 - pulse))), 1.2))
                p.drawEllipse(end, 3 + 9 * pulse, 3 + 9 * pulse)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(_qc(route_rgb, 60))
                p.drawEllipse(end, 5.0, 5.0)
                p.setBrush(_qc(route_rgb, 235))
                p.drawEllipse(end, 2.4, 2.4)
                if len(stops) == 2:
                    p.setBrush(_qc(route_rgb, 160))
                    p.drawEllipse(stops[0], 1.8, 1.8)

        # Traffic of the last minute: a soft wave along the field's bottom.
        if self._traffic_on and len(self._traffic) >= 2:
            vals = list(self._traffic)
            top = max(max(vals), 4096.0)
            band = 22.0
            base = field.bottom() - 1
            x0 = field.left()
            step = field.width() / (self._TRAFFIC - 1)
            start = self._TRAFFIC - len(vals)
            path = QPainterPath(QPointF(x0 + start * step, base))
            pts = []
            for i, v in enumerate(vals):
                pts.append(QPointF(x0 + (start + i) * step,
                                   base - band * (v / top) ** 0.6))
            for pt in pts:
                path.lineTo(pt)
            path.lineTo(QPointF(pts[-1].x(), base))
            path.closeSubpath()
            grad = QLinearGradient(0, base - band, 0, base)
            grad.setColorAt(0.0, _qc(rgb, 34))
            grad.setColorAt(1.0, _qc(rgb, 0))
            p.setBrush(QBrush(grad))
            p.drawPath(path)
            line = QPainterPath(pts[0])
            for pt in pts[1:]:
                line.lineTo(pt)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(_qc(rgb, 70), 1.0))
            p.drawPath(line)
        if self._traffic_on:
            f = QFont(self.font())
            f.setPixelSize(10)
            p.setFont(f)
            fmt = NetSpeedGraph._fmt
            text = f"↓ {fmt(self._rate[0])}   ↑ {fmt(self._rate[1])}"
            p.setPen(QColor(255, 255, 255, 120))
            p.drawText(QRectF(field.left(), field.bottom() - 16, field.width() - 14, 14),
                       Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, text)
        p.setPen(Qt.PenStyle.NoPen)

        # Dust.
        speed = {"connecting": 26.0, "on": 10.0, "error": 6.0}.get(st, 5.0)
        Wf, Hf = field.width(), field.height()
        for (fx, fy, size, ph, sp, tint) in self._motes:
            y = (fy * Hf - t * speed * sp) % (Hf + 20) - 10
            x = fx * Wf + 9.0 * math.sin(t * 0.4 * sp + ph)
            fade = math.sin(math.pi * max(0.0, min(1.0, (y + 10) / (Hf + 20))))
            a = (22 + 40 * (0.5 + 0.5 * math.sin(t * 1.3 * sp + ph))) * fade
            col = rgb if tint > 0.45 else (255, 255, 255)
            if st not in ("on", "error"):
                a *= 0.7
            p.setBrush(_qc(col, int(a)))
            p.drawEllipse(QPointF(x, y), size, size)
        p.end()


# ──────────────────────────────────────────────────────────────
#  Layer icons
# ──────────────────────────────────────────────────────────────

class _LayerBadge(QWidget):
    """Rounded glass tile holding a layer icon; glows when the layer is live."""

    def __init__(self, tag: str, parent=None):
        super().__init__(parent)
        self._tag = tag
        self._state = ""
        self.setFixedSize(38, 38)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def set_state(self, state: str) -> None:
        self._state = state
        self.update()

    def paintEvent(self, _e) -> None:
        c = theme()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        live = self._state == "active"
        rgb = c["layers"][self._tag]
        rad = min(10.0, float(c["radius"]) * 0.6)
        rect = QRectF(3, 3, self.width() - 6, self.height() - 6)
        p.setBrush(QColor(255, 255, 255, 10) if c["dark"] else QColor(0, 0, 0, 8))
        gb = c["glass_border"]
        p.setPen(QPen(_qc(gb, gb[3]), 1.0))
        p.drawRoundedRect(rect, rad, rad)
        ic = 20.0 if self._tag == "tor" else 18.0
        icons.draw(p, icons.LAYER_ICONS[self._tag],
                   QRectF(rect.center().x() - ic / 2, rect.center().y() - ic / 2, ic, ic),
                   _qc(rgb, 255 if live else 170))


# ──────────────────────────────────────────────────────────────
#  LayerRow — one privacy layer in the "Privacy layers" panel
# ──────────────────────────────────────────────────────────────

_LAYER_META: dict[str, tuple[str, str]] = {
    "tor":          ("Tor",          _tr("Onion routing for all TCP traffic")),
    "dnscrypt":     ("DNSCrypt",     _tr("Encrypted, authenticated DNS")),
    "i2p":          ("I2P",          _tr("Invisible Internet overlay")),
    "onion_server": (_tr("Onion Server"), _tr("Publish a folder as a .onion site")),
}

_STATE_TEXT = {"active": _tr("ACTIVE"), "connecting": _tr("STARTING"), "error": _tr("ERROR"), "": _tr("READY")}


class LayerRow(QFrame):
    """Same interface the main window used with the old ServiceCard."""

    toggled          = pyqtSignal(str, bool)
    settings_clicked = pyqtSignal(str)

    def __init__(self, tag: str, checked: bool = True, parent=None):
        super().__init__(parent)
        self._tag = tag
        title, desc = _LAYER_META[tag]
        self.setObjectName("layerRow")
        self.setFixedHeight(60)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(8, 6, 10, 6)
        lay.setSpacing(12)

        self._badge = _LayerBadge(tag)
        lay.addWidget(self._badge)

        text = QVBoxLayout()
        text.setSpacing(1)
        text.setContentsMargins(0, 0, 0, 0)
        name = QLabel(title)
        name.setObjectName("layerName")
        sub = QLabel(desc)
        sub.setObjectName("layerDesc")
        text.addStretch()
        text.addWidget(name)
        text.addWidget(sub)
        text.addStretch()
        lay.addLayout(text, stretch=1)

        self._status = QLabel(_STATE_TEXT[""])
        self._status.setObjectName("statePill")
        self._status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._status.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        lay.addWidget(self._status, alignment=Qt.AlignmentFlag.AlignVCenter)
        self._status.setVisible(False)

        gear = QPushButton()
        gear.setObjectName("gearBtn")
        gear.setIconSize(icons.qsize(15))
        self._gear = gear
        gear.setCursor(Qt.CursorShape.PointingHandCursor)
        gear.setToolTip(_tr("{layer} settings", layer=title))
        gear.clicked.connect(lambda: self.settings_clicked.emit(self._tag))
        lay.addWidget(gear)

        self._toggle = ToggleSwitch(checked=checked)
        self._toggle.setToolTip(_tr("Use {layer}", layer=title))
        self._toggle.toggled.connect(lambda v: self.toggled.emit(self._tag, v))
        lay.addWidget(self._toggle)
        self.refresh_theme()

    def refresh_theme(self) -> None:
        self._gear.setIcon(icons.icon("sliders-horizontal", theme()["text_muted"]))
        self._badge.update()
        self._toggle.update()
        self.update()

    @property
    def is_checked(self) -> bool:
        return self._toggle.isChecked()

    def set_status(self, state: str) -> None:
        # Idle rows carry no pill: "READY" on every row was noise.
        self._status.setVisible(bool(state))
        self._status.setText(_STATE_TEXT.get(state, _tr("READY")))
        self._status.setProperty("state", state)
        self._status.style().unpolish(self._status)
        self._status.style().polish(self._status)
        self._badge.set_state(state)

    def set_enabled_ui(self, enabled: bool) -> None:
        self._toggle.setEnabled(enabled)


# Backwards-compatible name.
ServiceCard = LayerRow


# ──────────────────────────────────────────────────────────────
#  NetSpeedGraph — live throughput in the hero panel
# ──────────────────────────────────────────────────────────────

_HISTORY = 40  # seconds of rolling history


class NetSpeedGraph(QWidget):
    """Rolling throughput chart with current ↓/↑ figures; expands when active."""

    _FULL_H = 64
    sample = pyqtSignal(float, float)       # bytes/s down, up — once a second

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(0)
        self.setMaximumHeight(0)

        self._last_rx = self._last_tx = 0
        self._last_time = 0.0
        self._cur_down = self._cur_up = 0.0
        self._hist_down: deque[float] = deque(maxlen=_HISTORY)
        self._hist_up:   deque[float] = deque(maxlen=_HISTORY)

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(1000)

        self._anim = QPropertyAnimation(self, b"maximumHeight")
        self._anim.setDuration(380)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.hide()

    def set_active(self, active: bool) -> None:
        try:
            self._anim.finished.disconnect()
        except (TypeError, RuntimeError):
            pass
        if active:
            self._last_rx = self._last_tx = 0
            self._last_time = 0.0
            self._cur_down = self._cur_up = 0.0
            self._hist_down = deque(maxlen=_HISTORY)
            self._hist_up = deque(maxlen=_HISTORY)
            self.show()
            self._anim.stop()
            self._anim.setStartValue(self.maximumHeight())
            self._anim.setEndValue(self._FULL_H)
            self._anim.start()
        else:
            self._anim.stop()
            self._anim.setStartValue(self.maximumHeight())
            self._anim.setEndValue(0)
            self._anim.finished.connect(self.hide)
            self._anim.start()

    def sizeHint(self) -> QSize:
        return QSize(300, self._FULL_H)

    @staticmethod
    def _read_bytes() -> tuple[int, int]:
        rx = tx = 0
        try:
            with open("/proc/net/dev") as f:
                for line in f:
                    if ":" not in line:
                        continue
                    iface, data = line.split(":", 1)
                    if iface.strip() == "lo":
                        continue
                    fields = data.split()
                    if len(fields) < 9:
                        continue
                    rx += int(fields[0])
                    tx += int(fields[8])
        except Exception:
            pass
        return rx, tx

    @staticmethod
    def _fmt(bps: float) -> str:
        if bps >= 1_048_576:
            return f"{bps / 1_048_576:.1f} MB/s"
        if bps >= 1_024:
            return f"{bps / 1_024:.0f} KB/s"
        return f"{max(0, bps):.0f} B/s"

    def _tick(self) -> None:
        rx, tx = self._read_bytes()
        now = time.monotonic()
        if self._last_time > 0 and now > self._last_time:
            dt = now - self._last_time
            self._cur_down = max(0.0, (rx - self._last_rx) / dt)
            self._cur_up = max(0.0, (tx - self._last_tx) / dt)
            self._hist_down.append(self._cur_down)
            self._hist_up.append(self._cur_up)
            self.sample.emit(self._cur_down, self._cur_up)
        self._last_rx, self._last_tx, self._last_time = rx, tx, now
        if self.isVisible():
            self.update()

    def paintEvent(self, _e) -> None:
        c = theme()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        W, H = float(self.width()), float(self.height())
        if H < 14:
            return
        tm = QColor(c["text_muted"])
        down_c, up_c = c["accent"], (tm.red(), tm.green(), tm.blue())

        # ── figures (left) ─────────────────────────────────────
        LBL_W = 118.0
        small = QFont()
        small.setPixelSize(10)
        big = QFont()
        big.setPixelSize(14)
        big.setWeight(QFont.Weight.DemiBold)
        muted = QColor(c["text_muted"])
        for i, (label, val, col) in enumerate(((_tr("Download"), self._cur_down, down_c),
                                               (_tr("Upload"), self._cur_up, up_c))):
            y = 6 + i * (H - 6) / 2
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(_qc(col))
            p.drawEllipse(QRectF(2, y + 4, 6, 6))
            p.setFont(small)
            p.setPen(muted)
            p.drawText(QRectF(14, y - 1, LBL_W, 14), Qt.AlignmentFlag.AlignLeft, label)
            p.setFont(big)
            p.setPen(QColor(c["text"]))
            p.drawText(QRectF(14, y + 11, LBL_W, 18), Qt.AlignmentFlag.AlignLeft, self._fmt(val))

        # ── chart (right) ──────────────────────────────────────
        gx, gy = LBL_W + 6, 6.0
        gw, gh = W - gx - 2, H - 12
        if gw < 20:
            return
        grid = QColor(255, 255, 255, 18) if c["dark"] else QColor(0, 0, 0, 18)
        p.setPen(QPen(grid, 1, Qt.PenStyle.DashLine))
        for f in (0.0, 0.5, 1.0):
            yy = gy + gh * f
            p.drawLine(QPointF(gx, yy), QPointF(gx + gw, yy))

        down, up = list(self._hist_down), list(self._hist_up)
        if min(len(down), len(up)) < 2:
            return
        top = max(max(down + up), 2048.0) * 1.15
        step = gw / (_HISTORY - 1)

        def series(pts, rgb) -> None:
            n = len(pts)
            x0 = gx + gw - (n - 1) * step
            ys = [gy + gh - (v / top) * gh for v in pts]
            line = QPainterPath()
            line.moveTo(x0, ys[0])
            for i in range(1, n):
                xa, xb = x0 + (i - 1) * step, x0 + i * step
                xm = (xa + xb) / 2
                line.cubicTo(xm, ys[i - 1], xm, ys[i], xb, ys[i])
            area = QPainterPath(line)
            area.lineTo(x0 + (n - 1) * step, gy + gh)
            area.lineTo(x0, gy + gh)
            area.closeSubpath()
            fill = QLinearGradient(0, gy, 0, gy + gh)
            fill.setColorAt(0.0, _qc(rgb, 34 if c["dark"] else 28))
            fill.setColorAt(1.0, _qc(rgb, 0))
            p.fillPath(area, fill)
            p.setPen(QPen(_qc(rgb), 1.4, Qt.PenStyle.SolidLine,
                          Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(line)

        series(down, down_c)
        series(up, up_c)
