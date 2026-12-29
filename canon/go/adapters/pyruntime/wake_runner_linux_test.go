package pyruntime

import (
	"os"
	"path/filepath"
	"testing"

	"frostline/ports"
)

// Only a runner whose note says that it is parked is woken: the request is made for that one and nobody else.
func TestOnlyAParkedRunnerIsWoken(t *testing.T) {
	for name, tc := range map[string]struct {
		note  string
		wakes bool
	}{
		"parked":           {`{"parks": 2, "parked": true, "stays": null, "at_utc": "x"}`, true},
		"back in python":   {`{"parks": 2, "parked": false, "resumed": "caches"}`, false},
		"never parked":     {"", false},
		"not a note":       {"[", false},
		"parked by a word": {`{"parked": "yes"}`, false},
	} {
		t.Run(name, func(t *testing.T) {
			ref, dir := controlRoot(t)
			if tc.note != "" {
				if err := os.WriteFile(filepath.Join(dir, "runner-park.json"), []byte(tc.note), 0o600); err != nil {
					t.Fatal(err)
				}
			}
			woke, err := WakeRunner(t.Context(), ref)
			if err != nil || woke != tc.wakes {
				t.Fatalf("woke %v (%v), want %v", woke, err, tc.wakes)
			}
			made, err := filepath.Glob(filepath.Join(dir, "frostline-wake-*.req"))
			if err != nil || (len(made) == 1) != tc.wakes {
				t.Fatalf("requests %v (%v), want one: %v", made, err, tc.wakes)
			}
		})
	}
}

// A launch without a control folder has no runner to wake, and a note that is a link is not read.
func TestNoRunnerIsWokenThroughALinkOrWithoutAFolder(t *testing.T) {
	ref, dir := controlRoot(t)
	if woke, err := WakeRunner(t.Context(), ports.ControlRef{Root: ref.Root, Launch: "20261206T101010Z-ffff", UID: ref.UID}); woke || err != nil {
		t.Fatalf("woke %v, %v", woke, err)
	}
	if woke, err := WakeRunner(t.Context(), ports.ControlRef{Root: ref.Root, UID: ref.UID}); woke || err != nil {
		t.Fatalf("no launch: woke %v, %v", woke, err)
	}
	elsewhere := filepath.Join(t.TempDir(), "note")
	if err := os.WriteFile(elsewhere, []byte(`{"parked": true}`), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(elsewhere, filepath.Join(dir, "runner-park.json")); err != nil {
		t.Fatal(err)
	}
	if woke, err := WakeRunner(t.Context(), ref); woke || err == nil {
		t.Fatalf("a note that is a link: woke %v, %v", woke, err)
	}
}
