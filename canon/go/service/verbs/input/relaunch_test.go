package inputverbs

import (
	"errors"
	"testing"

	"frostline/ports"
	"frostline/service"
)

// A relaunch that runs is waited for, one that nobody finishes is run again: each input verb that reads the screen says which it is, with the
// command for it.
func TestAnInputDuringARelaunchNamesTheWayOut(t *testing.T) {
	t.Parallel()
	for _, c := range []struct {
		says, next string
		kind       ports.ReadKind
	}{
		{"the device is relaunching", "frostline --device d1 wait --for ready", ports.ReadRelaunching},
		{"the device relaunch was abandoned; nothing is finishing it", "frostline --device d1 relaunch", ports.ReadRelaunchLeft},
	} {
		read := &ports.ReadError{Kind: c.kind, Cause: errors.New("resident")}
		back, typed := unreadBack(read, false), unreadType(read)
		if back.kind != "no-session" || back.class != service.ClassNoSession || back.message != c.says || back.next.Said("d1").Next != c.next {
			t.Errorf("back: %+v %q", back, back.next.Said("d1").Next)
		}
		if typed.kind != "no-session" || typed.class != service.ClassNoSession || typed.message != c.says || typed.next.Said("d1").Next != c.next {
			t.Errorf("type: %+v %q", typed, typed.next.Said("d1").Next)
		}
	}
}
