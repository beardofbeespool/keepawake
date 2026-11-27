/*
 * Keep Awake panel widget.
 *
 * A cup in a circle. When KeepAwake is on, the circle stretches to the right into a
 * pill showing the countdown. It is only a front end: the KeepAwake app does the real
 * work. The widget reads the app's state file (every 2 s) and sends it commands with
 * `keepawake start|stop|mode ...`. Left click cycles 15 min -> 30 min -> ... ->
 * indefinitely -> off, middle click turns it off, right click opens the menu.
 */
import QtQuick
import QtQuick.Layouts
import org.kde.kirigami as Kirigami
import org.kde.plasma.core as PlasmaCore
import org.kde.plasma.plasmoid
import org.kde.plasma.plasma5support as P5Support

PlasmoidItem {
    id: root

    // ---- state (mirrors the app) ----
    property bool appRunning: false   // the app wrote its state file in the last 15 s
    property bool awake: false
    property bool indefinite: false
    property real deadline: 0         // epoch seconds
    property real remaining: 0        // seconds left, updated every second
    property int stepIndex: -1        // which duration a click cycle is on
    property real quietUntil: 0       // ignore the state file briefly after our own click
    property int polls: 0

    readonly property color amber: "#e8a33d"
    readonly property color grey: "#9aa0a6"

    readonly property var durations: [
        { label: "15 minutes", arg: "15" },
        { label: "30 minutes", arg: "30" },
        { label: "1 hour", arg: "60" },
        { label: "2 hours", arg: "120" },
        { label: "4 hours", arg: "240" },
        { label: "8 hours", arg: "480" },
        { label: "Indefinitely", arg: "inf" }
    ]

    readonly property string readCmd:
        'cat "$XDG_RUNTIME_DIR/keepawake.state" 2>/dev/null || echo missing'

    // Run the keepawake command; if the app is not running this starts it (detached).
    function ctl(args) {
        return 'K="$(command -v keepawake || echo "$HOME/.local/bin/keepawake")"; '
            + 'setsid -f "$K" ' + args + ' >/dev/null 2>&1'
    }

    function fmt(seconds) {
        var s = Math.max(0, Math.round(seconds))
        var h = Math.floor(s / 3600)
        var m = Math.floor((s % 3600) / 60)
        var sec = s % 60
        var pad = function (n) { return (n < 10 ? "0" : "") + n }
        return h > 0 ? (h + ":" + pad(m) + ":" + pad(sec)) : (m + ":" + pad(sec))
    }

    readonly property string labelText: !awake ? "" : (indefinite ? "∞" : fmt(remaining))

    function parseState(text) {
        if (Date.now() / 1000 < quietUntil)
            return
        // Formats: "off TS", "on inf TS", "on DEADLINE TS" (TS = heartbeat time)
        var parts = (text || "").trim().split(/\s+/)
        var ts = parseFloat(parts[parts.length - 1])
        var now = Date.now() / 1000
        if ((parts[0] !== "on" && parts[0] !== "off") || isNaN(ts) || now - ts > 15) {
            appRunning = false
            awake = false
            stepIndex = -1
            return
        }
        appRunning = true
        if (parts[0] === "off") {
            awake = false
            stepIndex = -1
        } else {
            awake = true
            indefinite = (parts[1] === "inf")
            deadline = indefinite ? 0 : parseFloat(parts[1])
        }
        tick()
    }

    function tick() {
        if (awake && !indefinite) {
            remaining = deadline - Date.now() / 1000
            if (remaining <= 0) {
                awake = false
                stepIndex = -1
            }
        }
    }

    // ---- actions ----
    function startArg(arg, idx) {
        // Update the display right away; the app confirms through its state file.
        awake = true
        appRunning = true
        indefinite = (arg === "inf")
        deadline = indefinite ? 0 : Date.now() / 1000 + parseInt(arg) * 60
        stepIndex = idx
        quietUntil = Date.now() / 1000 + 1.5
        tick()
        sh.run(ctl("start " + arg))
    }

    function stopNow() {
        awake = false
        stepIndex = -1
        quietUntil = Date.now() / 1000 + 1.5
        sh.run(ctl("stop"))
    }

    function cycle() {
        if (!awake) {
            startArg(durations[0].arg, 0)
        } else if (stepIndex < 0 || stepIndex + 1 >= durations.length) {
            stopNow()
        } else {
            startArg(durations[stepIndex + 1].arg, stepIndex + 1)
        }
    }

    function setMode(mode) {
        sh.run(ctl("mode " + mode))
    }

    P5Support.DataSource {
        id: sh
        engine: "executable"
        connectedSources: []
        onNewData: (sourceName, data) => {
            disconnectSource(sourceName)
            if (sourceName === root.readCmd)
                root.parseState(data["exit code"] === 0 ? data["stdout"] : "")
        }
        function run(cmd) {
            connectSource(cmd)
        }
    }

    Timer {
        interval: 1000
        running: true
        repeat: true
        triggeredOnStart: true
        onTriggered: {
            root.tick()
            if (root.polls++ % 2 === 0)
                sh.run(root.readCmd)
        }
    }

    // ---- look ----
    preferredRepresentation: fullRepresentation
    toolTipMainText: "Keep Awake"
    toolTipSubText: !appRunning ? "The KeepAwake app is not running. Click to start it."
        : (!awake ? "Not keeping awake. Click to start."
        : (indefinite ? "Keeping awake until turned off"
        : "Keeping awake: " + fmt(remaining) + " left"))

    Plasmoid.contextualActions: [
        PlasmaCore.Action { text: "15 minutes"; onTriggered: root.startArg("15", 0) },
        PlasmaCore.Action { text: "30 minutes"; onTriggered: root.startArg("30", 1) },
        PlasmaCore.Action { text: "1 hour"; onTriggered: root.startArg("60", 2) },
        PlasmaCore.Action { text: "2 hours"; onTriggered: root.startArg("120", 3) },
        PlasmaCore.Action { text: "4 hours"; onTriggered: root.startArg("240", 4) },
        PlasmaCore.Action { text: "8 hours"; onTriggered: root.startArg("480", 5) },
        PlasmaCore.Action { text: "Indefinitely"; onTriggered: root.startArg("inf", 6) },
        PlasmaCore.Action { isSeparator: true },
        PlasmaCore.Action { text: "Turn off"; enabled: root.awake; onTriggered: root.stopNow() },
        PlasmaCore.Action { isSeparator: true },
        PlasmaCore.Action { text: "Show in tray instead"; onTriggered: root.setMode("tray") }
    ]

    fullRepresentation: MouseArea {
        id: area
        hoverEnabled: true
        acceptedButtons: Qt.LeftButton | Qt.MiddleButton

        readonly property bool vertical: Plasmoid.formFactor === PlasmaCore.Types.Vertical
        readonly property real thickness: Math.max(16, (vertical ? width : height) - 6)

        Layout.minimumWidth: pill.width
        Layout.preferredWidth: pill.width
        Layout.minimumHeight: Kirigami.Units.iconSizes.small
        Layout.fillHeight: !vertical
        Layout.fillWidth: false

        onClicked: (mouse) => {
            if (mouse.button === Qt.MiddleButton)
                root.stopNow()
            else
                root.cycle()
        }

        Rectangle {
            id: pill
            x: area.vertical ? (area.width - width) / 2 : 0
            y: (area.height - height) / 2
            height: area.thickness
            // A circle when off; stretches right to hold the countdown when on.
            width: (root.awake && !area.vertical)
                ? height + label.implicitWidth + height * 0.25 - 2
                : height
            radius: height / 2
            clip: true
            color: area.containsMouse ? Qt.rgba(root.amber.r, root.amber.g, root.amber.b, 0.15)
                                      : "transparent"
            border.width: 2
            border.color: root.awake ? root.amber : (root.appRunning ? root.grey : Qt.darker(root.grey, 1.6))

            Behavior on width {
                NumberAnimation { duration: 200; easing.type: Easing.OutCubic }
            }

            Kirigami.Icon {
                x: (pill.height - width) / 2
                anchors.verticalCenter: parent.verticalCenter
                width: pill.height * 0.58
                height: width
                source: Qt.resolvedUrl("../icons/" + (root.awake ? "cup-filled.svg" : "cup.svg"))
                isMask: true
                color: pill.border.color
            }

            Text {
                id: label
                x: pill.height - 2
                anchors.verticalCenter: parent.verticalCenter
                text: root.labelText
                color: root.amber
                font.bold: true
                font.pixelSize: Math.round(pill.height * 0.48)
            }
        }
    }
}
