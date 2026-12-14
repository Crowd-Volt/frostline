package hostfacts

import (
	"errors"
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
	"time"

	"frostline/ports"
)

// The host's answer is believed only in its exact shape: counts are short plain decimals (SEC-posture-d1 F2: a 4,000-digit
// count is no answer, never decoded) and no more scenes took the spec than there are.
func TestRegionsStatusReadsOnlyTheHostsExactLine(t *testing.T) {
	t.Parallel()
	for line, want := range map[string]ports.RegionsState{
		"spec=division:334.5,0,0,951 scenes=1 sent=1": {Spec: "division:334.5,0,0,951", Scenes: 1, Sent: 1},
		"spec= scenes=2 sent=0":                       {Scenes: 2},
	} {
		if got, ok := parseRegionsStatus(line); !ok || got != want {
			t.Errorf("%q read as %+v %v", line, got, ok)
		}
	}
	for _, line := range []string{
		"", "spec= scenes=1", "spec= scenes=1 sent=2", "spec= scenes=01 sent=1", "spec= scenes=+1 sent=1", "spec= scenes=-1 sent=0",
		"spec= scenes=1 sent=1 extra=1", "spec=  scenes=1 sent=1", "spec= scenes=1\tsent=1", "spec= scenes=1 sent=1\r",
		"spec=../x scenes=1 sent=1", "spec=Division:1,0,0,1 scenes=1 sent=1", "scenes=1 spec= sent=1",
		"spec= scenes=1000000 sent=1", "spec= scenes=" + strings.Repeat("9", 4000) + " sent=" + strings.Repeat("9", 4000),
	} {
		if got, ok := parseRegionsStatus(line); ok {
			t.Errorf("%q read as %+v", line, got)
		}
	}
}

// fakeRegionsHost answers each new spec in frames as host_scene.m does, sent to one scene; each spec it read goes on the channel.
func fakeRegionsHost(t *testing.T, frames string) <-chan string {
	t.Helper()
	done := make(chan struct{})
	t.Cleanup(func() { close(done) })
	got := make(chan string, 8)
	go func() {
		var seen os.FileInfo
		for {
			select {
			case <-done:
				return
			case <-time.After(5 * time.Millisecond):
			}
			path := filepath.Join(frames, sceneRegionsFile)
			info, err := os.Stat(path)
			// a new request is a new inode or a new mtime, as host_scene.m reads it: a filesystem may hand the removed one's inode
			// number straight back (ext4 did on the check runner, 12-14)
			if err != nil || (seen != nil && os.SameFile(seen, info) && seen.ModTime().Equal(info.ModTime())) {
				continue
			}
			raw, err := os.ReadFile(path) //nolint:gosec // a test folder
			if err != nil {
				continue
			}
			seen = info
			spec := strings.TrimSpace(string(raw))
			got <- string(raw)
			stage := filepath.Join(frames, ".scene-regions-status.tmp")
			if os.WriteFile(stage, []byte("spec="+spec+" scenes=1 sent=1\n"), 0o600) == nil {
				_ = os.Rename(stage, filepath.Join(frames, sceneRegionsStatus))
			}
		}
	}()
	return got
}

