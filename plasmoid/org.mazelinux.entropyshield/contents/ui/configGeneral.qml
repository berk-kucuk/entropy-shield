/* Configure → Appearance: pick how the widget looks in the panel.  Every
 * choice is a live preview drawn by the same component the panel uses. */
import QtQuick
import QtQuick.Layouts
import QtQuick.Controls as QQC2
import org.kde.kirigami as Kirigami
import org.kde.kcmutils as KCM

KCM.SimpleKCM {
    id: page

    property string cfg_style: "pill"
    property bool cfg_showUptime: true
    property bool cfg_showGraph: true
    // Plasma also hands the defaults over; declaring them keeps it quiet.
    property string cfg_styleDefault: "pill"
    property bool cfg_showUptimeDefault: true
    property bool cfg_showGraphDefault: true

    readonly property bool tr: Qt.locale().name.startsWith("tr")
    function loc(en, trText) { return tr ? trText : en }

    readonly property var styles: [
        ["pill", loc("Pill", "Hap"), loc("Dot, city, uptime and a small traffic line", "Nokta, şehir, süre ve küçük trafik çizgisi")],
        ["minimal", loc("Minimal", "Sade"), loc("No background, in the panel's own colours", "Arka plansız, panelin kendi renklerinde")],
        ["ring", loc("Ring", "Halka"), loc("A round badge whose ring shows the state", "Halkası durumu gösteren yuvarlak rozet")],
        ["stats", loc("Stats", "İstatistik"), loc("City above, live speeds below", "Üstte şehir, altta canlı hızlar")],
        ["graph", loc("Graph", "Grafik"), loc("A live traffic graph with the uptime", "Süreyle birlikte canlı trafik grafiği")]
    ]

    // A sample to draw the previews with: connected, moving traffic.
    QtObject {
        id: sample
        property string conn: "connected"
        property string shortText: "Zurich"
        property string uptime: "1:02:05"
        property real down: 566000
        property real up: 46000
        property var downHistory: [120, 300, 250, 600, 420, 380, 700, 520, 450, 900, 610, 566, 480, 530, 620, 580, 700, 566]
    }

    ColumnLayout {
        spacing: Kirigami.Units.largeSpacing

        Kirigami.Heading {
            level: 4
            text: page.loc("Panel style", "Panel görünümü")
        }

        GridLayout {
            columns: 2
            columnSpacing: Kirigami.Units.largeSpacing
            rowSpacing: Kirigami.Units.largeSpacing
            Layout.fillWidth: true

            Repeater {
                model: page.styles
                delegate: Rectangle {
                    id: card
                    required property var modelData
                    readonly property bool sel: page.cfg_style === modelData[0]
                    Layout.fillWidth: true
                    Layout.preferredWidth: Kirigami.Units.gridUnit * 14
                    implicitHeight: Kirigami.Units.gridUnit * 6.5
                    radius: 10
                    color: Kirigami.Theme.backgroundColor
                    border.width: sel ? 2 : 1
                    border.color: sel ? Kirigami.Theme.highlightColor
                                      : hover.containsMouse ? Kirigami.Theme.hoverColor
                                      : Qt.rgba(Kirigami.Theme.textColor.r, Kirigami.Theme.textColor.g,
                                                Kirigami.Theme.textColor.b, 0.15)

                    // A strip of panel to show the style in.
                    Rectangle {
                        id: strip
                        anchors { left: parent.left; right: parent.right; top: parent.top; margins: 8 }
                        height: 44
                        radius: 6
                        color: "#1b1d21"
                        CompactView {
                            anchors.centerIn: parent
                            height: 40
                            width: implicitWidth
                            m: sample
                            style: card.modelData[0]
                            showUptime: page.cfg_showUptime
                            showGraph: page.cfg_showGraph
                            textColor: "#eeeeee"
                            enabled: false
                        }
                    }
                    ColumnLayout {
                        anchors { left: parent.left; right: parent.right; top: strip.bottom
                                  margins: 8; topMargin: 6 }
                        spacing: 0
                        QQC2.RadioButton {
                            text: card.modelData[1]
                            checked: card.sel
                            font.bold: true
                            onToggled: page.cfg_style = card.modelData[0]
                        }
                        QQC2.Label {
                            text: card.modelData[2]
                            opacity: 0.65
                            font: Kirigami.Theme.smallFont
                            wrapMode: Text.WordWrap
                            Layout.fillWidth: true
                            Layout.leftMargin: Kirigami.Units.gridUnit * 1.5
                        }
                    }
                    MouseArea {
                        id: hover
                        anchors.fill: parent
                        hoverEnabled: true
                        z: -1
                        onClicked: page.cfg_style = card.modelData[0]
                    }
                }
            }
        }

        Kirigami.Separator { Layout.fillWidth: true }

        QQC2.CheckBox {
            text: page.loc("Show how long you have been connected", "Bağlı kalınan süreyi göster")
            checked: page.cfg_showUptime
            onToggled: page.cfg_showUptime = checked
        }
        QQC2.CheckBox {
            text: page.loc("Show the traffic line (Pill style)", "Trafik çizgisini göster (Hap görünümü)")
            checked: page.cfg_showGraph
            onToggled: page.cfg_showGraph = checked
        }
    }
}
