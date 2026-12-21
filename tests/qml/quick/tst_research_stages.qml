import QtQuick
import QtTest
import Veyra
import VeyraTest 1.0

// The three AMD research stages are real controls: off on a fresh profile, a switch reveals its
// strength slider, the slider writes the percentage, and a gated stage says why it has no effect.
Item {
    id: root
    width: 560; height: 720
    ResearchStageEditor {
        id: editor
        x: 10; y: 10; width: 520
        namePrefix: "t-rs"
    }
    TestCase {
        name: "ResearchStages"
        when: windowShown
        property var savedCapabilities
        function init() {
            savedCapabilities = veyra.effectCapabilities
            const caps = Object.assign({}, savedCapabilities)
            for (const id of ["research-descale", "research-compression", "research-hdr-detail"])
                caps[id] = {available: true, reason: ""}
            veyra.effectCapabilities = caps
            veyra.videoSrQuality = 5
            veyra.dualSrEnabled = false
            veyra.contentAwareDescale = false
            veyra.compressionRestore = false
            veyra.compressionRestoreStrength = 50
            veyra.hdrDetailRestore = false
            veyra.hdrDetailRestoreStrength = 50
            veyra.researchStageStatus = {descale: "", compression: "", hdrDetail: ""}
        }
        function cleanup() { veyra.effectCapabilities = savedCapabilities; veyra.videoSrQuality = 2 }
        function child(name) {
            const c = findChild(editor, "t-rs-" + name)
            verify(c !== null, name)
            return c
        }
        function test_all_off_and_strength_rows_hidden() {
            compare(child("research-descale-toggle").checked, false)
            compare(child("research-compression-toggle").checked, false)
            compare(child("research-hdr-detail-toggle").checked, false)
            compare(child("research-compression-strength-row").visible, false)
            compare(child("research-hdr-detail-strength-row").visible, false)
        }
        function test_switch_reveals_strength_and_writes_percent() {
            child("research-compression-toggle").toggled(true)
            compare(veyra.compressionRestore, true)
            compare(child("research-compression-strength-row").visible, true)
            compare(child("research-compression-strength").value, 50)
            child("research-compression-strength").moved(35)
            compare(veyra.compressionRestoreStrength, 35)
            child("research-hdr-detail-toggle").toggled(true)
            compare(child("research-hdr-detail-strength-row").visible, true)
            child("research-hdr-detail-strength").moved(80)
            compare(veyra.hdrDetailRestoreStrength, 80)
        }
        function test_descale_needs_fsr_or_nis() {
            veyra.videoSrQuality = 2
            verify(!child("research-descale-toggle").parent.enabled, "RTX SR cannot turn descale on")
            veyra.videoSrQuality = 5
            verify(child("research-descale-toggle").parent.enabled, "FSR can")
            veyra.videoSrQuality = 24
            verify(child("research-descale-toggle").parent.enabled, "NIS can")
            veyra.dualSrEnabled = true
            verify(!child("research-descale-toggle").parent.enabled, "double SR cannot")
            veyra.contentAwareDescale = true
            verify(child("research-descale-toggle").parent.enabled, "an enabled stage can always be switched off")
        }
        function test_gating_reason_and_status_note() {
            const caps = Object.assign({}, veyra.effectCapabilities)
            caps["research-hdr-detail"] = {available: false, reason: "no shader"}
            veyra.effectCapabilities = caps
            verify(!child("research-hdr-detail-toggle").parent.enabled)
            compare(child("research-hdr-detail-note").text, "no shader")
            veyra.hdrDetailRestore = true
            veyra.researchStageStatus = {descale: "", compression: "", hdrDetail: ""}
            veyra.contentAwareDescale = true
            veyra.researchStageStatus = {descale: "blocked note", compression: "", hdrDetail: ""}
            compare(child("research-descale-note").text, "blocked note")
            compare(child("research-descale-note").visible, true)
        }
    }
}
