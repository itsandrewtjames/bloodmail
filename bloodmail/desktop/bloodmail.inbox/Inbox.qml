import QtQuick
import Quickshell
import Quickshell.Io
import qs.Ui

BarWidget {
    id: root
    moduleName: "bloodmail.inbox"
    implicitWidth: button.implicitWidth
    implicitHeight: button.implicitHeight
    readonly property string launcher: decodeURIComponent(Qt.resolvedUrl("launch").toString().replace(/^file:\/\//, ""))
    property bool missing: false

    Process {
        id: status
        command: [root.launcher, "status"]
        stdout: SplitParser {
            onRead: data => { root.missing = data.trim() === "missing" }
        }
    }
    Timer {
        interval: 60000
        triggeredOnStart: true
        running: true
        repeat: true
        onTriggered: { if (!status.running) status.running = true }
    }
    WidgetButton {
        id: button
        anchors.fill: parent
        bar: root.bar
        text: root.missing ? "󰇮 ·" : "󰇮"
        tooltipText: root.missing ? "Install BloodMail" : "Open BloodMail · Right-click to compose"
        onPressed: function (code) {
            if (code === Qt.LeftButton)
                Quickshell.execDetached([root.launcher, "open"])
            else if (code === Qt.RightButton)
                Quickshell.execDetached([root.launcher, "compose"])
        }
    }
}
