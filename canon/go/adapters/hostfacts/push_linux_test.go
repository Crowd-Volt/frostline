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
		state, err := askPush(t.Context(), dir, "org.example.toy", []byte(`{"aps":{"alert":"hi"}}`), 5*time.Second, time.Second)
		if err != nil || state.Outcome != "offered" || !state.Foreground || state.ID == "" {
			t.Fatalf("push %d: %+v %v", i, state, err)
		}
	}
	first, second := <-sent, <-sent
	if first == second || !strings.HasSuffix(second, "\norg.example.toy\n{\"aps\":{\"alert\":\"hi\"}}") {
		t.Fatalf("requests %q then %q", first, second)
	}
	silent, _ := sceneFrames(t)
	_, err := askPush(t.Context(), silent, "org.example.toy", []byte(`{"aps":{}}`), 50*time.Millisecond, time.Second)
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
			state, err := askPush(t.Context(), dir, "org.example.toy", []byte(`{"aps":{"alert":"hi"}}`), 5*time.Second, time.Second)
			if err != nil || state.Outcome != outcome {
				t.Fatalf("outcome %s: %+v %v", outcome, state, err)
			}
		})
	}
}

// The fetch field and the fetch-status line are the guest's too: only their exact shapes count.
func TestFetchFieldAndStatusReadOnlyTheExactShape(t *testing.T) {
	t.Parallel()
	for word, want := range map[string]string{"sent": "sent", "-": "-", "not-running": "not-running", "unsupported": "unsupported", "failed": "failed"} {
		got, _, ok := parsePushStatus("seq=7 outcome=silent foreground=0 id=- fetch=" + word)
		if !ok || got.Fetch != want {
			t.Errorf("fetch=%s: %+v %v", word, got, ok)
		}
	}
	for _, line := range []string{"seq=7 outcome=silent foreground=0 id=- fetch=", "seq=7 outcome=silent foreground=0 id=- fetch=SENT",
		"seq=7 outcome=silent foreground=0 id=- fetch=sent extra=1", "seq=7 outcome=silent foreground=0 id=- result=sent",
		"seq=7 outcome=silent foreground=0 id=- fetch=../x"} {
		if got, _, ok := parsePushStatus(line); ok {
			t.Errorf("%q read as %+v", line, got)
		}
	}
	for _, word := range []string{"answered", "refused", "timeout"} {
		if result, _, _, ok := parseFetchStatus("seq=7 result=" + word + " ms=1"); !ok || result != word {
			t.Errorf("result=%s: %s %v", word, result, ok)
		}
	}
	if result, ms, seq, ok := parseFetchStatus("seq=7 result=answered ms=1234"); !ok || result != "answered" || ms != 1234 || seq != 7 {
		t.Fatalf("good fetch line: %s %d %d %v", result, ms, seq, ok)
	}
	for _, line := range []string{"", "seq=7 result=answered", "seq=7 result=new-data ms=1", "seq=7 result=answered ms=-1",
		"seq=7 result=answered ms=+1", "seq=+7 result=answered ms=1", "seq=7  result=answered ms=1", "seq=7 result=answered ms=1 x=1",
		"seq=7 result=answered ms=99999999999", "ms=1 seq=7 result=new-data", "seq=7 result=answered ms=1\x1b",
		"seq=7 result=answered ms=" + strings.Repeat("0", 60) + "1"} {
		if result, ms, _, ok := parseFetchStatus(line); ok {
			t.Errorf("%q read as %s %d", line, result, ms)
		}
	}
}

// The reader's own cap on fetch-status is the parse's: a line the parse would take, in a file one byte past the
// cap, is no answer; the same line one byte shorter is.
func TestFetchStatusOverItsCapIsNotRead(t *testing.T) {
	t.Parallel()
	for _, size := range []int{fetchLineMax, fetchLineMax + 1} {
		dir, frames := sceneFrames(t)
		head := "seq=7 result=answered ms="
		body := head + strings.Repeat("0", size-len(head)-2) + "1\n" // leading zeros: ParseUint takes them
		if _, _, _, ok := parseFetchStatus(strings.TrimSuffix(body, "\n")); !ok {
			t.Fatalf("the %d-byte line itself does not parse", size)
		}
		if err := os.WriteFile(filepath.Join(frames, fetchStatusFile), []byte(body), 0o600); err != nil {
			t.Fatal(err)
		}
		watch, err := dir.Watch()
		if err != nil {
			t.Fatal(err)
		}
		var answer ports.PushState
		awaitFetch(t.Context(), dir, watch, 7, 50*time.Millisecond, &answer)
		_ = watch.Close()
		if want := size == fetchLineMax; answer.FetchAnswered != want {
			t.Errorf("a %d-byte fetch-status: answered %v", size, answer.FetchAnswered)
		}
	}
}

// fakeFetchHost answers each new push request with fetch=sent and, after delay, a fetch-status line (a stale one first, for
// another request); a negative delay never answers the fetch.
func fakeFetchHost(t *testing.T, frames string, delay time.Duration) {
	t.Helper()
	done := make(chan struct{})
	t.Cleanup(func() { close(done) })
	put := func(name, line string) {
		stage := filepath.Join(frames, "."+name)
		if os.WriteFile(stage, []byte(line), 0o600) == nil {
			_ = os.Rename(stage, filepath.Join(frames, name))
		}
	}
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
			seq, _, _ := strings.Cut(seen, "\n")
			put(fetchStatusFile, "seq=1 result=refused ms=1\n")
			put(pushStatusFile, fmt.Sprintf("seq=%s outcome=silent foreground=0 id=- fetch=sent\n", seq))
			if delay >= 0 {
				time.Sleep(delay)
				put(fetchStatusFile, fmt.Sprintf("seq=%s result=answered ms=%d\n", seq, delay.Milliseconds()))
			}
		}
	}()
}

// A sent fetch waits for its own fetch-status line; none within the fetch wait is an unanswered fetch, not a failed push.
func TestASentFetchWaitsForItsOwnAnswer(t *testing.T) {
	t.Parallel()
	dir, frames := sceneFrames(t)
	fakeFetchHost(t, frames, 30*time.Millisecond)
	state, err := askPush(t.Context(), dir, "org.example.toy", []byte(`{"aps":{"content-available":1}}`), 5*time.Second, 5*time.Second)
	if err != nil || state.Fetch != "sent" || !state.FetchAnswered || state.FetchResult != "answered" || state.FetchMS != 30 {
		t.Fatalf("answered fetch: %+v %v", state, err)
	}
	quiet, quietFrames := sceneFrames(t)
	fakeFetchHost(t, quietFrames, -1)
	start := time.Now()
	state, err = askPush(t.Context(), quiet, "org.example.toy", []byte(`{"aps":{"content-available":1}}`), 5*time.Second, 100*time.Millisecond)
	if err != nil || state.Fetch != "sent" || state.FetchAnswered || state.FetchResult != "" || time.Since(start) > 4*time.Second {
		t.Fatalf("unanswered fetch: %+v %v after %v", state, err, time.Since(start))
	}
}
