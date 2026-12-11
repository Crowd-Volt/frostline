package hostfacts

import (
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"frostline/ports"
)

// The display host writes the status line, and the guest can write any file in its frames folder: only the exact shape is an
// answer.
func TestPushStatusReadsOnlyTheHostsExactLine(t *testing.T) {
	t.Parallel()
	good, seq, ok := parsePushStatus("seq=1796907538817000000 outcome=offered foreground=1 id=5A1B2C3D-0000-4E5F-8A9B-0123456789AB")
	if !ok || seq != 1796907538817000000 || good.Outcome != "offered" || !good.Foreground || good.ID != "5A1B2C3D-0000-4E5F-8A9B-0123456789AB" {
		t.Fatalf("good line: %+v %d %v", good, seq, ok)
	}
	if none, _, ok := parsePushStatus("seq=7 outcome=malformed foreground=0 id=-"); !ok || none.ID != "" || none.Foreground {
		t.Fatalf("no request: %+v %v", none, ok)
	}
	for _, line := range []string{
		"", "seq=7 outcome=offered foreground=1", "seq=7 outcome=Offered foreground=1 id=-", "seq=7 outcome=offered foreground=2 id=-",
		"seq=x outcome=offered foreground=0 id=-", "seq=7 outcome=offered foreground=0 id=../../etc", "outcome=offered seq=7 foreground=0 id=-",
		"seq=7 outcome=offered foreground=0 id=- extra=1", "seq=7 outcome=" + strings.Repeat("a", 40) + " foreground=0 id=-",
		"seq=7 outcome=off\x1bered foreground=0 id=-",
	} {
		if got, _, ok := parsePushStatus(line); ok {
			t.Errorf("%q read as %+v", line, got)
		}
	}
}

// fakePushHost answers each new request in frames as the display host's push follower does, until the test ends; each request
// it read goes on the channel it returns.
func fakePushHost(t *testing.T, frames, outcome string) <-chan string {
	t.Helper()
	done := make(chan struct{})
	t.Cleanup(func() { close(done) })
	got := make(chan string, 8)
	go func() {
		seen := ""
		for {
			select {
			case <-done:
				return
			case <-time.After(5 * time.Millisecond):
			}
			raw, err := os.ReadFile(filepath.Join(frames, pushRequestFile)) //nolint:gosec // a test folder
			if err != nil || string(raw) == seen {
				continue
			}
			seen = string(raw)
			got <- seen
			seq, _, _ := strings.Cut(seen, "\n")
			line := fmt.Sprintf("seq=%s outcome=%s foreground=1 id=5A1B2C3D-0000-4E5F-8A9B-0123456789AB\n", seq, outcome)
			stage := filepath.Join(frames, ".push")
			if os.WriteFile(stage, []byte(line), 0o600) == nil {
				_ = os.Rename(stage, filepath.Join(frames, pushStatusFile))
			}
		}
	}()
	return got
}

// Two pushes in a row: the second replaces the first request (a publish never replaces a name), and each answer is matched to
// its own request by seq.
func TestPushRequestsFollowEachOtherAndCarryTheBundleAndPayload(t *testing.T) {
	t.Parallel()
	dir, frames := sceneFrames(t)
	sent := fakePushHost(t, frames, "offered")
	for i := range 2 {
		state, err := askPush(t.Context(), dir, "org.example.toy", []byte(`{"aps":{"alert":"hi"}}`), 5*time.Second)
		if err != nil || state.Outcome != "offered" || !state.Foreground || state.ID == "" {
			t.Fatalf("push %d: %+v %v", i, state, err)
		}
	}
	first, second := <-sent, <-sent
	if first == second || !strings.HasSuffix(second, "\norg.example.toy\n{\"aps\":{\"alert\":\"hi\"}}") {
		t.Fatalf("requests %q then %q", first, second)
	}
	silent, _ := sceneFrames(t)
	_, err := askPush(t.Context(), silent, "org.example.toy", []byte(`{"aps":{}}`), 50*time.Millisecond)
	var read *ports.ReadError
	if !errors.As(err, &read) || read.Kind != ports.ReadTimedOut {
		t.Fatalf("no host: %v, want a timed-out read", err)
	}
}

// Every word the display host answers reaches the core: the longest status lines (not-authorized, engine-busy) are over the
// scene follower's 96-byte line and timed out while push read its status with that cap.
func TestEveryPushOutcomeLineIsRead(t *testing.T) {
	t.Parallel()
	for _, outcome := range []string{"offered", "banner", "not-authorized", "silent", "unsupported", "rejected", "malformed", "no-engine",
		"engine-busy"} {
		t.Run(outcome, func(t *testing.T) {
			t.Parallel()
			dir, frames := sceneFrames(t)
			fakePushHost(t, frames, outcome)
			state, err := askPush(t.Context(), dir, "org.example.toy", []byte(`{"aps":{"alert":"hi"}}`), 5*time.Second)
			if err != nil || state.Outcome != outcome {
				t.Fatalf("outcome %s: %+v %v", outcome, state, err)
			}
		})
	}
}
