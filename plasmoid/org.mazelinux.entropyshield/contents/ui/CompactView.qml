/* What sits in the panel: one of the styles, picked in the widget's
 * Configure page, plus the clicks. */
import QtQuick

Item {
    id: view
    property var m
    property bool vertical: false
    property string style: "pill"
    property bool showUptime: true
    property bool showGraph: true
    property color textColor: "#f5f5f5"
    signal clicked()
    signal middleClicked()

    readonly property var sources: ({
        "pill": "PillStyle.qml", "minimal": "MinimalStyle.qml", "ring": "RingStyle.qml",
        "stats": "StatsStyle.qml", "graph": "GraphStyle.qml"
    })

    implicitWidth: loader.item ? loader.item.implicitWidth : 26
    implicitHeight: loader.item ? loader.item.implicitHeight : 26

    Loader {
        id: loader
        anchors.fill: parent
        source: view.sources[view.style] || "PillStyle.qml"
        onLoaded: {
            item.m = Qt.binding(() => view.m)
            item.vertical = Qt.binding(() => view.vertical)
            item.hovered = Qt.binding(() => mouse.containsMouse)
            item.showUptime = Qt.binding(() => view.showUptime)
            item.showGraph = Qt.binding(() => view.showGraph)
            item.textColor = Qt.binding(() => view.textColor)
        }
    }

    MouseArea {
        id: mouse
        anchors.fill: parent
        hoverEnabled: true
        acceptedButtons: Qt.LeftButton | Qt.MiddleButton
        cursorShape: Qt.PointingHandCursor
        onClicked: (e) => e.button === Qt.MiddleButton ? view.middleClicked() : view.clicked()
    }
}
