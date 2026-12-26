package runverbs

import (
	"os"
	"regexp"
	"strconv"
	"strings"
	"testing"

	"frostline/domain/nextstep"
)

// test_frame_step_clock's member-safe off reasons (#1631 review): every step frostline_frame gives for frame stepping being off
// is one a member may follow, so the broker's safe_next passes it whole (it drops a text naming an admin-only option or a host
// path). The steps are read from frostline_frame.py itself.
func TestBkEveryFrameStepOffHintReachesAMember(t *testing.T) {
	source, err := os.ReadFile("../../../stack/tools/frostline_frame.py")
	if err != nil {
		t.Fatal(err)
	}
	relaunch := strings.Contains(string(source), "\nRELAUNCH = ERR.start_again()\n") // Go's nextstep.StartAgain
	table := regexp.MustCompile(`(?s)\nOFF_NEXT = \{\n(.*?)\n\}`).FindStringSubmatch(string(source))
	if !relaunch || table == nil {
		t.Fatal("frostline_frame.py has no RELAUNCH or OFF_NEXT")
	}
	again := nextstep.StartAgain("").Said("")
	steps := map[string]string{"RELAUNCH": strconv.Quote(strings.TrimPrefix(again.Next, "frostline ")) + strconv.Quote(again.Hint)}
	for _, m := range regexp.MustCompile(`(?s)"([a-z0-9-]+)": (?:ERR\.Step\((.*?)\)|ERR\.(update_step)\(\)|RELAUNCH),(?:\n|$)`).FindAllStringSubmatch(table[1], -1) {
		steps[m[1]] = m[2]
		if m[3] != "" {
			steps[m[1]] = strconv.Quote("update") + strconv.Quote(nextstep.Update("").Said("").Hint)
		}
	}
	if len(steps) != 8 {
		t.Fatalf("RELAUNCH and OFF_NEXT have %d steps: %v", len(steps), steps)
	}
	text := regexp.MustCompile(`"([^"]*)"`)
	for code, step := range steps {
		words := []string{"frostline"} // the command's words, and the hint by itself
		for _, m := range text.FindAllStringSubmatch(step, -1) {
			if !strings.Contains(m[1], " ") {
				words = append(words, m[1])
			} else if got, ok := SafeNext(m[1], true); !ok || got != m[1] {
				t.Errorf("%s: SafeNext(%q, member) = %q %v", code, m[1], got, ok)
			}
		}
		command := strings.Join(words, " ")
		if got, ok := SafeNext(command, true); !ok || got != command {
			t.Errorf("%s: SafeNext(%q, member) = %q %v", code, command, got, ok)
		}
	}
}
