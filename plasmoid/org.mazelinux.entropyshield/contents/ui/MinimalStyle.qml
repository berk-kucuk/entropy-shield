/* Style "minimal": no background, just the status dot and the city in the
 * panel's own text colour, so it sits among the panel's other widgets. */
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

    readonly property bool on: m.conn === "connected"
    implicitWidth: vertical ? 22 : row.width + 8
    implicitHeight: 22

    Row {
        id: row
        anchors.centerIn: parent
        spacing: 6
        StatusDot { anchors.verticalCenter: parent.verticalCenter; size: 7; state_: s.m.conn; ok: s.ok }
        Text {
            visible: !s.vertical
            anchors.verticalCenter: parent.verticalCenter
            text: s.m.shortText
            color: s.textColor
            opacity: s.hovered ? 1 : 0.92
            font.pixelSize: 12
            font.weight: s.on ? Font.DemiBold : Font.Normal
        }
        Text {
            visible: !s.vertical && s.on && s.showUptime && text !== ""
            anchors.verticalCenter: parent.verticalCenter
            text: s.m.uptime
            color: s.textColor
            opacity: 0.55
            font.pixelSize: 11
            font.family: "monospace"
        }
    }
}
