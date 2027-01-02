package hostfacts

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"testing"
	"time"

	"frostline/ports"
)

// A take folder as the recorder leaves it: the folder, its session binding, and a real process standing in for the recorder.
type take struct {
	t       *testing.T
	process *exec.Cmd
	session map[string]string
	dir     string
	reaped  sync.Once
}

func newTake(t *testing.T) *take {
	t.Helper()
	dir := filepath.Join(t.TempDir(), "output")
	if err := os.Mkdir(dir, 0o700); err != nil {
		t.Fatal(err)
	}
	tk := &take{t: t, dir: dir, session: map[string]string{"session": "s1", "run": "/runs/s1", "frames": "/frames"}}
	tk.write("session.json", mustJSON(t, tk.session))
	return tk
}

func mustJSON(t *testing.T, v any) []byte {
	t.Helper()
	b, err := json.Marshal(v)
	if err != nil {
		t.Fatal(err)
	}
	return b
}

func (k *take) write(name string, data []byte) {
	k.t.Helper()
	if err := os.WriteFile(filepath.Join(k.dir, name), data, 0o600); err != nil {
		k.t.Fatal(err)
	}
}

// recorder starts the process the receipt names and publishes its identity as frostline_record.publish_identity does.
func (k *take) recorder() {
	k.t.Helper()
	k.process = exec.CommandContext(k.t.Context(), "sleep", "60")
	if err := k.process.Start(); err != nil {
		k.t.Fatal(err)
	}
	k.t.Cleanup(func() { _ = k.process.Process.Kill(); k.reap() })
	ident, _, err := processIdentity(k.process.Process.Pid)
	if err != nil {
		k.t.Fatal(err)
	}
	st, err := os.Lstat(k.dir)
	if err != nil {
		k.t.Fatal(err)
	}
	info := st.Sys().(*syscall.Stat_t) //nolint:forcetypeassert // linux
	receipt := map[string]any{"pid": ident.PID, "start_ticks": ident.Start, "uids": ident.UIDs, "boot_id": ident.Boot, "ino": inodeOf(k.t, ident.PID), "version": 1,
		"session": k.session, "output": k.dir, "directory": []uint64{uint64(info.Dev), info.Ino}, "owner": os.Geteuid()} //nolint:gosec // dev and inode
	k.write("recorder-identity.json", mustJSON(k.t, receipt))
	k.write("recorder.pid", []byte(strconv.Itoa(ident.PID)))
}

// finish is the recorder ending its take: its summary, then the marker that commits it and the receipt.
func (k *take) finish(summary map[string]any) {
	k.t.Helper()
	k.write("summary.json", mustJSON(k.t, summary))
	marker := map[string]string{}
	for _, name := range []string{"summary.json", "recorder-identity.json"} {
		data, err := os.ReadFile(filepath.Join(k.dir, name)) //nolint:gosec // the test's own temp folder
		if err != nil {
			k.t.Fatal(err)
		}
		sum := sha256.Sum256(data)
		marker[name] = hex.EncodeToString(sum[:])
	}
	k.write("recording-complete.json", mustJSON(k.t, marker))
}

// exit is the recorder process going away, reaped as a real one is by its parent.
func (k *take) exit() {
	k.t.Helper()
	_ = k.process.Process.Kill()
	k.reap()
}

// reap waits for the process once, whoever asks first (the test's goroutine, the cleanup).
func (k *take) reap() { k.reaped.Do(func() { _ = k.process.Wait() }) }

func fast(t *testing.T) {
	t.Helper()
	gone := recordGoneWait
	recordGoneWait = 150 * time.Millisecond
	t.Cleanup(func() { recordGoneWait = gone })
}

func text(t *testing.T, doc ports.StopAnswer, key string) string {
	t.Helper()
	var s string
	if err := json.Unmarshal(doc[key], &s); err != nil {
		t.Fatalf("%s of %v: %v", key, doc, err)
	}
	return s
}

// A recorder that sees DIR/stop ends its take and exits: the stop returns its own summary, as it wrote it.
func TestStopReturnsTheSummaryTheRecorderWrote(t *testing.T) {
	fast(t)
	k := newTake(t)
	k.recorder()
	go func() {
		for {
			if _, err := os.Stat(filepath.Join(k.dir, "stop")); err == nil {
				k.finish(map[string]any{"kept": 3, "seconds": 1.0})
				k.exit()
				return
			}
			time.Sleep(5 * time.Millisecond)
		}
	}()
	summary, already, err := Recordings{}.Stop(t.Context(), k.dir, 10*time.Second)
	if err != nil || already {
		t.Fatalf("stop: %v already=%v", err, already)
	}
	if string(summary["kept"]) != "3" || string(summary["seconds"]) != "1" && string(summary["seconds"]) != "1.0" {
		t.Fatalf("summary %v", summary)
	}
}

