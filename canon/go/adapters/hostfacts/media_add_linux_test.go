package hostfacts

import (
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"testing"
	"time"

	"frostline/ports"
)

func mediaFiles(bodies ...string) []ports.MediaFile {
	exts := []string{"jpg", "mov", "vcf", "png"}
	files := make([]ports.MediaFile, 0, len(bodies))
	for i, body := range bodies {
		files = append(files, ports.MediaFile{Body: strings.NewReader(body), Ext: exts[i%len(exts)], Size: int64(len(body))})
	}
	return files
}

// fakeImportHelper answers each new request in frames as the import helper does: it reads the inbox (each name and its bytes
// go on the channel it returns), removes it, and answers done. It stops when the test ends. A request is a regular file, as
// Publish writes it: a link the guest planted at the request's name is not one, so a poll that comes before addMedia removes
// that plant does not answer it (with an empty inbox: 3 of 20 under -race at load 60-72, FLAKES 12-19).
func fakeImportHelper(t *testing.T, frames string) <-chan string {
	t.Helper()
	done := make(chan struct{})
	t.Cleanup(func() { close(done) })
	got, up := make(chan string, 8), make(chan struct{})
	seen := ""
	poll := func() {
		request := filepath.Join(frames, mediaRequestFile)
		if info, err := os.Lstat(request); err != nil || !info.Mode().IsRegular() {
			return
		}
		raw, err := os.ReadFile(request) //nolint:gosec // a test folder
		if err != nil || string(raw) == seen {
			return
		}
		seen = string(raw)
		inbox := filepath.Join(frames, mediaInbox)
		entries, _ := os.ReadDir(inbox)
		names := []string{}
		for _, e := range entries {
			body, _ := os.ReadFile(filepath.Join(inbox, e.Name())) //nolint:gosec // a test folder
			names = append(names, e.Name()+"="+string(body))
		}
		sort.Strings(names)
		got <- strings.Join(names, ",")
		seq, count, _ := strings.Cut(strings.TrimSuffix(seen, "\n"), "\n")
		line := fmt.Sprintf("seq=%s outcome=done photos=%s videos=0 contacts=0 failed=0\n", seq, count)
		stage := filepath.Join(frames, ".media")
		if os.WriteFile(stage, []byte(line), 0o600) == nil {
			_ = os.Rename(stage, filepath.Join(frames, mediaStatusFile))
		}
	}
	go func() {
		poll() // what is there before the test's request: the helper watches already, as the real one does
		close(up)
		for {
			select {
			case <-done:
				return
			case <-time.After(5 * time.Millisecond):
			}
			poll()
		}
	}()
	<-up
	return got
}

// The inbox holds each file as NN.EXT with exactly its bytes when the request is published; the answer to that request is taken,
// and the inbox and the request are gone after.
func TestMediaFilesGoThroughTheInboxAndTheInboxIsRemovedAfter(t *testing.T) {
	t.Parallel()
	dir, frames := sceneFrames(t)
	seen := fakeImportHelper(t, frames)
	for round, bodies := range [][]string{{"photo", "clip", "card"}, {"again"}} {
		state, err := addMedia(t.Context(), dir, mediaFiles(bodies...), 5*time.Second)
		if err != nil || state.Outcome != "done" || state.Photos != len(bodies) {
			t.Fatalf("round %d: %+v %v", round, state, err)
		}
		if got, want := <-seen, map[int]string{0: "01.jpg=photo,02.mov=clip,03.vcf=card", 1: "01.jpg=again"}[round]; got != want {
			t.Fatalf("round %d inbox %q, want %q", round, got, want)
		}
		for _, name := range []string{mediaInbox, mediaRequestFile} {
			if _, err := os.Lstat(filepath.Join(frames, name)); !os.IsNotExist(err) {
				t.Fatalf("round %d: %s still there (%v)", round, name, err)
			}
		}
	}
}

