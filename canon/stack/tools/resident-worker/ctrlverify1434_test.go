package main

// VERIFY-1434 and the shared VERIFY-1436 F2/F4 regression tests: each fails when its fix is reverted.

import (
	"bytes"
	"encoding/binary"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
	"time"
)

func capErr(t *testing.T, r map[string]any, fd int, code, why string) {
	t.Helper()
	if fd >= 0 {
		_ = syscall.Close(fd)
		t.Fatalf("a refused capture carried a descriptor: %v", r)
	}
	e, ok := r["error"].(map[string]any)
	if !ok || e["code"] != code {
		t.Fatalf("want %s: %v", code, r)
	}
	if why != "" {
		if d, _ := e["data"].(map[string]any); d == nil || d["why"] != why {
			t.Fatalf("want why %s: %v", why, r)
		}
	}
}

// F1: a torn activity record (a writer stuck mid-update) hiding an older answer is never taken for "no record": no
// request is made from it, and the older pixels are never returned.
func TestATornActivityBaselineNeverYieldsAnOlderFrame(t *testing.T) {
	f := newFixture(t)
	f.start(t)
	dh := startDisplayHost(t, f.frames, 402*874*4)
	dh.silent.Store(true)
	dh.draw(50)
	dh.publish(50) // DisplayHost answered up to 50; display.rgba holds frame 50
	dh.tornAct.Store(true)
	dh.publish(50) // and now its record reads as mid-update, every time
	_ = os.Remove(filepath.Join(f.frames, demandPage))
	dh.silent.Store(false)
	r, fd := captureCall(t, f, 2, capParams(t, f, 2000))
	capErr(t, r, fd, "unavailable", "")
	if _, err := os.Stat(filepath.Join(f.frames, demandPage)); err == nil {
		t.Fatal("a frame was requested from an unknown served")
	}
}

// F2: without DisplayHost's present record the copy cannot be bracketed: refused, never delivered unbracketed.
func TestCaptureWithoutAPresentRecordIsRefused(t *testing.T) {
	f := newFixture(t)
	f.start(t)
	dh := startDisplayHost(t, f.frames, 402*874*4)
	dh.noPR.Store(true)
	dh.pwritePresent(make([]byte, 16), 0) // FLPR gone (an older DisplayHost, or FROSTLINE_PRESENT_RECORD=0)
	r, fd := captureCall(t, f, 2, capParams(t, f, 2000))
	capErr(t, r, fd, "device-failed", "no-present-record")
}

func TestARelaunchDuringTheCopyIsUnavailable(t *testing.T) {
	f := newFixture(t)
	f.start(t)
	startDisplayHost(t, f.frames, 402*874*4)
	defer func() { captureHook = nil }()
	captureHook = func(int) { captureHook = nil; relaunch(t, f) }
	r, fd := captureCall(t, f, 2, capParams(t, f, 2000))
	capErr(t, r, fd, "unavailable", "")
}

func TestADisplayBeyondTheSizeCapIsRefused(t *testing.T) {
	f := newFixture(t)
	f.startScreen(t, 5000, 5000) // 100 MB of RGBA: over the 64 MiB cap
	startDisplayHost(t, f.frames, 16)
	r, fd := captureCall(t, f, 2, capParams(t, f, 2000))
	capErr(t, r, fd, "device-failed", "display-size")
}

// F4: a frame file that is a link, or has a second name, is refused (#1418's rules), without following it.
func TestALinkedFrameFileIsRefused(t *testing.T) {
	for _, mk := range []func(frames, target string){
		func(frames, target string) { _ = os.Symlink(target, filepath.Join(frames, "display.rgba")) },
		func(frames, target string) { _ = os.Link(target, filepath.Join(frames, "display.rgba")) },
	} {
		f := newFixture(t)
		f.start(t)
		dh := startDisplayHost(t, f.frames, 402*874*4)
		dh.noDraw.Store(true)
		target := filepath.Join(f.frames, "elsewhere")
		_ = os.WriteFile(target, bytes.Repeat([]byte{7}, 402*874*4), 0o600)
		_ = os.Remove(filepath.Join(f.frames, "display.rgba"))
		mk(f.frames, target)
		r, fd := captureCall(t, f, 2, capParams(t, f, 2000))
		capErr(t, r, fd, "device-failed", "frame-file")
	}
}

