package service

import (
	"context"
	"errors"
	"slices"
	"testing"
	"time"

	"frostline/api/wire"
)

// A call that drives a paused device's screen or app is refused with the resume line; the verbs that read what is left of a
// device, end it or name snapshots pass, and so does every verb that does not use the screen. A device the check cannot read is
// not refused (the call goes on as before pause existed).
func TestAPausedDeviceRefusesTheCallsThatNeedItRunning(t *testing.T) {
	paused := map[string]bool{"d1": true}
	g := &PauseGate{Paused: func(_ context.Context, device string) (bool, error) {
		if device == "broken" {
			return false, errors.New("systemctl did not answer")
		}
		return paused[device], nil
	}}
	yes, no := true, false
	screen := Verb{Name: "tap", Guard: Guard{Screen: &yes}}
	for _, v := range []Verb{screen, {Name: "relaunch", Guard: Guard{Screen: &yes}}, {Name: "up", Guard: Guard{Screen: &yes}}} {
		f := g.Refusal(t.Context(), &v, "d1")
		if f == nil || f.Class != ClassSession || f.Next != "frostline --device d1 device resume" {
			t.Fatalf("%s on a paused device: %+v", v.Name, f)
		}
	}
	if f := g.Refusal(t.Context(), &screen, ""); f != nil {
		t.Fatalf("the solo device is not paused: %+v", f)
	}
	paused[""] = true
	g.Forget("") // a pause
	if f := g.Refusal(t.Context(), &screen, ""); f == nil || f.Next != "frostline device resume" {
		t.Fatalf("the paused solo device: %+v", f)
	}
	for _, v := range []Verb{{Name: "down", Guard: Guard{Screen: &yes}}, {Name: "autopsy", Guard: Guard{Screen: &yes}},
		{Name: "report", Guard: Guard{Screen: &yes}}, {Name: "state list", Guard: Guard{Screen: &yes}}, {Name: "state rm", Guard: Guard{Screen: &yes}},
		{Name: "status", Guard: Guard{Screen: &no}}, {Name: "logs"}, {Name: "device resume", Guard: Guard{Screen: &no}}} {
		if f := g.Refusal(t.Context(), &v, "d1"); f != nil {
			t.Fatalf("%s on a paused device was refused: %+v", v.Name, f)
		}
	}
	if f := g.Refusal(t.Context(), &screen, "broken"); f != nil {
		t.Fatalf("an unreadable pause refused the call: %+v", f)
	}
	var none *PauseGate
	if f := none.Refusal(t.Context(), &screen, "d1"); f != nil {
		t.Fatalf("no gate: %+v", f)
	}
}

// The gate asks the host at most once per device in pauseCacheFor; pause and resume forget the device, so the call after a
// resume is never refused from the cache.
func TestThePauseCheckIsCachedAndForgottenOnPauseAndResume(t *testing.T) {
	asked, paused := 0, true
	now := time.Unix(1000, 0)
	g := &PauseGate{Now: func() time.Time { return now }, Paused: func(context.Context, string) (bool, error) {
		asked++
		return paused, nil
	}}
	yes := true
	tap := Verb{Name: "tap", Guard: Guard{Screen: &yes}}
	for range 3 {
		if g.Refusal(t.Context(), &tap, "d1") == nil {
			t.Fatal("not refused")
		}
	}
	if asked != 1 {
		t.Fatalf("asked %d times", asked)
	}
	paused = false
	g.Forget("d1") // a resume
	if f := g.Refusal(t.Context(), &tap, "d1"); f != nil || asked != 2 {
		t.Fatalf("after a resume: %+v, asked %d", f, asked)
	}
	paused = true
	now = now.Add(pauseCacheFor + time.Millisecond)
	if f := g.Refusal(t.Context(), &tap, "d1"); f == nil || asked != 3 {
		t.Fatalf("after the cache: %+v, asked %d", f, asked)
	}
}

