package hostfacts

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"testing"
	"time"

	"frostline/domain/model"
	"frostline/ports"
)

// The session's record says which app is under test, and the observer's own Ask goes by it: with no such app running a shake is refused
// at once, where the test's runner would have been asked (and waited for).
func TestTheObserverAsksTheAppOfTheSessionsRecord(t *testing.T) {
	t.Parallel()
	f := newRefFixture(t, "agent-3-dv", "run")
	for _, dir := range []string{filepath.Join(f.run, "frames"), filepath.Join(f.state, "frostline-agent", "devices", "dv")} {
		if err := os.MkdirAll(dir, 0o700); err != nil {
			t.Fatal(err)
		}
	}
	f.session.Frames, f.session.UnderTest = model.NewGuestPath(filepath.Join(f.run, "frames")), "Target.app/Target"
	o := observer{session: &ObservationSession{session: f.session, device: "dv", state: f.state, uid: f.session.Endpoint.UID}}
	for verb, want := range map[string]ports.ReadKind{"shake": ports.ReadNoTarget, "pasteboard-read": ports.ReadStalled} {
		_, err := o.Ask(t.Context(), verb, "", 50*time.Millisecond, false)
		var read *ports.ReadError
		if !errors.As(err, &read) || read.Kind != want {
			t.Errorf("%s: %v, want kind %v", verb, err, want)
		}
	}
}

func TestRetargetInputRewritesTheSessionsContextCounter(t *testing.T) {
	t.Parallel()
	f := newRefFixture(t, "agent-1-dv", "run")
	devDir := filepath.Join(f.state, "frostline-agent", "devices", "dv")
	if err := os.MkdirAll(devDir, 0o700); err != nil {
		t.Fatal(err)
	}
	counter := filepath.Join(devDir, "context-agent-1-dv.n")
	if err := os.WriteFile(counter, []byte("1510681489"), 0o644); err != nil { //nolint:gosec // the writers' mode
		t.Fatal(err)
	}
	o := observer{session: &ObservationSession{session: f.session, device: "dv"}}
	if err := o.RetargetInput(t.Context(), 3939755087); err != nil {
		t.Fatal(err)
	}
	if body, _ := os.ReadFile(counter); string(body) != "3939755087" { //nolint:gosec // the test's own file
		t.Fatalf("counter %q", body)
	}
	if left, _ := filepath.Glob(filepath.Join(devDir, ".counter-*")); len(left) != 0 {
		t.Fatalf("staged files left: %v", left)
	}
	if err := o.RetargetInput(t.Context(), 0); err == nil {
		t.Fatal("a zero context was written")
	}

	// a plan writer holds the input lock: the rewrite waits for it rather than racing the plan's read
	held, err := LockRefInput(t.Context(), &f.session, "dv")
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(t.Context(), 100*time.Millisecond)
	defer cancel()
	if err = o.RetargetInput(ctx, 42); err == nil {
		t.Fatal("rewrote the counter under a held lock")
	}
	_ = held.Close()
	if body, _ := os.ReadFile(counter); string(body) != "3939755087" { //nolint:gosec // the test's own file
		t.Fatalf("counter changed under the lock: %q", body)
	}
}

// A link planted at the counter's name is replaced, never followed: the file it points at keeps its bytes.
func TestRetargetInputReplacesAPlantedLinkWithoutFollowingIt(t *testing.T) {
	t.Parallel()
	f := newRefFixture(t, "agent-2-dv", "run")
	devDir := filepath.Join(f.state, "frostline-agent", "devices", "dv")
	if err := os.MkdirAll(devDir, 0o700); err != nil {
		t.Fatal(err)
	}
	victim := filepath.Join(f.state, "victim")
	if err := os.WriteFile(victim, []byte("keep"), 0o600); err != nil {
		t.Fatal(err)
	}
	counter := filepath.Join(devDir, "context-agent-2-dv.n")
	if err := os.Symlink(victim, counter); err != nil {
		t.Fatal(err)
	}
	o := observer{session: &ObservationSession{session: f.session, device: "dv"}}
	if err := o.RetargetInput(t.Context(), 77); err != nil {
		t.Fatal(err)
	}
	if body, _ := os.ReadFile(victim); string(body) != "keep" { //nolint:gosec // the test's own file
		t.Fatalf("the link was followed: victim holds %q", body)
	}
	if info, err := os.Lstat(counter); err != nil || !info.Mode().IsRegular() {
		t.Fatalf("the counter is not a plain file now: %v %v", info, err)
	}
	if body, _ := os.ReadFile(counter); string(body) != "77" { //nolint:gosec // the test's own file
		t.Fatalf("counter %q", body)
	}
}
