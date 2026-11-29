package guest

import (
	"bytes"
	"context"
	"errors"
	"io"
	"os"
	"path/filepath"
	"sync"
	"syscall"
	"testing"
)

// logFixture is a guest folder with a.log holding data, pinned.
func logFixture(t *testing.T, data []byte) (string, *Directory) {
	t.Helper()
	guest := filepath.Join(t.TempDir(), "guest")
	if err := os.Mkdir(guest, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(guest, "a.log"), data, 0o600); err != nil {
		t.Fatal(err)
	}
	return guest, openGuest(t, guest)
}

func openLog(t *testing.T, d *Directory, b *Budget) *Log {
	t.Helper()
	l, err := d.OpenLog(t.Context(), b, "a.log")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = l.Close() })
	return l
}

// pattern is n bytes that differ by offset, so a read from the wrong place shows.
func pattern(n int) []byte {
	out := make([]byte, n)
	for i := range out {
		out[i] = byte(i*7 + i/251)
	}
	return out
}

// Ranges read as io.ReaderAt says: the start, the middle, across blocks, a last partial range (io.EOF), past the end.
func TestLogReadsRanges(t *testing.T) {
	data := pattern(3*logBlock + 12345)
	_, d := logFixture(t, data)
	b := bigBudget()
	l := openLog(t, d, b)
	if l.Size() != int64(len(data)) || l.Identity().Inode == 0 || l.Identity().Offset != 0 || b.Logs != 95 {
		t.Fatalf("size %d identity %+v logs %d", l.Size(), l.Identity(), b.Logs)
	}
	before := b.Bytes
	for _, c := range []struct {
		off  int64
		n    int
		want int
		eof  bool
	}{
		{0, 100, 100, false},
		{logBlock - 50, 100, 100, false},
		{1000, 2*logBlock + 7, 2*logBlock + 7, false},
		{int64(len(data)) - 10, 100, 10, true},
		{int64(len(data)), 10, 0, true},
		{int64(len(data)) + 99, 10, 0, true},
		{5, 0, 0, false},
	} {
		p := make([]byte, c.n)
		n, err := l.ReadAt(p, c.off)
		if n != c.want || (err == io.EOF) != c.eof || (err != nil && err != io.EOF) { //nolint:errorlint // io.ReaderAt's sentinel
			t.Fatalf("off %d n %d: got %d %v", c.off, c.n, n, err)
		}
		if n > 0 && !bytes.Equal(p[:n], data[c.off:c.off+int64(n)]) {
			t.Fatalf("off %d: wrong bytes", c.off)
		}
	}
	if spent := before - b.Bytes; spent != 100+100+2*logBlock+7+10 || b.Short() {
		t.Fatalf("spent %d short %v", spent, b.Short())
	}
	if _, err := l.ReadAt(make([]byte, 1), -1); !errors.Is(err, errNegativeOffset) {
		t.Fatalf("negative: %v", err)
	}
}

// A log that grows after it was opened is not read past its size at open.
func TestLogDoesNotReadGrowth(t *testing.T) {
	guest, d := logFixture(t, []byte("one\ntwo\n"))
	l := openLog(t, d, bigBudget())
	fh, err := os.OpenFile(filepath.Join(guest, "a.log"), os.O_APPEND|os.O_WRONLY, 0) //nolint:gosec // the test's own fixture
	if err != nil {
		t.Fatal(err)
	}
	_, _ = fh.WriteString("three\n")
	_ = fh.Close()
	p := make([]byte, 64)
	n, err := l.ReadAt(p, 0)
	if string(p[:n]) != "one\ntwo\n" || err != io.EOF || l.Size() != 8 { //nolint:errorlint // io.ReaderAt's sentinel
		t.Fatalf("%q %v %d", p[:n], err, l.Size())
	}
	if n, err := l.ReadAt(p, 8); n != 0 || err != io.EOF { //nolint:errorlint // io.ReaderAt's sentinel
		t.Fatalf("at size: %d %v", n, err)
	}
}

