/* Style "traffic": a live traffic line with the download and upload speeds
 * beside it, in the panel's own colours.  Not connected, it is the status dot
 * and a word. */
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
    readonly property bool tall: height >= 26

    implicitWidth: vertical ? 22 : row.width + 8
    implicitHeight: 26

    StatusDot {
        visible: s.vertical
        anchors.centerIn: parent
        size: 8; state_: s.m.conn; ok: s.ok
    }

    Row {
        id: row
        visible: !s.vertical
        anchors.centerIn: parent
        spacing: 7

        Sparkline {
            visible: s.on
            anchors.verticalCenter: parent.verticalCenter
            width: 46; height: Math.min(18, s.height - 6)
            values: s.m.downHistory
            active: s.on
            ok: s.ok
            lineWidth: 1.4
        }
        Column {
            visible: s.on
            anchors.verticalCenter: parent.verticalCenter
            // As wide as the longest figure, so the panel does not shift about.
            width: widest.width
            TextMetrics { id: widest; font: downText.font; text: "↓ 1023K" }
            Text {
                id: downText
                text: "↓ " + s.m.shortRate(s.m.down)
                color: s.textColor
                font.pixelSize: s.tall ? 10 : 11
            }
            Text {
                visible: s.tall
                text: "↑ " + s.m.shortRate(s.m.up)
                color: s.textColor
                opacity: 0.7
                font.pixelSize: 10
            }
        }
        StatusDot {
            visible: !s.on
            anchors.verticalCenter: parent.verticalCenter
            size: 7; state_: s.m.conn; ok: s.ok
        }
        Text {
            visible: !s.on
            anchors.verticalCenter: parent.verticalCenter
            text: s.m.shortText
            color: s.textColor
            font.pixelSize: 12
        }
    }
}
