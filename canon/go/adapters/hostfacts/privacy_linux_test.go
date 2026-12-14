package hostfacts

import (
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
	"time"

	"frostline/ports"
)

// The display host writes the status line, and the guest can write any file in its frames folder: only the exact shape is an
// answer.
func TestPrivacyStatusReadsOnlyTheHostsExactLine(t *testing.T) {
	t.Parallel()
	good, seq, ok := parsePrivacyStatus("seq=1796907538817000000 outcome=done service=-")
	if !ok || seq != 1796907538817000000 || good.Outcome != "done" || good.Service != "" {
		t.Fatalf("good line: %+v %d %v", good, seq, ok)
	}
	if failed, _, ok := parsePrivacyStatus("seq=7 outcome=failed service=media-library"); !ok || failed.Service != "media-library" {
		t.Fatalf("a failed service: %+v %v", failed, ok)
	}
	for _, line := range []string{
		"", "seq=7 outcome=done", "seq=7 outcome=Done service=-", "seq=x outcome=done service=-", "outcome=done seq=7 service=-",
		"seq=7 outcome=done service=- extra=1", "seq=7 outcome=" + strings.Repeat("a", 40) + " service=-",
		"seq=7 outcome=do\x1bne service=-", "seq=7 outcome=done service=../camera", "seq=7 outcome=done service=",
		"seq=7 outcome=done service=-" + strings.Repeat(" ", privacyLineMax),
		"seq=07 outcome=done service=-", "seq=+7 outcome=done service=-", "seq=7\toutcome=done service=-",
		"seq=7 outcome=done\vservice=-", "seq=7  outcome=done service=-", " seq=7 outcome=done service=-",
		"seq=7 outcome=done service=-\r", "seq=7 outcome=done service=- ",
	} {
		if got, _, ok := parsePrivacyStatus(line); ok {
			t.Errorf("%q read as %+v", line, got)
		}
	}
}

// fakePrivacyHost answers each new request in frames as the display host's privacy follower does, until the test ends; each
// request it read goes on the channel it returns.
func fakePrivacyHost(t *testing.T, frames, outcome, service string) <-chan string {
	t.Helper()
	done, stopped := make(chan struct{}), make(chan struct{})
	t.Cleanup(func() { close(done); <-stopped }) // joined: nothing of it runs after the test (a t.Error then panics under -race)
	got := make(chan string, 8)
	go func() {
		defer close(stopped)
		seen := ""
		for {
			select {
			case <-done:
				return
			case <-time.After(5 * time.Millisecond):
			}
			raw, err := os.ReadFile(filepath.Join(frames, privacyRequestFile)) //nolint:gosec // a test folder
			if err != nil || string(raw) == seen {
				continue
			}
			seen = string(raw)
			select {
			case got <- seen:
			case <-done:
				return
			}
			seq, _, _ := strings.Cut(seen, "\n")
			line := fmt.Sprintf("seq=%s outcome=%s service=%s\n", seq, outcome, service)
			stage := filepath.Join(frames, ".privacy")
			if os.WriteFile(stage, []byte(line), 0o600) == nil {
				_ = os.Rename(stage, filepath.Join(frames, privacyStatusFile))
			}
		}
	}()
	return got
}

// Two requests in a row: the second replaces the first (a publish never replaces a name), each answer is matched to its own
// request by seq, and no answer at all is a timed-out read.
func TestPrivacyRequestsFollowEachOtherAndCarryTheirWords(t *testing.T) {
	t.Parallel()
	dir, frames := sceneFrames(t)
	sent := fakePrivacyHost(t, frames, "done", "-")
	for i, request := range []string{"grant org.example.toy camera", "reset org.example.toy all"} {
		state, err := askPrivacy(t.Context(), dir, request, 5*time.Second)
		if err != nil || state.Outcome != "done" || state.Service != "" {
			t.Fatalf("request %d: %+v %v", i, state, err)
		}
	}
	first, second := <-sent, <-sent
	if !strings.HasSuffix(first, "\ngrant org.example.toy camera\n") || !strings.HasSuffix(second, "\nreset org.example.toy all\n") {
		t.Fatalf("requests %q then %q", first, second)
	}
	silent, _ := sceneFrames(t)
	_, err := askPrivacy(t.Context(), silent, "grant org.example.toy camera", 50*time.Millisecond)
	var read *ports.ReadError
	if !errors.As(err, &read) || read.Kind != ports.ReadTimedOut {
		t.Fatalf("no host: %v, want a timed-out read", err)
	}
}

