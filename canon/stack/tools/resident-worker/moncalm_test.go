package main

import (
	"bytes"
	"encoding/binary"
	"os"
	"path/filepath"
	"syscall"
	"testing"
	"time"
)

// A monitor whose device rests looks more and more rarely where nothing asks it to, and a change makes it look as before.
func TestAResultlessLookOfTheMonitorComesMoreAndMoreRarely(t *testing.T) {
	for _, c := range []struct{ base, calm, want float64 }{
		{2, 0, 2}, {2, 16, 2}, {2, 80, 10}, {2, 240, 30}, {2, 1e6, 30}, {5, 40, 5}, {5, 120, 15}, {5, 3600, 30},
	} {
		if got := monCalm(c.base, c.calm); got != c.want {
			t.Errorf("monCalm(%v, %v) = %v, want %v", c.base, c.calm, got, c.want)
		}
	}
}

func TestAFrameThatNothingTellsOfIsStillFound(t *testing.T) {
	frames := filepath.Join(t.TempDir(), "frames")
	if err := os.Mkdir(frames, 0o755); err != nil {
		t.Fatal(err)
	}
	rec := make([]byte, 72)
	binary.LittleEndian.PutUint32(rec, monPresentMagic)
	binary.LittleEndian.PutUint32(rec[4:], 1)
	present := func(seq uint64) {
		binary.LittleEndian.PutUint64(rec[8:], seq)
		if err := os.WriteFile(filepath.Join(frames, monPresentName), rec, 0o600); err != nil {
			t.Fatal(err)
		}
	}
	rgba, stamp := filepath.Join(frames, monRgbaName), time.Unix(1700000000, 0)
	paint := func(b byte) { // in place and with the old time: neither the record nor the stat says it
		f, err := os.OpenFile(rgba, os.O_WRONLY|os.O_CREATE, 0o600)
		if err != nil {
			t.Fatal(err)
		}
		_, err = f.WriteAt(bytes.Repeat([]byte{b}, 402*874*4), 0)
		if e := f.Close(); err != nil || e != nil {
			t.Fatal(err, e)
		}
		if err := os.Chtimes(rgba, stamp, stamp); err != nil {
			t.Fatal(err)
		}
	}
	present(1)
	paint(1)
	log, err := os.OpenFile(filepath.Join(t.TempDir(), "timeline.jsonl"), os.O_WRONLY|os.O_CREATE, 0o600)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = log.Close() }()
	m := &monitorPark{presentFd: -1, buf: make([]byte, 64<<10), logFd: int(log.Fd()), busyAt: 100}
	m.st.Prefix, m.st.UniqueFrames, m.st.FrameSize = filepath.Dir(frames), map[string]monFrame{}, [2]int64{402, 874}
	defer func() { m.closePresent() }()
	seen := func(at float64) bool {
		n := len(m.st.UniqueFrames)
		m.framePass(at, false)
		return len(m.st.UniqueFrames) > n
	}

	if !seen(100) || m.st.LastChange != 100 {
		t.Fatalf("the first frame was not taken: %d frames, last change %v", len(m.st.UniqueFrames), m.st.LastChange)
	}
	looks, last := 0, m.st.LastFullFrame
	for at := 100.25; at <= 700; at += 0.25 { // ten minutes in which nothing happens
		if seen(at) {
			t.Fatalf("a new frame at %v out of nothing", at)
		}
		if m.st.LastFullFrame != last {
			looks, last = looks+1, m.st.LastFullFrame
		}
	}
	if looks < 25 || looks > 45 { // at a look every 2 s: 300
		t.Errorf("%d digests of an unchanged frame in ten minutes", looks)
	}
	paint(2)
	found := 0.0
	for at := 700.25; at <= 760 && found == 0; at += 0.25 {
		if seen(at) {
			found = at - 700
		}
	}
	if found == 0 || found > monCalmMostS+0.25 {
		t.Errorf("a frame that nothing told of was found after %v s", found)
	}
	present(2) // and what the record tells is there in the same pass, however long the device has rested
	paint(3)
	if !seen(2000) {
		t.Error("a presented frame waited for the calm period")
	}
	if m.st.LastChange != 2000 || m.calm(2001) < monPresentFallbackS*8 || m.waitS(2001) != monRestWaitS {
		t.Errorf("one lone frame ended the rest: last change %v, calm %v, wait %v", m.st.LastChange, m.calm(2001), m.waitS(2001))
	}
	for i, at := range []float64{2060, 2120, 2180} { // the status bar's clock
		present(uint64(3 + i))
		paint(byte(4 + i))
		if !seen(at) || m.calm(at) < 1000 {
			t.Errorf("the frame at %v: calm %v", at, m.calm(at))
		}
	}
	present(9)
	paint(9)
	if !seen(2181) || m.calm(2181) != 0 || m.waitS(2182) != monFastWaitS || m.waitS(2187) != monIdleSleepS {
		t.Errorf("a second frame did not end the rest: calm %v, waits %v and %v", m.calm(2181), m.waitS(2182), m.waitS(2187))
	}
	var st syscall.Stat_t
	if syscall.Stat(rgba, &st) != nil || st.Mtim.Sec != stamp.Unix() {
		t.Fatal("this test's own file had a new time")
	}
}
