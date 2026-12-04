package session

import (
	"maps"
	"slices"
	"testing"
	"time"
)

// A fork's claim (one naming its parent) records what ends it and the script run it ends with, and settles on the run its launch
// made, as any started device does (#2017). A later claim of the session's own device by a fork takes the fork's Ends and Script;
// a plain claim (the fork's own up) leaves them. AllStarted lists only claims that still hold: once a person's run is the
// device's newest, the fork's claim lists nothing and owns nothing (REVIEW-2028b G1, G2).
func TestAForksClaimIsTheRunItLaunched(t *testing.T) {
	state := t.TempDir()
	plain, err := Open(func(key string) string { return map[string]string{"FROSTLINE_STATE": state}[key] })
	if err != nil {
		t.Fatal(err)
	}
	runs := map[string]string{}
	now := time.Unix(1_800_000_000, 0)
	plain.now = func() time.Time { return now }
	core := plain.WithCurrent(func(device string) (string, bool) { run, found := runs[device]; return run, found })
	if _, err = plain.Start("sessa", StartOptions{Kind: KindMCP, Keep: true}); err != nil {
		t.Fatal(err)
	}
	fork := Started{Name: "pf", Parent: "a-sessa", Ends: EndsRun, Script: "r-1"}
	if err = core.ClaimStarted("sessa", &fork); err != nil {
		t.Fatal(err)
	}
	if err = core.Claim("sessa", "pf", false); err != nil { // the fork's own up: a plain claim of a device the session holds
		t.Fatal(err)
	}
	if err = core.Launched("sessa", "pf", "agent-1-pf"); err != nil {
		t.Fatal(err)
	}
	runs["pf"] = "agent-1-pf"
	got := core.AllStarted()["sessa"]
	if len(got) != 1 || got[0].Ends != EndsRun || got[0].Script != "r-1" || got[0].Parent != "a-sessa" || got[0].Run != "agent-1-pf" {
		t.Fatalf("the fork's claim: %+v", got)
	}
	again := fork
	again.Script = "r-2"
	if err = core.ClaimStarted("sessa", &again); err != nil {
		t.Fatal(err)
	}
	if got = core.AllStarted()["sessa"]; len(got) != 1 || got[0].Script != "r-2" || got[0].Run != "agent-1-pf" {
		t.Fatalf("a later fork of the session's own device: %+v", got)
	}
	runs["pf"] = "agent-2-person" // a person's up under the name: the claim holds no more
	if all := core.AllStarted(); len(all["sessa"]) != 0 || slices.Contains(core.Owners("pf"), "sessa") {
		t.Fatalf("a claim of another run is listed or owns the device: %+v %v", all, core.Owners("pf"))
	}
}

// REVIEW-2028b H1: a claim no launch has settled holds over a live run only while the core that made it has that launch under
// way (its Boot, before Launched names the run). A core that ended mid-launch leaves the claim unbound; a later core's view does
// not count it, so a person's up of the name is never the session's. With no live run the claim still holds its launch window.
func TestAnUnsettledClaimHoldsOnlyItsOwnCoresLaunch(t *testing.T) {
	store := testStore(t)
	runs := map[string]string{}
	current := func(device string) (string, bool) { run, live := runs[device]; return run, live }
	dead := store.WithCurrent(current)
	if _, err := store.Start("sx1", StartOptions{Kind: KindMCP, Keep: true}); err != nil {
		t.Fatal(err)
	}
	if err := dead.ClaimStarted("sx1", &Started{Name: "pw", Ends: EndsSession, Parent: "a-sx1"}); err != nil {
		t.Fatal(err)
	}
	runs["pw"] = "agent-1-pw" // the claiming core's own launch made its run and has not settled it yet
	if owners := dead.Owners("pw"); !slices.Equal(owners, []ID{"sx1"}) {
		t.Fatalf("the core's own launch under way: owners %v", owners)
	}
	next := store.WithCurrent(current) // that core ended; the next one never launched pw
	delete(runs, "pw")
	if owners := next.Owners("pw"); !slices.Equal(owners, []ID{"sx1"}) {
		t.Fatalf("no run yet, within the launch window: owners %v", owners)
	}
	runs["pw"] = "person-run-1" // a person's up of the name since
	if owners := next.Owners("pw"); len(owners) != 0 {
		t.Fatalf("an unsettled claim holds a person's run: owners %v", owners)
	}
	if role, _ := next.Holding("sx1", "pw"); role != "" {
		t.Fatalf("an unsettled claim holds a person's run: role %q", role)
	}
	if all := next.AllStarted(); len(all["sx1"]) != 0 {
		t.Fatalf("an unsettled claim of a person's run is listed: %+v", all)
	}
	if err := dead.Launched("sx1", "pw", ""); err != nil { // a settled launch is no longer under way
		t.Fatal(err)
	}
	if dead.launching.has("sx1", "pw") {
		t.Fatal("a settled launch is still under way")
	}
}

