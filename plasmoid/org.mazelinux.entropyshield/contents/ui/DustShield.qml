/* The window's dust shield, small: grey when off, a stream of dust running
 * round it while connecting, green with a tick, red with '!'.  Drawn once per
 * state; it moves only while connecting and on screen. */
import QtQuick

Canvas {
    id: c
    property string conn: "off"
    property real phase: 0

    readonly property color tint: conn === "connected" ? "#22c55e"
                                : conn === "blocked" ? "#ef4444"
                                : conn === "connecting" ? "#f0f0f0" : "#969696"
    property var grains: []

    onConnChanged: requestPaint()
    onPhaseChanged: requestPaint()
    Component.onCompleted: { grains = build(); requestPaint() }

    Timer {
        interval: 60; repeat: true
        running: c.visible && c.conn === "connecting"
        onTriggered: c.phase = (c.phase + 0.037) % 1
    }

    // Points along the outline (100 × 100 box), as in gui/status_card.py.
    function build() {
        var seed = 7
        function rnd() { seed = (seed * 16807) % 2147483647; return seed / 2147483647 }
        function spread() { return rnd() + rnd() + rnd() + rnd() - 2 }
        var line = [[50, 7], [85, 20], [85, 48]], k, t, u
        function curve(a, b, d, e) {
            for (k = 1; k <= 24; k++) {
                t = k / 24; u = 1 - t
                line.push([u*u*u*a[0] + 3*u*u*t*b[0] + 3*u*t*t*d[0] + t*t*t*e[0],
                           u*u*u*a[1] + 3*u*u*t*b[1] + 3*u*t*t*d[1] + t*t*t*e[1]])
            }
        }
        curve([85, 48], [85, 71], [70, 87], [50, 95])
        curve([50, 95], [30, 87], [15, 71], [15, 48])
        line.push([15, 20], [50, 7])
        function along(pts, at) {
            var total = 0, seg = []
            for (var i = 1; i < pts.length; i++) {
                seg.push(Math.hypot(pts[i][0] - pts[i-1][0], pts[i][1] - pts[i-1][1]))
                total += seg[i - 1]
            }
            var d = at * total, j = 0
            while (j < seg.length - 1 && d > seg[j]) d -= seg[j++]
            var f = d / seg[j]
            return [pts[j][0] + (pts[j+1][0] - pts[j][0]) * f, pts[j][1] + (pts[j+1][1] - pts[j][1]) * f]
        }
        var out = [], i, p
        for (i = 0; i < 520; i++) {
            var at = (i + rnd()) / 520, far = rnd() < 0.14 ? 3.4 : 1
            p = along(line, at)
            out.push({ kind: "edge", at: at, x: p[0] + spread() * far, y: p[1] + spread() * far,
                       a: far > 1 ? 0.35 : 0.9 })
        }
        for (i = 0; i < 170; i++) {
            p = along([[33, 51], [45, 63], [68, 37]], rnd())
            out.push({ kind: "connected", x: p[0] + spread() * 1.5, y: p[1] + spread() * 1.5, a: 0.95 })
            p = i < 130 ? along([[50, 28], [50, 56]], rnd()) : [50 + spread() * 2, 68 + spread() * 2]
            out.push({ kind: "blocked", x: p[0] + spread() * 1.4, y: p[1] + spread() * 1.4, a: 0.95 })
        }
        return out
    }

    onPaint: {
        var ctx = getContext("2d"), k = width / 100
        ctx.reset()
        ctx.fillStyle = tint
        for (var i = 0; i < grains.length; i++) {
            var g = grains[i]
            if (g.kind !== "edge" && g.kind !== conn) continue
            var a = g.a
            if (conn === "connecting")
                a = 0.12 + 0.88 * Math.pow(1 - (((phase - g.at) % 1) + 1) % 1, 3)
            else if (conn !== "connected" && conn !== "blocked")
                a *= 0.65
            ctx.globalAlpha = a
            ctx.fillRect(g.x * k - 0.5, g.y * k - 0.5, 1, 1)
        }
    }
}
