package hostfacts

import (
	"os"
	"path/filepath"
	"testing"
)

// The runner of the device's own launch is woken, found through the session store; a device nobody knows wakes nobody.
func TestTheRunnerOfTheDevicesLaunchIsWoken(t *testing.T) {
	state := t.TempDir()
	const launch, other = "20261206T101010Z-abcd", "20261206T101010Z-ffff"
	for _, name := range []string{launch, other} {
		dir := filepath.Join(state, "control", name)
		if err := os.MkdirAll(dir, 0o700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(dir, "runner-park.json"), []byte(`{"parked": true}`), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	record := []byte(`{"id":"s1","state":"ready","boot_id":"b","t_up":10.25,"supervisor_pid":123,"app_run":"` + filepath.Join(state, "apps", launch) + `"}`)
	wake := WakeRunner(state, ownUID(), book{sessions: map[string][]byte{"named": record}})
	woken := func() []string {
		made, err := filepath.Glob(filepath.Join(state, "control", "*", "frostline-wake-*.req"))
		if err != nil {
			t.Fatal(err)
		}
		return made
	}
	wake(t.Context(), "nobody")
	if made := woken(); len(made) != 0 {
		t.Fatalf("an unknown device woke %v", made)
	}
	wake(t.Context(), "named")
	if made := woken(); len(made) != 1 || filepath.Base(filepath.Dir(made[0])) != launch {
		t.Fatalf("woken %v, want the launch %s alone", made, launch)
	}
}