// F2 (VERIFY-1436): growth, shrinking or an in-place change during the copy is refused, whatever FLPR says.
func TestAFrameThatChangesDuringTheCopyIsRefused(t *testing.T) {
	cases := map[string]func(path string){
		"grows": func(p string) {
			f, _ := os.OpenFile(p, os.O_APPEND|os.O_WRONLY, 0)
			_, _ = f.Write([]byte{1, 2, 3, 4})
			_ = f.Close()
		},
		"shrinks": func(p string) { _ = os.Truncate(p, 402*874*4-4) },
		"changes": func(p string) {
			time.Sleep(10 * time.Millisecond)
			f, _ := os.OpenFile(p, os.O_WRONLY, 0)
			_, _ = f.WriteAt([]byte{0xab}, 100)
			_ = f.Close()
		},
	}
	for name, change := range cases {
		t.Run(name, func(t *testing.T) {
			f := newFixture(t)
			f.start(t)
			startDisplayHost(t, f.frames, 402*874*4)
			defer func() { copyHook = nil }()
			copyHook = func() { change(filepath.Join(f.frames, "display.rgba")) }
			r, fd := captureCall(t, f, 2, capParams(t, f, 2000))
			capErr(t, r, fd, "device-failed", "changed")
		})
	}
}

func TestRefusedCapturesLeakNoDescriptors(t *testing.T) {
	f := newFixture(t)
	f.start(t)
	dh := startDisplayHost(t, f.frames, 402*874*4)
	dh.noPR.Store(true)
	dh.pwritePresent(make([]byte, 16), 0) // every capture refused: no present record
	p := capParams(t, f, 500)
	before := openFDs(t)
	for i := range 10 {
		if _, fd := captureCall(t, f, i+2, p); fd >= 0 {
			_ = syscall.Close(fd)
		}
	}
	time.Sleep(50 * time.Millisecond)
	if after := openFDs(t); after > before+2 {
		t.Fatalf("descriptors grew from %d to %d over 10 refused captures", before, after)
	}
}

// --- #1422 thread inspection (VERIFY-1434 check 2) ---

func threadFixture(t *testing.T) (string, func(tid, nnp string)) {
	root := t.TempDir()
	task := filepath.Join(root, "42", "task")
	mk := func(tid, nnp string) {
		_ = os.MkdirAll(filepath.Join(task, tid), 0o755)
		_ = os.WriteFile(filepath.Join(task, tid, "status"), []byte("Name:\tx\nNoNewPrivs:\t"+nnp+"\n"), 0o644)
	}
	mk("42", "0")
	old := procRoot
	procRoot = root
	t.Cleanup(func() { procRoot, taskHook, retryHook = old, nil, nil })
	return task, mk
}

func TestPersistentThreadChurnIsRefusedAfterFiveInspections(t *testing.T) {
	_, mk := threadFixture(t)
	n := 0
	taskHook = func() { n++; mk(fmt.Sprint(100+n), "0") } // a new thread during every inspection
	if nativeProcess(42) {
		t.Fatal("a task list that never settled was admitted")
	}
	if n != 5 {
		t.Fatalf("%d inspections, want 5", n)
	}
}

func TestAVanishedThreadIsInspectedAgainAndAdmitted(t *testing.T) {
	task, mk := threadFixture(t)
	_ = os.MkdirAll(filepath.Join(task, "43"), 0o755) // listed, but its status is gone (the thread ended)
	retryHook = func(int) { _ = os.RemoveAll(filepath.Join(task, "43")) }
	if !nativeProcess(42) {
		t.Fatal("a peer whose ended thread disappeared on the next inspection was refused")
	}
	_ = mk
}

func TestARefusedInspectionIsNotRetried(t *testing.T) {
	_, mk := threadFixture(t)
	mk("43", "1") // a sandboxed thread
	retries := 0
	retryHook = func(int) { retries++ }
	if nativeProcess(42) || retries != 0 {
		t.Fatalf("admitted=%v after %d retries; a refusal must end the check", !true, retries)
	}
}

// selfNoNewPrivs reads true in a process that set NoNewPrivs (the server's own check; not stubbable).
func TestSelfNoNewPrivsSeesTheFlag(t *testing.T) {
	cmd := exec.Command(os.Args[0], "-test.run=^TestSelfNNPHelper$")
	cmd.Env = append(os.Environ(), "FROSTLINE_SELF_NNP=1")
	out, err := cmd.CombinedOutput()
	if err != nil || !strings.Contains(string(out), "nnp=true") {
		t.Fatalf("%v %s", err, out)
	}
	if selfNoNewPrivs() {
		t.Fatal("the test process reads as NoNewPrivs")
	}
}

