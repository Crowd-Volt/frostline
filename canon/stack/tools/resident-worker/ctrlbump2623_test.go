package main

// #2623: a request page another writer makes while bumpWant creates one is opened and bumped, never answered unavailable;
// one made unsafe in that window is still refused; and a page we create is bumped under its lock, never written over.

import (
	"bytes"
	"encoding/binary"
	"os"
	"path/filepath"
	"sync"
	"testing"
	"time"
)

func demandWant(t *testing.T, fr string) (uint64, int) {
	t.Helper()
	b, err := os.ReadFile(filepath.Join(fr, demandPage))
	if err != nil || len(b) < 32 {
		t.Fatalf("the request page: %d bytes, %v", len(b), err)
	}
	w0, want, beat, chk := binary.LittleEndian.Uint64(b[0:]), binary.LittleEndian.Uint64(b[8:]),
		binary.LittleEndian.Uint64(b[16:]), binary.LittleEndian.Uint64(b[24:])
	if chk != demandCheck(w0, want, beat) {
		t.Fatalf("the request page's check word is wrong: %x", b[:32])
	}
	return want, len(b)
}

// bumpWait is the lock wait a capture gives bumpWant: its own time left, here frame.capture's 2 s.
const bumpWait = 2 * time.Second

func setDemandHook(t *testing.T, hook func(at string)) {
	t.Helper()
	demandHook = hook
	t.Cleanup(func() { demandHook = nil })
}

func TestABumpRacingAPageCreateBumpsThatPage(t *testing.T) {
	fr := t.TempDir()
	setDemandHook(t, func(at string) {
		if at == "create" { // DisplayHost (or another capture) makes the page first, at want 41
			page := append(demandBytes(41, 7), make([]byte, demandPageSize-32)...)
			if err := os.WriteFile(filepath.Join(fr, demandPage), page, 0o664); err != nil {
				t.Error(err)
			}
		}
	})
	got, ok := bumpWant(fr, 10, bumpWait)
	if !ok || got != 42 {
		t.Fatalf("bumpWant = %d, %v; want 42 (the page made first, bumped)", got, ok)
	}
	if want, size := demandWant(t, fr); want != 42 || size != demandPageSize {
		t.Fatalf("the page asks for %d in %d bytes; want 42 in %d", want, size, demandPageSize)
	}
}

func TestAnUnsafePageMadeInTheCreateWindowIsRefused(t *testing.T) {
	for _, tc := range []struct {
		name string
		make func(t *testing.T, page, outside string)
	}{
		{"symlink", func(t *testing.T, page, outside string) {
			if err := os.Symlink(outside, page); err != nil {
				t.Error(err)
			}
		}},
		{"hard link", func(t *testing.T, page, outside string) {
			if err := os.Link(outside, page); err != nil {
				t.Error(err)
			}
		}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			fr := t.TempDir()
			outside := filepath.Join(t.TempDir(), "host-file")
			before := append(demandBytes(41, 0), "host bytes"...)
			if err := os.WriteFile(outside, before, 0o664); err != nil {
				t.Fatal(err)
			}
			setDemandHook(t, func(at string) {
				if at == "create" {
					tc.make(t, filepath.Join(fr, demandPage), outside)
				}
			})
			if got, ok := bumpWant(fr, 10, bumpWait); ok {
				t.Fatalf("bumpWant through a %s answered %d", tc.name, got)
			}
			if after, err := os.ReadFile(outside); err != nil || !bytes.Equal(after, before) {
				t.Fatalf("the file behind the %s changed: %q, %v", tc.name, after, err)
			}
		})
	}
}

func TestAPageWeCreateIsBumpedUnderItsLock(t *testing.T) {
	fr := t.TempDir()
	setDemandHook(t, func(at string) {
		if at == "lock" { // another capture opened our new page and bumped it from its newer served (49) first
			f, err := os.OpenFile(filepath.Join(fr, demandPage), os.O_RDWR, 0)
			if err != nil {
				t.Error(err)
				return
			}
			defer func() { _ = f.Close() }()
			if _, err := f.WriteAt(demandBytes(50, 0), 0); err != nil {
				t.Error(err)
			}
		}
	})
	got, ok := bumpWant(fr, 10, bumpWait)
	if !ok || got != 51 {
		t.Fatalf("bumpWant = %d, %v; want 51 (after the other capture's 50)", got, ok)
	}
	if want, size := demandWant(t, fr); want != 51 || size != demandPageSize {
		t.Fatalf("the page asks for %d in %d bytes; want 51 in %d", want, size, demandPageSize)
	}
}

// raceWait is the lock wait of a racer in TestCapturesRacingToMakeThePageAllRequest: a hang guard, not a bound. Each
// racer holds the page's lock for a few syscalls, but a starved check can freeze the whole test process for seconds while
// one racer holds it; a racer that wakes after its wait has passed tries the lock once more and, still held by the frozen
// holder, gives up (a capture whose own time is up, which is not what this test is about).
const raceWait = time.Minute

// Without hooks: captures racing to make the page all make a request, each its own.
func TestCapturesRacingToMakeThePageAllRequest(t *testing.T) {
	const racers = 4
	for round := range 300 {
		fr := t.TempDir()
		var wg sync.WaitGroup
		got := make([]uint64, racers)
		start := make(chan struct{})
		for i := range racers {
			wg.Go(func() {
				<-start
				w, ok := bumpWant(fr, 10, raceWait)
				if !ok {
					w = 0
				}
				got[i] = w
			})
		}
		close(start)
		wg.Wait()
		seen := map[uint64]bool{}
		for _, w := range got {
			if w <= 10 || w > 10+racers || seen[w] {
				t.Fatalf("round %d: the racers' requests are %v; want each of 11..%d once", round, got, 10+racers)
			}
			seen[w] = true
		}
		if want, size := demandWant(t, fr); want != 10+racers || size != demandPageSize {
			t.Fatalf("round %d: the page asks for %d in %d bytes; want %d in %d", round, want, size, 10+racers, demandPageSize)
		}
	}
}
