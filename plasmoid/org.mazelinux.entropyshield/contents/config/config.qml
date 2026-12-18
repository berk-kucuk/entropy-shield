import QtQuick
import org.kde.plasma.configuration

ConfigModel {
    ConfigCategory {
        name: Qt.locale().name.startsWith("tr") ? "Görünüm" : "Appearance"
        icon: "preferences-desktop-theme-global"
        source: "configGeneral.qml"
    }
}