// The server asks its pause gate for every call; a server with none refuses nothing.
func TestTheServerAsksItsPauseGate(t *testing.T) {
	yes := true
	tap := Verb{Name: "tap", Guard: Guard{Screen: &yes}}
	s := &Server{cfg: Config{Pause: &PauseGate{Paused: func(context.Context, string) (bool, error) { return true, nil }}}}
	if f := s.pausedRefusal(&tap, &wire.Call{Verb: "tap", Device: "d1"}); f == nil || f.Next != "frostline --device d1 device resume" {
		t.Fatalf("%+v", f)
	}
	if f := (&Server{}).pausedRefusal(&tap, &wire.Call{Verb: "tap", Device: "d1"}); f != nil {
		t.Fatalf("no gate: %+v", f)
	}
}

// The gate over the real catalog: root's rulings name what a paused device still answers (down, status, logs, device list,
// device resume, autopsy, report, state list, state rm) and what it refuses (relaunch, up, and every call that reaches into
// the device: device spawn's tool would run inside the stopped unit). Every verb that names a device is refused unless it is on
// the pass list, and the test pins every verb a paused device answers, the exempt ones too: a verb added to the catalog either is
// refused or fails this test until someone classifies it here.
func TestThePauseGateOverTheCatalogRefusesByDefault(t *testing.T) {
	m, err := ManifestFromSchema(catalog(t))
	if err != nil {
		t.Fatal(err)
	}
	for _, name := range pausePasses() {
		if _, ok := m.Lookup(name); !ok {
			t.Errorf("pausePasses names %q, which the catalog does not have", name)
		}
	}
	for _, name := range []string{"relaunch", "up", "device spawn", "look", "tap", "type", "wait", "expect", "record", "fork", "test",
		"frame", "state save", "state restore", "device appearance", "device open-url", "net", "_shot", "_ocr", "_prewarm"} {
		v, ok := m.Lookup(name)
		if !ok || !PauseApplies(&v) {
			t.Errorf("%s: a paused device must refuse it (in catalog: %v)", name, ok)
		}
	}
	passing := make([]string, 0, len(m.verbs))
	for name, v := range m.verbs {
		if !PauseApplies(&v) {
			passing = append(passing, name)
		}
	}
	slices.Sort(passing)
	// every verb a paused device still answers, the ones that name no device's session (exempt) too: a verb added to the catalog
	// lands outside this list, so the gate refuses it until someone decides otherwise and writes it here
	want := []string{"_admit", "_blob", "_cache-build", "_cache-kick", "_enroll", "_evidence", "_forward-agent", "_forward-ended", "_ls-prep", "_order-check",
		"_ps", "_read-run", "_runtime", "_scrub", "_session", "_supervise", "_views-gc", "_warm-wait", "app add", "app list", "app remove", "artifacts",
		"autopsy", "device ask", "device claim", "device hold", "device list", "device pause", "device release", "device resume", "device trust", "device types", "device untrust", "doctor", "down",
		"gc", "help", "logs", "mcp", "report", "run", "setup", "state list", "state rm", "status", "token", "update", "version"}
	if !slices.Equal(passing, want) {
		t.Fatalf("device calls a paused device answers: %v, want %v (a change here is a decision: say it in the PR)", passing, want)
	}
	yes, no := true, false
	for _, v := range []Verb{{Name: "device newthing", Guard: Guard{DeviceGate: "owner", Screen: &no}}, {Name: "newthing", Guard: Guard{Screen: &no}},
		{Name: "newread", Guard: Guard{DeviceGate: "exempt"}}, {Name: "newlook", Guard: Guard{DeviceGate: "exempt", Screen: &yes}}} {
		if !PauseApplies(&v) {
			t.Errorf("an unclassified verb %+v passed the pause gate", v)
		}
	}
	if v, ok := m.Lookup("device list"); !ok || PauseApplies(&v) {
		t.Error("device list must answer on a paused device")
	}
}

// An answer the gate asked for before a pause or resume forgot the device is not kept: the next call asks again.
func TestAnAnswerFromBeforeAForgetIsNotKept(t *testing.T) {
	var g *PauseGate
	g = &PauseGate{Paused: func(context.Context, string) (bool, error) {
		g.Forget("d1") // a pause finished while this lookup ran
		return false, nil
	}}
	tap := Verb{Name: "tap", Guard: Guard{DeviceGate: "owner"}}
	_ = g.Refusal(t.Context(), &tap, "d1")
	g.mu.Lock()
	_, kept := g.seen["d1"]
	g.mu.Unlock()
	if kept {
		t.Fatal("the gate kept an answer read before the device was forgotten")
	}
}