// lab 5 r11: a take that had already ended answers its summary, and says nothing was stopped.
func TestStopOfAnEndedTakeAnswersItsOwnResult(t *testing.T) {
	fast(t)
	k := newTake(t)
	k.recorder()
	k.finish(map[string]any{"kept": 7})
	k.exit()
	summary, already, err := Recordings{}.Stop(t.Context(), k.dir, time.Second)
	if err != nil || !already || string(summary["already_ended"]) != "true" || string(summary["kept"]) != "7" {
		t.Fatalf("stop of an ended take: %v %v %v", summary, already, err)
	}
	if !(Recordings{}).Complete(k.dir) {
		t.Fatal("an ended take is complete")
	}
}

// A summary alone commits nothing: the recorder's identity is not there, so the take is retained, never signalled.
func TestStopRefusesATakeWithASummaryAndNoIdentity(t *testing.T) {
	fast(t)
	k := newTake(t)
	k.write("summary.json", []byte(`{"kept":1}`))
	_, _, err := Recordings{}.Stop(t.Context(), k.dir, time.Second)
	var own *ports.OwnershipError
	if !errors.As(err, &own) || !strings.Contains(own.Message, "no recorder-identity.json") {
		t.Fatalf("stop: %v", err)
	}
}

// A recorder that died without a summary answers what is on disk, plainly, after the bounded wait.
func TestStopOfADeadRecorderReturnsTheFramesOnDisk(t *testing.T) {
	fast(t)
	k := newTake(t)
	k.recorder()
	k.exit()
	if err := os.Mkdir(filepath.Join(k.dir, "frames"), 0o700); err != nil {
		t.Fatal(err)
	}
	for _, name := range []string{"000001.png", "000002.png"} {
		k.write(filepath.Join("frames", name), []byte("png"))
	}
	k.write("live.json", []byte(`{"state":"recording","frames_written":2}`))
	if !(Recordings{}).Kept(k.dir) {
		t.Fatal("two frames on the disk are nothing recorded")
	}
	summary, already, err := Recordings{}.Stop(t.Context(), k.dir, 5*time.Second)
	if err != nil || already {
		t.Fatalf("stop: %v already=%v", err, already)
	}
	if string(summary["kept"]) != "2" || string(summary["recovered"]) != "true" || text(t, summary, "ended_by") != "recorder-gone" {
		t.Fatalf("recovered summary %v", summary)
	}
	if !strings.Contains(text(t, summary, "note"), "2 frames are on disk in "+k.dir+"/frames") {
		t.Fatalf("note %q", text(t, summary, "note"))
	}
	if _, ok := summary["last_state"]; !ok {
		t.Fatal("the recorder's last word is kept")
	}
}

func TestStopOfADeadRecorderWithNoFramesSaysNothingWasCaptured(t *testing.T) {
	fast(t)
	k := newTake(t)
	k.recorder()
	k.exit()
	if (Recordings{}).Kept(k.dir) || (Recordings{}).Kept(filepath.Join(k.dir, "gone")) {
		t.Fatal("a folder with no frame has something recorded")
	}
	summary, _, err := Recordings{}.Stop(t.Context(), k.dir, 5*time.Second)
	if err != nil || string(summary["kept"]) != "0" || !strings.Contains(text(t, summary, "note"), "nothing was captured") {
		t.Fatalf("stop: %v %v", summary, err)
	}
}

// A recorder that never answers is signalled through a verified pidfd, and the stop says so and keeps the take.
func TestStopOfARecorderThatNeverAnswersSignalsItAndRetainsTheTake(t *testing.T) {
	fast(t)
	k := newTake(t)
	k.recorder()
	k.write("live.json", []byte(`{"state":"recording","frames_written":4,"host_s":2.5}`))
	_, _, err := Recordings{}.Stop(t.Context(), k.dir, 100*time.Millisecond)
	var own *ports.OwnershipError
	if !errors.As(err, &own) || !strings.Contains(own.Message, "SIGTERM sent through verified pidfd") ||
		!strings.Contains(own.Message, "the recorder said recording, 4 frames written, 2.5 host s") {
		t.Fatalf("stop: %v", err)
	}
	done := make(chan error, 1)
	go func() { k.reap(); done <- nil }()
	select {
	case <-done:
	case <-time.After(5 * time.Second):
		t.Fatal("the recorder was not signalled")
	}
}

