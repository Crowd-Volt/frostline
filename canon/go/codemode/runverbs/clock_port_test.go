package runverbs

import (
	"os"
	"regexp"
	"strings"
	"testing"
)

// test_frame_step_clock's member-safe off reasons (#1631 review): every hint frostline_frame gives for frame stepping being off
// is one a member may follow, so the broker's safe_next passes it whole (it drops a hint naming an admin-only option or a host
// path). The hints are read from frostline_frame.py itself.
func TestBkEveryFrameStepOffHintReachesAMember(t *testing.T) {
	source, err := os.ReadFile("../../../stack/tools/frostline_frame.py")
	if err != nil {
		t.Fatal(err)
	}
	text := string(source)
	relaunch := regexp.MustCompile(`(?m)^RELAUNCH = "([^"]+)"$`).FindStringSubmatch(text)
	table := regexp.MustCompile(`(?s)\nOFF_NEXT = \{\n(.*?)\n\}`).FindStringSubmatch(text)
	if relaunch == nil || table == nil {
		t.Fatal("frostline_frame.py has no RELAUNCH or OFF_NEXT")
	}
	hints := map[string]string{}
	entry := regexp.MustCompile(`^\s*"([a-z0-9-]+)": (?:"([^"]+)"|(RELAUNCH)),$`)
	for _, line := range strings.Split(table[1], "\n") {
		m := entry.FindStringSubmatch(line)
		if m == nil {
			t.Fatalf("an OFF_NEXT line this test cannot read: %q", line)
		}
		hints[m[1]] = m[2]
		if m[3] != "" {
			hints[m[1]] = relaunch[1]
		}
	}
	if len(hints) != 7 {
		t.Fatalf("OFF_NEXT has %d codes: %v", len(hints), hints)
	}
	hints["RELAUNCH"] = relaunch[1]
	for code, hint := range hints {
		if got, ok := SafeNext(hint, true); !ok || got != hint {
			t.Errorf("%s: SafeNext(%q, member) = %q %v", code, hint, got, ok)
		}
	}
}
