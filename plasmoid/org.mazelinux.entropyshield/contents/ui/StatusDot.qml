/* A status dot: green with a slow halo when protected, a breathing amber
 * while connecting, red when traffic is blocked, grey otherwise. */
import QtQuick

Item {
    id: dot
    property real size: 8
    property string state_: "off"

    readonly property color tint: state_ === "connected" ? "#22c55e"
                                : state_ === "connecting" ? "#eab308"
                                : state_ === "blocked" ? "#ef4444" : "#5e5e5e"
    width: size; height: size

    Rectangle {
        id: halo
        anchors.centerIn: parent
        width: dot.size; height: dot.size; radius: width / 2
        color: "transparent"
        border.width: 1.5
        border.color: dot.tint
        opacity: 0
        visible: dot.state_ === "connected" || dot.state_ === "blocked"
        SequentialAnimation on scale {
            running: halo.visible; loops: Animation.Infinite
            NumberAnimation { from: 1; to: 2.6; duration: 1800; easing.type: Easing.OutCubic }
            PauseAnimation { duration: 600 }
        }
        SequentialAnimation on opacity {
            running: halo.visible; loops: Animation.Infinite
            NumberAnimation { from: 0.7; to: 0; duration: 1800; easing.type: Easing.OutCubic }
            PauseAnimation { duration: 600 }
        }
    }

    Rectangle {
        anchors.fill: parent
        radius: width / 2
        color: dot.tint
        Behavior on color { ColorAnimation { duration: 250 } }
        SequentialAnimation on opacity {
            running: dot.state_ === "connecting"; loops: Animation.Infinite
            NumberAnimation { to: 0.3; duration: 600; easing.type: Easing.InOutSine }
            NumberAnimation { to: 1; duration: 600; easing.type: Easing.InOutSine }
            onRunningChanged: if (!running) parent.opacity = 1
        }
    }
}
