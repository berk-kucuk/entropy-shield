"""The status card: a shield of fine dust that shows the connection state, and
a dotted map zoomed in on the route between here and the exit."""
from __future__ import annotations

import math
import random
import time

from PyQt6.QtCore import QPointF, QRectF, Qt, QTimer
from PyQt6.QtGui import (
    QBrush, QColor, QFont, QFontMetricsF, QLinearGradient, QPainter,
    QPainterPath, QPen, QPixmap, QPolygonF, QRadialGradient,
)
from PyQt6.QtWidgets import QWidget

from core import worldmap
from gui.themes import current as theme
from gui.widgets import GlassPanel

_IDLE_RGB, _BUSY_RGB = (150, 150, 150), (240, 240, 240)
_LEVELS = 9                 # grains are drawn in this many steps of opacity
_TABLE = 600                # points the outline is sampled at


def _qc(rgb, a: float) -> QColor:
    return QColor(int(rgb[0]), int(rgb[1]), int(rgb[2]), max(0, min(255, int(a))))


def _ease(x: float) -> float:
    return 0.0 if x <= 0 else 1.0 if x >= 1 else 1.0 - (1.0 - x) ** 3


def _outline() -> list[tuple[float, float, float, float]]:
    """(x, y, outward normal) along the shield, clockwise from its tip, in a
    100 × 100 box."""
    p = QPainterPath(QPointF(50, 7))
    p.lineTo(85, 20)
    p.lineTo(85, 48)
    p.cubicTo(85, 71, 70, 87, 50, 95)
    p.cubicTo(30, 87, 15, 71, 15, 48)
    p.lineTo(15, 20)
    p.closeSubpath()
    pts = [p.pointAtPercent(i / _TABLE) for i in range(_TABLE)]
    out = []
    for i, a in enumerate(pts):
        b = pts[(i + 1) % _TABLE]
        dx, dy = b.x() - a.x(), b.y() - a.y()
        n = math.hypot(dx, dy) or 1.0
        out.append((a.x(), a.y(), dy / n, -dx / n))
    return out


class _Grain:
    __slots__ = ("kind", "u", "off", "halo", "fill", "tick", "bang", "size",
                 "r", "delay")


_EDGE, _FILL, _GLYPH = 0, 1, 2