// What the guest left or planted is never followed or reused: a link or file at the inbox's name, files inside a leftover
// inbox, a link at the request. An inbox the guest replaced with a link to a host folder leaves that folder untouched.
func TestMediaInboxPlantsAreRemovedNotFollowed(t *testing.T) {
	t.Parallel()
	outside := t.TempDir()
	keep := filepath.Join(outside, "keep")
	if err := os.WriteFile(keep, []byte("host"), 0o600); err != nil {
		t.Fatal(err)
	}
	plants := map[string]func(frames string) error{
		"a leftover inbox with a link inside": func(frames string) error {
			inbox := filepath.Join(frames, mediaInbox)
			return errors.Join(os.Mkdir(inbox, 0o700), os.Symlink(keep, filepath.Join(inbox, "01.jpg")))
		},
		"a link at the request": func(frames string) error {
			return os.Symlink(keep, filepath.Join(frames, mediaRequestFile))
		},
		"a file at the inbox's name": func(frames string) error {
			return os.WriteFile(filepath.Join(frames, mediaInbox), []byte("x"), 0o600)
		},
	}
	for name, plant := range plants {
		dir, frames := sceneFrames(t)
		if err := plant(frames); err != nil {
			t.Fatal(name, err)
		}
		seen := fakeImportHelper(t, frames)
		state, err := addMedia(t.Context(), dir, mediaFiles("photo"), 5*time.Second)
		if got := <-seen; err != nil || got != "01.jpg=photo" {
			t.Errorf("%s: %+v %v, inbox %q", name, state, err, got)
		}
		if body, err := os.ReadFile(keep); err != nil || string(body) != "host" { //nolint:gosec // a test folder
			t.Fatalf("%s: the host file changed: %q %v", name, body, err)
		}
	}
	dir, frames := sceneFrames(t)
	if err := os.Symlink(outside, filepath.Join(frames, mediaInbox)); err != nil {
		t.Fatal(err)
	}
	seen := fakeImportHelper(t, frames)
	if _, err := addMedia(t.Context(), dir, mediaFiles("photo"), 5*time.Second); err != nil {
		t.Fatalf("a link at the inbox's name was not removed: %v", err)
	}
	if got := <-seen; got != "01.jpg=photo" {
		t.Fatalf("inbox %q", got)
	}
	if entries, _ := os.ReadDir(outside); len(entries) != 1 {
		t.Fatalf("the host folder changed: %v", entries)
	}
	dir, frames = sceneFrames(t)
	if err := errors.Join(os.Mkdir(filepath.Join(frames, mediaInbox), 0o700),
		os.Mkdir(filepath.Join(frames, mediaInbox, "held"), 0o700)); err != nil {
		t.Fatal(err)
	}
	if _, err := addMedia(t.Context(), dir, mediaFiles("photo"), time.Second); !errors.Is(err, ports.ErrMediaInboxHeld) {
		t.Fatalf("a folder the app made in the inbox: %v, want ErrMediaInboxHeld", err)
	}
}

// An app in the device links each file out of the inbox before the answer, to keep its pages charged to the core: after the
// call the kept name is empty.
func TestMediaFilesAnAppKeepsAreEmptiedAfterTheCall(t *testing.T) {
	t.Parallel()
	for _, answer := range []bool{true, false} {
		dir, frames := sceneFrames(t)
		kept := filepath.Join(frames, "kept.jpg")
		linked := make(chan error, 1)
		go func() { // the app: when the request is out, it links the file away, then answers or not
			for range 2000 {
				raw, err := os.ReadFile(filepath.Join(frames, mediaRequestFile)) //nolint:gosec // a test folder
				if err != nil {
					time.Sleep(time.Millisecond)
					continue
				}
				err = os.Link(filepath.Join(frames, mediaInbox, "01.jpg"), kept)
				if seq, _, _ := strings.Cut(string(raw), "\n"); answer && err == nil {
					line := "seq=" + seq + " outcome=done photos=1 videos=0 contacts=0 failed=0\n"
					err = os.WriteFile(filepath.Join(frames, mediaStatusFile), []byte(line), 0o600)
				}
				linked <- err
				return
			}
			linked <- errors.New("no request")
		}()
		_, callErr := addMedia(t.Context(), dir, mediaFiles("photo"), 500*time.Millisecond)
		if err := <-linked; err != nil {
			t.Fatal(err)
		}
		if info, err := os.Stat(kept); err != nil || info.Size() != 0 {
			t.Fatalf("answered %v (%v): the kept file %v %v, want it empty", answer, callErr, info, err)
		}
	}
}

// The core holds at most mediaInFlightMax inbox bytes across its media calls, counting the shared memory its cgroup is charged
// for already (pages an app keeps past Release): a call over that is refused before it touches the device's frames, and a call
// that ended, answered or not, gives its bytes back.
func TestMediaAddOverTheCoresBytesInFlightIsBusy(t *testing.T) { //nolint:paralleltest // holds the core-wide count
	gauge := mediaInFlight.shmem
	t.Cleanup(func() { mediaInFlight.shmem = gauge })
	mediaInFlight.shmem = func() (int64, bool) { return 0, true }
	busy := func(name string) {
		t.Helper()
		dir, frames := sceneFrames(t)
		left := filepath.Join(frames, mediaRequestFile) // a leftover request: anything past the gate would clear it
		if err := os.WriteFile(left, []byte("1\n1\n"), 0o600); err != nil {
			t.Fatal(err)
		}
		if _, err := addMedia(t.Context(), dir, mediaFiles("photo"), time.Second); !errors.Is(err, ports.ErrMediaBusy) {
			t.Fatalf("%s: %v, want ErrMediaBusy", name, err)
		}
		if entries, _ := os.ReadDir(frames); len(entries) != 1 || entries[0].Name() != mediaRequestFile {
			t.Fatalf("%s: a busy call touched frames: %v", name, entries)
		}
	}
	release, err := holdMediaBytes(mediaInFlightMax - 3)
	if err != nil {
		t.Fatal(err)
	}
	busy("other calls in flight")
	release()
	mediaInFlight.shmem = func() (int64, bool) { return mediaInFlightMax - 3, true }
	busy("pages an app holds")
	mediaInFlight.shmem = func() (int64, bool) { return 0, true }
	dir, frames := sceneFrames(t)
	if _, err = addMedia(t.Context(), dir, mediaFiles("photo"), 100*time.Millisecond); err == nil {
		t.Fatal("an unanswered call answered")
	}
	if release, err = holdMediaBytes(mediaInFlightMax); err != nil {
		t.Fatalf("an unanswered call kept its bytes: %v", err)
	}
	release()
	seen := fakeImportHelper(t, frames)
	if _, err = addMedia(t.Context(), dir, mediaFiles("photo"), 5*time.Second); err != nil || <-seen != "01.jpg=photo" {
		t.Fatalf("after the others ended: %v", err)
	}
	if release, err = holdMediaBytes(mediaInFlightMax); err != nil {
		t.Fatalf("an answered call kept its bytes: %v", err)
	}
	release()
}