// Nothing is signalled that is not the take's own: a receipt for another process, a wrong owner or another folder is refused.
func TestStopNeverSignalsWhatTheReceiptDoesNotProve(t *testing.T) {
	fast(t)
	// A receipt of another process reads as a recorder that is gone, and a gone one is answered from what is on disk once
	// that window passes. Here the stop's own wait must end first, however late a loaded box wakes it.
	recordGoneWait = time.Hour
	for name, mutate := range map[string]func(map[string]any){
		"another inode":      func(r map[string]any) { r["ino"] = 7 },
		"another boot":       func(r map[string]any) { r["boot_id"] = "b" },
		"another start time": func(r map[string]any) { r["start_ticks"] = "1"; delete(r, "ino") }, // a receipt of before the inode
		"another owner":      func(r map[string]any) { r["owner"] = os.Geteuid() + 1 },
		"another folder":     func(r map[string]any) { r["output"] = "/elsewhere/output" },
		"another directory":  func(r map[string]any) { r["directory"] = []uint64{1, 2} },
		"another session":    func(r map[string]any) { r["session"] = map[string]string{"session": "s2", "run": "/runs/s2"} },
	} {
		t.Run(name, func(t *testing.T) {
			k := newTake(t)
			k.recorder()
			raw, err := os.ReadFile(filepath.Join(k.dir, "recorder-identity.json"))
			if err != nil {
				t.Fatal(err)
			}
			var receipt map[string]any
			if err := json.Unmarshal(raw, &receipt); err != nil {
				t.Fatal(err)
			}
			mutate(receipt)
			k.write("recorder-identity.json", mustJSON(t, receipt))
			_, _, stopErr := Recordings{}.Stop(t.Context(), k.dir, 100*time.Millisecond)
			var own *ports.OwnershipError
			if !errors.As(stopErr, &own) || !strings.Contains(own.Message, "signal refused") {
				t.Fatalf("stop: %v", stopErr)
			}
			if err := k.process.Process.Signal(syscall.Signal(0)); err != nil {
				t.Fatalf("the process was signalled: %v", err)
			}
		})
	}
}

// A receipt that is a link, or a file of another owner or one anyone may write, is not trusted.
func TestStopDoesNotTrustAReceiptItCannotVerify(t *testing.T) {
	fast(t)
	k := newTake(t)
	k.recorder()
	path := filepath.Join(k.dir, "recorder-identity.json")
	if err := os.Chmod(path, 0o666); err != nil { //nolint:gosec // a receipt anyone may write is the case under test
		t.Fatal(err)
	}
	_, _, err := Recordings{}.Stop(t.Context(), k.dir, 100*time.Millisecond)
	var own *ports.OwnershipError
	if !errors.As(err, &own) || !strings.Contains(own.Message, "signal refused") {
		t.Fatalf("a writable receipt: %v", err)
	}
	if err := os.Chmod(path, 0o640); err != nil { //nolint:gosec // as the recorder publishes it
		t.Fatal(err)
	}
	moved := path + ".real"
	if err := os.Rename(path, moved); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(moved, path); err != nil {
		t.Fatal(err)
	}
	if _, _, err := (Recordings{}).Stop(t.Context(), k.dir, 100*time.Millisecond); !errors.As(err, &own) {
		t.Fatalf("a linked receipt: %v", err)
	}
}

// A stop is as long as the call: it ends when the call does, and signals nothing.
func TestStopEndsWithItsCall(t *testing.T) {
	fast(t)
	k := newTake(t)
	k.recorder()
	ctx, cancel := context.WithCancel(t.Context())
	cancel()
	if _, _, err := (Recordings{}).Stop(ctx, k.dir, time.Minute); !errors.Is(err, context.Canceled) {
		t.Fatalf("stop of a cancelled call: %v", err)
	}
	if err := k.process.Process.Signal(syscall.Signal(0)); err != nil {
		t.Fatalf("the process was signalled: %v", err)
	}
}

