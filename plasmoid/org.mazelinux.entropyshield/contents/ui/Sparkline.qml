/* A smooth traffic line, scaled to its own peak, with an optional soft fill. */
import QtQuick

Canvas {
    id: c
    property var values: []
    property bool active: true
    property bool fill: true
    property real lineWidth: 1.6
    property color ok: "#22c55e"
    property color tint: active ? ok : Qt.rgba(0.5, 0.5, 0.5, 0.5)

    onValuesChanged: requestPaint()
    onActiveChanged: requestPaint()
    onTintChanged: requestPaint()
    onWidthChanged: requestPaint()
    onHeightChanged: requestPaint()

    onPaint: {
        var ctx = getContext("2d")
        ctx.reset()
        var v = values || []
        var n = Math.max(v.length, 2)
        var peak = 1
        for (var i = 0; i < v.length; i++) peak = Math.max(peak, v[i])
        var pad = lineWidth
        function y(k) {
            var val = k < v.length ? v[k] : 0
            return height - pad - (active ? (val / peak) : 0) * (height - 2 * pad)
        }
        function x(k) { return k * (width / (n - 1)) }
        ctx.beginPath()
        ctx.moveTo(0, y(0))
        for (var k = 1; k < n; k++) {
            var mx = (x(k - 1) + x(k)) / 2
            ctx.bezierCurveTo(mx, y(k - 1), mx, y(k), x(k), y(k))
        }
        ctx.lineWidth = lineWidth
        ctx.strokeStyle = tint
        ctx.lineJoin = "round"
        ctx.stroke()
        if (fill && active) {
            ctx.lineTo(width, height)
            ctx.lineTo(0, height)
            ctx.closePath()
            var g = ctx.createLinearGradient(0, 0, 0, height)
            g.addColorStop(0, Qt.rgba(0.13, 0.77, 0.37, 0.30))
            g.addColorStop(1, Qt.rgba(0.13, 0.77, 0.37, 0.0))
            ctx.fillStyle = g
            ctx.fill()
        }
    }
}
