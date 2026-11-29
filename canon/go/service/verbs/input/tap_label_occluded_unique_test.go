// REVIEW-1790: --unique keeps the covered-target refusal and the status-bar band even with --allow-occluded, as Python did.
package inputverbs_test

import (
	"strings"
	"testing"

	"frostline/domain/observe"
	"frostline/ports"
)

// Python: allow_covered = not unique and allow_occluded, so --unique --allow-occluded still refuses a node no touch reaches.
func TestTapLabelUniqueRefusesACoveredTargetEvenWithAllowOccluded(t *testing.T) {
	cover := observe.Node{ID: 9, Class: "UIView", Label: "Banner", Visible: yes(), Center: []float64{100, 200}, Frame: []float64{0, 150, 402, 100}}
	b, l := labelBox(t, []observe.Node{button(1, "Next", 100, 200), cover})
	no, by := false, int64(9)
	l.hits = map[observe.NodeID]ports.Hit{1: {Hit: &no, By: &by}}
	got := b.run("a", "tap-label", "Next", "--unique", "--allow-occluded")
	if len(b.sent) != 0 || !strings.Contains(got.raw, `"ok":false`) {
		t.Fatalf("tapped a target --unique must refuse: %d plans sent, answer %s", len(b.sent), got.raw)
	}
}

// Python status band applies under --unique --allow-occluded (allow_covered False).
func TestTapLabelUniqueKeepsTheStatusBarBandEvenWithAllowOccluded(t *testing.T) {
	bar := observe.Node{ID: 5, Class: "_UIStatusBar", Visible: yes(), Center: []float64{201, 20}, Frame: []float64{0, 0, 402, 54}}
	hidden := pt(2, "Gone", "UILabel", 100, 30)
	hidden.Frame = []float64{80, 20, 40, 30}
	b, l := labelBox(t, []observe.Node{bar, hidden})
	l.bar = 54
	got := b.run("b", "tap-label", "Gone", "--unique", "--allow-occluded")
	if len(b.sent) != 0 || !strings.Contains(got.raw, `"ok":false`) {
		t.Fatalf("tapped a target --unique must refuse: %d plans sent, answer %s", len(b.sent), got.raw)
	}
}
