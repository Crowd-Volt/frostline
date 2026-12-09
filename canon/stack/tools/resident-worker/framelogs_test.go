package main

import (
	"bytes"
	"os"
	"path/filepath"
	"testing"
)

func TestFrameLogsHeadTailRestart(t *testing.T) {
	frames, out := t.TempDir(), filepath.Join(t.TempDir(), "fl")
	now := 100.0
	f := &frameLogs{On: true, Frames: frames, Out: out, FileCap: 20, TotalCap: 1000, Head: 10, Period: 2, Files: map[string]*flFile{},
		clock: func() float64 { return now }}
	p := filepath.Join(frames, "notifyd.stderr")
	_ = os.WriteFile(p, []byte("0123456789abcdefghijKLMNOP"), 0o644)
	_ = os.WriteFile(filepath.Join(frames, "ignored.txt"), []byte("x"), 0o644)
	f.sync(true)
	head, _ := os.ReadFile(filepath.Join(out, "notifyd.stderr"))
	tail, _ := os.ReadFile(filepath.Join(out, "notifyd.stderr.tail"))
	if string(head) != "0123456789" || string(tail) != "ghijKLMNOP" {
		t.Fatalf("head %q tail %q", head, tail)
	}
	x := flFileOf(t, f, "notifyd.stderr")
	if x.Seen != 26 || x.Kept != 20 || !x.Truncated || f.Kept != 20 {
		t.Fatalf("counters %+v kept %d", *x, f.Kept)
	}
	// more bytes: the tail keeps the last HEAD bytes across a flush from disk
	fh, _ := os.OpenFile(p, os.O_APPEND|os.O_WRONLY, 0)
	_, _ = fh.WriteString("qrs")
	_ = fh.Close()
	now += 20
	f.sync(true)
	tail, _ = os.ReadFile(filepath.Join(out, "notifyd.stderr.tail"))
	if string(tail) != "jKLMNOPqrs" {
		t.Fatalf("tail after append %q", tail)
	}
	// a relaunch: the file starts again (smaller), the restart marker goes to the tail
	_ = os.Remove(p)
	_ = os.WriteFile(p, []byte("new"), 0o644)
	f.sync(true)
	if flFileOf(t, f, "notifyd.stderr").Restarts != 1 {
		t.Fatal("restart not counted")
	}
	tail, _ = os.ReadFile(filepath.Join(out, "notifyd.stderr.tail"))
	if !bytes.HasSuffix(tail, []byte("new")) || len(tail) != 10 {
		t.Fatalf("tail after restart %q", tail)
	}
	idx, _ := os.ReadFile(filepath.Join(out, "index.json"))
	if !bytes.Contains(idx, []byte("\"updated\": 120.0,")) || !bytes.Contains(idx, []byte("\"restarts\": 1")) {
		t.Fatalf("index %s", idx)
	}
}

// flFileOf is the counters frameLogs keeps for NAME, or the test fails.
func flFileOf(t *testing.T, f *frameLogs, name string) *flFile {
	t.Helper()
	x, ok := f.Files[name]
	if !ok || x == nil {
		t.Fatalf("no file %q in %v", name, f.Files)
	}
	return x
}
