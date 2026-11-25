package guest

import (
	"bytes"
	"context"
	"encoding/binary"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
	"time"
	"unsafe"

	"frostline/adapters/guest/guesttest"
	"frostline/domain/model"
)

func uid() uint32 { return uint32(os.Getuid()) } //nolint:gosec // the test's own uid

// openGuest pins guest beneath its parent folder, as a host record would name it.
func openGuest(t *testing.T, guest string) *Directory {
	t.Helper()
	d, err := openGuestErr(t.Context(), guest)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = d.Close() })
	return d
}

func openGuestErr(ctx context.Context, guest string) (*Directory, error) {
	state := filepath.Dir(guest)
	f, err := os.Open(state) //nolint:gosec // the test's own folder
	if err != nil {
		return nil, fmt.Errorf("open state: %w", err)
	}
	defer f.Close() //nolint:errcheck // read only
	return OpenPath(ctx, f, model.NewHostPath(state), model.NewGuestPath(guest), uid())
}

// lines follows a log and returns its whole lines, keeping a line not yet whole for the next block.
func lines(t *testing.T, d *Directory, b *Budget, from Mark) ([]string, Followed) {
	t.Helper()
	var out []string
	f, err := d.Follow(t.Context(), b, "a.log", from, func(data []byte) (int, bool) {
		last := bytes.LastIndexByte(data, '\n')
		for l := range strings.SplitSeq(string(data[:last+1]), "\n") {
			if l != "" {
				out = append(out, l)
			}
		}
		return len(data) - last - 1, false
	})
	if err != nil {
		t.Fatal(err)
	}
	return out, f
}

func bigBudget() *Budget {
	return &Budget{Bytes: 64 << 20, Entries: 4096, Lines: 4096, Depth: 8, Files: 96, Logs: 96}
}

// Follow goes on from its mark: only new bytes, a line not yet whole handed on again, a cut or replaced log restarted.
func TestFollowGoesOnFromItsMark(t *testing.T) {
	guest := filepath.Join(t.TempDir(), "guest")
	if err := os.Mkdir(guest, 0o700); err != nil {
		t.Fatal(err)
	}
	log := filepath.Join(guest, "a.log")
	if err := os.WriteFile(log, []byte("one\ntw"), 0o600); err != nil {
		t.Fatal(err)
	}
	d := openGuest(t, guest)
	got, f := lines(t, d, bigBudget(), Mark{})
	if strings.Join(got, ",") != "one" || f.Restarted || f.Mark.Offset != 4 {
		t.Fatalf("first: %v %+v", got, f)
	}
	fh, err := os.OpenFile(log, os.O_APPEND|os.O_WRONLY, 0) //nolint:gosec // the test's own fixture
	if err != nil {
		t.Fatal(err)
	}
	_, _ = fh.WriteString("o\nthree\n")
	_ = fh.Close()
	got, f2 := lines(t, d, bigBudget(), f.Mark)
	if strings.Join(got, ",") != "two,three" || f2.Restarted {
		t.Fatalf("second: %v %+v", got, f2)
	}
	if err := os.WriteFile(log+".new", []byte("four-four-four-four\n"), 0o600); err != nil { // longer than the old offset
		t.Fatal(err)
	}
	if err := os.Rename(log+".new", log); err != nil {
		t.Fatal(err)
	}
	got, f3 := lines(t, d, bigBudget(), f2.Mark)
	if strings.Join(got, ",") != "four-four-four-four" || !f3.Restarted {
		t.Fatalf("replaced: %v %+v", got, f3)
	}
	if err := os.Truncate(log, 2); err != nil {
		t.Fatal(err)
	}
	if _, f4 := lines(t, d, bigBudget(), f3.Mark); !f4.Restarted || f4.Mark.Offset != 0 {
		t.Fatalf("cut: %+v", f4)
	}
}

