//go:build linux

package run

import (
	"context"
	"os"
	"regexp"
	"slices"
	"strings"
	"sync"
	"testing"

	"frostline/codemode/runjson"
)

// The agent skill's saved check runs as written against the real prelude and broker (test_skill_code_mode.SavedCheck, ported;
// the skill's text checks stay in Python).

var skillCheck = regexp.MustCompile("(?s)```ts\n(.*?)```")

// skillSection is one "## title" section of docs/agent/SKILL.md.
func skillSection(t *testing.T, title string) string {
	t.Helper()
	text, err := os.ReadFile("../../../docs/agent/SKILL.md")
	if err != nil {
		t.Fatal(err)
	}
	_, after, found := strings.Cut(string(text), "## "+title+"\n")
	if !found {
		t.Fatalf("SKILL.md has no section %q", title)
	}
	body, _, _ := strings.Cut(after, "\n## ")
	return body
}

// skillDevice answers look with the code screen and anything else with ok, and keeps each call's words past the device.
type skillDevice struct {
	seen [][]string
	mu   sync.Mutex
}

func (s *skillDevice) Call(_ context.Context, argv []string, _ CallOptions) jsonValue {
	words := slices.Clone(argv[3:])
	s.mu.Lock()
	s.seen = append(s.seen, words)
	s.mu.Unlock()
	if words[0] == "look" {
		return runjson.Object{"ok": true, "cmd": "look", "verdict": "ok", "rows": []any{},
			"labels": []any{runjson.Object{"label": "Enter the code", "role": "text", "x": 20, "y": 90}}}
	}
	return runjson.Object{"ok": true, "cmd": words[0]}
}

func TestGuestSkillSavedCheckRunsAsWritten(t *testing.T) {
	checks := skillCheck.FindAllStringSubmatch(skillSection(t, "A saved check"), -1)
	if len(checks) != 1 {
		t.Fatalf("the saved check section has %d checks, want 1", len(checks))
	}
	device := &skillDevice{}
	run := runGuest(t, checks[0][1], device, nil)
	if run.status != 0 {
		t.Fatalf("the check exited %d:\n%s", run.status, run.out)
	}
	if !strings.Contains(run.out, "code screen after") {
		t.Fatalf("output %s", run.out)
	}
	verbs := make([]string, len(device.seen))
	for i, words := range device.seen {
		verbs[i] = words[0]
	}
	if !slices.Equal(verbs, []string{"relaunch", "tap", "type", "key", "look", "expect"}) {
		t.Fatalf("calls %q", device.seen)
	}
	last := strings.Join(device.seen[len(device.seen)-1], " ")
	if !strings.Contains(last, "Enter the code") || !strings.Contains(last, "Phone number") {
		t.Fatalf("the expect is %q", last)
	}
}
