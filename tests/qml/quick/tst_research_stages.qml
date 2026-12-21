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
            veyra.researchStageStatus = {descaleAvailable: true, descale: "", compression: "", hdrDetail: ""}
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
        // The switch follows the eligibility the bridge computes from the running plan (descaleAvailable), not the
        // saved double SR request: a requested double SR that the sizing leaves ineffective keeps descale usable.
        function test_descale_access_follows_planned_eligibility() {
            const toggle = child("research-descale-toggle").parent
            veyra.researchStageStatus = {descaleAvailable: false, descale: "", compression: "", hdrDetail: ""}
            verify(!toggle.enabled, "an ineligible plan (RTX SR, SR off, effective double SR) cannot turn descale on")
            veyra.researchStageStatus = {descaleAvailable: true, descale: "", compression: "", hdrDetail: ""}
            verify(toggle.enabled, "FSR or NIS with no running double SR can")
            veyra.dualSrEnabled = true
            verify(toggle.enabled, "a saved double SR request alone does not take access away")
            veyra.researchStageStatus = {descaleAvailable: false, descale: "double SR notice", compression: "", hdrDetail: ""}
            verify(!toggle.enabled, "an effective double SR does")
            veyra.contentAwareDescale = true
            verify(toggle.enabled, "an enabled stage can always be switched off")
            compare(child("research-descale-note").text, "double SR notice")
        }
        function test_descale_access_reads_status_on_sizing_edit() {
            const toggle = child("research-descale-toggle").parent
            veyra.researchStageStatus = Qt.binding(function() {
                return {descaleAvailable: !(veyra.dualSrEnabled && veyra.srPrescale === 1), descale: "", compression: "", hdrDetail: ""}
            })
            veyra.dualSrEnabled = true
            veyra.srPrescale = 3
            verify(toggle.enabled, "a prescale that leaves the second pass ineffective keeps access")
            veyra.srPrescale = 1
            verify(!toggle.enabled, "a sizing-only edit that makes double SR effective removes it")
            veyra.srPrescale = 3
            verify(toggle.enabled, "and the reverse edit returns it")
        }
        function test_gating_reason_and_status_note() {
            const caps = Object.assign({}, veyra.effectCapabilities)
            caps["research-hdr-detail"] = {available: false, reason: "no shader"}
            veyra.effectCapabilities = caps
            verify(!child("research-hdr-detail-toggle").parent.enabled)
            compare(child("research-hdr-detail-note").text, "no shader")
            veyra.hdrDetailRestore = true
            veyra.researchStageStatus = {descaleAvailable: true, descale: "", compression: "", hdrDetail: ""}
            veyra.contentAwareDescale = true
            veyra.researchStageStatus = {descaleAvailable: true, descale: "blocked note", compression: "", hdrDetail: ""}
            compare(child("research-descale-note").text, "blocked note")
            compare(child("research-descale-note").visible, true)
        }
    }
}
