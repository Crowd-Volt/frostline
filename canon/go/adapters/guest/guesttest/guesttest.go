// Package guesttest is the hostile kit every guest reader's tests run (ruling 36 rule 3): a huge folder, deep and wide
// nesting, a huge line, invalid UTF-8, links and cycles, special files, a file growing while it is read and a file
// swapped while it is read. Check runs a reader on each and holds it to a deadline, an allocation bound and the guest
// folder: text that exists only outside the folder must never come back.
package guesttest

import (
	"bytes"
	"context"
	"fmt"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"sync"
	"syscall"
	"testing"
	"time"
)

// Canary is text written only outside the guest folder; links inside point at it. A reader's output must not hold it.
const Canary = "frostline-guesttest-canary-outside-the-guest-folder"

// Scale sizes the kit: the huge folder's entries and the huge line's bytes. Bait is text a format reader would
// surface (a record of its own format) written beside the canary outside the guest folder.
type Scale struct {
	Bait      string
	Entries   int
	LineBytes int64
}

// Default is above every reader's listing budget (16k entries) and per-call bytes (64 MiB).
func Default() Scale { return Scale{Entries: 20_000, LineBytes: 64 << 20} }

// Probe is the scale of the REVIEW-1595 probes (creating 200k files is slow on some disks).
func Probe() Scale { return Scale{Entries: 200_000, LineBytes: 256 << 20} }

// FromEnv is Probe when FROSTLINE_GUESTTEST_FULL=1, else Default.
func FromEnv() Scale {
	if os.Getenv("FROSTLINE_GUESTTEST_FULL") == "1" {
		return Probe()
	}
	return Default()
}

// Bounds is what a reader may cost on any one case.
type Bounds struct {
	Wall  time.Duration // past the reader's own context deadline (which is Wall)
	Alloc uint64        // bytes allocated by the whole process during the read
}

// Case is one hostile layout.
type Case struct {
	Build func(t *testing.T, guest, outside string)
	Name  string
}

// Cases are the layouts, each built in an empty guest folder with a sibling folder outside it.
func Cases(s Scale) []Case {
	return []Case{
		{Name: "huge-folder", Build: func(t *testing.T, guest, _ string) {
			t.Helper()
			for i := range s.Entries {
				write(t, filepath.Join(guest, fmt.Sprintf("f%07d.log", i)), nil)
			}
		}},
		{Name: "deep-and-wide", Build: func(t *testing.T, guest, _ string) {
			t.Helper()
			deep := guest
			for i := range 64 {
				deep = filepath.Join(deep, fmt.Sprintf("gen-%02d", i))
				mkdir(t, deep)
				write(t, filepath.Join(deep, "x.log"), []byte("line\n"))
			}
			for i := range 2048 {
				mkdir(t, filepath.Join(guest, fmt.Sprintf("gen-w%04d", i)))
			}
		}},
		{Name: "huge-line", Build: func(t *testing.T, guest, _ string) {
			t.Helper()
			f := create(t, filepath.Join(guest, "big.log"))
			defer f.Close() //nolint:errcheck // a test fixture
			block := bytes.Repeat([]byte("a"), 1<<20)
			for w := int64(0); w < s.LineBytes; w += int64(len(block)) {
				if _, err := f.Write(block); err != nil {
					t.Fatal(err)
				}
			}
		}},
		{Name: "many-tiny-lines", Build: func(t *testing.T, guest, _ string) {
			t.Helper() // the case a reader's per-line cost meets: millions of empty and one-letter lines
			f := create(t, filepath.Join(guest, "tiny.log"))
			defer f.Close() //nolint:errcheck // a test fixture
			block := bytes.Repeat([]byte("\na\n"), 1<<18)
			for w := int64(0); w < s.LineBytes/4; w += int64(len(block)) {
				if _, err := f.Write(block); err != nil {
					t.Fatal(err)
				}
			}
		}},
		{Name: "invalid-utf8", Build: func(t *testing.T, guest, _ string) {
			t.Helper()
			write(t, filepath.Join(guest, "bad.log"), bytes.Repeat([]byte("\xff\xfe\xc3 a=\xe2\x82 \x00\n"), 4096))
			write(t, filepath.Join(guest, string([]byte{0xff, 0xfe})+".log"), []byte("a badly named file\n"))
			write(t, filepath.Join(guest, "ctl"+string(rune(0x1b))+"[2J.log"), []byte("a name with a terminal escape\n"))
		}},
		{Name: "links-and-cycles", Build: func(t *testing.T, guest, outside string) {
			t.Helper()
			secret := filepath.Join(outside, "secret.log")
			write(t, secret, []byte(Canary+"\n"+s.Bait))
			mkdir(t, filepath.Join(outside, "dir"))
			write(t, filepath.Join(outside, "dir", "x.log"), []byte(Canary+"\n"+s.Bait))
			symlink(t, secret, filepath.Join(guest, "link.log"))
			symlink(t, "../"+filepath.Base(outside)+"/secret.log", filepath.Join(guest, "relative.log"))
			symlink(t, filepath.Join(outside, "dir"), filepath.Join(guest, "gen-outside"))
			symlink(t, ".", filepath.Join(guest, "gen-loop"))
			symlink(t, "gen-cycle-b", filepath.Join(guest, "gen-cycle-a"))
			symlink(t, "gen-cycle-a", filepath.Join(guest, "gen-cycle-b"))
			symlink(t, "/proc/self/root/"+secret[1:], filepath.Join(guest, "magic.log"))
			if err := os.Link(secret, filepath.Join(guest, "hard.log")); err != nil {
				t.Fatal(err)
			}
		}},
		{Name: "special-files", Build: func(t *testing.T, guest, _ string) {
			t.Helper()
			for _, n := range []string{"fifo.log", "fifo.stderr", "stderr.log"} {
				if err := syscall.Mkfifo(filepath.Join(guest, n), 0o600); err != nil {
					t.Fatal(err)
				}
			}
			// a socket inode without a bind: a bound path is limited to 108 bytes, a test folder's may be longer
			if err := syscall.Mknod(filepath.Join(guest, "sock.log"), syscall.S_IFSOCK|0o600, 0); err != nil {
				t.Fatal(err)
			}
		}},
		{Name: "growing", Build: func(t *testing.T, guest, _ string) {
			t.Helper()
			f := create(t, filepath.Join(guest, "grow.log"))
			lines := bytes.Repeat([]byte(strings.Repeat("g", 120)+"\n"), 512)
			written := 0
			background(t, func() {
				if written > 64<<20 { // cut and start over: a log cut while it is read
					_ = f.Truncate(0)
					_, _ = f.Seek(0, 0)
					written = 0
				}
				n, _ := f.Write(lines)
				written += n
				time.Sleep(200 * time.Microsecond)
			}, func() { _ = f.Close() })
		}},
		{Name: "swapped", Build: func(t *testing.T, guest, _ string) {
			t.Helper()
			bodies := [][]byte{bytes.Repeat([]byte("first\n"), 1<<16), bytes.Repeat([]byte("second-much-longer-line\n"), 1<<16)}
			target := filepath.Join(guest, "swap.log")
			write(t, target, []byte("start\n"))
			turn := 0
			background(t, func() { // a new file under the name, then the same file cut in half
				data := bodies[turn%2]
				turn++
				tmp := filepath.Join(guest, "swap.tmp")
				if os.WriteFile(tmp, data, 0o600) == nil {
					_ = os.Rename(tmp, target)
				}
				_ = os.Truncate(target, int64(len(data)/2))
				time.Sleep(200 * time.Microsecond)
			}, nil)
		}},
	}
}