// hiddenProc is a /proc that shows nobody's process, as a team box's (hidepid=invisible) does with a recorder that is not dumpable.
func hiddenProc(t *testing.T) {
	t.Helper()
	was := procRoot
	procRoot = t.TempDir()
	t.Cleanup(func() { procRoot = was })
}

// A recorder that /proc hides is running until it has ended: a stop waits for its summary and does not call it gone.
func TestStopWaitsForARecorderThatProcHides(t *testing.T) {
	fast(t)
	k := newTake(t)
	k.recorder()
	hiddenProc(t)
	if alive, known := (Recordings{}).Alive(k.dir); !alive || !known {
		t.Fatalf("a hidden recorder: %v %v", alive, known)
	}
	go func() {
		time.Sleep(3 * recordGoneWait) // longer than a stop waits for a recorder that is gone
		k.finish(map[string]any{"kept": 9, "ended_by": "stop"})
		k.exit()
	}()
	summary, _, err := Recordings{}.Stop(t.Context(), k.dir, 20*time.Second)
	if err != nil || string(summary["kept"]) != "9" || string(summary["recovered"]) != "" {
		t.Fatalf("the stop: %v %v", summary, err)
	}
	if alive, known := (Recordings{}).Alive(k.dir); alive || !known {
		t.Fatalf("an ended recorder: %v %v", alive, known)
	}
}

// The same before its receipt is there: the pid file alone names it.
func TestAHiddenRecorderWithoutAReceiptIsNotGone(t *testing.T) {
	fast(t)
	k := newTake(t)
	k.recorder()
	hiddenProc(t)
	if err := os.Remove(filepath.Join(k.dir, "recorder-identity.json")); err != nil {
		t.Fatal(err)
	}
	_, _, err := Recordings{}.Stop(t.Context(), k.dir, 4*recordGoneWait)
	var own *ports.OwnershipError
	if !errors.As(err, &own) || !strings.Contains(own.Message, "stop timed out") {
		t.Fatalf("the stop: %v", err)
	}
}

// live.json and its session, as a status reads them, and the recorder's pid (a zombie is not running).
func TestLiveAndAliveReadTheTakesFolder(t *testing.T) {
	k := newTake(t)
	if _, _, err := (Recordings{}).Live(k.dir); !errors.Is(err, ports.ErrNoLive) {
		t.Fatalf("a take that has not started: %v", err)
	}
	k.write("live.json", []byte(`{"state":"recording","frames_written":3,"seconds":20.0}`))
	live, session, err := Recordings{}.Live(k.dir)
	if err != nil || session != "s1" || string(live["seconds"]) != "20.0" {
		t.Fatalf("live: %v %q %v", live, session, err)
	}
	if _, known := (Recordings{}).Alive(k.dir); known {
		t.Fatal("no recorder.pid says nothing")
	}
	k.recorder()
	if alive, known := (Recordings{}).Alive(k.dir); !alive || !known {
		t.Fatalf("a running recorder: %v %v", alive, known)
	}
	k.exit()
	if alive, known := (Recordings{}).Alive(k.dir); alive || !known {
		t.Fatalf("an ended recorder: %v %v", alive, known)
	}
}

// A completion marker that no longer matches the summary commits nothing.
func TestAChangedSummaryIsNotATrustedResult(t *testing.T) {
	k := newTake(t)
	k.recorder()
	k.finish(map[string]any{"kept": 1})
	k.write("summary.json", []byte(`{"kept":999}`))
	if (Recordings{}).Complete(k.dir) {
		t.Fatal("a summary changed after its commit is not complete")
	}
}

// The stop marker and the video the take reports are read through the take's own folder: a link or a pipe in a folder the
// recorder's account can write never redirects the core (security review of the record flip, findings 3 and 4).
func TestAStopMarkerThroughALinkOrAPipeIsRefused(t *testing.T) {
	for _, kind := range []string{"link", "pipe", "file"} {
		t.Run(kind, func(t *testing.T) {
			k := newTake(t)
			victim := filepath.Join(t.TempDir(), "victim")
			if err := os.WriteFile(victim, []byte("keep"), 0o600); err != nil {
				t.Fatal(err)
			}
			marker := filepath.Join(k.dir, "stop")
			switch kind {
			case "link":
				if err := os.Symlink(victim, marker); err != nil {
					t.Fatal(err)
				}
			case "pipe":
				if err := syscall.Mkfifo(marker, 0o600); err != nil {
					t.Fatal(err)
				}
			}
			root, err := os.OpenRoot(k.dir)
			if err != nil {
				t.Fatal(err)
			}
			defer func() { _ = root.Close() }()
			done := make(chan error, 1)
			go func() { done <- writeStop(root) }()
			select {
			case err = <-done:
			case <-time.After(5 * time.Second):
				t.Fatal("the stop marker waited on a pipe")
			}
			if (kind == "file") != (err == nil) {
				t.Fatalf("%s: %v", kind, err)
			}
			if data, _ := os.ReadFile(victim); kind == "link" && string(data) != "keep" { //nolint:gosec // the test's own temp file
				t.Fatalf("the link's target was written: %q", data)
			}
		})
	}
}

