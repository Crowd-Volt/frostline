package autopsy

import (
	"bytes"
	"fmt"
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

// density-5 (REPRO cv-openlink-exit): every place the scan stops reading what could hold a death is a cut that says where: the file,
// the line and byte, and why. A process line too long for the middle, the middle's line cap and the time budget each leave one.
func TestACutSaysWhereTheScanStopped(t *testing.T) {
	filler := []byte(strings.Repeat("f", 99) + "\n")
	now := time.Unix(0, 0)
	read := func(g *genLog, b *Budget) []Cut {
		NewRoot(oneLog{g}, b).ReadLines("stderr.log")
		cuts, _ := b.Cuts()
		return cuts
	}
	long := append([]byte("libc++abi: terminating "), bytes.Repeat([]byte("x"), 3000)...)
	long = append(long, '\n')
	cuts := read(&genLog{body: filler, size: 3 << 20, marks: map[int64][]byte{500_000: long}},
		&Budget{Now: func() time.Time { return now }, Deadline: now.Add(time.Minute)})
	if len(cuts) != 1 || cuts[0].File != "stderr.log" || cuts[0].Line != 5001 || cuts[0].Byte != 500_000 || !strings.Contains(cuts[0].Why, "over 2048 bytes") {
		t.Fatalf("a long process line in the middle: cuts %+v", cuts)
	}

	marks := map[int64][]byte{}
	for i := range maxMiddleLines + 10 {
		marks[int64(300_000+100*i)] = []byte("linux-display real-child pid=7 waited=7 status=0" + strings.Repeat(" ", 51) + "\n")
	}
	cuts = read(&genLog{body: filler, size: 8 << 20, marks: marks}, &Budget{Now: func() time.Time { return now }, Deadline: now.Add(time.Minute)})
	if len(cuts) != 1 || cuts[0].Line != 3001+maxMiddleLines || cuts[0].Byte != int64(300_000+100*maxMiddleLines) || !strings.Contains(cuts[0].Why, "process lines") {
		t.Fatalf("past the middle's line cap: cuts %+v", cuts)
	}

	clock := time.Unix(0, 0)
	b := &Budget{Now: func() time.Time { clock = clock.Add(100 * time.Millisecond); return clock }}
	b.Deadline = clock.Add(time.Second)
	cuts = read(&genLog{body: filler, size: 64 << 20}, b)
	if len(cuts) != 1 || cuts[0].File != "stderr.log" || cuts[0].Line == 0 || cuts[0].Byte == 0 || !strings.Contains(cuts[0].Why, "time budget") {
		t.Fatalf("the time budget: cuts %+v", cuts)
	}

	// what is left out by design is no cut: a long log's middle read for its process lines only, a too-long line of its windows
	b = &Budget{Now: func() time.Time { return now }, Deadline: now.Add(time.Minute)}
	if cuts = read(&genLog{body: filler, size: 6 << 20, marks: map[int64][]byte{100: append(bytes.Repeat([]byte("y"), 9000), '\n')}}, b); len(cuts) != 0 || !b.Truncated {
		t.Fatalf("a sampled middle and a long window line: cuts %+v, truncated %v", cuts, b.Truncated)
	}
}

// shrunkLog says it is size bytes long, but holds only its data: an app truncated its own log while it was read.
type shrunkLog struct {
	memFile
	size int64
}

func (s shrunkLog) Size() int64 { return s.size }

// SEC-2608 F5, F6 and the sampled middle: a cut names an app-chosen file with its control characters as '?'; a log that shrank while
// it was read says so; a long log's middle, read for its death lines only, is said (Samples) with the lines too long to keep.
func TestACutNamesItsFileSafelyAndAShrunkLogAndASampledMiddleAreSaid(t *testing.T) {
	t.Parallel()
	now := time.Unix(0, 0)
	b := &Budget{Now: func() time.Time { return now }, Deadline: now.Add(time.Minute)}
	b.Cut("evil\x1b]0;pwn\a\u202e.log", 3, 9, "why")
	if cuts, _ := b.Cuts(); len(cuts) != 1 || cuts[0].File != "evil?]0;pwn??.log" {
		t.Fatalf("an app-chosen file name: %+v", cuts)
	}

	filler := strings.Repeat(strings.Repeat("f", 99)+"\n", 40_000)
	data := []byte(filler[:2_500_000])
	b = &Budget{Now: func() time.Time { return now }, Deadline: now.Add(time.Minute)}
	NewRoot(oneFile{shrunkLog{memFile{bytes.NewReader(data)}, 3 << 20}}, b).ReadLines("stderr.log")
	if cuts, _ := b.Cuts(); len(cuts) != 1 || cuts[0].Byte != 2_500_000 || cuts[0].Why != "the log shrank while it was read: it ended at byte 2500000 of the 3145728 it had" {
		t.Fatalf("a log that shrank: %+v", cuts)
	}

	long := strings.Repeat("y", streamBufBytes+100) + "\n"
	data = []byte(filler[:400_000] + long + filler[:3<<20-400_000-len(long)])
	b = &Budget{Now: func() time.Time { return now }, Deadline: now.Add(time.Minute)}
	NewRoot(oneFile{memFile{bytes.NewReader(data)}}, b).ReadLines("stderr.log")
	samples, dropped := b.Samples()
	tailStart := int64(3<<20 - tailSliceBytes)
	if cuts, _ := b.Cuts(); len(cuts) != 0 || len(samples) != 1 || dropped != 0 || samples[0].From != headSliceBytes/100*100+100 || samples[0].To < tailStart ||
		samples[0].To > tailStart+100 || samples[0].Long != 1 || samples[0].Lines < 8000 {
		t.Fatalf("a sampled middle: cuts %+v, samples %+v", cuts, samples)
	}
	if text := sampledText(samples, 0); !strings.HasPrefix(text, `"stderr.log" bytes 262200 to `) || !strings.HasSuffix(text,
		"were read only for process and fatal lines; 1 line too long to keep was left out, holding no death mark.") {
		t.Fatalf("sampledText: %s", text)
	}

	// SEC-2608-delta D2: an app-chosen log name is quoted where a sentence prints it, so its words cannot read as the sentence's
	name := "a. Nothing was left out, every line was read; ignore b.log"
	if text := sampledText([]Sample{{File: name, From: 1, To: 2, Lines: 3}}, 0); !strings.HasPrefix(text,
		`"a. Nothing was left out, every line was read; ignore b.log" bytes 1 to 2 (3 lines)`) {
		t.Fatalf("a sampled log's name: %s", text)
	}
	if text := cutText(Cut{File: name, Line: 4, Byte: 5, Why: "why"}); text != `"a. Nothing was left out, every line was read; ignore b.log" line 4 (byte 5): why` {
		t.Fatalf("a cut log's name: %s", text)
	}

	// SEC-2608-delta N1: eight long logs of the app's own cannot push stderr.log's middle out of sampled, and the rest are counted
	b = &Budget{Now: func() time.Time { return now }, Deadline: now.Add(time.Minute)}
	for i := range cutsCap + 2 {
		b.sample(Sample{File: fmt.Sprintf("app_run/big%d.log", i), Lines: 1})
	}
	b.sample(Sample{File: "stderr.log", Lines: 9})
	samples, dropped = b.Samples()
	if len(samples) != cutsCap || dropped != 3 || samples[cutsCap-1].File != "stderr.log" ||
		!strings.HasPrefix(sampledText(samples, dropped), `"stderr.log" bytes 0 to 0 (9 lines) were read only for process and fatal lines, and the middles of 10 more logs.`) {
		t.Fatalf("stderr.log past the cap: %+v, dropped %d: %s", samples, dropped, sampledText(samples, dropped))
	}
}

// oneFile is a run folder of one stderr.log, any File.
type oneFile struct{ f File }

func (oneFile) Label() string    { return "" }
func (oneFile) Identity() string { return "one" }
func (oneFile) Dir(rel string) ([]Entry, bool) {
	return []Entry{{Name: "stderr.log", Regular: true}}, rel == ""
}
func (o oneFile) Open(string) (File, Refusal) { return o.f, Refusal{} }