// Half, open, then half again: each request replaces the last, the last answer is cleared first so the second half is not
// answered by the first one's line, and each answer names its own spec.
func TestRegionRequestsFollowEachOtherAndTakeOnlyTheirOwnAnswer(t *testing.T) {
	t.Parallel()
	dir, frames := sceneFrames(t)
	sent := fakeRegionsHost(t, frames)
	for _, spec := range []string{"division:334.5,0,0,951", "", "division:334.5,0,0,951"} {
		state, err := askRegions(t.Context(), dir, spec, 5*time.Second)
		if err != nil || state.Spec != spec || state.Sent != 1 {
			t.Fatalf("%q: %+v %v", spec, state, err)
		}
		if got := <-sent; got != spec+"\n" {
			t.Fatalf("published %q, want %q", got, spec+"\n")
		}
	}
	stale, staleFrames := sceneFrames(t)
	if err := os.WriteFile(filepath.Join(staleFrames, sceneRegionsStatus), []byte("spec= scenes=1 sent=1\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	_, err := askRegions(t.Context(), stale, "", 100*time.Millisecond)
	var read *ports.ReadError
	if !errors.As(err, &read) || read.Kind != ports.ReadTimedOut || !errors.Is(err, errRegionsAnswer) {
		t.Fatalf("the last call's answer, no host: %v, want a timed-out read", err)
	}
}

// SEC-posture-d1 F3: a folder at the request name, or at the answer's, is an error at once, not a wait; nothing outside frames
// is written through a link at the request name. SEC-posture-d1-fold N2: nor through a hard link there; and what the guest puts
// at the answer's name after the request (a FIFO, a link to an outside file holding a valid answer) is never an answer.
func TestNoPlantAtTheRegionNamesIsWrittenThrough(t *testing.T) {
	t.Parallel()
	const wait = 200 * time.Millisecond
	for _, name := range []string{sceneRegionsFile, sceneRegionsStatus} {
		dir, frames := sceneFrames(t)
		if err := os.Mkdir(filepath.Join(frames, name), 0o700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(frames, name, "x"), nil, 0o600); err != nil {
			t.Fatal(err)
		}
		start := time.Now() // a failure that waited would take the whole 5 s
		_, err := askRegions(t.Context(), dir, "", 5*time.Second)
		var read *ports.ReadError
		if !errors.As(err, &read) || read.Kind != ports.ReadFailed || time.Since(start) > 2*time.Second {
			t.Fatalf("a folder at %s: %v after %s, want a failed read at once", name, err, time.Since(start))
		}
	}
	outside := t.TempDir()
	victim := filepath.Join(outside, "victim")
	if err := os.WriteFile(victim, []byte("keep"), 0o600); err != nil {
		t.Fatal(err)
	}
	dir, frames := sceneFrames(t)
	if err := os.Symlink(victim, filepath.Join(frames, sceneRegionsFile)); err != nil {
		t.Fatal(err)
	}
	if _, err := askRegions(t.Context(), dir, "", wait); !errors.Is(err, errRegionsAnswer) {
		t.Fatalf("no host, so no answer: %v", err)
	}
	if kept, _ := os.ReadFile(victim); string(kept) != "keep" { //nolint:gosec // a test folder
		t.Fatalf("the victim now holds %q", kept)
	}
	hard, hardFrames := sceneFrames(t)
	if err := os.Link(victim, filepath.Join(hardFrames, sceneRegionsFile)); err != nil {
		t.Fatal(err)
	}
	if _, err := askRegions(t.Context(), hard, "division:1,0,0,2", wait); !errors.Is(err, errRegionsAnswer) {
		t.Fatalf("a hard link at the request, no host: %v", err)
	}
	if kept, _ := os.ReadFile(victim); string(kept) != "keep" { //nolint:gosec // a test folder
		t.Fatalf("the hard link's other name now holds %q", kept)
	}
	const spec = "division:1,0,0,2"
	answer := filepath.Join(outside, "answer")
	if err := os.WriteFile(answer, []byte("spec="+spec+" scenes=1 sent=1\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	for name, plant := range map[string]func(path string) error{
		"a fifo":                           func(path string) error { return syscall.Mkfifo(path, 0o600) },
		"a link to an outside answer":      func(path string) error { return os.Symlink(answer, path) },
		"a hard link to an outside answer": func(path string) error { return os.Link(answer, path) },
	} {
		t.Run(name, func(t *testing.T) {
			t.Parallel()
			dir, frames := sceneFrames(t)
			plantOnEachRequest(t, frames, sceneRegionsFile, func(string) { renameInto(t, frames, sceneRegionsStatus, plant) })
			start := time.Now()
			state, err := askRegions(t.Context(), dir, spec, wait)
			if took := time.Since(start); !errors.Is(err, errRegionsAnswer) || took > wait+2*time.Second {
				t.Fatalf("read as %+v, %v after %s", state, err, took)
			}
		})
	}
	t.Run("the exact line in a plain file", func(t *testing.T) { // the control: the same plant, believed
		t.Parallel()
		dir, frames := sceneFrames(t)
		plantOnEachRequest(t, frames, sceneRegionsFile, func(string) {
			renameInto(t, frames, sceneRegionsStatus, func(path string) error {
				return os.WriteFile(path, []byte("spec="+spec+" scenes=1 sent=1\n"), 0o600)
			})
		})
		if state, err := askRegions(t.Context(), dir, spec, 5*time.Second); err != nil || state.Sent != 1 {
			t.Fatalf("%+v %v", state, err)
		}
	})
}

// The session's profile is the variant's devicetype token, else the record's device_type.
func TestSessionDeviceTypeIsTheHostRecords(t *testing.T) {
	t.Parallel()
	for _, c := range []struct{ variant, recorded, want string }{
		{"lean+devicetype.iphone-duo", "iphone-17-pro", "iphone-duo"},
		{"devicetype.iphone-duo-closed", "", "iphone-duo-closed"},
		{"lean", "iphone-17-pro", "iphone-17-pro"},
		{"devicetype.-x+devicetype.Duo", "iphone-17-pro", "iphone-17-pro"},
		{"devicetype." + strings.Repeat("a", 42), "r", "r"},
	} {
		if got := sessionDeviceType(c.variant, c.recorded); got != c.want {
			t.Errorf("%q %q: %q, want %q", c.variant, c.recorded, got, c.want)
		}
	}
}
