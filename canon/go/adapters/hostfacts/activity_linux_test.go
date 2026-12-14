package hostfacts

import (
	"context"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"frostline/adapters/guest"
	"frostline/adapters/guest/guesttest"
	"frostline/ports"
)

// The display host writes the status line, and the guest can write any file in its frames folder: only the exact shape is an
// answer.
func TestActivityStatusReadsOnlyTheHostsExactLine(t *testing.T) {
	t.Parallel()
	good, seq, ok := parseActivityStatus("seq=1796907538817000000 outcome=sent")
	if !ok || seq != 1796907538817000000 || good.Outcome != "sent" {
		t.Fatalf("good line: %+v %d %v", good, seq, ok)
	}
	for _, line := range []string{
		"", "seq=7", "outcome=sent seq=7", "seq=7 outcome=Sent", "seq=7 outcome=sent extra=1", "seq=x outcome=sent",
		"seq=-7 outcome=sent", "seq=+7 outcome=sent", "seq= outcome=sent", "seq=7  outcome=sent", "seq=7 outcome=../x",
		"seq=7 outcome=" + strings.Repeat("a", 40), "seq=7 outcome=se\x1bnt", "seq=99999999999999999999 outcome=sent",
	} {
		if got, _, ok := parseActivityStatus(line); ok {
			t.Errorf("%q read as %+v", line, got)
		}
	}
}

// fakeActivityHost answers each new request in frames as the display host's activity follower does, until the test ends; each
// request it read goes on the channel it returns.
func fakeActivityHost(t *testing.T, frames, outcome string) <-chan string {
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
			raw, err := os.ReadFile(filepath.Join(frames, activityRequestFile)) //nolint:gosec // a test folder
			if err != nil || string(raw) == seen {
				continue
			}
			seen = string(raw)
			got <- seen
			seq, _, _ := strings.Cut(seen, "\n")
			stage := filepath.Join(frames, ".activity")
			if os.WriteFile(stage, fmt.Appendf(nil, "seq=%s outcome=%s\n", seq, outcome), 0o600) == nil {
				_ = os.Rename(stage, filepath.Join(frames, activityStatusFile))
			}
		}
	}()
	return got
}

// Two requests in a row: the second replaces the first (a publish never replaces a name), each carries the bundle and the link
// on their own lines, and each answer is matched to its own request by seq.
func TestActivityRequestsFollowEachOtherAndCarryTheBundleAndLink(t *testing.T) {
	t.Parallel()
	dir, frames := sceneFrames(t)
	sent := fakeActivityHost(t, frames, "sent")
	for i := range 2 {
		link := fmt.Sprintf("https://example.test/item/%d", i)
		state, err := askActivity(t.Context(), dir, "org.example.toy", link, 5*time.Second)
		if err != nil || state.Outcome != "sent" {
			t.Fatalf("request %d: %+v %v", i, state, err)
		}
		lines := strings.Split(<-sent, "\n")
		if len(lines) != 4 || lines[1] != "org.example.toy" || lines[2] != link || lines[3] != "" {
			t.Fatalf("request %d as published: %q", i, lines)
		}
	}
}

// A host that never answers, or answers another request, is a read error once the wait is over: never a stale outcome.
func TestAnActivityRequestNobodyAnswersIsAReadError(t *testing.T) {
	t.Parallel()
	dir, frames := sceneFrames(t)
	if err := os.WriteFile(filepath.Join(frames, activityStatusFile), []byte("seq=1 outcome=sent\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	_, err := askActivity(t.Context(), dir, "org.example.toy", "https://example.test/", 150*time.Millisecond)
	var read *ports.ReadError
	if !errors.As(err, &read) || read.Kind != ports.ReadTimedOut || !errors.Is(err, errActivityAnswer) {
		t.Fatalf("no answer: %v, want a timed-out read", err)
	}
}

// The request and its answer under ruling 36's hostile kit: whatever the device left in its frames folder, and a status file
// that is a link to a file outside it, one request takes bounded time and memory, reads no outside text, and is no answer.
func TestAnActivityRequestUnderTheHostileKit(t *testing.T) {
	outside := filepath.Join(t.TempDir(), "status")
	if err := os.WriteFile(outside, []byte("seq=1 outcome="+guesttest.Canary+"\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	guesttest.Check(t, guesttest.FromEnv(), guesttest.Bounds{Wall: 3 * time.Second, Alloc: 32 << 20},
		func(ctx context.Context, frames string) (string, error) {
			if err := os.Symlink(outside, filepath.Join(frames, activityStatusFile)); err != nil {
				return "", fmt.Errorf("plant the status link: %w", err)
			}
			anchor, err := os.Open(filepath.Dir(frames)) //nolint:gosec // a test folder
			if err != nil {
				return "", fmt.Errorf("open the anchor: %w", err)
			}
			defer func() { _ = anchor.Close() }()
			dir, err := guest.Open(ctx, anchor, filepath.Base(frames), uint32(os.Getuid())) //nolint:gosec // a uid
			if err != nil {
				return "", fmt.Errorf("open the frames: %w", err)
			}
			defer func() { _ = dir.Close() }()
			state, err := askActivity(ctx, dir, "org.example.toy", "https://example.test/", 300*time.Millisecond)
			if err == nil {
				return state.Outcome, errors.New("a planted status was an answer")
			}
			return state.Outcome, err
		})
}
