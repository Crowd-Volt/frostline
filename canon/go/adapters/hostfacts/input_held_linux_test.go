package hostfacts

import (
	"context"
	"os"
	"path/filepath"
	"testing"

	"frostline/domain/model"
	"frostline/ports"
)

func TestUnplayedInputIsTheLastPlanWithoutAResult(t *testing.T) {
	f := newRefFixture(t, "s1", "r1")
	frames := filepath.Join(f.run, "frames")
	if err := os.Mkdir(frames, 0o700); err != nil {
		t.Fatal(err)
	}
	f.session.Frames = model.NewGuestPath(frames)
	write := func(path, body string) {
		t.Helper()
		if err := os.WriteFile(path, []byte(body), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	waiting := func() bool {
		t.Helper()
		got, err := UnplayedInput(context.Background(), f.state, uint32(os.Getuid()), "", &f.session) //nolint:gosec // a uid
		if err != nil {
			t.Fatal(err)
		}
		return got
	}
	counter := filepath.Join(f.state, "frostline-agent", "plan-s1.n")
	if waiting() {
		t.Fatal("no plan was ever sent")
	}
	write(counter, "1")
	if waiting() {
		t.Fatal("the next plan is the first")
	}
	write(counter, "3") // plans 1 and 2 were sent
	// the Python tap writes the counter under a team account's umask 002
	if err := os.Chmod(counter, 0o664); err != nil { //nolint:gosec // the shape the writer leaves
		t.Fatal(err)
	}
	write(filepath.Join(frames, "frostline-plan-result-1.json"), `{"plan":1,"status":"done"}`)
	if !waiting() {
		t.Fatal("plan 2 has no result: the injector still holds it")
	}
	write(filepath.Join(frames, "frostline-plan-result-2.json"), `{"plan":2,"status":"done"}`)
	if waiting() {
		t.Fatal("plan 2 was played")
	}
}

// A clock nothing is stepping leaves the frame on screen; one being stepped still draws the frames a capture asks for.
func TestOnlyAStandingClockIsCapturedAsItIs(t *testing.T) {
	for state, want := range map[string]bool{"frozen": true, "paused": true, "stepping": false, "warmup": false} {
		if got := standing(ports.Hold{State: state}, true); got != want {
			t.Fatalf("%s: standing %v", state, got)
		}
	}
	if standing(ports.Hold{State: "frozen"}, false) {
		t.Fatal("nothing holds the clock")
	}
}
