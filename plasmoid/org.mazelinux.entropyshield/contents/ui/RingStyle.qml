/* Style "ring": a round OLED badge whose ring is the state: a slowly turning
 * green arc when protected, a spinning amber arc while connecting, solid red
 * when traffic is blocked, a thin grey circle when off.  The uptime can sit
 * beside it. */
import QtQuick

Item {
    id: s
    property var m
    property bool vertical: false
    property bool hovered: false
    property bool showUptime: true
    property bool showGraph: true
    property color textColor: "#f5f5f5"

    readonly property bool on: m.conn === "connected"
    readonly property real d: vertical ? Math.min(width - 4, 26) : Math.max(18, Math.min(height - 6, 28))
    readonly property color tint: m.conn === "connected" ? "#22c55e"
                                : m.conn === "connecting" ? "#eab308"
                                : m.conn === "blocked" ? "#ef4444" : "#5e5e5e"
    readonly property bool withText: !vertical && on && showUptime && m.uptime !== ""

    implicitWidth: vertical ? 26 : d + (withText ? label.width + 8 : 0) + 4
    implicitHeight: vertical ? d + 4 : 28

    Rectangle {
        id: badge
        x: 2
        anchors.verticalCenter: parent.verticalCenter
        width: s.d; height: s.d; radius: s.d / 2
        color: "#0a0a0a"
        border.width: s.hovered ? 1 : 0
        border.color: Qt.rgba(1, 1, 1, 0.25)

        Canvas {
            id: ring
            anchors.fill: parent
            property real turn: 0
            onTurnChanged: requestPaint()
            Connections { target: s; function onTintChanged() { ring.requestPaint() } }
            NumberAnimation on turn {
                from: 0; to: 360; loops: Animation.Infinite
                duration: s.m.conn === "connecting" ? 900 : 6000
                running: s.m.conn === "connecting" || s.m.conn === "connected"
            }
            onPaint: {
                var ctx = getContext("2d"); ctx.reset()
                var c = width / 2, r = c - 2.2
                ctx.lineWidth = 2.2
                ctx.lineCap = "round"
                // the track
                ctx.beginPath(); ctx.arc(c, c, r, 0, Math.PI * 2)
                ctx.strokeStyle = Qt.rgba(1, 1, 1, s.m.conn === "disconnected" || s.m.conn === "off" ? 0.22 : 0.08)
                ctx.stroke()
                var a = turn * Math.PI / 180 - Math.PI / 2
                var span = s.m.conn === "connecting" ? 1.4 : s.m.conn === "connected" ? 4.6
                         : s.m.conn === "blocked" ? Math.PI * 2 : 0
                if (span > 0) {
                    ctx.beginPath(); ctx.arc(c, c, r, a, a + span)
                    ctx.strokeStyle = s.tint
                    ctx.stroke()
                }
            }
        }
        Rectangle {
            anchors.centerIn: parent
            width: s.d * 0.26; height: width; radius: width / 2
            color: s.tint
        }
    }

    Text {
        id: label
        visible: s.withText
        anchors { left: badge.right; leftMargin: 7; verticalCenter: parent.verticalCenter }
        text: s.m.uptime
        color: s.textColor
        font.pixelSize: 11
        font.family: "monospace"
    }
}