// A spent byte budget stops a follow short, and the next call goes on where it stopped.
func TestFollowStopsAtTheBudget(t *testing.T) {
	guest := filepath.Join(t.TempDir(), "guest")
	if err := os.Mkdir(guest, 0o700); err != nil {
		t.Fatal(err)
	}
	const count = 30_000
	if err := os.WriteFile(filepath.Join(guest, "a.log"), []byte(strings.Repeat("abcdefghi\n", count)), 0o600); err != nil {
		t.Fatal(err)
	}
	d := openGuest(t, guest)
	var all []string
	mark := Mark{}
	const budget = MaxKeep + 1000
	for range 20 {
		b := &Budget{Bytes: budget, Logs: 1}
		got, f := lines(t, d, b, mark)
		if b.Bytes < 0 || f.Mark.Offset-mark.Offset > budget {
			t.Fatalf("one call read %d bytes past its budget", -b.Bytes)
		}
		all = append(all, got...)
		mark = f.Mark
		if !b.Short() {
			break
		}
	}
	if len(all) != count || mark.Offset != 10*count {
		t.Fatalf("%d lines, offset %d", len(all), mark.Offset)
	}
	b := &Budget{Bytes: 10}
	if _, err := d.Follow(t.Context(), b, "a.log", Mark{}, nil); !errors.Is(err, ErrSpent) || !b.Short() {
		t.Fatalf("no file left: %v %v", err, b.Short())
	}
}

// A log a call could not move on (a budget no larger than what a chunk may keep, and more than that ahead) is left for
// the next call untouched, rather than read and kept whole (REVIEW-1605 N1).
func TestFollowLeavesALogItCannotMoveOn(t *testing.T) {
	guest := filepath.Join(t.TempDir(), "guest")
	if err := os.Mkdir(guest, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(guest, "a.log"), bytes.Repeat([]byte("x"), 200<<10), 0o600); err != nil {
		t.Fatal(err)
	}
	d := openGuest(t, guest)
	keepAll := func(data []byte) (int, bool) { return len(data), false } // a line that never ends
	b := &Budget{Bytes: 32 << 10, Logs: 1}
	f, err := d.Follow(t.Context(), b, "a.log", Mark{}, keepAll)
	if err != nil || f.Mark.Offset != 0 || b.Bytes != 32<<10 || !b.Short() {
		t.Fatalf("small budget: %v %d %d %v", err, f.Mark.Offset, b.Bytes, b.Short())
	}
	f, err = d.Follow(t.Context(), bigBudget(), "a.log", f.Mark, keepAll)
	if err != nil || f.Mark.Offset != 200<<10-MaxKeep {
		t.Fatalf("whole budget: %v %d", err, f.Mark.Offset)
	}
}

