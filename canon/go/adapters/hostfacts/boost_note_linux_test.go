package hostfacts

import (
	"os"
	"testing"

	"golang.org/x/sys/unix"
)

// A boost note's threads get back the CPUs they had: every thread it names by a number, but not one the boost found already wide (a
// thread born during it), which takes the unit's own set.
func TestABoostNoteGivesEachThreadItsOwnCPUsBack(t *testing.T) {
	note := &boostNote{Wide: "0,1,2,3", Base: "2,3", Weight: "250", Threads: map[string]string{"11": "2", "12": "0,1,2,3", "13": "0,1", "x": "2"}}
	h := note.hold(burstRoots{}, t.TempDir(), uint32(os.Getuid())) //nolint:gosec // a uid
	want := map[int]unix.CPUSet{11: cpuSetOf("2"), 13: cpuSetOf("0,1")}
	if len(h.orig) != len(want) || h.orig[11] != want[11] || h.orig[13] != want[13] {
		t.Fatalf("threads to put back %v, want %v", h.orig, want)
	}
	if !h.haveBase || h.base != cpuSetOf("2,3") || !h.weighted || h.weight != "250" {
		t.Fatalf("the unit's own set and weight: %+v", h)
	}
}
