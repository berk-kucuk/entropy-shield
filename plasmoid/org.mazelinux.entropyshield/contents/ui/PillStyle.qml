/*
 * Style "pill": a small OLED pill with a live status dot, where you come
 * out and how long you have been connected, plus a tiny traffic line.
 * On a vertical panel it shrinks to the dot alone.
 */
import QtQuick

Item {
    id: pill

    property var m                       // the model: main.qml's root
    property bool vertical: false
    property bool hovered: false
    property bool showUptime: true
    property bool showGraph: true
    property color textColor: "#f5f5f5"

    readonly property bool on: m.conn === "connected"
    readonly property real pillH: vertical ? Math.min(width - 4, 26) : Math.max(18, Math.min(height - 8, 26))

    implicitWidth: vertical ? 26 : body.width + 4
    implicitHeight: vertical ? pillH + 4 : 26

    Rectangle {
        id: body
        anchors.centerIn: parent
        height: pill.pillH
        width: pill.vertical ? pill.pillH : row.width + 22
        radius: height / 2
        color: "#0a0a0a"
        border.width: 1
        border.color: pill.hovered ? Qt.rgba(1, 1, 1, 0.28)
                     : pill.on ? Qt.rgba(0.13, 0.77, 0.37, 0.35) : Qt.rgba(1, 1, 1, 0.13)
        Behavior on border.color { ColorAnimation { duration: 200 } }
        Behavior on width { NumberAnimation { duration: 220; easing.type: Easing.OutCubic } }

        Row {
            id: row
            anchors.centerIn: parent
            spacing: 7

            StatusDot {
                anchors.verticalCenter: parent.verticalCenter
                size: 8
                state_: pill.m.conn
            }

            Text {
                visible: !pill.vertical
                anchors.verticalCenter: parent.verticalCenter
                text: pill.m.shortText
                color: "#f5f5f5"
                font.pixelSize: 11
                font.weight: Font.DemiBold
            }

            Rectangle {
                visible: !pill.vertical && pill.on && (pill.showUptime || pill.showGraph)
                anchors.verticalCenter: parent.verticalCenter
                width: 1; height: 10
                color: Qt.rgba(1, 1, 1, 0.16)
            }

            Text {
                visible: !pill.vertical && pill.on && pill.showUptime && text !== ""
                anchors.verticalCenter: parent.verticalCenter
                text: pill.m.uptime
                color: "#22c55e"
                font.pixelSize: 10
                font.family: "monospace"
            }

            Sparkline {
                visible: !pill.vertical && pill.on && pill.showGraph
                anchors.verticalCenter: parent.verticalCenter
                width: 30; height: 12
                values: pill.m.downHistory
                active: pill.on
                lineWidth: 1.2
                fill: false
            }
        }
    }
}