// A take's video is the finished video.mp4; a recorder that died first left the live encoder's own file, which recovery names.
// A take made with --video may hold its frames in the video alone.
func TestAVideoWithoutFramesIsSomethingRecorded(t *testing.T) {
	k := newTake(t)
	if err := os.WriteFile(filepath.Join(k.dir, "video.unfinished.mp4"), make([]byte, 4096), 0o600); err != nil {
		t.Fatal(err)
	}
	if !(Recordings{}).Kept(k.dir) {
		t.Fatal("an encoded video is nothing recorded")
	}
}

// A take with nothing recorded is deleted, so what cannot be read counts as recorded.
func TestATakeThatCannotBeReadIsKept(t *testing.T) {
	k := newTake(t)
	must := func(err error) {
		t.Helper()
		if err != nil {
			t.Fatal(err)
		}
	}
	file := filepath.Join(k.dir, "file")
	must(os.WriteFile(file, nil, 0o600))
	if !(Recordings{}).Kept(filepath.Join(file, "output")) {
		t.Error("its folder does not open")
	}
	must(os.RemoveAll(filepath.Join(k.dir, "frames")))
	if (Recordings{}).Kept(k.dir) {
		t.Fatal("no frames, no raw frames and no video is nothing recorded")
	}
	must(os.WriteFile(filepath.Join(k.dir, "frames"), nil, 0o600)) // it opens, and lists nothing
	if !(Recordings{}).Kept(k.dir) {
		t.Error("its frames cannot be listed")
	}
	must(os.Remove(filepath.Join(k.dir, "frames")))
	must(os.WriteFile(filepath.Join(k.dir, "frames.raw"), []byte("raw"), 0o600))
	if !(Recordings{}).Kept(k.dir) {
		t.Error("raw frames alone are nothing recorded")
	}
}

func TestTheTakesVideoIsTheMP4ElseTheUnfinishedOne(t *testing.T) {
	k := newTake(t)
	root, err := os.OpenRoot(k.dir)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = root.Close() }()
	for _, name := range []string{"video.unfinished.mp4", "video.mp4"} {
		if err := os.WriteFile(filepath.Join(k.dir, name), make([]byte, 4096), 0o600); err != nil {
			t.Fatal(err)
		}
		if v := findVideo(t.Context(), root, k.dir); v == nil || v.path != filepath.Join(k.dir, name) {
			t.Fatalf("with %s written the take's video is %+v", name, v)
		}
	}
}

func TestAVideoThatIsALinkIsNotProbed(t *testing.T) {
	k := newTake(t)
	target := filepath.Join(t.TempDir(), "elsewhere.mp4")
	if err := os.WriteFile(target, make([]byte, 4096), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(target, filepath.Join(k.dir, "video.mp4")); err != nil {
		t.Fatal(err)
	}
	root, err := os.OpenRoot(k.dir)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = root.Close() }()
	if v := findVideo(t.Context(), root, k.dir); v != nil {
		t.Fatalf("a link was taken for the take's video: %+v", v)
	}
}

// The raw frames a dead recorder left are said by their size; a file it had only opened holds nothing to say.
func TestARecoveredTakeSaysItsRawFramesOnlyWhenItHasSome(t *testing.T) {
	dir := t.TempDir()
	root, err := os.OpenRoot(dir)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = root.Close() }()
	for _, c := range []struct {
		want any
		body string
	}{{nil, ""}, {int64(3), "raw"}} {
		if err := os.WriteFile(filepath.Join(dir, "frames.raw"), []byte(c.body), 0o600); err != nil {
			t.Fatal(err)
		}
		if got := recovered(t.Context(), root, dir)["raw_bytes"]; got != c.want {
			t.Errorf("%d bytes: raw_bytes %v, want %v", len(c.body), got, c.want)
		}
	}
}