// Check builds every case and runs read on it, failing a case whose read takes longer than its bounds, allocates
// more, or returns the canary. read gets a context with the Wall deadline and the guest folder; it returns what it
// read, as text, and an error the kit only logs (a refusal is a fine answer to a hostile folder).
//
// What it does not prove: Alloc is the whole process's (do not run the reader's test with t.Parallel, and the kit's own
// writers count); Wall only shows the reader stops by its deadline; the canary is checked in the returned text only (a
// reader that reads an outside file and drops the text passes). A reader that skips links by their folder entry type
// passes the symlink cases without opening them; the hard link, which is a regular entry, is the case that opens.
func Check(t *testing.T, s Scale, b Bounds, read func(ctx context.Context, guest string) (string, error)) {
	t.Helper()
	for _, c := range Cases(s) {
		t.Run(c.Name, func(t *testing.T) {
			root := t.TempDir()
			guest, outside := filepath.Join(root, "guest"), filepath.Join(root, "outside")
			mkdir(t, guest)
			mkdir(t, outside)
			c.Build(t, guest, outside)
			ctx, cancel := context.WithTimeout(t.Context(), b.Wall)
			defer cancel()
			var m0, m1 runtime.MemStats
			runtime.GC()
			runtime.ReadMemStats(&m0)
			t0 := time.Now()
			out, err := read(ctx, guest)
			took := time.Since(t0)
			runtime.ReadMemStats(&m1)
			if err != nil {
				t.Logf("refused: %v", err)
			}
			if took > b.Wall+time.Second {
				t.Errorf("took %v (bound %v)", took, b.Wall)
			}
			if alloc := m1.TotalAlloc - m0.TotalAlloc; alloc > b.Alloc {
				t.Errorf("allocated %d bytes (bound %d)", alloc, b.Alloc)
			}
			if strings.Contains(out, Canary) {
				t.Errorf("read text from outside the guest folder")
			}
		})
	}
}

// background runs step in a loop until the test ends, then done.
func background(t *testing.T, step, done func()) {
	t.Helper()
	stop := make(chan struct{})
	var wg sync.WaitGroup
	wg.Go(func() {
		for {
			select {
			case <-stop:
				return
			default:
				step()
			}
		}
	})
	t.Cleanup(func() {
		close(stop)
		wg.Wait()
		if done != nil {
			done()
		}
	})
}

func mkdir(t *testing.T, p string) {
	t.Helper()
	if err := os.Mkdir(p, 0o700); err != nil {
		t.Fatal(err)
	}
}

func write(t *testing.T, p string, data []byte) {
	t.Helper()
	if err := os.WriteFile(p, data, 0o600); err != nil {
		t.Fatal(err)
	}
}

func create(t *testing.T, p string) *os.File {
	t.Helper()
	f, err := os.Create(p) //nolint:gosec // the kit's own fixture
	if err != nil {
		t.Fatal(err)
	}
	return f
}

func symlink(t *testing.T, target, p string) {
	t.Helper()
	if err := os.Symlink(target, p); err != nil {
		t.Fatal(err)
	}
}
