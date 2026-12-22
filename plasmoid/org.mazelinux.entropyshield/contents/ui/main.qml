/*
 * Entropy Shield — Plasma 6 panel widget.
 *
 * In the panel: one of four styles (pill, minimal, ring, traffic), picked
 * under Configure → Appearance, showing the status, where you come out, how
 * long you have been connected and the traffic.  Its popup holds
 * the status, uptime, live traffic, a connect button, your Mullvad locations
 * and the profiles.
 *
 * It keeps no state of its own:
 *   * it reads the state file the Entropy Shield window writes in the user's
 *     runtime directory ($XDG_RUNTIME_DIR/entropy-shield/state.json), and
 *   * it runs `entropy-shield --toggle / --location <key> / --profile <name> / --show`, which
 *     hand the command to the running window (or start it).
 * The window writes its own translations into the state file, so the widget
 * speaks the app's language.
 */
import QtQuick
import QtQuick.Layouts
import org.kde.plasma.plasmoid
import org.kde.plasma.core as PlasmaCore
import org.kde.plasma.plasma5support as Plasma5Support
import org.kde.kirigami as Kirigami

PlasmoidItem {
    id: root

    // ── the model the two views read ───────────────────────────────────────
    property var st: ({})
    property bool running: st.state !== undefined
    property string conn: running ? st.state : "off"
    property var strings: st.strings || ({})
    property int now: Math.floor(Date.now() / 1000)
    property var downHistory: []
    property int lastUpdate: 0
    readonly property string where: running ? (st.where || "") : ""
    readonly property string ip: running && conn === "connected" ? (st.ip || "") : ""
    readonly property string profile: st.profile || ""
    readonly property var locations: running ? (st.locations || []) : []
    readonly property real down: st.down || 0
    readonly property real up: st.up || 0
    readonly property string modeName: st.mode === "mullvad" ? t("mullvad", "Mullvad VPN")
                                                             : t("entropy", "Entropy layers")

    function t(key, fallback) { return strings[key] || fallback }

    readonly property string stateText: !running ? t("not_running", "Entropy Shield is not running")
                                        : conn === "connected" ? t("protected", "Protected")
                                        : conn === "connecting" ? t("connecting", "Connecting…")
                                        : conn === "blocked" ? t("blocked", "Traffic blocked")
                                        : t("unprotected", "Not protected")

    // The pill: the city you come out in, or a one-word state.
    readonly property string shortText: !running ? t("off", "Off")
                                        : conn === "connected" ? (where.split(",")[0].split(" · ")[0] || t("protected", "Protected"))
                                        : conn === "connecting" ? t("connecting", "Connecting…")
                                        : conn === "blocked" ? t("blocked", "Traffic blocked")
                                        : t("off", "Off")

    readonly property string uptime: {
        if (!st.since || conn !== "connected") return ""
        var s = Math.max(0, now - st.since)
        var h = Math.floor(s / 3600), m = Math.floor(s / 60) % 60, sec = s % 60
        function two(n) { return (n < 10 ? "0" : "") + n }
        return (h > 0 ? h + ":" : "") + two(m) + ":" + two(sec)
    }

    function rate(b) {
        if (b >= 1048576) return (b / 1048576).toFixed(1) + " MB/s"
        if (b >= 1024) return Math.round(b / 1024) + " KB/s"
        return Math.round(b) + " B/s"
    }

    function shortRate(b) {
        if (b >= 1048576) return (b / 1048576).toFixed(1) + "M"
        if (b >= 1024) return Math.round(b / 1024) + "K"
        return Math.round(b) + "B"
    }

    function ingest(data) {
        st = data
        now = Math.floor(Date.now() / 1000)
        if (data.updated && data.updated !== lastUpdate) {
            lastUpdate = data.updated
            var h = downHistory.slice(-39)
            h.push(data.state === "connected" ? (data.down || 0) : 0)
            downHistory = h
        }
        if (data.state !== "connected" && downHistory.length) downHistory = []
    }

    // ── state: read the window's state file ────────────────────────────────
    readonly property string readCmd:
        'f="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/entropy-shield/state.json"; ' +
        'p=$(sed -n \'s/.*"pid": \\([0-9]*\\).*/\\1/p\' "$f" 2>/dev/null); ' +
        '[ -n "$p" ] && kill -0 "$p" 2>/dev/null && cat "$f"; true'

    Plasma5Support.DataSource {
        id: reader
        engine: "executable"
        interval: root.expanded ? 1000 : 2000
        connectedSources: [root.readCmd]
        onNewData: (source, data) => {
            var out = (data["stdout"] || "").trim()
            if (!out) { root.st = ({}); root.downHistory = []; return }
            try { root.ingest(JSON.parse(out)) } catch (e) { root.st = ({}) }
        }
    }

    // ── commands: hand them to the window ─────────────────────────────────
    Plasma5Support.DataSource {
        id: runner
        engine: "executable"
        connectedSources: []
        onNewData: (source, data) => disconnectSource(source)
        function exec(args) { connectSource("entropy-shield " + args) }
    }

    Timer {
        interval: 1000; repeat: true
        running: root.conn === "connected"
        onTriggered: root.now = Math.floor(Date.now() / 1000)
    }

    Plasmoid.icon: "entropy-shield"
    Plasmoid.backgroundHints: PlasmaCore.Types.NoBackground
    preferredRepresentation: compactRepresentation
    toolTipMainText: "Entropy Shield"
    toolTipSubText: stateText + (where ? " · " + where : "")

    Plasmoid.contextualActions: [
        PlasmaCore.Action {
            text: root.conn === "connected" || root.conn === "connecting"
                  ? root.t("disconnect", "Disconnect") : root.t("connect", "Connect")
            icon.name: "network-vpn"
            onTriggered: runner.exec("--toggle")
        },
        PlasmaCore.Action {
            text: root.t("reconnect", "Reconnect")
            icon.name: "view-refresh"
            visible: root.conn === "connected"
            onTriggered: runner.exec("--reconnect")
        },
        PlasmaCore.Action {
            text: root.t("open", "Open Entropy Shield")
            icon.name: "entropy-shield"
            onTriggered: runner.exec("--show")
        }
    ]

    compactRepresentation: CompactView {
        m: root
        vertical: Plasmoid.formFactor === PlasmaCore.Types.Vertical
        style: Plasmoid.configuration.style
        showUptime: Plasmoid.configuration.showUptime
        showGraph: Plasmoid.configuration.showGraph
        textColor: Kirigami.Theme.textColor
        Layout.minimumWidth: implicitWidth
        Layout.preferredWidth: implicitWidth
        Layout.minimumHeight: vertical ? implicitHeight : -1
        onClicked: root.expanded = !root.expanded
        onMiddleClicked: runner.exec("--toggle")
    }

    fullRepresentation: FullView {
        m: root
        Layout.minimumWidth: implicitWidth
        Layout.preferredWidth: implicitWidth
        Layout.minimumHeight: implicitHeight
        Layout.preferredHeight: implicitHeight
        onToggle: runner.exec("--toggle")
        onReconnect: runner.exec("--reconnect")
        onProfile: (key) => runner.exec("--profile " + key)
        // The key goes through a shell: only the characters a key can have.
        onLocation: (key) => { if (/^[a-z0-9][a-z0-9 -]*$/.test(key)) runner.exec("--location '" + key + "'") }
        onOpen: { runner.exec("--show"); root.expanded = false }
    }
}
