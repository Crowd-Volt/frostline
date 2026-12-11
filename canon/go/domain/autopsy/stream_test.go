package autopsy

import (
	"bytes"
	"io"
	"strings"
	"testing"
	"time"
)

// genLog is a log the test makes up as it is read: size bytes of body (repeated, each line ended by a newline unless body has
// none), with marks placed at offsets. It counts the bytes read, and nothing of it is ever on disk.
type genLog struct {
	marks map[int64][]byte
	body  []byte
	size  int64
	read  int64
}

func (g *genLog) ReadAt(p []byte, off int64) (int, error) {
	n := 0
	for n < len(p) && off+int64(n) < g.size {
		at := off + int64(n)
		p[n] = g.body[at%int64(len(g.body))]
		n++
	}
	for at, mark := range g.marks {
		if at+int64(len(mark)) <= off || at >= off+int64(n) {
			continue
		}
		for i, c := range mark {
			if j := at + int64(i) - off; j >= 0 && j < int64(n) {
				p[j] = c
			}
		}
	}
	g.read += int64(n)
	if n < len(p) {
		return n, io.EOF
	}
	return n, nil
}

func (g *genLog) Size() int64      { return g.size }
func (g *genLog) ModTime() float64 { return 0 }
func (g *genLog) Close() error     { return nil }

type oneLog struct{ log *genLog }

func (o oneLog) Label() string    { return "" }
func (o oneLog) Identity() string { return "gen" }
func (o oneLog) Dir(rel string) ([]Entry, bool) {
	return []Entry{{Name: "stderr.log", Regular: true}}, rel == ""
}
func (o oneLog) Open(string) (File, Refusal) { return o.log, Refusal{} }

// L2: the middle of a long log keeps its process lines bounded in bytes as well as in number: a process line longer
// than maxMiddleLineBytes is left out, and so is every one past maxMiddleBytes, each counted, whatever its bytes decode to.
func TestTheMiddleKeepsItsProcessLinesBoundedInBytes(t *testing.T) {
	filler := []byte(strings.Repeat("f", 99) + "\n") // marks start on its line starts and are whole lines of 100s of bytes
	pad := func(head string, fill byte, size int) []byte {
		return append(append([]byte(head), bytes.Repeat([]byte{fill}, size-len(head)-1)...), '\n')
	}
	long := pad("linux-display launched actual-child pid=9 ", 0xff, 3100)
	marks := map[int64][]byte{1_000_000: long}
	line := pad("libc++abi: terminating ", 0xff, 1000) // invalid UTF-8 decodes to 3 bytes a byte
	at := int64(2_000_000)
	for range 2000 {
		marks[at] = line
		at += int64(len(line)) + 100
	}
	g := &genLog{body: filler, size: 16 << 20, marks: marks}
	now := time.Unix(0, 0)
	b := &Budget{Now: func() time.Time { return now }, Deadline: now.Add(time.Minute)}
	lines := NewRoot(oneLog{g}, b).ReadLines("stderr.log")
	kept, keptBytes := 0, 0
	for _, l := range lines {
		if strings.HasPrefix(l.Text, "linux-display launched") {
			t.Fatalf("a %d-byte process line was kept", len(l.Text))
		}
		if strings.HasPrefix(l.Text, "libc++abi:") {
			kept++
			keptBytes += len(l.Text)
		}
	}
	if want := maxMiddleBytes / len(line); kept != want || b.TruncatedLines < 2000-want+1 {
		t.Fatalf("kept %d middle lines (%d bytes), want %d; %d counted as left out", kept, keptBytes, want, b.TruncatedLines)
	}
}

