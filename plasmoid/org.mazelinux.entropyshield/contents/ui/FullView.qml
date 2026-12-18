/*
 * The popup: an OLED card with the status, where you come out, how long you
 * have been connected, live traffic, one big connect button and the profiles.
 */
import QtQuick
import QtQuick.Layouts

Rectangle {
    id: card

    property var m
    signal toggle()
    signal profile(string key)
    signal open()

    readonly property bool on: m.conn === "connected"
    readonly property bool busy: m.conn === "connecting"
    readonly property color dim: "#6b6b6b"
    readonly property color muted: "#a3a3a3"
    readonly property color line: Qt.rgba(1, 1, 1, 0.09)

    implicitWidth: 340
    clip: true
    implicitHeight: col.implicitHeight + 36
    color: "#050505"
    radius: 16
    border.width: 1
    border.color: line

    // A soft glow behind the status when protected.
    Rectangle {
        anchors.horizontalCenter: parent.horizontalCenter
        y: -60
        width: parent.width * 1.1; height: 180
        radius: height / 2
        opacity: card.on ? 0.55 : card.m.conn === "blocked" ? 0.4 : 0
        Behavior on opacity { NumberAnimation { duration: 400 } }
        gradient: Gradient {
            GradientStop { position: 0; color: card.m.conn === "blocked" ? Qt.rgba(0.94, 0.27, 0.27, 0.18)
                                                                         : Qt.rgba(0.13, 0.77, 0.37, 0.16) }
            GradientStop { position: 1; color: "transparent" }
        }
    }

    ColumnLayout {
        id: col
        anchors { left: parent.left; right: parent.right; top: parent.top; margins: 18 }
        spacing: 14

        // ── header ───────────────────────────────────────────────
        RowLayout {
            Layout.fillWidth: true
            Text {
                text: "ENTROPY SHIELD"
                color: card.dim
                font.pixelSize: 10; font.weight: Font.Bold; font.letterSpacing: 1.6
                Layout.fillWidth: true
            }
            Rectangle {
                visible: card.m.running
                implicitWidth: modeText.implicitWidth + 16; implicitHeight: 20
                radius: 10
                color: "transparent"
                border.width: 1; border.color: card.line
                Text {
                    id: modeText
                    anchors.centerIn: parent
                    text: card.m.modeName
                    color: card.muted
                    font.pixelSize: 10; font.weight: Font.DemiBold
                }
            }
        }

        // ── status ───────────────────────────────────────────────
        RowLayout {
            Layout.fillWidth: true
            spacing: 12
            Item {
                Layout.preferredWidth: 14; Layout.preferredHeight: 14
                Layout.alignment: Qt.AlignTop
                Layout.topMargin: 8
                StatusDot { anchors.centerIn: parent; size: 12; state_: card.m.conn }
            }
            ColumnLayout {
                spacing: 3
                Layout.fillWidth: true
                Text {
                    text: card.m.stateText
                    color: card.on ? "#22c55e" : card.m.conn === "blocked" ? "#f87171" : "#f5f5f5"
                    font.pixelSize: 24; font.weight: Font.Bold
                    Layout.fillWidth: true
                    elide: Text.ElideRight
                }
                Text {
                    visible: text !== ""
                    text: card.m.where
                    color: card.muted
                    font.pixelSize: 12
                    Layout.fillWidth: true
                    elide: Text.ElideRight
                }
                Text {
                    visible: text !== ""
                    text: card.m.ip
                    color: card.dim
                    font.pixelSize: 11; font.family: "monospace"
                }
            }
        }

        // ── uptime and traffic ───────────────────────────────────
        Rectangle {
            visible: card.m.running
            Layout.fillWidth: true
            implicitHeight: 104
            radius: 12
            color: "#0c0c0c"
            border.width: 1; border.color: card.line

            ColumnLayout {
                anchors { fill: parent; margins: 12 }
                spacing: 6
                RowLayout {
                    Layout.fillWidth: true
                    ColumnLayout {
                        spacing: 1
                        Text { text: card.m.t("uptime", "Connected for"); color: card.dim; font.pixelSize: 10 }
                        Text {
                            text: card.on ? card.m.uptime : "––:––"
                            color: card.on ? "#f5f5f5" : card.dim
                            font.pixelSize: 17; font.family: "monospace"; font.weight: Font.DemiBold
                        }
                    }
                    Item { Layout.fillWidth: true }
                    ColumnLayout {
                        spacing: 1
                        Text {
                            text: "↓ " + card.m.rate(card.on ? card.m.down : 0)
                            color: card.on ? "#22c55e" : card.dim
                            font.pixelSize: 12; font.family: "monospace"
                            Layout.alignment: Qt.AlignRight
                        }
                        Text {
                            text: "↑ " + card.m.rate(card.on ? card.m.up : 0)
                            color: card.muted
                            font.pixelSize: 12; font.family: "monospace"
                            Layout.alignment: Qt.AlignRight
                        }
                    }
                }
                Sparkline {
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    values: card.m.downHistory
                    active: card.on
                }
            }
        }

        // ── connect ──────────────────────────────────────────────
        Rectangle {
            id: btn
            Layout.fillWidth: true
            implicitHeight: 44
            radius: 12
            readonly property bool stop: card.on || card.busy || card.m.conn === "blocked"
            color: !card.m.running ? "#f5f5f5"
                 : stop ? (btnMouse.containsMouse ? "#1a0b0b" : "#0f0f0f")
                 : (btnMouse.containsMouse ? "#ffffff" : "#ececec")
            border.width: stop ? 1 : 0
            border.color: Qt.rgba(0.94, 0.27, 0.27, btnMouse.containsMouse ? 0.7 : 0.4)
            Behavior on color { ColorAnimation { duration: 150 } }
            Text {
                anchors.centerIn: parent
                text: !card.m.running ? card.m.t("start", "Start Entropy Shield")
                     : btn.stop ? card.m.t("disconnect", "Disconnect") : card.m.t("connect", "Connect")
                color: btn.stop && card.m.running ? "#fca5a5" : "#0a0a0a"
                font.pixelSize: 14; font.weight: Font.Bold
            }
            MouseArea {
                id: btnMouse
                anchors.fill: parent
                hoverEnabled: true
                cursorShape: Qt.PointingHandCursor
                onClicked: card.m.running ? card.toggle() : card.open()
            }
        }

        // ── profiles ─────────────────────────────────────────────
        ColumnLayout {
            visible: card.m.running
            Layout.fillWidth: true
            spacing: 7
            Text {
                text: card.m.t("profiles", "Profiles").toUpperCase()
                color: card.dim
                font.pixelSize: 10; font.weight: Font.Bold; font.letterSpacing: 1.4
            }
            Rectangle {
                Layout.fillWidth: true
                implicitHeight: 36
                radius: 10
                color: "#0c0c0c"
                border.width: 1; border.color: card.line
                RowLayout {
                    anchors { fill: parent; margins: 3 }
                    spacing: 3
                    Repeater {
                        model: [["everyday", "Everyday"], ["private", "Private"], ["maximum", "Maximum"]]
                        delegate: Rectangle {
                            required property var modelData
                            readonly property bool sel: card.m.profile === modelData[0]
                            Layout.fillWidth: true
                            Layout.fillHeight: true
                            radius: 8
                            color: sel ? "#1c1c1c" : segMouse.containsMouse ? "#141414" : "transparent"
                            border.width: sel ? 1 : 0
                            border.color: Qt.rgba(0.13, 0.77, 0.37, 0.45)
                            Behavior on color { ColorAnimation { duration: 120 } }
                            Text {
                                anchors.centerIn: parent
                                text: card.m.t(modelData[0], modelData[1])
                                color: parent.sel ? "#f5f5f5" : card.muted
                                font.pixelSize: 12
                                font.weight: parent.sel ? Font.Bold : Font.Normal
                            }
                            MouseArea {
                                id: segMouse
                                anchors.fill: parent
                                hoverEnabled: true
                                cursorShape: Qt.PointingHandCursor
                                onClicked: card.profile(modelData[0])
                            }
                        }
                    }
                }
            }
        }

        // ── footer ───────────────────────────────────────────────
        Text {
            visible: card.m.running
            Layout.alignment: Qt.AlignRight
            text: card.m.t("open", "Open Entropy Shield") + "  ↗"
            color: openMouse.containsMouse ? "#f5f5f5" : card.muted
            font.pixelSize: 11
            MouseArea {
                id: openMouse
                anchors.fill: parent
                hoverEnabled: true
                cursorShape: Qt.PointingHandCursor
                onClicked: card.open()
            }
        }
    }
}
