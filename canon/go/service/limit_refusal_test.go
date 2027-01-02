package service

import (
	"encoding/json"
	"os"
	"strings"
	"testing"

	"frostline/domain/device"
)

// TestCallShareRefusalNamesTheLimit: a call over the account's share answers busy with the limit it hit, the next step and how the
// share grows (DESIGN-limits-usage 2d), keeps the reason a typed caller reads, and keeps the words older callers match.
func TestCallShareRefusalNamesTheLimit(t *testing.T) {
	for _, tc := range []struct {
		name       string
		wantLimit  string
		wantRaise  string
		wantPhrase string
		limit      int
		store      bool
		diag       bool
	}{
		{"share", "calls", "each device you have up adds 2 calls", "already has 10 Frostline calls open", 10, false, false},
		{"share at its top", "calls", "none: 64 is the most", "already has 64 Frostline calls open", MaxCallShare, false, false},
		{"store lane", "store-calls", "", "store calls open", MaxStoreConns, true, false},
		{"diagnostic lane", "diagnostic-calls", "", "doctor and device list calls open", MaxDiagCalls, false, true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			f := callShareRefusal(tc.limit, tc.store, tc.diag, 0)
			if f.Class != ClassBusy || !strings.Contains(f.Message, tc.wantPhrase) || f.Said().Hint == "" {
				t.Fatalf("refusal = %+v", f)
			}
			var obj struct {
				Error  string `json:"error"`
				Reason string `json:"reason"`
				Raise  string `json:"raise"`
				Hint   string `json:"hint"`
				Limit  Limit  `json:"limit"`
			}
			if err := json.Unmarshal(f.Printed("tap"), &obj); err != nil {
				t.Fatal(err)
			}
			want := Limit{Name: tc.wantLimit, Scope: "account", Value: tc.limit, Used: tc.limit}
			if obj.Limit != want || obj.Error != "busy" || obj.Reason != "connections" || obj.Hint != f.Said().Hint {
				t.Fatalf("object = %+v, want limit %+v", obj, want)
			}
			if (tc.wantRaise == "") != (obj.Raise == "") || !strings.Contains(obj.Raise, tc.wantRaise) {
				t.Fatalf("raise = %q, want %q", obj.Raise, tc.wantRaise)
			}
			var data struct{ Reason string }
			if err := json.Unmarshal(f.Wire().Data, &data); err != nil || data.Reason != "connections" {
				t.Fatalf("typed error data = %s", f.Wire().Data)
			}
		})
	}
}

// TestBoxAndDeviceRefusalsNameTheLimit: the box's and a device's caps say which limit, at its value.
func TestBoxAndDeviceRefusalsNameTheLimit(t *testing.T) {
	b := newBox()
	b.total = MaxAdmitted
	if _, f := b.take(1, false); f == nil || !strings.Contains(string(f.Printed("look")), `"limit":{"name":"box-calls","scope":"box","value":256,"used":256}`) {
		t.Fatalf("box refusal = %+v", f)
	}
	f := busyAnswer("queue-full", "d1")
	if !strings.Contains(string(f.Printed("tap")), `"limit":{"name":"device-queue","scope":"device","value":16}`) {
		t.Fatalf("device refusal = %s", f.Printed("tap"))
	}
}

// TestABusyThatEndsByItselfSaysToAskAgain: an inbox that is full is empty a moment later, and `device list`, the way on of any busy, does
// not help there. A wedged device stays wedged until the call that holds it ends, so it does not say to ask at once.
func TestABusyThatEndsByItselfSaysToAskAgain(t *testing.T) {
	for reason, want := range map[device.Busy]bool{device.QueueFull: true, device.InboxFull: true, device.Wedged: false, device.Occupied: false} {
		said := busyAnswer(reason, "d1").For("d1").Said()
		if got := said.Hint == againHint && said.Next == ""; got != want {
			t.Errorf("%s says %+v: to ask again %v, want %v", reason, said, got, want)
		}
	}
}

// TestTheSkillNamesTheHintToAskAgain: an agent repeats a call for these words and for no other busy, so the two stay the same.
func TestTheSkillNamesTheHintToAskAgain(t *testing.T) {
	skill, err := os.ReadFile("../../docs/agent/SKILL.md")
	if err != nil {
		t.Fatal(err)
	}
	words, _, _ := strings.Cut(againHint, " in a moment")
	if !strings.Contains(string(skill), "`hint` says \""+words+"\"") {
		t.Errorf("the skill does not name the hint %q", words)
	}
}