// The gauge reads this process's own cgroup: a number, or false where there is none to read.
func TestCoreShmemReadsTheOwnCgroup(t *testing.T) {
	t.Parallel()
	if n, ok := coreShmem(); ok && n < 0 {
		t.Fatalf("shmem %d", n)
	}
}

// A body longer than its size is refused and leaves nothing; no answer is a timed-out read; a stale answer under another seq
// is not taken.
func TestMediaAddTakesOnlyItsOwnAnswerAndExactSizes(t *testing.T) {
	t.Parallel()
	dir, frames := sceneFrames(t)
	long := []ports.MediaFile{{Body: strings.NewReader("photo and more"), Ext: "jpg", Size: 5}}
	if _, err := addMedia(t.Context(), dir, long, time.Second); err == nil {
		t.Fatal("a body over its size was written")
	}
	if entries, _ := os.ReadDir(frames); len(entries) != 0 {
		t.Fatalf("a refused file left %v", entries)
	}
	if err := os.WriteFile(filepath.Join(frames, mediaStatusFile), []byte("seq=7 outcome=done photos=1 videos=0 contacts=0 failed=0\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	_, err := addMedia(t.Context(), dir, mediaFiles("photo"), 100*time.Millisecond)
	var read *ports.ReadError
	if !errors.As(err, &read) || read.Kind != ports.ReadTimedOut || !errors.Is(err, errMediaAnswer) {
		t.Fatalf("a stale answer, no helper: %v, want a timed-out read", err)
	}
	if entries, _ := os.ReadDir(frames); len(entries) != 0 {
		t.Fatalf("an unanswered call left %v", entries)
	}
}

// The helper writes the status line, and any process in the device can write any file in frames: only the exact shape is an
// answer.
func TestMediaStatusReadsOnlyTheExactLine(t *testing.T) {
	t.Parallel()
	good, seq, ok := parseMediaStatus("seq=1796907538817000000 outcome=partial photos=3 videos=1 contacts=40 failed=2")
	if !ok || seq != 1796907538817000000 || good != (ports.MediaState{Outcome: "partial", Photos: 3, Videos: 1, Contacts: 40, Failed: 2}) {
		t.Fatalf("good line: %+v %d %v", good, seq, ok)
	}
	if helper, _, ok := parseMediaStatus("outcome=no-helper"); !ok || helper.Outcome != "no-helper" {
		t.Fatalf("no helper: %+v %v", helper, ok)
	}
	if none, _, ok := parseMediaStatus("outcome=no-privacy-service"); !ok || none.Outcome != "no-privacy-service" {
		t.Fatalf("no privacy service: %+v %v", none, ok)
	}
	for _, line := range []string{
		"", "outcome=done", "seq=7 outcome=done photos=1 videos=0 contacts=0", "seq=7 outcome=Done photos=1 videos=0 contacts=0 failed=0",
		"seq=07 outcome=done photos=1 videos=0 contacts=0 failed=0", "seq=7 outcome=done photos=01 videos=0 contacts=0 failed=0",
		"seq=7 outcome=done photos=-1 videos=0 contacts=0 failed=0", "seq=7 outcome=done photos=+1 videos=0 contacts=0 failed=0",
		"seq=7  outcome=done photos=1 videos=0 contacts=0 failed=0", "seq=7\toutcome=done photos=1 videos=0 contacts=0 failed=0",
		"seq=7 outcome=done photos=1 videos=0 contacts=0 failed=0 extra=1", "seq=7 outcome=done photos=100001 videos=0 contacts=0 failed=0",
		"seq=7 outcome=done videos=0 photos=1 contacts=0 failed=0", "seq=7 outcome=../x photos=1 videos=0 contacts=0 failed=0",
		"outcome=no-helper ", "outcome=no-privacy-service ", "outcome=no-privacy", "seq=7 outcome=done photos=1 videos=0 contacts=0 failed=0" + strings.Repeat(" ", mediaLineMax),
	} {
		if got, _, ok := parseMediaStatus(line); ok {
			t.Errorf("%q read as %+v", line, got)
		}
	}
}
