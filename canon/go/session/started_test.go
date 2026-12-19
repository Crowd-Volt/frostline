package session

import (
	"errors"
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
	other := Started{Name: "pf", Ends: EndsSession} // another launch of pf by the session while the fork's is under way
	if err = core.ClaimStarted("sessa", &other); !errors.Is(err, ErrLaunching) {
		t.Fatalf("a second launch of pf while the fork's is under way: %v, want ErrLaunching (SEC-3424 N-b)", err)
	}
	up := Started{Name: "pf", Ends: EndsSession, Launch: fork.Launch} // the fork's own up, which joins its claim (Caller.JoinClaim)
	if err = core.ClaimStarted("sessa", &up); err != nil {
		t.Fatal(err)
	}
	if len(fork.Launch) != 32 || up.Launch != fork.Launch { // the up's launch carries the fork's claim's token (#2089)
		t.Fatalf("launch tokens: the fork's claim %q, its up %q", fork.Launch, up.Launch)
	}
	if err = core.Launched("sessa", "pf", "agent-1-pf"); err != nil {
		t.Fatal(err)
	}
	runs["pf"] = "agent-1-pf"
	got := core.AllStarted()["sessa"]
	if len(got) != 1 || got[0].Ends != EndsRun || got[0].Script != "r-1" || got[0].Parent != "a-sessa" || got[0].Run != "agent-1-pf" {
		t.Fatalf("the fork's claim: %+v", got)
	}
	again := Started{Name: "pf", Parent: "a-sessa", Ends: EndsRun, Script: "r-2"}
	if err = core.ClaimStarted("sessa", &again); err != nil {
		t.Fatal(err)
	}
	if got = core.AllStarted()["sessa"]; len(got) != 1 || got[0].Script != "r-2" || got[0].Run != "agent-1-pf" {
		t.Fatalf("a later fork of the session's own device: %+v", got)
	}
	// a launch again of a device the session holds from an earlier run takes a token of its own, for the run it makes (Again)
	if len(again.Launch) != 32 || again.Launch == fork.Launch || got[0].Again != again.Launch || got[0].Launch != fork.Launch {
		t.Fatalf("a launch again answered token %q; the claim %+v", again.Launch, got[0])
	}
	if err = core.Launched("sessa", "pf", ""); err != nil { // that fork's launch made no run: the claim keeps agent-1-pf
		t.Fatal(err)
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

// REVIEW-2028b N1, #2089: a core that starts settles every claim an ended core's launch left with no run, by the launch token the
// claim gave its launch, never by time. A claim is bound to its device's newest run when that run's record carries the claim's
// token (the ended core's own launch, which stays the session's), whenever that run began; it is dropped when the newest run is
// another launch's: a person's (no token) or another claim's, and when the claim has no token at all. A claim whose device has no
// record, or only the one it had as this core started, waits (the launch can still write its own), and only a final pass drops
// it. A claim already bound is left as it is.
func TestACoreThatStartsSettlesTheClaimsAnEndedCoreLeft(t *testing.T) {
	unsettledCleared(t)
	store := testStore(t)
	store.now = func() time.Time { return time.Unix(1_800_000_000, 0) }
	core := store.WithCurrent(func(string) (string, bool) { return "", false })
	if _, err := store.Start("sx1", StartOptions{Kind: KindMCP, Keep: true}); err != nil {
		t.Fatal(err)
	}
	tokens := map[string]string{}
	for _, name := range []string{"own", "ownlate", "persons", "others", "none", "earlier", "earliertoken", "settled", "untokened"} {
		started := Started{Name: name, Ends: EndsSession}
		if err := core.ClaimStarted("sx1", &started); err != nil {
			t.Fatal(err)
		}
		if len(started.Launch) != 32 || slices.Contains(slices.Collect(maps.Values(tokens)), started.Launch) {
			t.Fatalf("claim %s: launch token %q is not a new one", name, started.Launch)
		}
		tokens[name] = started.Launch
	}
	if err := core.Launched("sx1", "settled", "run-settled"); err != nil {
		t.Fatal(err)
	}
	if _, err := store.Update("sx1", func(r *Record) { // a claim made before claims carried a token
		for i := range r.Devices {
			if r.Devices[i].Name == "untokened" {
				r.Devices[i].Launch = ""
			}
		}
	}); err != nil {
		t.Fatal(err)
	}
	runs := map[string]NewestRun{
		"own":          {ID: "run-own", Launch: tokens["own"]},
		"ownlate":      {ID: "run-ownlate", Launch: tokens["ownlate"], Before: true}, // written before this core started: still the launch's
		"persons":      {ID: "run-person"},                                           // a person's up since this core started
		"others":       {ID: "run-others", Launch: tokens["own"]},                    // another claim's launch
		"earlier":      {ID: "run-earlier", Before: true},                            // the device's run before the claim
		"earliertoken": {ID: "run-earliertoken", Launch: tokens["own"], Before: true},
		"settled":      {ID: "run-other", Launch: tokens["settled"]},
		"untokened":    {ID: "run-untokened"},
	}
	newest := func(device string) (NewestRun, bool) {
		r, ok := runs[device]
		return r, ok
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
	bound, dropped, waiting, err := store.SettleUnbound("", false, newest)
	if err != nil || bound != 2 || dropped != 3 || !slices.Equal(waiting, []string{"none", "earlier", "earliertoken"}) {
		t.Fatalf("SettleUnbound = %d bound, %d dropped, waiting %v, %v", bound, dropped, waiting, err)
	}
	want := map[string]string{"own": "run-own", "ownlate": "run-ownlate", "settled": "run-settled", "none": "", "earlier": "", "earliertoken": ""}
	if got := claims(); !maps.Equal(got, want) {
		t.Fatalf("claims after the start: %v, want %v", got, want)
	}
	runs["earlier"] = NewestRun{ID: "run-launch", Launch: tokens["earlier"]} // the ended core's launch wrote its record
	runs["earliertoken"] = NewestRun{ID: "run-person2"}                      // a person's up replaced the earlier run
	if bound, dropped, waiting, err = store.SettleUnbound("", false, newest); err != nil || bound != 1 || dropped != 1 || !slices.Equal(waiting, []string{"none"}) {
		t.Fatalf("after the records changed: %d bound, %d dropped, waiting %v, %v", bound, dropped, waiting, err)
	}
	if _, dropped, waiting, err = store.SettleUnbound("none", true, newest); err != nil || dropped != 1 || len(waiting) != 0 {
		t.Fatalf("the final pass: %d dropped, waiting %v, %v", dropped, waiting, err)
	}
	want = map[string]string{"own": "run-own", "ownlate": "run-ownlate", "settled": "run-settled", "earlier": "run-launch"}
	if got := claims(); !maps.Equal(got, want) {
		t.Fatalf("claims after the final pass: %v, want %v", got, want)
	}
}
