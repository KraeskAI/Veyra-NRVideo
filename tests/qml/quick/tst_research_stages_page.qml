import QtQuick
import QtTest
import Veyra
import VeyraTest 1.0

// The real list-mode inspector carries the research card, closed by default and listing nothing as enabled.
Item {
    id: fixture
    width: 1280; height: 1800
    ProPage {
        id: page
        parent: fixture; width: fixture.width; height: fixture.height
        visible: true; enabled: true
        tab: "quality"
    }
    TestCase {
        name: "ResearchStagesPage"
        when: windowShown
        function test_card_exists_with_all_stages_off() {
            const card = findChild(page, "list-research")
            verify(card !== null, "research card on the quality tab")
            compare(card.summary, "已关闭")
            for (const n of ["research-descale-toggle", "research-compression-toggle", "research-hdr-detail-toggle"]) {
                const c = findChild(page, "list-" + n)
                verify(c !== null, n)
                compare(c.checked, false)
            }
        }
    }
}
