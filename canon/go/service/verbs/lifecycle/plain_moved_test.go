package lifecycleverbs

import (
	"context"
	"encoding/json"
	"strings"
	"testing"

	"frostline/api/wire"
	"frostline/ports"
	"frostline/ports/fake"
	"frostline/service"
)

// movedBoot is a plain up the runtime moved to d1 because only tool devices were up (L4-0232 c): its answer says `moved`.
type movedBoot struct {
	*fake.Runtime
	moved string
}

func (b *movedBoot) Boot(context.Context, ports.RunAs, *ports.BootSpec) (ports.Launch, error) {
	done := ports.Report{"ok": json.RawMessage(`true`), "session": json.RawMessage(`"s2"`), "device": json.RawMessage(`"d1"`)}
	if b.moved != "" {
		done["moved"], _ = json.Marshal(b.moved) //nolint:errchkjson // a string
	}
	return ports.Launch{Session: "s2", Device: "d1", Done: done}, nil
}

// A plain up that moved marks its record plain_moved (over its own run only), so the core sends later plain calls there
// (#3072: a plain look after it said "no current device session" and a plain down left the app running). An up that did not move,
// or one that named its device, marks nothing.
func TestAPlainUpThatMovedMarksItsRecord(t *testing.T) {
	t.Parallel()
	for _, tc := range []struct {
		device, moved string
		marked        bool
	}{
		{"", "only tool devices (exec-host) were up: this launch took a free device", true},
		{"", "", false},
		{"d1", "only tool devices (exec-host) were up: this launch took a free device", false},
	} {
		log := &mergeLog{appRecord: appRecord{doc: `{"id":"s2"}`}}
		h := &Up{Sessions: log, Runtime: &movedBoot{Runtime: &fake.Runtime{}, moved: tc.moved}, ups: &launches{}}
		log.up = h
		c := &service.Request{Output: wire.OutputJSON, Stdout: &strings.Builder{}, Stderr: &strings.Builder{}, Args: upArgs(t), Device: wire.DeviceID(tc.device)}
		if _, err := h.Handle(t.Context(), c); err != nil {
			t.Fatal(err)
		}
		marked := false
		for _, m := range log.merges {
			if strings.HasPrefix(m, "plain_moved ") && strings.Contains(m, `"plain_moved":true`) {
				marked = true
			}
		}
		if marked != tc.marked {
			t.Errorf("device %q moved %q: marked %t, merges %q", tc.device, tc.moved, marked, log.merges)
		}
	}
}
