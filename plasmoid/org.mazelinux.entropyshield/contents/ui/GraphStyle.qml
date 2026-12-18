/* Style "graph": an OLED chip led by a wide live traffic graph, with the
 * status dot and the uptime (or the state) beside it. */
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
    readonly property real h: vertical ? 26 : Math.max(18, Math.min(height - 6, 30))

    implicitWidth: vertical ? 26 : body.width + 4
    implicitHeight: 30

    Rectangle {
        id: body
        anchors.centerIn: parent
        height: s.h
        width: s.vertical ? s.h : row.width + 18
        radius: 8
        color: "#0a0a0a"
        border.width: 1
        border.color: s.hovered ? Qt.rgba(1, 1, 1, 0.28)
                     : s.on ? Qt.rgba(0.13, 0.77, 0.37, 0.35) : Qt.rgba(1, 1, 1, 0.13)
        Behavior on width { NumberAnimation { duration: 220; easing.type: Easing.OutCubic } }

        StatusDot {
            visible: s.vertical
            anchors.centerIn: parent
            size: 7; state_: s.m.conn
        }

        Row {
            id: row
            visible: !s.vertical
            anchors.centerIn: parent
            spacing: 8

            // The graph, in its own inset well.
            Rectangle {
                anchors.verticalCenter: parent.verticalCenter
                width: 58; height: s.h - 8
                radius: 5
                color: "#060606"
                clip: true
                Sparkline {
                    anchors { fill: parent; margins: 1; topMargin: 3 }
                    values: s.m.downHistory
                    active: s.on
                    lineWidth: 1.3
                }
            }
            StatusDot { anchors.verticalCenter: parent.verticalCenter; size: 7; state_: s.m.conn }
            Text {
                anchors.verticalCenter: parent.verticalCenter
                text: s.on && s.showUptime && s.m.uptime ? s.m.uptime : s.m.shortText
                color: s.on ? "#f5f5f5" : "#a3a3a3"
                font.pixelSize: 11
                font.family: s.on && s.showUptime && s.m.uptime ? "monospace" : ""
                font.weight: Font.DemiBold
            }
        }
    }
}
