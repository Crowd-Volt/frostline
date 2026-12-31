package hostfacts

import (
	"context"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync/atomic"
	"syscall"
	"testing"
	"time"

	"frostline/domain/lifecycle"
	"frostline/domain/model"
	"frostline/ports"
)

// halfOpen is a posture as the profile says it, and the line of it with seq 7: the runner writes the same one for the start of the phone
// (canon/stack/runner/tests/test_device_profiles.py) and the display host reads it (screen_geometry.h fl_posture_parse).
var halfOpen = lifecycle.Posture{Name: "half", Panel: 3, Points: [2]int{669, 951}, Hinge: 2, Angle: 1.5708, Regions: "division:334.5,0,0,951"} //nolint:gochecknoglobals // a constant

func TestPostureLineIsTheRunnersOwn(t *testing.T) {
	t.Parallel()
	for want, posture := range map[string]lifecycle.Posture{
		"seq=7 posture=half screen=3 hinge=2,1.5708 regions=division:334.5,0,0,951\n": halfOpen,
		"seq=7 posture=closed screen=1 hinge=1,0 regions=\n":                          {Name: "closed", Panel: 1, Hinge: 1},
		"seq=7 posture=open screen=3 hinge=3,3.14159 regions=\n":                      {Name: "open", Panel: 3, Hinge: 3, Angle: 3.14159},
	} {
		if got := postureLine(posture, 7); got != want {
			t.Errorf("%q, want %q", got, want)
		}
	}
	seen := halfOpen
	seen.Motion = true // the one word more, which the display host takes and a runner never writes (runtime/arm-display/tests/test_screen_geometry.py)
	if got, want := postureLine(seen, 7), "seq=7 posture=half screen=3 hinge=2,1.5708 motion=1 regions=division:334.5,0,0,951\n"; got != want {
		t.Errorf("%q, want %q", got, want)
	}
}

// The host's answer is believed only in its exact shape and with the request's own seq: counts are short plain decimals
// (a 4,000-digit count is no answer, never decoded) and no more scenes took the posture than there are.
func TestPostureStatusReadsOnlyTheHostsExactLine(t *testing.T) {
	t.Parallel()
	for line, want := range map[string]ports.PostureState{
		"seq=7 scenes=1 sent=1 applied=1 failed=0 shown=1 ms=84 stands=4":                   {Scenes: 1, Sent: 1, Applied: 1, Shown: true, Took: 84 * time.Millisecond, Orientation: model.LandscapeLeft},
		"seq=7 scenes=2 sent=2 applied=1 failed=0 shown=0 ms=8000 stands=0 error=no-answer": {Scenes: 2, Sent: 2, Applied: 1, Took: 8 * time.Second, Error: "no-answer"},
		"seq=7 scenes=0 sent=0 applied=0 failed=0 shown=0 ms=0 stands=0 error=malformed":    {Error: "malformed"},
	} {
		if got, ok := parsePostureStatus(line, 7); !ok || got != want {
			t.Errorf("%q read as %+v %v", line, got, ok)
		}
	}
	const good = "seq=7 scenes=1 sent=1 applied=1 failed=0 shown=1 ms=84 stands=1"
	for _, line := range []string{
		"", "seq=6" + good[5:], "seq=07" + good[5:], good[6:], good + " ", good + " error=", good + " error=../x", good + " error=no-answer x=1",
		strings.Replace(good, "sent=1", "sent=2", 1), strings.Replace(good, "applied=1", "applied=2", 1), strings.Replace(good, "shown=1", "shown=2", 1), strings.Replace(good, "stands=1", "stands=5", 1), strings.TrimSuffix(good, " stands=1"),
		strings.Replace(good, "scenes=1", "scenes=01", 1), strings.Replace(good, "scenes=1", "scenes=+1", 1), strings.Replace(good, "failed=0", "failed=-1", 1),
		strings.Replace(good, " sent=1", "", 1), strings.Replace(good, " sent=1", "\tsent=1", 1), good + "\r",
		strings.Replace(good, "ms=84", "ms=1000000", 1), strings.Replace(good, "ms=84", "ms="+strings.Repeat("9", 4000), 1),
	} {
		if got, ok := parsePostureStatus(line, 7); ok {
			t.Errorf("%q read as %+v", line, got)
		}
	}
}

// fakePostureHost answers each new request in frames as host_scene.m does; each line it read goes on the channel.
func fakePostureHost(t *testing.T, frames string) <-chan string {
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
			path := filepath.Join(frames, postureFile)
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
			got <- string(raw)
			seq, _, _ := strings.Cut(string(raw), " ")
			stage := filepath.Join(frames, ".posture-status.tmp")
			if os.WriteFile(stage, []byte(seq+" scenes=1 sent=1 applied=1 failed=0 shown=1 ms=5 stands=0\n"), 0o600) == nil {
				_ = os.Rename(stage, filepath.Join(frames, postureStatus))
			}
		}
	}()
	return got
}

