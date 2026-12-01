package sqlite_test

import (
	"encoding/json"
	"fmt"
	"path/filepath"
	"testing"

	"frostline/adapters/sqlite"
	"frostline/domain/lifecycle"
)

// What schema 9 added, taken away again by the tests that wind a database back to an older schema.
const (
	dropLaunchIndex  = `DROP INDEX owners_launch`
	dropLaunch       = `ALTER TABLE owners DROP COLUMN launch`
	dropLaunchDevice = `ALTER TABLE owners DROP COLUMN launch_device`
	dropLaunchOwner  = `ALTER TABLE owners DROP COLUMN launch_owner`
	dropLaunched     = `ALTER TABLE owners DROP COLUMN launched`
	dropRunDocs      = `DROP TABLE run_docs`
	dropAppRecords   = `DROP TABLE app_records`
)

const boxState = lifecycle.BoxState("/st")

func launchDoc(id, state, run, appRun string) []byte {
	b, _ := json.Marshal(map[string]string{"id": id, "state": state, "run": run, "app_run": appRun})
	return b
}

// launched boots a session of run on device as `up` does: a record with no app run, then the supervisor's merge that names it.
func launched(t *testing.T, store *sqlite.Store, device, run, appRun string, box ...lifecycle.BoxState) {
	t.Helper()
	id := "s-" + run
	_, err := store.PutSession(t.Context(), device, launchDoc(id, "launching", "/st/runs/"+run, ""), func([]byte) bool { return true }, box...)
	must(t, err)
	wrote, _, err := store.MergeSession(t.Context(), device, launchDoc(id, "ready", "/st/runs/"+run, appRun), []string{"state", "app_run"}, nil, box...)
	if err != nil || !wrote {
		t.Fatalf("merge %s: %v %v", run, wrote, err)
	}
}

// recorded is the launch of run as "id@device", "" when there is none.
func recorded(t *testing.T, store *sqlite.Store, run string) string {
	t.Helper()
	launch, device, at, found, err := store.RunLaunch(t.Context(), run)
	must(t, err)
	if !found {
		return ""
	}
	if at.IsZero() {
		t.Fatalf("%s: a launch with no time", run)
	}
	return launch + "@" + device
}

func owned(t *testing.T, store *sqlite.Store, owner string, runs ...string) {
	t.Helper()
	for _, run := range runs {
		must(t, store.SetOwner(t.Context(), sqlite.OwnerRun, run, owner))
	}
}

func appRunOf(id string) string { return "/st/demoapp-launch/r/" + id }

func TestTheBoxRecordsARunsLaunchBesideItsOwner(t *testing.T) {
	store := open(t, filepath.Join(t.TempDir(), "s.sqlite"), sqlite.Options{})
	owned(t, store, "alice", "r1", "r2", "r3")
	launched(t, store, "d1", "r1", appRunOf("L1"), boxState)
	launched(t, store, sqlite.SoloSession, "r2", appRunOf("L2"), boxState)
	// the device's next up replaces the session record: the older run's launch stays
	launched(t, store, "d1", "r3", appRunOf("L3"), boxState)
	for run, want := range map[string]string{"r1": "L1@d1", "r2": "L2@solo", "r3": "L3@d1"} {
		if got := recorded(t, store, run); got != want {
			t.Errorf("%s: %q, want %q", run, got, want)
		}
	}
	// a put that names its app run at once records it too
	owned(t, store, "alice", "r4")
	_, err := store.PutSession(t.Context(), "d4", launchDoc("s4", "launching", "/st/runs/r4", appRunOf("L4")), nil, boxState)
	must(t, err)
	if got := recorded(t, store, "r4"); got != "L4@d4" {
		t.Errorf("r4: %q", got)
	}
}

