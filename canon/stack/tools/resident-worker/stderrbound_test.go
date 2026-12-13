package main

// The app writes its stderr.log as it likes: a sparse or flooded file must not grow the parked monitor by its size.

import (
	"os"
	"path/filepath"
	"regexp"
	"testing"
)

func TestOnePassReadsABoundedPartOfALargeStderr(t *testing.T) {
	const passMax, lineMax = 8 << 20, 64 << 10 // monitor.py STDERR_PASS_MAX, LINE_MAX
	p := filepath.Join(t.TempDir(), "stderr.log")
	f, err := os.Create(p)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = f.Close() }()
	if err := f.Truncate(64 << 20); err != nil { // sparse: 64 MiB of zero bytes and no newline
		t.Fatal(err)
	}
	log, err := os.Create(filepath.Join(t.TempDir(), "timeline.jsonl"))
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = log.Close() }()
	m := &monitorPark{logFd: int(log.Fd()), presentFd: -1, stderrFd: int(f.Fd()), buf: make([]byte, 256<<10),
		msRx: regexp.MustCompile(`ms:(\w+)`), st: monState{T0: wall()}}
	chunk := m.readStderr()
	if len(chunk) != passMax {
		t.Fatalf("one pass read %d bytes, want at most %d", len(chunk), passMax)
	}
	m.takeStderr(chunk)
	if m.st.StderrOffset != passMax || len(m.countPending) > lineMax || len(m.pending) > 4096 {
		t.Fatalf("offset %d, an unended line kept %d bytes, pending %d", m.st.StderrOffset, len(m.countPending), len(m.pending))
	}
	for range 7 {
		m.takeStderr(m.readStderr())
	}
	if m.st.StderrOffset != 64<<20 || len(m.countPending) > lineMax {
		t.Fatalf("after the passes: offset %d, unended line %d bytes", m.st.StderrOffset, len(m.countPending))
	}
	if rest := m.readStderr(); len(rest) != 0 {
		t.Fatalf("%d bytes past the end", len(rest))
	}
}