class DustEmblem(QWidget):
    """A shield drawn in dust.

    * off        – its outline in dim, still dust.
    * connecting – a bright stream runs round it, trailing loose grains.
    * on         – the dust bursts outwards, then settles as a green shield
                   with a tick, and stays still.
    * error      – a red shield with '!', one side crumbling away.

    It moves only while connecting and for a moment after each change; in
    between it is one cached picture."""

    _COUNT = {_EDGE: 780, _FILL: 190, _GLYPH: 260}
    _SETTLE = 1.4                   # seconds until every grain has arrived

    def __init__(self, size: int = 88, parent=None):
        super().__init__(parent)
        self.setFixedSize(size, size)
        self._state = "off"
        self._clock = time.monotonic()
        self._t = 0.0
        self._since = -10.0
        self._from: list[tuple[float, float, float]] | None = None
        self._rgb_from = self._rgb_to = _IDLE_RGB
        self._picture: QPixmap | None = None
        self._build()
        self._timer = QTimer(self)
        self._timer.setInterval(40)
        self._timer.timeout.connect(self._step)

    def _build(self) -> None:
        rng = random.Random(7)
        rnd = rng.random

        def spread() -> float:
            return rnd() + rnd() + rnd() + rnd() - 2.0

        def along(points, n) -> list[tuple[float, float]]:
            segs = [(a, b, math.dist(a, b)) for a, b in zip(points, points[1:])]
            total = sum(s[2] for s in segs)
            out = []
            for _ in range(n):
                d = rnd() * total
                for a, b, ln in segs:
                    if d <= ln or (a, b, ln) == segs[-1]:
                        f = d / ln
                        out.append((a[0] + (b[0] - a[0]) * f + spread() * 1.5,
                                    a[1] + (b[1] - a[1]) * f + spread() * 1.5))
                        break
                    d -= ln
            return out

        self._table = _outline()
        glyphs = self._COUNT[_GLYPH]
        tick = along([(33, 51), (45, 63), (68, 37)], glyphs)
        bang = along([(50, 28), (50, 56)], glyphs - 60) + [
            (50 + spread() * 3, 68 + spread() * 3) for _ in range(60)]
        self._grains: list[_Grain] = []
        for kind, count in self._COUNT.items():
            for i in range(count):
                g = _Grain()
                g.kind = kind
                g.halo = kind == _EDGE and rnd() < 0.16
                g.u = (i + rnd()) / count if kind == _EDGE else rnd()
                g.off = spread() * (3.0 if kind != _EDGE else 5.0 if g.halo else 1.15)
                g.fill = g.tick = g.bang = None
                if kind == _FILL:
                    x, y = self._edge(g.u, 0.0)
                    s = math.sqrt(rnd()) * 0.86
                    g.fill = (50 + (x - 50) * s, 49 + (y - 49) * s)
                elif kind == _GLYPH:
                    g.tick, g.bang = tick[i], bang[i]
                g.size = min(2, int(3 * rnd() * rnd()))
                g.r = rnd()
                g.delay = 0.28 + rnd() * 0.3 if kind == _GLYPH else rnd() * 0.22
                self._grains.append(g)

    def _edge(self, u: float, off: float) -> tuple[float, float]:
        x, y, nx, ny = self._table[int((u % 1.0) * _TABLE) % _TABLE]
        return x + nx * off, y + ny * off

    # ── where each grain belongs ──────────────────────────────

    def _target(self, g: _Grain, state: str, t: float) -> tuple[float, float, float]:
        """(x, y, opacity) in the 100 × 100 box."""
        kind = g.kind
        if state == "connecting":
            u = g.u + t * (0.05 if kind == _EDGE else 0.11 + 0.05 * g.r)
            behind = (t * 0.62 - u) % 1.0        # 0 at the stream's head
            lit = (1.0 - behind) ** 3.2
            loose = 1.0 + 3.2 * behind ** 0.7 * (0.7 if kind == _EDGE else 1.3)
            x, y = self._edge(u, g.off * loose)
            return x, y, (0.10 if kind == _EDGE else 0.02) + 0.9 * lit
        if state == "off":
            if kind == _FILL:
                return (*g.fill, 0.07)
            x, y = self._edge(g.u, g.off * 1.15)
            return x, y, 0.12 if kind == _GLYPH else 0.24 if g.halo else 0.56
        if kind == _GLYPH:
            return (*(g.tick if state == "on" else g.bang), 0.95)
        if kind == _FILL:
            return (*g.fill, 0.24)
        off, drop = g.off, 0.0
        if state == "error" and 0.12 < g.u < 0.36:
            drop = g.r * g.r * 15 * math.sin((g.u - 0.12) / 0.24 * math.pi)
        x, y = self._edge(g.u, off + drop)
        return x, y + drop * 0.7, 0.3 if g.halo else 0.88

    def _positions(self) -> list[tuple[float, float, float]]:
        st, t, came = self._state, self._t, self._from
        if came is None:
            return [self._target(g, st, t) for g in self._grains]
        out = []
        age = t - self._since
        burst = st in ("on", "error")
        for g, (fx, fy, fa) in zip(self._grains, came):
            x, y, a = self._target(g, st, t)
            p = _ease((age - g.delay) / 0.75)
            if p < 1.0:
                if burst and p > 0.0:
                    push = math.sin(math.pi * p) * (2 + 10 * g.r * g.r)
                    dx, dy = x - 50, y - 50
                    n = math.hypot(dx, dy) or 1.0
                else:
                    push, dx, dy, n = 0.0, 0.0, 0.0, 1.0
                x = fx + (x - fx) * p + dx / n * push
                y = fy + (y - fy) * p + dy / n * push
                a = fa + (a - fa) * p
            out.append((x, y, a))
        return out

    # ── state ─────────────────────────────────────────────────

    @property
    def state(self) -> str:
        return self._state

    @property
    def moving(self) -> bool:
        return self._state == "connecting" or (
            self._from is not None and self._t - self._since < self._SETTLE)

    def set_state(self, state: str) -> None:
        if state == self._state:
            return
        self._t = time.monotonic() - self._clock
        self._from = self._positions()          # start from where each grain is
        self._rgb_from = self.rgb()
        self._state, self._since = state, self._t
        c = theme()
        self._rgb_to = {"on": c["status_ok"], "error": c["status_bad"],
                        "connecting": _BUSY_RGB}.get(state, _IDLE_RGB)
        self._picture = None
        if self.isVisible():
            self._timer.start()
        self.update()

    def rgb(self) -> tuple:
        f = _ease((self._t - self._since) / 0.5)
        return tuple(a + (b - a) * f for a, b in zip(self._rgb_from, self._rgb_to))

    def showEvent(self, e) -> None:
        super().showEvent(e)
        self._step()
        if self.moving:
            self._timer.start()

    def hideEvent(self, e) -> None:
        super().hideEvent(e)
        self._timer.stop()

    def _step(self) -> None:
        self._t = time.monotonic() - self._clock
        if not self.moving:
            self._timer.stop()
            self._from = None
        self._picture = None
        self.update()

    # ── painting ──────────────────────────────────────────────

    def paintEvent(self, _e) -> None:
        # The window behind repaints more often than the dust moves.
        p = QPainter(self)
        dpr = self.devicePixelRatioF()
        if self._picture is None or self._picture.devicePixelRatio() != dpr:
            pm = QPixmap(math.ceil(self.width() * dpr), math.ceil(self.height() * dpr))
            pm.setDevicePixelRatio(dpr)
            pm.fill(Qt.GlobalColor.transparent)
            q = QPainter(pm)
            self._draw(q)
            q.end()
            self._picture = pm
        p.drawPixmap(0, 0, self._picture)

    def _draw(self, p: QPainter) -> None:
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        size = float(self.width())
        k = size / 100.0
        rgb = self.rgb()
        if self._state in ("on", "error"):
            lit = _ease((self._t - self._since - 0.2) / 0.7)
            glow = QRadialGradient(QPointF(size / 2, size / 2), size / 2)
            glow.setColorAt(0.0, _qc(rgb, 43 * lit))
            glow.setColorAt(1.0, _qc(rgb, 0))
            p.fillRect(self.rect(), glow)
        # One drawPoints per size and opacity step: far cheaper than a call
        # per grain.
        groups: dict[tuple[int, int], list[QPointF]] = {}
        for g, (x, y, a) in zip(self._grains, self._positions()):
            level = int(a * _LEVELS + 0.5)
            if level > 0:
                groups.setdefault((g.size, min(level, _LEVELS)), []).append(
                    QPointF(x * k, y * k))
        for (step, level), pts in groups.items():
            p.setPen(QPen(_qc(rgb, 255 * level / _LEVELS), 0.95 + 0.36 * step,
                          Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawPoints(QPolygonF(pts))


class StatusCard(GlassPanel):
    """The card itself: text and emblem are laid out by the window; the map
    fills the upper corner beyond them and fades out towards them."""

    MAP_W, MAP_H = 250, 128
    _DOT_GAP = 3.6

    def __init__(self, parent=None):
        super().__init__(parent)
        self._state = "off"
        self._home = self._entry = self._exit = None        # (lon, lat)
        self._exit_name = self._home_name = ""
        self._land: QPixmap | None = None
        self._land_key = None
        self._clock = time.monotonic()
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._flow)

    def set_state(self, state: str) -> None:
        if state != self._state:
            self._state = state
            self._run()
            self.update()

    def set_places(self, home=None, exit=None, entry=None,
                   home_name: str = "", exit_name: str = "") -> None:
        """(lon, lat) pairs or None.  The route runs home → entry → exit."""
        new = (home, exit, entry, home_name, exit_name)
        if new == (self._home, self._exit, self._entry,
                   self._home_name, self._exit_name):
            return
        self._home, self._exit, self._entry, self._home_name, self._exit_name = new
        self._run()
        self.update()

    # ── the dust that travels along the route ─────────────────

    def _routed(self) -> bool:
        return self._state in ("on", "connecting") and self._exit is not None

    def _run(self) -> None:
        if self._routed() and self.isVisible():
            self._timer.start(40 if self._state == "connecting" else 80)
        else:
            self._timer.stop()

    def _flow(self) -> None:
        self.update(self._route_box().toAlignedRect())

    def showEvent(self, e) -> None:
        super().showEvent(e)
        self._run()

    def hideEvent(self, e) -> None:
        super().hideEvent(e)
        self._timer.stop()

    # ── the map's window on the world ─────────────────────────

    def _map_rect(self) -> QRectF:
        x = 0 if self.isRightToLeft() else self.width() - self.MAP_W
        return QRectF(x, 4, self.MAP_W, self.MAP_H)

    def _view(self) -> tuple[float, float, float]:
        """(west edge, north edge, degrees shown across)."""
        shown = [self._home]
        if self._routed():
            shown += [self._entry, self._exit]
        pts = [ll for ll in shown if ll]
        ratio = self.MAP_H / self.MAP_W
        if not pts:
            return -180.0, 78.0, 360.0
        lons, lats = [ll[0] for ll in pts], [ll[1] for ll in pts]
        # The places keep clear of the text on the left and the card's edges.
        span = max(62.0, (max(lons) - min(lons)) / 0.5,
                   (max(lats) - min(lats)) / 0.62 / ratio)
        span = min(360.0, span)
        west = (max(lons) + min(lons)) / 2 - span * (0.38 if self.isRightToLeft() else 0.47)
        west = max(-180.0, min(180.0 - span, west))
        tall = span * ratio
        north = (max(lats) + min(lats)) / 2 + tall * 0.52
        if tall < 138:
            north = max(-58.0 + tall, min(80.0, north))
        return west, north, span

    def _at(self, ll) -> QPointF:
        west, north, span = self._view()
        r = self._map_rect()
        k = r.width() / span
        return QPointF(r.left() + (ll[0] - west) * k, r.top() + (north - ll[1]) * k)

    def _land_pixmap(self) -> QPixmap:
        """The land dots of the present view, drawn once."""
        west, north, span = self._view()
        dpr = self.devicePixelRatioF()
        key = (west, north, span, dpr)
        if self._land is not None and self._land_key == key:
            return self._land
        pm = QPixmap(math.ceil(self.MAP_W * dpr), math.ceil(self.MAP_H * dpr))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.GlobalColor.transparent)
        k = self.MAP_W / span
        dots = worldmap.land_in(west, north, west + span, north - self.MAP_H / k,
                                self._DOT_GAP / k)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        fade = (QLinearGradient(self.MAP_W, 0, 0, 0) if self.isRightToLeft()
                else QLinearGradient(0, 0, self.MAP_W, 0))
        fade.setColorAt(0.0, QColor(255, 255, 255, 0))
        fade.setColorAt(0.32, QColor(255, 255, 255, 92))
        fade.setColorAt(1.0, QColor(255, 255, 255, 92))
        p.setPen(QPen(QBrush(fade), 1.9, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawPoints(QPolygonF([QPointF((lon - west) * k, (north - lat) * k)
                                for lon, lat in dots]))
        p.end()
        self._land, self._land_key = pm, key
        return pm

    def _legs(self) -> list[QPainterPath]:
        stops = [self._at(ll) for ll in (self._home, self._entry, self._exit) if ll]
        legs = []
        for a, b in zip(stops, stops[1:]):
            d = b - a
            path = QPainterPath(a)
            # Bowed to one side, always the upper one.
            side = 1.0 if d.x() >= 0 else -1.0
            path.quadTo((a + b) / 2 + QPointF(d.y() * 0.2 * side, -abs(d.x()) * 0.2 - 2), b)
            legs.append(path)
        return legs

    def _route_box(self) -> QRectF:
        box = QRectF()
        for leg in self._legs():
            box = box.united(leg.boundingRect())
        return box.adjusted(-10, -10, 10, 10)

    # ── painting ──────────────────────────────────────────────

    def paintEvent(self, e) -> None:
        super().paintEvent(e)
        area = self._map_rect()
        if self.width() < 360 or not e.rect().intersects(area.toAlignedRect()):
            return
        radius = float(theme()["radius"])
        clip = QPainterPath()
        clip.addRoundedRect(QRectF(self.rect()), radius, radius)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setClipPath(clip)
        p.setOpacity(1.0 if self._routed() else 0.6)
        p.drawPixmap(area.topLeft(), self._land_pixmap())
        p.setOpacity(1.0)

        rgb = theme()["status_ok"] if self._state == "on" else (225, 225, 225)
        if self._routed():
            t = time.monotonic() - self._clock
            head = t / (1.1 if self._state == "connecting" else 2.6)
            legs = self._legs()
            for leg in legs:
                p.setPen(QPen(_qc(rgb, 90), 1.4))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawPath(leg)
            p.setPen(Qt.PenStyle.NoPen)
            for i in range(16):
                # A small comet of dust, running over all legs in turn.
                u = (head % 1.0) * len(legs) * 1.15 - i * 0.012
                if legs and 0.0 <= u < len(legs):
                    pt = legs[int(u)].pointAtPercent(u % 1.0)
                    drift = 0.13 * i
                    p.setBrush(_qc(rgb, 255 * (1 - i / 16)))
                    p.drawEllipse(pt + QPointF(drift * math.sin(i * 2.4),
                                               drift * math.cos(i * 1.7)),
                                  1.5 - i * 0.05, 1.5 - i * 0.05)
            if self._entry:
                p.setBrush(_qc(rgb, 200))
                p.drawEllipse(self._at(self._entry), 2.4, 2.4)
            self._place(p, self._at(self._exit), rgb, 3.6, self._exit_name, True)
        if self._home:
            self._place(p, self._at(self._home), (255, 255, 255), 3.0,
                        self._home_name, False)
        p.end()

    def _place(self, p: QPainter, at: QPointF, rgb, r: float, name: str,
               strong: bool) -> None:
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(_qc(rgb, 45))
        p.drawEllipse(at, r + 4.2, r + 4.2)
        p.setBrush(_qc(rgb, 255))
        p.drawEllipse(at, r, r)
        if not name:
            return
        f = QFont(self.font())
        f.setPixelSize(12)
        f.setWeight(QFont.Weight.DemiBold if strong else QFont.Weight.Medium)
        fm = QFontMetricsF(f)
        x = at.x() + 12
        if x + fm.horizontalAdvance(name) > self.width() - 10:
            x = at.x() - 12 - fm.horizontalAdvance(name)
        text = QPainterPath()
        text.addText(QPointF(x, at.y() + fm.capHeight() / 2), f, name)
        # A dark rim keeps the name readable on top of the dots.
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(8, 8, 8, 235), 4, Qt.PenStyle.SolidLine,
                      Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.drawPath(text)
        p.fillPath(text, QColor(245, 245, 245) if strong else QColor(181, 181, 181))