// Half, closed, then half again: each request replaces the last one, and only the answer that carries its own seq is taken, so the
// second half is not answered by the first one's line.
func TestPostureRequestsFollowEachOtherAndTakeOnlyTheirOwnAnswer(t *testing.T) {
	t.Parallel()
	dir, frames := sceneFrames(t)
	sent := fakePostureHost(t, frames)
	closed := lifecycle.Posture{Name: "closed", Panel: 1, Hinge: 1}
	for i, posture := range []lifecycle.Posture{halfOpen, closed, halfOpen} {
		seq := uint64(10 + i) //nolint:gosec // a small number
		state, err := askPosture(t.Context(), dir, posture, seq, 5*time.Second)
		if err != nil || state.Applied != 1 || !state.Shown {
			t.Fatalf("%s: %+v %v", posture.Name, state, err)
		}
		if got := <-sent; got != postureLine(posture, seq) {
			t.Fatalf("published %q", got)
		}
	}
	stale, staleFrames := sceneFrames(t)
	watcher := make(chan struct{})
	go func() { // the answer to somebody else's request
		defer close(watcher)
		time.Sleep(20 * time.Millisecond)
		_ = os.WriteFile(filepath.Join(staleFrames, postureStatus), []byte("seq=8 scenes=1 sent=1 applied=1 failed=0 shown=1 ms=5 stands=0\n"), 0o600)
	}()
	_, err := askPosture(t.Context(), stale, halfOpen, 9, 200*time.Millisecond)
	<-watcher
	var read *ports.ReadError
	if !errors.As(err, &read) || read.Kind != ports.ReadTimedOut || !errors.Is(err, errPostureAnswer) {
		t.Fatalf("another request's answer: %v, want a timed-out read", err)
	}
}

// cutOff is a context that is over once it has been asked left times.
type cutOff struct {
	over            chan struct{}
	context.Context //nolint:containedctx // a test's own
	left            atomic.Int64
}

func (c *cutOff) Err() error {
	if n := c.left.Add(-1); n > 0 {
		return nil
	} else if n == 0 {
		close(c.over)
	}
	return context.Canceled
}

func (c *cutOff) Done() <-chan struct{} { return c.over }

// Wherever a request is cut off, the phone's posture is one of the two lines, whole: the old one or the new one, never none.
func TestARequestThatIsCutOffLeavesThePhoneItsPosture(t *testing.T) {
	t.Parallel()
	before, asked := postureLine(lifecycle.Posture{Name: "closed", Panel: 1, Hinge: 1}, 6), postureLine(halfOpen, 7)
	seen := map[string]int{}
	for left := range int64(40) {
		dir, frames := sceneFrames(t)
		path := filepath.Join(frames, postureFile)
		if err := os.WriteFile(path, []byte(before), 0o600); err != nil {
			t.Fatal(err)
		}
		ctx := &cutOff{Context: t.Context(), over: make(chan struct{})}
		ctx.left.Store(left + 1)
		_, _ = askPosture(ctx, dir, halfOpen, 7, 20*time.Millisecond)
		line, err := os.ReadFile(path) //nolint:gosec // a test folder
		if err != nil || (string(line) != before && string(line) != asked) {
			t.Fatalf("cut off at question %d: the phone has %q, %v", left, line, err)
		}
		seen[string(line)]++
		if rest, _ := filepath.Glob(filepath.Join(frames, ".frostline-text-*")); len(rest) != 0 {
			t.Errorf("cut off at question %d: %q left behind", left, rest)
		}
	}
	if seen[before] == 0 || seen[asked] == 0 {
		t.Fatalf("the cuts must fall on both sides of the change: %v", seen)
	}
}

