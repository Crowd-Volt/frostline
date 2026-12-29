package main

import (
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func mslCache(t *testing.T) *mslHold {
	t.Helper()
	d := t.TempDir()
	for _, n := range []string{"req", "tmp"} {
		if err := os.Mkdir(filepath.Join(d, n), 0o700); err != nil {
			t.Fatal(err)
		}
	}
	return &mslHold{req: filepath.Join(d, "req"), marks: filepath.Join(d, "tmp"), watch: -1}
}

func putFile(t *testing.T, path string) {
	t.Helper()
	if err := os.WriteFile(path, nil, 0o600); err != nil {
		t.Fatal(err)
	}
}

func TestOneSleeperWakesForARequestAndAnotherWhenItStillLies(t *testing.T) {
	h, key := mslCache(t), strings.Repeat("a1", 32)
	if k, next := h.look(); k != "" || next != mslLook {
		t.Fatalf("empty folder: %q, look again after %v", k, next)
	}
	putFile(t, filepath.Join(h.req, key+".json"))
	if k, _ := h.look(); k != key {
		t.Fatalf("the first sleeper wakes for %q, want the request", k)
	}
	if k, next := h.look(); k != "" || next != mslOther {
		t.Fatalf("the second one: %q, look again after %v", k, next)
	}
	mark, old := filepath.Join(h.marks, "wake-"+key), time.Now().Add(-2*mslOther)
	if err := os.Chtimes(mark, old, old); err != nil {
		t.Fatal(err)
	}
	if k, _ := h.look(); k != key {
		t.Fatal("a request that still lies there after a second wakes nobody")
	}
	late := time.Now().Add(time.Hour) // the clock was set back since: such a mark must not hold for an hour
	if err := os.Chtimes(mark, late, late); err != nil {
		t.Fatal(err)
	}
	if k, _ := h.look(); k != key {
		t.Fatal("a mark from the future holds the request")
	}
}

func TestARequestBehindManyOtherNamesIsFound(t *testing.T) {
	h, key := mslCache(t), strings.Repeat("0f", 32)
	for i := range 3 * mslBatch {
		putFile(t, filepath.Join(h.req, fmt.Sprintf("junk-%05d", i)))
	}
	for _, n := range []string{key + ".tmp", key[1:] + ".json", strings.ToUpper(key) + ".json", "x" + key + ".json"} {
		putFile(t, filepath.Join(h.req, n))
	}
	if k, next := h.look(); k != "" || next != mslLook {
		t.Fatalf("no name here is a request: %q, %v", k, next)
	}
	putFile(t, filepath.Join(h.req, key+".json"))
	if k, _ := h.look(); k != key {
		t.Fatalf("got %q", k)
	}
}

func TestALinkInPlaceOfTheRequestFolderIsNotFollowed(t *testing.T) {
	h, key := mslCache(t), strings.Repeat("c3", 32)
	moved := h.req + "-moved"
	if err := os.Rename(h.req, moved); err != nil {
		t.Fatal(err)
	}
	putFile(t, filepath.Join(moved, key+".json"))
	if err := os.Symlink(moved, h.req); err != nil {
		t.Fatal(err)
	}
	if k, _ := h.look(); k != "" {
		t.Fatal("it followed a link")
	}
}

func TestASleeperWithoutRoomForAMarkWakes(t *testing.T) {
	h, key := mslCache(t), strings.Repeat("9b", 32)
	putFile(t, filepath.Join(h.req, key+".json"))
	h.marks = filepath.Join(h.marks, "gone")
	if k, _ := h.look(); k != key {
		t.Fatal("nobody would wake")
	}
}

// The watch comes before the look: a request that arrives between them is an event, not one that waits for the next look.
func TestARequestThatComesAtAnyMomentWakesAtOnce(t *testing.T) {
	for i := range 200 {
		h, key := mslCache(t), fmt.Sprintf("%064x", i)
		woken := make(chan string, 1)
		go func() {
			k, _ := holdForShader(filepath.Dir(h.req), nil)
			woken <- k
		}()
		wait := time.Duration(i) * 3 * time.Microsecond
		for t0 := time.Now(); time.Since(t0) < wait; { // (a sleep of microseconds is not to be had)
		}
		putFile(t, filepath.Join(h.req, key+".json"))
		select {
		case k := <-woken:
			if k != key {
				t.Fatalf("woken for %q, want %q", k, key)
			}
		case <-time.After(mslLook / 2):
			t.Fatalf("a request %v after the start waits for the next look", wait)
		}
	}
}