// A log cut shorter under the reader gives what is left and io.EOF, and the budget pays only for that.
func TestLogCutUnderTheReader(t *testing.T) {
	data := pattern(2*logBlock + 100)
	guest, d := logFixture(t, data)
	b := bigBudget()
	l := openLog(t, d, b)
	if err := os.Truncate(filepath.Join(guest, "a.log"), logBlock+3); err != nil {
		t.Fatal(err)
	}
	before := b.Bytes
	p := make([]byte, len(data))
	n, err := l.ReadAt(p, 0)
	if n != logBlock+3 || err != io.EOF || !bytes.Equal(p[:n], data[:n]) || before-b.Bytes != int64(n) { //nolint:errorlint // io.ReaderAt's sentinel
		t.Fatalf("%d %v spent %d", n, err, before-b.Bytes)
	}
	if err := os.Truncate(filepath.Join(guest, "a.log"), 0); err != nil {
		t.Fatal(err)
	}
	if n, err := l.ReadAt(p[:10], 50); n != 0 || err != io.EOF { //nolint:errorlint // io.ReaderAt's sentinel
		t.Fatalf("empty: %d %v", n, err)
	}
}

// A log replaced or unlinked after it was opened is still the pinned one.
func TestLogKeepsThePinnedFile(t *testing.T) {
	guest, d := logFixture(t, []byte("pinned bytes\n"))
	l := openLog(t, d, bigBudget())
	log := filepath.Join(guest, "a.log")
	if err := os.WriteFile(log+".new", []byte("other file, longer than the pinned\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Rename(log+".new", log); err != nil {
		t.Fatal(err)
	}
	p := make([]byte, 64)
	if n, _ := l.ReadAt(p, 0); string(p[:n]) != "pinned bytes\n" {
		t.Fatalf("replaced: %q", p[:n])
	}
	if err := os.Remove(log); err != nil {
		t.Fatal(err)
	}
	if n, _ := l.ReadAt(p, 7); string(p[:n]) != "bytes\n" {
		t.Fatalf("unlinked: %q", p[:n])
	}
}

// OpenLog refuses what Follow refuses: a link at the leaf, a FIFO (without hanging), a second link, another owner, a
// folder, and a name that is not a plain name (spending nothing). Each refused open still spends one Logs.
func TestOpenLogRefusesHostileLeaves(t *testing.T) {
	guest, d := logFixture(t, []byte("x\n"))
	outside := filepath.Join(filepath.Dir(guest), "outside.log")
	if err := os.WriteFile(outside, []byte("canary\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(outside, filepath.Join(guest, "link.log")); err != nil {
		t.Fatal(err)
	}
	if err := syscall.Mkfifo(filepath.Join(guest, "fifo.log"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(guest, "hard.log"), []byte("h\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Link(filepath.Join(guest, "hard.log"), filepath.Join(guest, "hard2.log")); err != nil {
		t.Fatal(err)
	}
	if err := os.Mkdir(filepath.Join(guest, "dir.log"), 0o700); err != nil {
		t.Fatal(err)
	}
	for _, c := range []struct {
		want error
		name string
	}{
		{ErrLink, "link.log"},
		{ErrNotRegular, "fifo.log"},
		{ErrLink, "hard.log"},
		{ErrNotRegular, "dir.log"},
	} {
		b := bigBudget()
		if l, err := d.OpenLog(t.Context(), b, c.name); !errors.Is(err, c.want) || l != nil || b.Logs != 95 {
			t.Errorf("%s: %v (logs %d)", c.name, err, b.Logs)
		}
	}
	for _, name := range []string{"../outside.log", "sub/a.log", "..", ".", "", "/a.log", "a\x00.log", "a\n.log"} {
		b := bigBudget()
		if _, err := d.OpenLog(t.Context(), b, name); !errors.Is(err, ErrEscape) || b.Logs != 96 {
			t.Errorf("%q: %v (logs %d)", name, err, b.Logs)
		}
	}
	other := *d
	other.uid = uid() + 1 // the inode is the test's own: a different expected owner exercises the leaf check
	if _, err := other.OpenLog(t.Context(), bigBudget(), "a.log"); !errors.Is(err, ErrOwner) {
		t.Errorf("other owner: %v", err)
	}
}

// A done context refuses the open, and stops a read between blocks with what it read, marking the budget short.
func TestLogStopsOnTheContext(t *testing.T) {
	_, d := logFixture(t, pattern(2*logBlock))
	ctx, cancel := context.WithCancel(t.Context())
	cancel()
	b := bigBudget()
	if _, err := d.OpenLog(ctx, b, "a.log"); !errors.Is(err, context.Canceled) || !b.Short() {
		t.Fatalf("open: %v %v", err, b.Short())
	}
	ctx, cancel = context.WithCancel(t.Context())
	b = bigBudget()
	l, err := d.OpenLog(ctx, b, "a.log")
	if err != nil {
		t.Fatal(err)
	}
	defer l.Close() //nolint:errcheck // read only
	cancel()
	before := b.Bytes
	if n, err := l.ReadAt(make([]byte, 10), 0); n != 0 || !errors.Is(err, context.Canceled) || !b.Short() || b.Bytes != before {
		t.Fatalf("read: %d %v %v", n, err, b.Short())
	}
}

// A spent budget stops a read with exactly the bytes paid for; a spent Logs allowance refuses the open.
func TestLogStopsAtTheBudget(t *testing.T) {
	data := pattern(3 * logBlock)
	_, d := logFixture(t, data)
	if _, err := d.OpenLog(t.Context(), &Budget{Bytes: 1 << 30}, "a.log"); !errors.Is(err, ErrSpent) {
		t.Fatalf("no logs: %v", err)
	}
	b := &Budget{Bytes: logBlock + 17, Logs: 1}
	l := openLog(t, d, b)
	p := make([]byte, len(data))
	n, err := l.ReadAt(p, 0)
	if n != logBlock+17 || !errors.Is(err, ErrSpent) || !b.Short() || b.Bytes != 0 || !bytes.Equal(p[:n], data[:n]) {
		t.Fatalf("%d %v %v %d", n, err, b.Short(), b.Bytes)
	}
	if n, err := l.ReadAt(p[:1], 0); n != 0 || !errors.Is(err, ErrSpent) {
		t.Fatalf("after: %d %v", n, err)
	}
	// A caller's backwards loop ends at the budget, however large the log.
	b = &Budget{Bytes: 5*logBlock/2 + 1, Logs: 1}
	l = openLog(t, d, b)
	read := 0
	for p := l.Size(); p > 0; {
		off := max(0, p-logBlock)
		n, err := l.ReadAt(make([]byte, p-off), off)
		read += n
		if err != nil {
			break
		}
		p = off
	}
	if read != 5*logBlock/2+1 || b.Bytes != 0 {
		t.Fatalf("loop read %d, left %d", read, b.Bytes)
	}
}

// Concurrent reads return the right bytes and pay exactly for them (run with -race).
func TestLogConcurrentReads(t *testing.T) {
	data := pattern(4*logBlock + 999)
	_, d := logFixture(t, data)
	b := bigBudget()
	l := openLog(t, d, b)
	before := b.Bytes
	var wg sync.WaitGroup
	var mu sync.Mutex
	total := 0
	for i := range 16 {
		wg.Go(func() {
			off := int64(i) * int64(len(data)) / 16
			p := make([]byte, logBlock+i)
			n, err := l.ReadAt(p, off)
			if err != nil && err != io.EOF { //nolint:errorlint // io.ReaderAt's sentinel
				t.Errorf("%d: %v", i, err)
			}
			if !bytes.Equal(p[:n], data[off:off+int64(n)]) {
				t.Errorf("%d: wrong bytes", i)
			}
			mu.Lock()
			total += n
			mu.Unlock()
		})
	}
	wg.Wait()
	if before-b.Bytes != int64(total) || b.Short() {
		t.Fatalf("spent %d, read %d", before-b.Bytes, total)
	}
}

// Close releases the file once; a second Close is harmless, and a read after it fails without panicking.
func TestLogCloseTwice(t *testing.T) {
	_, d := logFixture(t, []byte("abc\n"))
	l, err := d.OpenLog(t.Context(), bigBudget(), "a.log")
	if err != nil {
		t.Fatal(err)
	}
	if err := l.Close(); err != nil {
		t.Fatal(err)
	}
	if err := l.Close(); err != nil {
		t.Fatalf("second close: %v", err)
	}
	if n, err := l.ReadAt(make([]byte, 2), 0); n != 0 || err == nil || err == io.EOF { //nolint:errorlint // io.ReaderAt's sentinel
		t.Fatalf("after close: %d %v", n, err)
	}
}

// Log is what the logs domain reads (logs.File).
var _ interface {
	io.ReaderAt
	Size() int64
} = (*Log)(nil)