func TestOnlyTheBoxAndOnlyOwnedRunsAreRecorded(t *testing.T) {
	store := open(t, filepath.Join(t.TempDir(), "s.sqlite"), sqlite.Options{})
	owned(t, store, "alice", "r1")
	launched(t, store, "d1", "r1", appRunOf("L1")) // a person's write
	launched(t, store, "d2", "unowned", appRunOf("L2"), boxState)
	owned(t, store, "alice", "unowned") // an owner recorded after the launch gets no launch with it
	for _, run := range []string{"r1", "unowned"} {
		if got := recorded(t, store, run); got != "" {
			t.Errorf("%s: %q", run, got)
		}
	}
}

// Only ids are kept, of folders directly where the box keeps them.
func TestAPathThatIsNoRunOrAppRunOfTheBoxRecordsNothing(t *testing.T) {
	store := open(t, filepath.Join(t.TempDir(), "s.sqlite"), sqlite.Options{})
	for i, appRun := range []string{"/st/launch/r/L1", "/elsewhere/demoapp-launch/r/L1", "/st/demoapp-launch/r/a/L1",
		"/st/demoapp-launch/r/..", "/st/demoapp-launch/r", "/st/demoapp-launch/r/.hidden", "/st/demoapp-launch/r/a..b",
		"/st/demoapp-launch/r/L1/../../../etc", "L1", ""} {
		run := fmt.Sprintf("r%d", i)
		owned(t, store, "alice", run)
		launched(t, store, fmt.Sprintf("d%d", i), run, appRun, boxState)
		if got := recorded(t, store, run); got != "" {
			t.Errorf("%q recorded %q", appRun, got)
		}
	}
	owned(t, store, "alice", "x")
	_, err := store.PutSession(t.Context(), "dx", launchDoc("sx", "launching", "/other/runs/x", appRunOf("L1")), nil, boxState)
	must(t, err)
	if got := recorded(t, store, "x"); got != "" {
		t.Errorf("a run outside the box's runs: %q", got)
	}
}

// A launch id used again is the new run's alone, and a later write of the old run's record does not take it back.
func TestAReusedLaunchIDNeverKeepsAnotherRunsOwner(t *testing.T) {
	for name, newOwner := range map[string]string{"owned": "bob", "unowned": ""} {
		t.Run(name, func(t *testing.T) {
			store := open(t, filepath.Join(t.TempDir(), "s.sqlite"), sqlite.Options{})
			owned(t, store, "alice", "r1")
			launched(t, store, "d1", "r1", appRunOf("L1"), boxState)
			if newOwner != "" {
				owned(t, store, newOwner, "r2")
			}
			launched(t, store, "d2", "r2", appRunOf("L1"), boxState)
			wrote, _, err := store.MergeSession(t.Context(), "d1", launchDoc("s-r1", "ended", "/st/runs/r1", appRunOf("L1")),
				[]string{"state"}, nil, boxState)
			if err != nil || !wrote {
				t.Fatalf("ending r1: %v %v", wrote, err)
			}
			if got := recorded(t, store, "r1"); got != "" {
				t.Errorf("r1 still has %q", got)
			}
			if got, want := recorded(t, store, "r2"), map[bool]string{true: "L1@d2"}[newOwner != ""]; got != want {
				t.Errorf("r2: %q, want %q", got, want)
			}
		})
	}
}

func TestAChangeOfOwnerVoidsTheLaunch(t *testing.T) {
	store := open(t, filepath.Join(t.TempDir(), "s.sqlite"), sqlite.Options{})
	ctx := t.Context()
	owned(t, store, "alice", "r1", "r2")
	launched(t, store, "d1", "r1", appRunOf("L1"), boxState)
	launched(t, store, "d2", "r2", appRunOf("L2"), boxState)
	owned(t, store, "bob", "r1") // a run name used again after its folder was removed
	must(t, store.ClearOwner(ctx, sqlite.OwnerRun, "r2"))
	owned(t, store, "alice", "r2")
	for _, run := range []string{"r1", "r2"} {
		if got := recorded(t, store, run); got != "" {
			t.Errorf("%s: %q", run, got)
		}
	}
}
