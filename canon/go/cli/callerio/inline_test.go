package callerio

import (
	"encoding/json"
	"strings"
	"testing"

	"frostline/domain/gesture"
)

// An inline plan is at most 32 KiB, and its escaped text must leave the 64 KiB frame room for the rest of the call.
func TestAnInlinePlanFitsTheCallFrame(t *testing.T) {
	samples := strings.TrimSuffix(strings.Repeat(`{"t":0,"x":1,"y":1},`, 1600), ",")
	fits := `{"fingers":[[` + samples + `]]}`
	fits += strings.Repeat(" ", gesture.MaxInline-len(fits))
	for name, c := range map[string]struct {
		plan    string
		refused bool
	}{
		"over 32 KiB":        {`[[[0,1,1],[1,2,2]]` + strings.Repeat(" ", gesture.MaxInline) + `]`, true},
		"newlines escape 2x": {`[[[0,1,1],[1,2,2]]` + strings.Repeat("\n", 30<<10) + `]`, true},
		"32 KiB of samples":  {fits, false},
	} {
		raw, err := json.Marshal(c.plan)
		if err != nil {
			t.Fatal(err)
		}
		if got := inlinePlanTooLarge(raw); got != c.refused {
			t.Errorf("%s (%d bytes, %d escaped): refused %t", name, len(c.plan), len(raw), got)
		}
	}
	if inlinePlanTooLarge(nil) {
		t.Error("a call with no --plan-json was refused")
	}
}