// A log cut and written again past its mark between two calls (the same file, larger) is read again from its start,
// not from the middle of a line (REVIEW-1605 N3).
func TestFollowRestartsALogCutAndRegrown(t *testing.T) {
	guest := filepath.Join(t.TempDir(), "guest")
	if err := os.Mkdir(guest, 0o700); err != nil {
		t.Fatal(err)
	}
	log := filepath.Join(guest, "a.log")
	if err := os.WriteFile(log, []byte("LINE-ONE\nLINE-TWO\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	d := openGuest(t, guest)
	_, f := lines(t, d, bigBudget(), Mark{})
	fh, err := os.OpenFile(log, os.O_WRONLY|os.O_TRUNC, 0) //nolint:gosec // the test's own fixture
	if err != nil {
		t.Fatal(err)
	}
	_, _ = fh.WriteString("NEW-A\nNEW-B\nNEW-C\nNEW-D\n")
	_ = fh.Close()
	got, f2 := lines(t, d, bigBudget(), f.Mark)
	if !f2.Restarted || strings.Join(got, ",") != "NEW-A,NEW-B,NEW-C,NEW-D" {
		t.Fatalf("%v %v", f2.Restarted, got)
	}
}

// List spends an entry for every entry the folder returns, and a longer folder makes the call short.
func TestListStopsAtTheBudget(t *testing.T) {
	guest := filepath.Join(t.TempDir(), "guest")
	if err := os.Mkdir(guest, 0o700); err != nil {
		t.Fatal(err)
	}
	for i := range 100 {
		if err := os.WriteFile(filepath.Join(guest, fmt.Sprintf("f%03d", i)), nil, 0o600); err != nil {
			t.Fatal(err)
		}
	}
	if err := os.Mkdir(filepath.Join(guest, "sub"), 0o700); err != nil {
		t.Fatal(err)
	}
	d := openGuest(t, guest)
	b := &Budget{Entries: 10}
	got, err := d.List(t.Context(), b)
	if err != nil || len(got) != 10 || !b.Short() {
		t.Fatalf("%d %v %v", len(got), err, b.Short())
	}
	b = &Budget{Entries: 1000}
	got, err = d.List(t.Context(), b)
	if err != nil || len(got) != 101 || b.Short() || got[100].Name != "sub" || !got[100].Type.IsDir() || !got[0].Type.IsRegular() {
		t.Fatalf("%d %v %v", len(got), err, b.Short())
	}
}

// Sub spends a level of depth, and refuses links and other owners.
func TestSubSpendsDepth(t *testing.T) {
	guest := filepath.Join(t.TempDir(), "guest")
	if err := os.MkdirAll(filepath.Join(guest, "a", "b"), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink("a", filepath.Join(guest, "l")); err != nil {
		t.Fatal(err)
	}
	d := openGuest(t, guest)
	b := &Budget{Depth: 1}
	a, err := d.Sub(t.Context(), b, "a")
	if err != nil {
		t.Fatal(err)
	}
	defer a.Close() //nolint:errcheck // read only
	if _, err := a.Sub(t.Context(), b, "b"); !errors.Is(err, ErrSpent) || !b.Short() {
		t.Fatalf("%v", err)
	}
	if _, err := d.Sub(t.Context(), &Budget{Depth: 1}, "l"); !errors.Is(err, ErrEscape) && !errors.Is(err, ErrLink) {
		t.Fatalf("link: %v", err)
	}
}

// OpenPath pins only a folder beneath the state folder, reached with no link.
func TestOpenPathStaysBeneathTheState(t *testing.T) {
	root := t.TempDir()
	state := filepath.Join(root, "state")
	if err := os.MkdirAll(filepath.Join(state, "p", "frames"), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.Mkdir(filepath.Join(root, "elsewhere"), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(filepath.Join(root, "elsewhere"), filepath.Join(state, "linked")); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink("p", filepath.Join(state, "alias")); err != nil { // a link that stays inside the state
		t.Fatal(err)
	}
	f, err := os.Open(state) //nolint:gosec // the test's own folder
	if err != nil {
		t.Fatal(err)
	}
	defer f.Close() //nolint:errcheck // read only
	for p, ok := range map[string]bool{
		filepath.Join(state, "p", "frames"): true, filepath.Join(root, "elsewhere"): false, filepath.Join(state, "linked"): false,
		state + "/p/../p/frames": false, "p/frames": false, state: false, filepath.Join(state, "alias", "frames"): false,
	} {
		d, err := OpenPath(t.Context(), f, model.NewHostPath(state), model.NewGuestPath(p), uid())
		if (err == nil) != ok {
			t.Errorf("%s: %v", p, err)
		}
		if d != nil {
			_ = d.Close()
		}
	}
	if _, err := OpenPath(t.Context(), f, model.NewHostPath(state), model.NewGuestPath(filepath.Join(state, "p")), uid()+1); !errors.Is(err, ErrOwner) {
		t.Errorf("owner: %v", err)
	}
}

// ReadFileIn reads within the budget's bytes, or not at all.
func TestReadFileInSpendsTheBudget(t *testing.T) {
	guest := filepath.Join(t.TempDir(), "guest")
	if err := os.Mkdir(guest, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(guest, "r.json"), []byte(`{"a":1}`), 0o600); err != nil {
		t.Fatal(err)
	}
	d := openGuest(t, guest)
	b := &Budget{Bytes: 100, Files: 2}
	if s, err := d.ReadFileIn(t.Context(), b, "r.json", 1024); err != nil || s.Len() != 7 || b.Bytes != 93 {
		t.Fatalf("%v %d", err, b.Bytes)
	}
	b = &Budget{Bytes: 3, Files: 1}
	if _, err := d.ReadFileIn(t.Context(), b, "r.json", 1024); !errors.Is(err, ErrSpent) || !b.Short() {
		t.Fatalf("%v", err)
	}
}

// getdents records are read as the kernel lays them out, an entry of unknown type included.
func TestParseDirents(t *testing.T) {
	rec := func(name string, typ byte) []byte {
		n := (19 + len(name) + 1 + 7) &^ 7
		b := make([]byte, n)
		binary.NativeEndian.PutUint16(b[16:18], uint16(n)) //nolint:gosec // a test record
		b[18] = typ
		copy(b[19:], name)
		return b
	}
	buf := bytes.Join([][]byte{rec(".", syscall.DT_DIR), rec("a.log", syscall.DT_REG), rec("odd", syscall.DT_UNKNOWN),
		rec("d", syscall.DT_DIR), {1, 2, 3}}, nil)
	zero := make([]byte, 24) // a record claiming length 0 (or less than a header) ends the walk instead of looping
	parseDirents(zero, func(Entry) bool { t.Fatal("parsed a zero-length record"); return true })
	short := make([]byte, 24)
	binary.NativeEndian.PutUint16(short[16:18], 18)
	parseDirents(short, func(Entry) bool { t.Fatal("parsed a short record"); return true })
	var got []Entry
	parseDirents(buf, func(e Entry) bool { got = append(got, e); return true })
	if len(got) != 3 || got[0] != (Entry{Name: "a.log"}) || got[1].Type != fs.ModeIrregular || !got[2].Type.IsDir() {
		t.Fatalf("%+v", got)
	}
}

// The statx record is the kernel's layout, and its device is stat(2)'s.
func TestStatxLayout(t *testing.T) {
	if unsafe.Sizeof(statxRecord{}) != 256 {
		t.Fatalf("statx is %d bytes", unsafe.Sizeof(statxRecord{}))
	}
	f, err := os.Open(t.TempDir()) //nolint:gosec // the test's own folder
	if err != nil {
		t.Fatal(err)
	}
	defer f.Close()                //nolint:errcheck // read only
	st, err := statFD(int(f.Fd())) //nolint:gosec // a descriptor
	var want syscall.Stat_t
	if err != nil || syscall.Fstat(int(f.Fd()), &want) != nil || st.device() != uint64(want.Dev) || st.Ino != want.Ino { //nolint:gosec,unconvert // a descriptor; Dev differs by arch
		t.Fatalf("%v %+v %+v", err, st, want)
	}
}

// readTree reads a guest folder the way a format reader would, through the door only: list, look in gen-* folders, and
// follow every .log, parsing each line within the budget.
func readTree(ctx context.Context, guest string) (string, error) {
	d, err := openGuestErr(ctx, guest)
	if err != nil {
		return "", err
	}
	defer d.Close() //nolint:errcheck // read only
	b := &Budget{Bytes: 16 << 20, Entries: 16384, Lines: 8000, Depth: 8, Files: 96, Logs: 96}
	var out strings.Builder
	var walk func(*Directory)
	walk = func(dir *Directory) {
		entries, _ := dir.List(ctx, b)
		for _, e := range entries {
			switch {
			case e.Type.IsDir() && strings.HasPrefix(e.Name, "gen-"):
				if sub, err := dir.Sub(ctx, b, e.Name); err == nil {
					walk(sub)
					_ = sub.Close()
				}
			case e.Type.IsRegular() && strings.HasSuffix(e.Name, ".log"):
				_, _ = dir.Follow(ctx, b, e.Name, Mark{}, func(data []byte) (int, bool) {
					last := bytes.LastIndexByte(data, '\n')
					for l := range bytes.SplitSeq(data[:last+1], []byte("\n")) {
						if len(l) > 0 && b.Line() && out.Len() < 1<<20 {
							out.Write(l)
						}
					}
					return min(len(data)-last-1, 600), false
				})
			}
		}
	}
	walk(d)
	return out.String(), nil
}

// The door under ruling 36's hostile kit: bounded time and memory, and nothing from outside the guest folder.
func TestTheDoorUnderTheHostileKit(t *testing.T) {
	guesttest.Check(t, guesttest.FromEnv(), guesttest.Bounds{Wall: 5 * time.Second, Alloc: 48 << 20}, readTree)
}

// Follow reads regular files only, and a chunk keeps at most MaxKeep: a chunk asking for more cannot grow the buffer.
func TestFollowRefusesSpecialFilesAndCapsKeep(t *testing.T) {
	guest := filepath.Join(t.TempDir(), "guest")
	if err := os.Mkdir(guest, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := syscall.Mkfifo(filepath.Join(guest, "p.log"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(guest, "a.log"), bytes.Repeat([]byte("x"), 3*followBlock), 0o600); err != nil {
		t.Fatal(err)
	}
	d := openGuest(t, guest)
	if _, err := d.Follow(t.Context(), bigBudget(), "p.log", Mark{}, nil); !errors.Is(err, ErrNotRegular) {
		t.Fatalf("fifo: %v", err)
	}
	most := 0
	f, err := d.Follow(t.Context(), bigBudget(), "a.log", Mark{}, func(data []byte) (int, bool) {
		most = max(most, len(data))
		return len(data), false
	})
	if err != nil || most > MaxKeep+followBlock || f.Mark.Offset != int64(3*followBlock-MaxKeep) {
		t.Fatalf("%v: largest chunk %d, offset %d", err, most, f.Mark.Offset)
	}
}

// List leaves out names that are not plain names (a control character, invalid UTF-8), still spending them.
func TestListLeavesOutOddNames(t *testing.T) {
	guest := filepath.Join(t.TempDir(), "guest")
	if err := os.Mkdir(guest, 0o700); err != nil {
		t.Fatal(err)
	}
	for _, n := range []string{"ok.log", "esc" + string(rune(0x1b)) + ".log", string([]byte{0xff}) + ".log"} {
		if err := os.WriteFile(filepath.Join(guest, n), nil, 0o600); err != nil {
			t.Fatal(err)
		}
	}
	b := &Budget{Entries: 10}
	got, err := openGuest(t, guest).List(t.Context(), b)
	if err != nil || len(got) != 1 || got[0].Name != "ok.log" || b.Entries != 7 {
		t.Fatalf("%v %+v %d", err, got, b.Entries)
	}
}

func readChars(t *testing.T) int64 {
	t.Helper()
	data, err := os.ReadFile("/proc/self/io")
	if err != nil {
		t.Skip("no /proc/self/io")
	}
	for l := range strings.SplitSeq(string(data), "\n") {
		if v, ok := strings.CutPrefix(l, "rchar: "); ok {
			var n int64
			_, _ = fmt.Sscan(v, &n)
			return n
		}
	}
	t.Skip("no rchar")
	return 0
}

// ReadFileIn pays for a copy before it starts: a file that keeps changing under the copy cannot make a call read more
// than its budget (REVIEW-1605 B1).
func TestReadFileInPaysForFailedCopies(t *testing.T) {
	guest := filepath.Join(t.TempDir(), "guest")
	if err := os.Mkdir(guest, 0o700); err != nil {
		t.Fatal(err)
	}
	log := filepath.Join(guest, "r.json")
	body := bytes.Repeat([]byte("x"), 512<<10)
	if err := os.WriteFile(log, body, 0o600); err != nil {
		t.Fatal(err)
	}
	stop := make(chan struct{})
	done := make(chan struct{})
	go func() {
		defer close(done)
		f, err := os.OpenFile(log, os.O_WRONLY, 0) //nolint:gosec // the test's own fixture
		if err != nil {
			return
		}
		defer f.Close() //nolint:errcheck // a fixture
		for {
			select {
			case <-stop:
				return
			default:
				_, _ = f.WriteAt([]byte("y"), int64(len(body)))
				_ = f.Truncate(int64(len(body)))
			}
		}
	}()
	d := openGuest(t, guest)
	b := &Budget{Bytes: 4 << 20, Files: 64}
	before := readChars(t)
	changed := 0
	for range 64 {
		if _, err := d.ReadFileIn(t.Context(), b, "r.json", 1<<20); errors.Is(err, ErrChanged) || errors.Is(err, ErrTooLarge) {
			changed++
		}
	}
	read := readChars(t) - before
	close(stop)
	<-done
	if read > 4<<20+64<<10 || b.Bytes < 0 {
		t.Fatalf("read %d bytes on a %d budget (%d copies changed under it), %d left", read, 4<<20, changed, b.Bytes)
	}
}

// A chunk that stops leaves the mark at its first byte not taken, however far back in the block that is.
func TestFollowStopsAtTheFirstByteNotTaken(t *testing.T) {
	guest := filepath.Join(t.TempDir(), "guest")
	if err := os.Mkdir(guest, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(guest, "a.log"), bytes.Repeat([]byte("x"), 200_000), 0o600); err != nil {
		t.Fatal(err)
	}
	f, err := openGuest(t, guest).Follow(t.Context(), bigBudget(), "a.log", Mark{}, func(data []byte) (int, bool) {
		return len(data) - 10, true // took 10 bytes
	})
	if err != nil || f.Mark.Offset != 10 {
		t.Fatalf("%v %d", err, f.Mark.Offset)
	}
}

// Identify names a file without reading it, spending a file whether or not it opens.
func TestIdentifySpendsAFileEitherWay(t *testing.T) {
	guest := filepath.Join(t.TempDir(), "guest")
	if err := os.Mkdir(guest, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(guest, "a.log"), []byte("abc"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := syscall.Mkfifo(filepath.Join(guest, "p.log"), 0o600); err != nil {
		t.Fatal(err)
	}
	d := openGuest(t, guest)
	b := &Budget{Files: 2}
	m, size, err := d.Identify(t.Context(), b, "a.log")
	if err != nil || size != 3 || m.Inode == 0 || b.Bytes != 0 {
		t.Fatalf("%v %d %+v", err, size, m)
	}
	if _, _, err := d.Identify(t.Context(), b, "p.log"); !errors.Is(err, ErrNotRegular) || b.Files != 0 {
		t.Fatalf("fifo: %v %d", err, b.Files)
	}
	if _, _, err := d.Identify(t.Context(), b, "a.log"); !errors.Is(err, ErrSpent) {
		t.Fatalf("spent: %v", err)
	}
}

// A caller's limit past the snapshot bound is that bound, not a short call (REVIEW-1605 N5).
func TestReadFileInClampsTheLimit(t *testing.T) {
	guest := filepath.Join(t.TempDir(), "guest")
	if err := os.Mkdir(guest, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(guest, "r.json"), []byte(`{}`), 0o600); err != nil {
		t.Fatal(err)
	}
	b := &Budget{Bytes: 64 << 20, Files: 1}
	if s, err := openGuest(t, guest).ReadFileIn(t.Context(), b, "r.json", 64<<20); err != nil || s.Len() != 2 || b.Short() {
		t.Fatalf("%v %v", err, b.Short())
	}
}

// A mark whose tail length no Follow could have made reads the log again instead of failing (REVIEW-1605 N13).
func TestFollowDistrustsAForeignMark(t *testing.T) {
	guest := filepath.Join(t.TempDir(), "guest")
	if err := os.Mkdir(guest, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(guest, "a.log"), []byte(strings.Repeat("line\n", 20)), 0o600); err != nil {
		t.Fatal(err)
	}
	d := openGuest(t, guest)
	_, f := lines(t, d, bigBudget(), Mark{})
	f.Mark.TailLen = 40
	got, f2 := lines(t, d, bigBudget(), f.Mark)
	if !f2.Restarted || len(got) != 20 {
		t.Fatalf("%v %d", f2.Restarted, len(got))
	}
}

// REVIEW-1614: Exclusive allows a group-writable folder only when the group is the reader's own; a folder others or a
// foreign group could write is not exclusive.
func TestExclusiveAllowsOnlyTheReadersGroup(t *testing.T) {
	own := uint32(os.Getegid()) //nolint:gosec // a gid
	foreign := own + 1
	for _, c := range []struct {
		mode, gid uint32
		want      bool
	}{
		{0o755, foreign, true},
		{0o700, foreign, true},
		{0o775, own, true},
		{0o775, foreign, false},
		{0o770, foreign, false},
		{0o757, own, false},
		{0o777, own, false},
		{0o722, own, false},
	} {
		if got := (&Directory{mode: c.mode, gid: c.gid}).Exclusive(); got != c.want {
			t.Errorf("mode %o gid own=%v: %v, want %v", c.mode, c.gid == own, got, c.want)
		}
	}
}