func TestSelfNNPHelper(t *testing.T) {
	if os.Getenv("FROSTLINE_SELF_NNP") == "" {
		t.Skip("helper mode only")
	}
	_, _, _ = syscall.RawSyscall6(syscall.SYS_PRCTL, 38, 1, 0, 0, 0, 0)
	fmt.Printf("nnp=%v\n", selfNoNewPrivs())
	_ = binary.LittleEndian
}

// F4: a frame file of another owner is refused (the guest files are the service user's).
func TestAFrameOfAnotherOwnerIsRefused(t *testing.T) {
	oldGuestUID := guestUID
	t.Cleanup(func() { guestUID = oldGuestUID })
	guestUID = func() int { return os.Geteuid() + 1 } // every guest file now reads as another owner's
	f := newFixture(t)
	f.start(t)
	startDisplayHost(t, f.frames, 402*874*4) // answers every request: only the owner check stands in the way
	r, fd := captureCall(t, f, 2, capParams(t, f, 2000))
	if fd >= 0 {
		_ = syscall.Close(fd)
		t.Fatal("a file of another owner was read")
	}
	if r["error"] == nil {
		t.Fatal(r)
	}
}

// F3 (strict JSON): a guest reply with a duplicate key is not a reply.
func TestAGuestReplyWithDuplicateKeysIsRefused(t *testing.T) {
	dir := t.TempDir()
	_ = os.WriteFile(filepath.Join(dir, "r.json"), []byte(`{"status":"ok","status":"done"}`), 0o600)
	if _, err := receipt(filepath.Join(dir, "r.json"), 4096); err == nil {
		t.Fatal("a duplicate-key reply was accepted")
	}
	_ = os.WriteFile(filepath.Join(dir, "r.json"), []byte("{\"status\":\"\xff\"}"), 0o600)
	if _, err := receipt(filepath.Join(dir, "r.json"), 4096); err == nil {
		t.Fatal("an invalid UTF-8 reply was accepted")
	}
}

// A page a guest corrupts while a capture waits is rewritten with the request (the wake-up repairs it).
func TestACorruptedPageIsRepairedWhileWaiting(t *testing.T) {
	f := newFixture(t)
	f.start(t)
	dh := startDisplayHost(t, f.frames, 402*874*4)
	dh.silent.Store(true)
	p := capParams(t, f, 2000)
	corrupted := make(chan string, 1)
	go func() {
		// the guest corrupts the request once the capture has made it: a fixed sleep could land first, and the guest would then
		// create the page itself (the capture's create then finds it there: an `unavailable` answer, not the repair under test)
		path := filepath.Join(f.frames, demandPage)
		for end := time.Now().Add(time.Second); ; time.Sleep(2 * time.Millisecond) {
			if b, err := os.ReadFile(path); err == nil && len(b) >= 32 && binary.LittleEndian.Uint64(b[8:]) != 0 {
				break
			}
			if time.Now().After(end) {
				corrupted <- "the capture made no request within 1 s"
				dh.silent.Store(false)
				return
			}
		}
		page := make([]byte, 4096)
		binary.LittleEndian.PutUint64(page[0:], uint64(demandMagic)|1<<32) // a valid magic, a want of 0, a wrong check
		binary.LittleEndian.PutUint64(page[24:], 99)
		err := os.WriteFile(path, page, 0o664)
		dh.silent.Store(false)
		corrupted <- fmt.Sprintf("corrupted at %s (write error %v)", time.Now().Format("15:04:05.000"), err)
	}()
	r, fd := captureCall(t, f, 2, p)
	if fd < 0 {
		// say what the fake DisplayHost and the page held, so a failure on a loaded runner names its cause
		page, _ := os.ReadFile(filepath.Join(f.frames, demandPage))
		served, rec, torn := servedOf(f.frames)
		t.Fatalf("the corrupted request was never repaired: %v; at %s the page's words %x, served %d (record %v, torn %v), silent %v, %s",
			r, time.Now().Format("15:04:05.000"), page[:min(len(page), 32)], served, rec, torn, dh.silent.Load(), <-corrupted)
	}
	_ = syscall.Close(fd)
}

func TestADeviceRecordWithoutASessionKeyIsRefused(t *testing.T) {
	f := newFixture(t)
	if _, err := newCtrlDevice(map[string]any{"state": f.state, "socket_root": f.state, "key": "", "session_key": f.session, "core_socket": f.sock,
		"sid": "test", "t_up": 1.5, "frames": f.frames, "text_timeout_s": 2.0, "screen_w": 402.0, "screen_h": 874.0, "app_scale": 3.0}); err == nil {
		t.Fatal("a device record without a session key was accepted")
	}
}