// REVIEW-2028b N1: a core that starts settles every claim an ended core's launch left with no run. A claim is bound to its
// device's newest run when that run's launch began at or after the claim and before this core started (the ended core's own
// launch, which stays the session's); it is dropped when the newest run began since (a person's up) or before the claim (a
// person's earlier run, even one only half a second earlier: N1a). A claim whose device has no launch record yet waits (the
// launch can still write it), and only a final pass drops it. A claim already bound is left as it is.
func TestACoreThatStartsSettlesTheClaimsAnEndedCoreLeft(t *testing.T) {
	store := testStore(t)
	claimedAt := time.Unix(1_800_000_000, 0)
	store.now = func() time.Time { return claimedAt }
	core := store.WithCurrent(func(string) (string, bool) { return "", false })
	if _, err := store.Start("sx1", StartOptions{Kind: KindMCP, Keep: true}); err != nil {
		t.Fatal(err)
	}
	for _, name := range []string{"own", "persons", "none", "old", "settled", "before"} {
		if err := core.ClaimStarted("sx1", &Started{Name: name, Ends: EndsSession}); err != nil {
			t.Fatal(err)
		}
	}
	if err := core.Launched("sx1", "settled", "run-settled"); err != nil {
		t.Fatal(err)
	}
	born := claimedAt.Add(30 * time.Second)
	runs := map[string]struct {
		began time.Time
		run   string
	}{
		"own":     {claimedAt.Add(2 * time.Second), "run-own"},
		"persons": {born.Add(5 * time.Second), "run-person"},
		"old":     {claimedAt.Add(-time.Hour), "run-old"},
		"settled": {claimedAt.Add(time.Second), "run-other"},
		"before":  {claimedAt.Add(-500 * time.Millisecond), "run-before"}, // began half a second before the claim
	}
	newest := func(device string) (string, time.Time, bool) {
		r, ok := runs[device]
		return r.run, r.began, ok
	}
	claims := func() map[string]string {
		record := store.Read("sx1")
		if record == nil {
			t.Fatal("the session's record is gone")
		}
		got := map[string]string{}
		for _, d := range record.Devices {
			got[d.Name] = d.Run
		}
		return got
	}
	bound, dropped, waiting, err := store.SettleUnbound(born, "", false, newest)
	if err != nil || bound != 1 || dropped != 3 || !slices.Equal(waiting, []string{"none"}) {
		t.Fatalf("SettleUnbound = %d bound, %d dropped, waiting %v, %v", bound, dropped, waiting, err)
	}
	if got, want := claims(), map[string]string{"own": "run-own", "settled": "run-settled", "none": ""}; !maps.Equal(got, want) {
		t.Fatalf("claims after the start: %v, want %v", got, want)
	}
	if _, dropped, waiting, err = store.SettleUnbound(born, "none", true, newest); err != nil || dropped != 1 || len(waiting) != 0 {
		t.Fatalf("the final pass: %d dropped, waiting %v, %v", dropped, waiting, err)
	}
	if got, want := claims(), map[string]string{"own": "run-own", "settled": "run-settled"}; !maps.Equal(got, want) {
		t.Fatalf("claims after the final pass: %v, want %v", got, want)
	}
}
