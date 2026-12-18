/* Style "stats": a two-line OLED chip, the city on top and live download and
 * upload speeds below.  On a thin panel it folds into one line. */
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
    readonly property bool tall: height >= 34
    readonly property real h: vertical ? 26 : Math.max(18, Math.min(height - 6, 38))

    implicitWidth: vertical ? 26 : body.width + 4
    implicitHeight: vertical ? 30 : 30

    function short(b) {
        if (b >= 1048576) return (b / 1048576).toFixed(1) + "M"
        if (b >= 1024) return Math.round(b / 1024) + "K"
        return Math.round(b) + "B"
    }

    Rectangle {
        id: body
        anchors.centerIn: parent
        height: s.h
        width: s.vertical ? s.h : Math.max(lines.width, 40) + 22
        radius: 8
        color: "#0a0a0a"
        border.width: 1
        border.color: s.hovered ? Qt.rgba(1, 1, 1, 0.28)
                     : s.on ? Qt.rgba(0.13, 0.77, 0.37, 0.35) : Qt.rgba(1, 1, 1, 0.13)

        StatusDot {
            visible: s.vertical
            anchors.centerIn: parent
            size: 8; state_: s.m.conn
        }

        Column {
            id: lines
            visible: !s.vertical
            anchors.centerIn: parent
            spacing: 1
            Row {
                spacing: 6
                StatusDot { anchors.verticalCenter: parent.verticalCenter; size: 6; state_: s.m.conn }
                Text {
                    text: s.m.shortText + (s.on && s.showUptime && s.m.uptime && !s.tall ? "  " + s.m.uptime : "")
                    color: "#f5f5f5"
                    font.pixelSize: s.tall ? 10 : 11
                    font.weight: Font.DemiBold
                }
                Text {
                    visible: s.tall && s.on && s.showUptime && s.m.uptime !== ""
                    text: s.m.uptime
                    color: "#6b6b6b"
                    font.pixelSize: 9; font.family: "monospace"
                    anchors.verticalCenter: parent.verticalCenter
                }
            }
            Text {
                visible: s.tall
                text: "↓ " + s.short(s.on ? s.m.down : 0) + "   ↑ " + s.short(s.on ? s.m.up : 0)
                color: s.on ? "#22c55e" : "#5e5e5e"
                font.pixelSize: 10
                font.family: "monospace"
            }
        }
    }
}
