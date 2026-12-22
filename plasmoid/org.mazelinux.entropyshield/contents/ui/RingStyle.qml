/* Style "ring": a round badge whose ring is the state: whole and green when
 * protected, a spinning amber arc while connecting, whole and red when
 * traffic is blocked, a thin grey circle when off.  The uptime can sit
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
    property color ok: "#22c55e"
    function ink(a) { return Qt.rgba(textColor.r, textColor.g, textColor.b, a) }

    readonly property bool on: m.conn === "connected"
    readonly property real d: vertical ? Math.min(width - 4, 26) : Math.max(18, Math.min(height - 6, 28))
    readonly property color tint: m.conn === "connected" ? s.ok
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
        color: s.ink(s.hovered ? 0.12 : 0)

        Canvas {
            id: ring
            anchors.fill: parent
            property real turn: 0
            onTurnChanged: requestPaint()
            Connections { target: s; function onTintChanged() { ring.requestPaint() } }
            NumberAnimation on turn {
                from: 0; to: 360; loops: Animation.Infinite
                duration: 900
                running: s.m.conn === "connecting"
            }
            onPaint: {
                var ctx = getContext("2d"); ctx.reset()
                var c = width / 2, r = c - 2.2
                ctx.lineWidth = 2.2
                ctx.lineCap = "round"
                // the track
                ctx.beginPath(); ctx.arc(c, c, r, 0, Math.PI * 2)
                ctx.strokeStyle = s.ink(s.m.conn === "disconnected" || s.m.conn === "off" ? 0.3 : 0.12)
                ctx.stroke()
                var a = turn * Math.PI / 180 - Math.PI / 2
                var span = s.m.conn === "connecting" ? 1.4
                         : s.on || s.m.conn === "blocked" ? Math.PI * 2 : 0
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