// L3: a line longer than the reader's buffer is skipped with the time budget checked as it goes, so one huge line does
// not outlast the budget.
func TestOneHugeLineStopsAtTheBudget(t *testing.T) {
	g := &genLog{body: []byte("x"), size: 256 << 20}
	clock := time.Unix(0, 0)
	b := &Budget{Now: func() time.Time { clock = clock.Add(100 * time.Millisecond); return clock }}
	b.Deadline = clock.Add(time.Second)
	if lines := NewRoot(oneLog{g}, b).ReadLines("stderr.log"); len(lines) != 0 || !b.Truncated {
		t.Fatalf("lines %v, truncated %v", lines, b.Truncated)
	}
	if g.read > 32<<20 {
		t.Fatalf("read %d MiB of one line past its budget", g.read>>20)
	}
}

// SEC-2578 S1: the long-line budget check counts bytes across lines, so lines just under longLineCheckBytes (each skipped whole,
// never reaching the per-line check, and too few to reach the 1024-line check) still stop at the budget.
func TestLinesJustUnderTheCheckSizeStopAtTheBudget(t *testing.T) {
	g := &genLog{body: append(bytes.Repeat([]byte("x"), longLineCheckBytes-2), '\n'), size: 256 << 20}
	clock := time.Unix(0, 0)
	b := &Budget{Now: func() time.Time { clock = clock.Add(100 * time.Millisecond); return clock }}
	b.Deadline = clock.Add(time.Second)
	if lines := NewRoot(oneLog{g}, b).ReadLines("stderr.log"); len(lines) != 0 || !b.Truncated {
		t.Fatalf("lines %d, truncated %v", len(lines), b.Truncated)
	}
	if g.read > 32<<20 {
		t.Fatalf("read %d MiB of lines just under %d bytes past the budget", g.read>>20, longLineCheckBytes)
	}
}

// SEC-2578-delta D4: lines of streamBufBytes-1 bytes each fit the buffer (never skipped as long), and 1024 of them are 64 MiB: the
// outer byte check, counted across lines, stops them at the budget.
func TestBufferSizedLinesStopAtTheBudget(t *testing.T) {
	g := &genLog{body: append(bytes.Repeat([]byte("x"), streamBufBytes-2), '\n'), size: 256 << 20}
	clock := time.Unix(0, 0)
	b := &Budget{Now: func() time.Time { clock = clock.Add(100 * time.Millisecond); return clock }}
	b.Deadline = clock.Add(time.Second)
	if lines := NewRoot(oneLog{g}, b).ReadLines("stderr.log"); len(lines) != 0 || !b.Truncated {
		t.Fatalf("lines %d, truncated %v", len(lines), b.Truncated)
	}
	if g.read > 32<<20 {
		t.Fatalf("read %d MiB of %d-byte lines past the budget", g.read>>20, streamBufBytes-1)
	}
}

// SEC-2592 S4-2: a NUL the app wrote first, within the 512 bytes a file is sniffed by, no longer hides a log's lines: the launcher's
// receipt after it is read, in a log read whole and in one streamed. A file that is not a log is still left out as binary.
func TestANulTheAppWroteFirstHidesNoLogLine(t *testing.T) {
	receipt := "linux-display real-child pid=7 waited=7 status=b"
	for _, size := range []int64{4000, 3_000_000} {
		g := func() *genLog {
			return &genLog{body: []byte(strings.Repeat("f", 99) + "\n"), size: size,
				marks: map[int64][]byte{0: []byte("x\x00\n"), size - 100: []byte(receipt + "\n")}}
		}
		now := time.Unix(0, 0)
		budget := func() *Budget { return &Budget{Now: func() time.Time { return now }, Deadline: now.Add(time.Minute)} }
		// stderr.log by its log priority; the .stderr, .out and .log names by their suffix alone.
		for _, name := range []string{"stderr.log", "app.stderr", "app.out", "provider.log"} {
			found := false
			for _, l := range NewRoot(oneLog{g()}, budget()).ReadLines(name) {
				found = found || l.Text == receipt
			}
			if !found {
				t.Fatalf("size %d: the receipt after the NUL in %s was not read", size, name)
			}
		}
		if lines := NewRoot(oneLog{g()}, budget()).ReadLines("frames.bin"); lines != nil {
			t.Fatalf("size %d: a binary file read as %d lines", size, len(lines))
		}
	}
}
