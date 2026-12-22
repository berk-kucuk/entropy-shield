import QtQuick
import org.kde.plasma.configuration
import "../ui/strings.js" as Strings

ConfigModel {
    ConfigCategory {
        name: Strings.tr("Appearance", Qt.locale().name)
        icon: "preferences-desktop-theme-global"
        source: "configGeneral.qml"
    }
}
