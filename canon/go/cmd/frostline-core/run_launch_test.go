package main

import (
	"path/filepath"
	"testing"

	"frostline/adapters/sqlite"
	"frostline/domain/principal"
)

// A run's launch is recorded from the box's own write of its session record. An admin's direct shell writes records of their own
// runs, and could name any folder in one: its write records no launch.
func TestOnlyTheBoxsWriteRecordsARunsLaunch(t *testing.T) {
	state := t.TempDir()
	store := testOwners(t)
	h := sessionHandler(store, fixedAdmins{in: []string{"ada"}}, state)
	for who, c := range map[string]struct {
		device, run string
		as          principal.Principal
		want        bool
	}{
		"the box":  {"d1", "r1", serviceUser, true},
		"an admin": {"d2", "r2", principal.Principal{Account: "ada", Role: principal.RoleAdmin}, false},
	} {
		must(t, store.SetOwner(t.Context(), sqlite.OwnerRun, c.run, "ada"))
		must(t, store.SetOwner(t.Context(), sqlite.OwnerDevice, c.device, "ada"))
		doc := jsonArg(t, map[string]string{"id": "s-" + c.run, "state": "launching", "run": filepath.Join(state, "runs", c.run),
			"app_run": filepath.Join(state, "demoapp-launch", "r", "L-"+c.run)})
		if out, _ := sessionCall(t, h, c.as, jsonArg(t, map[string]string{"action": "put", "device": c.device, "doc": doc})); out.Code != 0 {
			t.Fatalf("%s: %+v", who, out)
		}
		_, device, _, found, err := store.RunLaunch(t.Context(), c.run)
		must(t, err)
		if found != c.want || found && device != c.device {
			t.Errorf("%s: recorded %v on %q", who, found, device)
		}
	}
}
