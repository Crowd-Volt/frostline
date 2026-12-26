package scenetap

import (
	"context"
	"encoding/binary"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"golang.org/x/sys/unix"
)

// A reader that wants rows ahead of the screen says so on a page of its own, once and not with each beat, again when the page has gone,
// and takes it away when it no longer wants them or ends. One that does not ask never makes it.
func TestRowsPageLivesAsLongAsItIsWanted(t *testing.T) {
	dir, d := openDir(t)
	page := filepath.Join(dir, RowsPage)
	says := func(want string) {
		t.Helper()
		if b, err := os.ReadFile(page); string(b) != want || (want == "") != os.IsNotExist(err) { //nolint:gosec // a test file
			t.Fatalf("the page says %q (%v), not %q", b, err, want)
		}
	}
	s, err := Open(t.Context(), d, 1, nil, nil)
	if err != nil {
		t.Fatal(err)
	}
	time.Sleep(2 * BeatEvery)
	says("")
	s.RowsAhead(t.Context(), 874)
	says("874")
	was, _ := os.Lstat(page)
	time.Sleep(3 * BeatEvery)
	if is, e := os.Lstat(page); e != nil || !os.SameFile(was, is) {
		t.Fatal("the page was made again while it was there")
	}
	s.RowsAhead(t.Context(), 600)
	says("600")
	if e := os.Remove(page); e != nil { // another reader that wanted them ended
		t.Fatal(e)
	}
	for end := time.Now().Add(5 * time.Second); ; time.Sleep(10 * time.Millisecond) {
		if _, e := os.Lstat(page); e == nil {
			break
		}
		if time.Now().After(end) {
			t.Fatal("the page did not come back")
		}
	}
	s.RowsAhead(t.Context(), 0)
	time.Sleep(2 * BeatEvery)
	says("")
	s.RowsAhead(t.Context(), 874)
	if e := s.Close(); e != nil {
		t.Fatal(e)
	}
	says("")
	s.RowsAhead(t.Context(), 874) // one that comes after the end: nobody would take the page away
	says("")
}

// A reader that was killed leaves its page. The app hears of a name only when it comes into the folder, and it gave the rows up when
// that reader's beat stopped: the next reader that asks puts the page there anew.
func TestAPageLeftByAKilledReaderIsPutThereAnew(t *testing.T) {
	dir, d := openDir(t)
	page := filepath.Join(dir, RowsPage)
	if err := os.WriteFile(page, []byte("874"), 0o600); err != nil {
		t.Fatal(err)
	}
	held, err := os.Open(page) //nolint:gosec // the test's own. As long as it is open nothing else gets its number: ext4 gives a free one to the very next file
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = held.Close() }()
	left, err := held.Stat()
	if err != nil {
		t.Fatal(err)
	}
	s, err := Open(t.Context(), d, 1, nil, nil)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = s.Close() }()
	s.RowsAhead(t.Context(), 874)
	is, err := os.Lstat(page)
	if err != nil {
		t.Fatal(err)
	}
	if os.SameFile(left, is) {
		t.Fatal("the page is still the one that was left: the app hears nothing")
	}
}

// Another reader that asks puts its number there in one step: the app hears of the name again, and it is never missing meanwhile, or the
// rows of the reader that was there would go and come.
func TestAnotherAskIsHeardAndLeavesNoGap(t *testing.T) {
	dir, d := openDir(t)
	reader := func() *Stream {
		s, err := Open(t.Context(), d, 1, nil, nil)
		if err != nil {
			t.Fatal(err)
		}
		t.Cleanup(func() { _ = s.Close() })
		return s
	}
	first, second := reader(), reader()
	first.RowsAhead(t.Context(), 874)
	fd, err := unix.InotifyInit1(unix.IN_CLOEXEC | unix.IN_NONBLOCK)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = unix.Close(fd) }()
	if _, err := unix.InotifyAddWatch(fd, dir, unix.IN_MOVED_TO|unix.IN_DELETE); err != nil {
		t.Fatal(err)
	}
	second.RowsAhead(t.Context(), 600)
	if b, err := os.ReadFile(filepath.Join(dir, RowsPage)); string(b) != "600" { //nolint:gosec // a test file
		t.Fatalf("the page says %q, %v", b, err)
	}
	came := false
	for buf := make([]byte, 4096); ; {
		n, err := unix.Read(fd, buf)
		if err != nil {
			break // no more
		}
		for at := 0; at+unix.SizeofInotifyEvent <= n; {
			mask, size := binary.NativeEndian.Uint32(buf[at+4:]), int(binary.NativeEndian.Uint32(buf[at+12:]))
			name := strings.TrimRight(string(buf[at+unix.SizeofInotifyEvent:][:size]), "\x00")
			at += unix.SizeofInotifyEvent + size
			if name == RowsPage && mask&unix.IN_DELETE != 0 {
				t.Fatal("the page was missing for a moment")
			}
			came = came || name == RowsPage
		}
	}
	if !came {
		t.Fatal("no word of the page's name")
	}
}

// The page of a reader that was killed goes once a reader that asks for nothing is alone, or an app that starts later would make rows
// ahead for nobody. While the reader that asked is there it stays.
func TestAKilledReadersPageGoesWithTheNextReader(t *testing.T) {
	dir, d := openDir(t)
	page := filepath.Join(dir, RowsPage)
	alive, kill := context.WithCancel(t.Context())
	defer kill()
	asks, err := Open(alive, d, 1, nil, nil)
	if err != nil {
		t.Fatal(err)
	}
	asks.RowsAhead(t.Context(), 874)
	plain, err := Open(t.Context(), d, 1, nil, nil)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = plain.Close() }()
	time.Sleep(placeStale + 2*BeatEvery)
	if _, err := os.Lstat(page); err != nil {
		t.Fatalf("the page went while its reader is there: %v", err)
	}
	kill() // no beat more, and nothing cleared up
	<-asks.done
	for end := time.Now().Add(placeStale + 5*time.Second); ; time.Sleep(20 * time.Millisecond) {
		if _, err := os.Lstat(page); os.IsNotExist(err) {
			return
		}
		if time.Now().After(end) {
			t.Fatal("the page is still there")
		}
	}
}
