import QtQuick
import QtQuick.Layouts
import "EffectSupport.js" as Support

// The three AMD research stages (docs/AMD_M3, AMD_M4, AMD_M6): content-aware inverse scaling,
// compression restoration and HDR detail restoration. Every switch starts off; strengths are
// percentages and take effect live while the stage runs.
ColumnLayout {
    id: editor
    property string namePrefix: "list"
    spacing: 6
    // Reading the settings the notes depend on keeps the status current: the status map itself only
    // notifies with the media state.
    readonly property var status: {
        const track = [veyra.contentAwareDescale, veyra.compressionRestore, veyra.compressionRestoreStrength,
                       veyra.hdrDetailRestore, veyra.hdrDetailRestoreStrength, veyra.srEnabled, veyra.videoSrQuality,
                       veyra.dualSrEnabled]
        return veyra.researchStageStatus || ({})
    }
    readonly property bool descaleSr: veyra.srEnabled && (veyra.srAlgorithmOf(veyra.videoSrQuality) === "5"
                                                         || veyra.videoSrQuality === 24) && !veyra.dualSrEnabled

    Text {
        text: qsTr("实验性画质处理：默认全部关闭，仅在需要时开启。")
        color: Theme.t2
        font.family: Theme.fontUi
        font.pixelSize: 11
        wrapMode: Text.WordWrap
        Layout.fillWidth: true
    }
    VRow {
        label: qsTr("内容感知逆缩放")
        hint: qsTr("游戏机常把 1080p、720p 的画面放大后输出。开启后检测实际渲染分辨率，先还原再用 FSR 或 NIS 超分；原生画面和带噪点的片源照常处理。需要 FSR 3.1 或 NIS 超分。")
        // A stage that is already on can always be switched off; turning it on needs FSR or NIS SR.
        enabled: Support.available(veyra, "research-descale") && (editor.descaleSr || veyra.contentAwareDescale)
        opacity: enabled ? 1 : 0.4
        VSwitch {
            objectName: editor.namePrefix + "-research-descale-toggle"
            checked: veyra.contentAwareDescale
            onToggled: checked => veyra.contentAwareDescale = checked
        }
    }
    Text {
        objectName: editor.namePrefix + "-research-descale-note"
        text: !Support.available(veyra, "research-descale") ? Support.reason(veyra, "research-descale") : (editor.status.descale || "")
        visible: text.length > 0 && (veyra.contentAwareDescale || !Support.available(veyra, "research-descale"))
        color: Theme.t2
        font.family: Theme.fontUi
        font.pixelSize: 11
        wrapMode: Text.WordWrap
        Layout.fillWidth: true
    }

    VRow {
        label: qsTr("压缩伪影修复")
        hint: qsTr("在超分之前去除视频压缩产生的方块边界和边缘蚊噪，保留画面噪点与字幕、界面的锐利边缘。仅用于视频和实时画面。")
        enabled: Support.available(veyra, "research-compression")
        opacity: enabled ? 1 : 0.4
        VSwitch {
            objectName: editor.namePrefix + "-research-compression-toggle"
            checked: veyra.compressionRestore
            onToggled: checked => veyra.compressionRestore = checked
        }
    }
    VRow {
        objectName: editor.namePrefix + "-research-compression-strength-row"
        visible: veyra.compressionRestore
        enabled: Support.available(veyra, "research-compression")
        opacity: enabled ? 1 : 0.4
        label: qsTr("修复强度")
        hint: qsTr("实时生效，无需重建；调到 0 等同关闭。")
        value: Math.round(compressionStrength.displayedValue) + "%"
        VSlider {
            id: compressionStrength
            objectName: editor.namePrefix + "-research-compression-strength"
            from: 0; to: 100; stepSize: 5; live: false; valueFromModel: true
            value: veyra.compressionRestoreStrength
            onMoved: value => veyra.compressionRestoreStrength = Math.round(value)
        }
    }
    Text {
        objectName: editor.namePrefix + "-research-compression-note"
        text: !Support.available(veyra, "research-compression") ? Support.reason(veyra, "research-compression") : (editor.status.compression || "")
        visible: text.length > 0 && (veyra.compressionRestore || !Support.available(veyra, "research-compression"))
        color: Theme.t2
        font.family: Theme.fontUi
        font.pixelSize: 11
        wrapMode: Text.WordWrap
        Layout.fillWidth: true
    }

    VRow {
        label: qsTr("HDR 细节还原")
        hint: qsTr("在最终输出前按感知亮度恢复细节，避免光晕和高光、暗部溢出；HDR10 与 SDR 都可使用。")
        enabled: Support.available(veyra, "research-hdr-detail")
        opacity: enabled ? 1 : 0.4
        VSwitch {
            objectName: editor.namePrefix + "-research-hdr-detail-toggle"
            checked: veyra.hdrDetailRestore
            onToggled: checked => veyra.hdrDetailRestore = checked
        }
    }
    VRow {
        objectName: editor.namePrefix + "-research-hdr-detail-strength-row"
        visible: veyra.hdrDetailRestore
        enabled: Support.available(veyra, "research-hdr-detail")
        opacity: enabled ? 1 : 0.4
        label: qsTr("还原强度")
        hint: qsTr("实时生效，无需重建；调到 0 等同关闭。")
        value: Math.round(hdrDetailStrength.displayedValue) + "%"
        VSlider {
            id: hdrDetailStrength
            objectName: editor.namePrefix + "-research-hdr-detail-strength"
            from: 0; to: 100; stepSize: 5; live: false; valueFromModel: true
            value: veyra.hdrDetailRestoreStrength
            onMoved: value => veyra.hdrDetailRestoreStrength = Math.round(value)
        }
    }
    Text {
        objectName: editor.namePrefix + "-research-hdr-detail-note"
        text: !Support.available(veyra, "research-hdr-detail") ? Support.reason(veyra, "research-hdr-detail") : (editor.status.hdrDetail || "")
        visible: text.length > 0 && (veyra.hdrDetailRestore || !Support.available(veyra, "research-hdr-detail"))
        color: Theme.t2
        font.family: Theme.fontUi
        font.pixelSize: 11
        wrapMode: Text.WordWrap
        Layout.fillWidth: true
    }
}