// A folder at the request name, or at the answer's, is an error at once, not a wait; nothing outside frames
// is written through a link at the request name, nor through a hard link there; and what the guest puts
// at the answer's name after the request (a FIFO, a link to an outside file holding a valid answer) is never an answer.
func TestNoPlantAtThePostureNamesIsWrittenThrough(t *testing.T) {
	t.Parallel()
	const wait = 200 * time.Millisecond
	for _, name := range []string{postureFile, postureStatus} {
		dir, frames := sceneFrames(t)
		if err := os.Mkdir(filepath.Join(frames, name), 0o700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(frames, name, "x"), nil, 0o600); err != nil {
			t.Fatal(err)
		}
		start := time.Now() // a failure that waited would take the whole 5 s
		_, err := askPosture(t.Context(), dir, halfOpen, 7, 5*time.Second)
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
	if err := os.Symlink(victim, filepath.Join(frames, postureFile)); err != nil {
		t.Fatal(err)
	}
	if _, err := askPosture(t.Context(), dir, halfOpen, 7, wait); !errors.Is(err, errPostureAnswer) {
		t.Fatalf("no host, so no answer: %v", err)
	}
	if kept, _ := os.ReadFile(victim); string(kept) != "keep" { //nolint:gosec // a test folder
		t.Fatalf("the victim now holds %q", kept)
	}
	hard, hardFrames := sceneFrames(t)
	if err := os.Link(victim, filepath.Join(hardFrames, postureFile)); err != nil {
		t.Fatal(err)
	}
	if _, err := askPosture(t.Context(), hard, halfOpen, 7, wait); !errors.Is(err, errPostureAnswer) {
		t.Fatalf("a hard link at the request, no host: %v", err)
	}
	if kept, _ := os.ReadFile(victim); string(kept) != "keep" { //nolint:gosec // a test folder
		t.Fatalf("the hard link's other name now holds %q", kept)
	}
	const line = "seq=7 scenes=1 sent=1 applied=1 failed=0 shown=1 ms=5 stands=0\n"
	answer := filepath.Join(outside, "answer")
	if err := os.WriteFile(answer, []byte(line), 0o600); err != nil {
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
			plantOnEachRequest(t, frames, postureFile, func(string) { renameInto(t, frames, postureStatus, plant) })
			start := time.Now()
			state, err := askPosture(t.Context(), dir, halfOpen, 7, wait)
			if took := time.Since(start); !errors.Is(err, errPostureAnswer) || took > wait+2*time.Second {
				t.Fatalf("read as %+v, %v after %s", state, err, took)
			}
		})
	}
	t.Run("the exact line in a plain file", func(t *testing.T) { // the control: the same plant, believed
		t.Parallel()
		dir, frames := sceneFrames(t)
		plantOnEachRequest(t, frames, postureFile, func(string) {
			renameInto(t, frames, postureStatus, func(path string) error {
				return os.WriteFile(path, []byte(line), 0o600)
			})
		})
		if state, err := askPosture(t.Context(), dir, halfOpen, 7, 5*time.Second); err != nil || state.Sent != 1 {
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

func TestAPhonesOwnWordForItsPosture(t *testing.T) {
	t.Parallel()
	state := t.TempDir()
	frames := filepath.Join(state, "frames")
	if err := os.Mkdir(frames, 0o700); err != nil {
		t.Fatal(err)
	}
	l := &Lifecycle{State: state}
	if got := l.Posture(t.Context(), model.NewGuestPath(frames)); got != "" {
		t.Fatalf("a phone with one screen: %q", got)
	}
	file := filepath.Join(frames, postureFile)
	long := "seq=1 posture=open " + strings.Repeat("x", postureSaysMax)
	for line, want := range map[string]string{
		postureLine(lifecycle.Posture{Name: "half", Panel: 3, Hinge: 2, Angle: 2.3, Motion: true, Regions: "division:1,2,3,4"}, 7): "half",
		"seq=1 posture=closed screen=1\n": "closed", "seq=1 posture=<b>open</b>": "", "posture=open": "", "seq=1 open": "", "": "", long: "",
	} {
		if err := os.WriteFile(file, []byte(line), 0o600); err != nil {
			t.Fatal(err)
		}
		if got := l.Posture(t.Context(), model.NewGuestPath(frames)); got != want {
			t.Errorf("%.60q: %q, want %q", line, got, want)
		}
	}
	other := filepath.Join(state, "other")
	if err := errors.Join(os.WriteFile(other, []byte("seq=1 posture=open "), 0o600), os.Remove(file), os.Symlink(other, file)); err != nil {
		t.Fatal(err)
	}
	if got := l.Posture(t.Context(), model.NewGuestPath(frames)); got != "" || l.Posture(t.Context(), model.NewGuestPath("")) != "" || l.Posture(t.Context(), model.NewGuestPath("/etc")) != "" {
		t.Errorf("a link in the folder, no folder, another folder: %q", got)
	}
}

// An app that ends in the middle of a fold ends the wait: its display host ends with it. An answer that still comes counts.
func TestAPostureStopsWaitingForAnAppThatEnded(t *testing.T) {
	for name, answers := range map[string]bool{"nobody answers": false, "the host still answers": true} {
		t.Run(name, func(t *testing.T) {
			app := exec.CommandContext(t.Context(), "sleep", "60")
			if err := app.Start(); err != nil {
				t.Skipf("cannot start a process: %v", err)
			}
			f := exitFixture(t, app.Process.Pid)
			f.session.Endpoint.Root, f.session.Endpoint.UID = f.state, uint32(os.Getuid()) //nolint:gosec // uid
			frames := filepath.Join(f.state, "frames-a")
			left := make(chan struct{})
			go func() {
				defer close(left)
				for i := 0; i < 400; i++ { // the request is out
					if _, err := os.Stat(filepath.Join(frames, postureFile)); err == nil {
						break
					}
					time.Sleep(5 * time.Millisecond)
				}
				_ = app.Process.Kill()
				_ = app.Wait()
				if answers {
					fakePostureHost(t, frames)
				}
			}()
			phone := observer{session: &ObservationSession{session: f.session, state: f.state, uid: uint32(os.Getuid())}} //nolint:gosec // uid
			began := time.Now()
			answer, err := phone.Posture(t.Context(), halfOpen, 20*time.Second)
			<-left
			var read *ports.ReadError
			switch {
			case answers && (err != nil || answer.Applied != 1):
				t.Errorf("%+v %v", answer, err)
			case !answers && (!errors.As(err, &read) || read.Kind != ports.ReadAppEnded):
				t.Errorf("%+v %v, want an app that ended", answer, err)
			}
			if took := time.Since(began); took > 10*time.Second {
				t.Errorf("after %s", took)
			}
		})
	}
}
