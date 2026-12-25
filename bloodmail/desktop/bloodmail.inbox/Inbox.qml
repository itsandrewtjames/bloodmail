import QtQuick
import Quickshell
import qs.Ui

BarWidget {
    id: root
    moduleName: "bloodmail.inbox"
    implicitWidth: button.implicitWidth
    implicitHeight: button.implicitHeight

    WidgetButton {
        id: button
        anchors.fill: parent
        bar: root.bar
        text: "󰇮"
        tooltipText: "BloodMail"
        onPressed: function (button) {
            if (button === Qt.LeftButton)
                Quickshell.execDetached(["bloodmail"])
            else if (button === Qt.RightButton)
                Quickshell.execDetached(["bloodmail", "--compose"])
        }
    }
}
