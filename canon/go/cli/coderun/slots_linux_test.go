package coderun

import (
	"encoding/json"
	"testing"

	"frostline/cli/arbiter"
)

// A team member's run ceiling is its slots; a personal box answers null, and an answer that is no number names none either.
func TestSlotsOfReadsOnlyANumber(t *testing.T) {
	for raw, want := range map[string]struct {
		slots int
		named bool
	}{"4": {4, true}, "0": {0, true}, "null": {0, false}, `"4"`: {0, false}, "": {0, false}} {
		fields := arbiter.Fields{}
		if raw != "" {
			fields["slots"] = json.RawMessage(raw)
		}
		if slots, named := slotsOf(fields); slots != want.slots || named != want.named {
			t.Errorf("slots %q: %d %v, want %d %v", raw, slots, named, want.slots, want.named)
		}
	}
}
