/*
 * Style "pill": a small pill in the panel's colours, with a live status dot, where you come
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
    property color ok: "#22c55e"
    function ink(a) { return Qt.rgba(textColor.r, textColor.g, textColor.b, a) }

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
        color: pill.ink(pill.hovered ? 0.13 : 0.07)
        border.width: 1
        border.color: pill.ink(pill.hovered ? 0.36 : 0.22)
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
                ok: pill.ok
            }

            Text {
                visible: !pill.vertical
                anchors.verticalCenter: parent.verticalCenter
                text: pill.m.shortText
                color: pill.textColor
                font.pixelSize: 11
                font.weight: Font.DemiBold
            }

            Rectangle {
                visible: !pill.vertical && pill.on && (pill.showUptime || pill.showGraph)
                anchors.verticalCenter: parent.verticalCenter
                width: 1; height: 10
                color: pill.ink(0.2)
            }

            Text {
                visible: !pill.vertical && pill.on && pill.showUptime && text !== ""
                anchors.verticalCenter: parent.verticalCenter
                text: pill.m.uptime
                color: pill.ink(0.8)
                font.pixelSize: 10
                font.family: "monospace"
            }

            Sparkline {
                visible: !pill.vertical && pill.on && pill.showGraph
                anchors.verticalCenter: parent.verticalCenter
                width: 30; height: 12
                values: pill.m.downHistory
                active: pill.on
                ok: pill.ok
                lineWidth: 1.2
                fill: false
            }
        }
    }
}