// An answer to another request (an older seq, or one the guest wrote) is no answer: the core waits for its own.
func TestAPrivacyAnswerToAnotherRequestIsNotTaken(t *testing.T) {
	t.Parallel()
	dir, frames := sceneFrames(t)
	if err := os.WriteFile(filepath.Join(frames, privacyStatusFile), []byte("seq=7 outcome=done service=-\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	_, err := askPrivacy(t.Context(), dir, "grant org.example.toy camera", 100*time.Millisecond)
	var read *ports.ReadError
	if !errors.As(err, &read) || read.Kind != ports.ReadTimedOut {
		t.Fatalf("a stale answer was taken: %v", err)
	}
}

// The longest answer the host writes (a 20-digit seq, its longest outcome and service) is read whole.
func TestTheLongestPrivacyAnswerIsRead(t *testing.T) {
	t.Parallel()
	dir, frames := sceneFrames(t)
	fakePrivacyHost(t, frames, "unsupported", "media-library")
	state, err := askPrivacy(t.Context(), dir, "grant org.example.toy all", 5*time.Second)
	if err != nil || state.Outcome != "unsupported" || state.Service != "media-library" {
		t.Fatalf("%+v %v", state, err)
	}
}

// plantOnEachRequest runs plant with the seq of each new request the core publishes at frames/request, until the test ends.
func plantOnEachRequest(t *testing.T, frames, request string, plant func(seq string)) {
	t.Helper()
	done, stopped := make(chan struct{}), make(chan struct{})
	t.Cleanup(func() { close(done); <-stopped }) // joined: nothing of it runs after the test (a t.Error then panics under -race)
	go func() {
		defer close(stopped)
		seen := ""
		for {
			select {
			case <-done:
				return
			case <-time.After(2 * time.Millisecond):
			}
			raw, err := os.ReadFile(filepath.Join(frames, request)) //nolint:gosec // a test folder
			if err != nil || string(raw) == seen {
				continue
			}
			seen = string(raw)
			seq, _, _ := strings.Cut(seen, "\n")
			plant(seq)
		}
	}()
}

// renameInto puts a file made by build at frames/status in one rename, as a guest would.
func renameInto(t *testing.T, frames, status string, build func(path string) error) {
	t.Helper()
	staged := filepath.Join(frames, ".plant")
	_ = os.RemoveAll(staged)
	if err := build(staged); err != nil {
		t.Error(err)
		return
	}
	if err := os.Rename(staged, filepath.Join(frames, status)); err != nil {
		t.Error(err)
	}
}

// What the guest can put at privacy-status: none is an answer, none is followed out of frames, read past the
// line cap or waited on past the request's wait. An exact line in a plain file is believed: it is the device's own report.
func TestNoPlantAtPrivacyStatusIsAnAnswer(t *testing.T) {
	t.Parallel()
	outside := t.TempDir()
	answer := func(seq string) []byte { return []byte("seq=" + seq + " outcome=done service=-\n") }
	plants := map[string]func(path, seq string) error{
		"a link to a host file": func(path, seq string) error {
			target := filepath.Join(outside, "status-"+seq)
			if err := os.WriteFile(target, answer(seq), 0o600); err != nil {
				return fmt.Errorf("host file: %w", err)
			}
			return os.Symlink(target, path)
		},
		"a hard link": func(path, seq string) error {
			target := path + "-" + seq
			if err := os.WriteFile(target, answer(seq), 0o600); err != nil {
				return fmt.Errorf("link target: %w", err)
			}
			return os.Link(target, path)
		},
		"a fifo":   func(path, _ string) error { return syscall.Mkfifo(path, 0o600) },
		"a folder": func(path, _ string) error { return os.Mkdir(path, 0o700) },
		"a line past the cap": func(path, seq string) error {
			return os.WriteFile(path, []byte("seq="+seq+" outcome=done service=-"+strings.Repeat(" ", privacyLineMax)+"\n"), 0o600)
		},
		"a sparse GiB": func(path, seq string) error {
			f, err := os.Create(path) //nolint:gosec // a test folder
			if err != nil {
				return fmt.Errorf("sparse file: %w", err)
			}
			if _, err = f.Write(answer(seq)); err == nil {
				err = f.Truncate(1 << 30)
			}
			return errors.Join(err, f.Close())
		},
		"tabs and a carriage return": func(path, seq string) error {
			return os.WriteFile(path, []byte("seq="+seq+"\toutcome=done\vservice=-\r\n"), 0o600)
		},
		"a leading zero": func(path, seq string) error {
			return os.WriteFile(path, []byte("seq=0"+seq+" outcome=done service=-\n"), 0o600)
		},
		"a plus sign": func(path, seq string) error {
			return os.WriteFile(path, []byte("seq=+"+seq+" outcome=done service=-\n"), 0o600)
		},
	}
	const wait = 300 * time.Millisecond
	for name, plant := range plants {
		t.Run(name, func(t *testing.T) {
			t.Parallel()
			dir, frames := sceneFrames(t)
			plantOnEachRequest(t, frames, privacyRequestFile, func(seq string) {
				renameInto(t, frames, privacyStatusFile, func(path string) error { return plant(path, seq) })
			})
			start := time.Now()
			state, err := askPrivacy(t.Context(), dir, "revoke org.example.toy camera", wait)
			if took := time.Since(start); err == nil || !errors.Is(err, errPrivacyAnswer) || took > wait+2*time.Second {
				t.Fatalf("read as %+v, %v after %s", state, err, took)
			}
		})
	}
	t.Run("the exact line", func(t *testing.T) {
		t.Parallel()
		dir, frames := sceneFrames(t)
		plantOnEachRequest(t, frames, privacyRequestFile, func(seq string) {
			renameInto(t, frames, privacyStatusFile, func(path string) error { return os.WriteFile(path, answer(seq), 0o600) })
		})
		if state, err := askPrivacy(t.Context(), dir, "revoke org.example.toy camera", 5*time.Second); err != nil || state.Outcome != "done" {
			t.Fatalf("%+v %v", state, err)
		}
	})
}

// What the guest can put at privacy-request before the core writes one: the core never writes through it, never
// creates a file outside frames and never waits on it.
func TestNoPlantAtPrivacyRequestIsWrittenThrough(t *testing.T) {
	t.Parallel()
	const wait = 200 * time.Millisecond
	for _, name := range []string{"link", "dangling link", "fifo"} {
		t.Run(name, func(t *testing.T) {
			t.Parallel()
			outside := t.TempDir()
			victim, absent := filepath.Join(outside, "victim"), filepath.Join(outside, "absent")
			if err := os.WriteFile(victim, []byte("keep"), 0o600); err != nil {
				t.Fatal(err)
			}
			dir, frames := sceneFrames(t)
			request := filepath.Join(frames, privacyRequestFile)
			var err error
			switch name {
			case "link":
				err = os.Symlink(victim, request)
			case "dangling link":
				err = os.Symlink(absent, request)
			default:
				err = syscall.Mkfifo(request, 0o600)
			}
			if err != nil {
				t.Fatal(err)
			}
			start := time.Now()
			if _, err = askPrivacy(t.Context(), dir, "grant org.example.toy camera", wait); !errors.Is(err, errPrivacyAnswer) {
				t.Fatalf("no host, so no answer: %v", err)
			}
			if took := time.Since(start); took > wait+2*time.Second {
				t.Fatalf("took %s", took)
			}
			kept, _ := os.ReadFile(victim) //nolint:gosec // a test folder
			info, statErr := os.Lstat(request)
			if _, absentErr := os.Stat(absent); string(kept) != "keep" || absentErr == nil || statErr != nil || !info.Mode().IsRegular() {
				t.Fatalf("victim %q, outside created %v, request %v %v", kept, absentErr == nil, info, statErr)
			}
		})
	}
	t.Run("folder", func(t *testing.T) {
		t.Parallel()
		dir, frames := sceneFrames(t)
		if err := os.Mkdir(filepath.Join(frames, privacyRequestFile), 0o700); err != nil {
			t.Fatal(err)
		}
		start := time.Now()
		if _, err := askPrivacy(t.Context(), dir, "grant org.example.toy camera", wait); err == nil || time.Since(start) > wait+2*time.Second {
			t.Fatalf("a folder in the way is an error at once: %v after %s", err, time.Since(start))
		}
	})
}
