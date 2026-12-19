//go:build linux

package run

import (
	"slices"
	"testing"

	"frostline/codemode/typecheck"
)

// SEC-3449 FU-1 S1 and FU-2: each session gets a warm checker of its own, and three sessions of one member hold at most two
// warm seats between them.
func TestEachSessionHasItsOwnWarmChecker(t *testing.T) {
	t.Setenv("XDG_RUNTIME_DIR", t.TempDir())
	was := newWarm
	t.Cleanup(func() { newWarm = was })
	var made []*typecheck.Warm
	newWarm = func(kit, self string, environ []string) *typecheck.Warm {
		w := was(kit, self, environ)
		made = append(made, w)
		return w
	}
	kit := t.TempDir()
	var stops []func()
	for range 3 {
		_, _, stop := NewWarmCheck(kit, nil)
		stops = append(stops, stop)
	}
	defer func() {
		for _, stop := range stops {
			stop()
		}
	}()
	if len(made) != 3 || slices.Contains(made[1:], made[0]) || made[1] == made[2] {
		t.Fatalf("three sessions made %d checkers, not three of their own: %p", len(made), made)
	}
	var seated []func()
	for _, w := range made {
		if w.Seat == nil {
			t.Fatal("a session's checker takes no seat")
		}
		if release, ok := w.Seat(); ok {
			seated = append(seated, release)
		}
	}
	for _, release := range seated {
		release()
	}
	if len(seated) != 2 {
		t.Errorf("%d of three sessions got a warm seat, want 2", len(seated))
	}
}
