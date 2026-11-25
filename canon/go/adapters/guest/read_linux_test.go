package guest

import (
	"context"
	"errors"
	"io"
	"io/fs"
	"net"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"testing"
	"time"
)

func openAnchor(t *testing.T, path string) *os.File {
	t.Helper()
	anchor, err := os.Open(path) //nolint:gosec // host-selected test fixture
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		if closeErr := anchor.Close(); closeErr != nil {
			t.Error(closeErr)
		}
	})
	return anchor
}

func testUID() uint32 {
	return uint32(os.Geteuid()) //nolint:gosec // Linux uid_t is uint32
}

func testDirectory(t *testing.T) (string, *os.File, *Directory) {
	t.Helper()
	root := t.TempDir()
	active := filepath.Join(root, "frames")
	if err := os.Mkdir(active, 0o700); err != nil {
		t.Fatal(err)
	}
	anchor := openAnchor(t, root)
	dir, err := Open(t.Context(), anchor, "frames", testUID())
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		if closeErr := dir.Close(); closeErr != nil {
			t.Error(closeErr)
		}
	})
	return active, anchor, dir
}

func TestSnapshot(t *testing.T) {
	active, _, dir := testDirectory(t)
	path := filepath.Join(active, "sample")
	if err := os.WriteFile(path, []byte("frame"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Rename(active, active+"-previous"); err != nil {
		t.Fatal(err)
	}
	if err := os.Mkdir(active, 0o700); err != nil {
		t.Fatal(err)
	}
	snapshot, err := dir.ReadFile(t.Context(), "sample", 5)
	if err != nil {
		t.Fatal(err)
	}
	got, err := io.ReadAll(snapshot.Reader())
	if err != nil || string(got) != "frame" || snapshot.Len() != 5 {
		t.Fatalf("pinned snapshot = %q, %v", got, err)
	}
	source := snapshot.Source()
	var directory, sample syscall.Stat_t
	if statErr := syscall.Stat(active+"-previous", &directory); statErr != nil {
		t.Fatal(statErr)
	}
	if statErr := syscall.Stat(filepath.Join(active+"-previous", "sample"), &sample); statErr != nil {
		t.Fatal(statErr)
	}
	if source.Directory != inodeOf(&directory) || source.File != inodeOf(&sample) ||
		source.Name != "sample" || source.UID != sample.Uid || source.Size != sample.Size ||
		source.Modified != sample.Mtim || source.Changed != sample.Ctim || source.Captured.IsZero() {
		t.Fatalf("provenance: %+v", source)
	}
	if _, readErr := dir.ReadFile(t.Context(), "sample", 4); !errors.Is(readErr, ErrTooLarge) {
		t.Fatalf("oversized snapshot: %v", readErr)
	}
}

func TestRejectSpecialFiles(t *testing.T) {
	root, anchor, dir := testDirectory(t)
	regular := filepath.Join(root, "regular")
	if err := os.WriteFile(regular, nil, 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Link(regular, filepath.Join(root, "hardlink")); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(regular, filepath.Join(root, "symlink")); err != nil {
		t.Fatal(err)
	}
	if err := syscall.Mkfifo(filepath.Join(root, "fifo"), 0o600); err != nil {
		t.Fatal(err)
	}
	// /proc resolves the test directory handle and keeps AF_UNIX's path within its fixed size.
	var listener net.ListenConfig
	sock, err := listener.Listen(t.Context(), "unix", "/proc/self/fd/"+strconv.FormatUint(uint64(anchor.Fd()), 10)+"/frames/socket")
	if err != nil {
		t.Fatal(err)
	}
	defer sock.Close() //nolint:errcheck // temporary fixture
	if linkErr := os.Symlink(root, filepath.Join(root, "directory-link")); linkErr != nil {
		t.Fatal(linkErr)
	}
	if _, openErr := Open(t.Context(), anchor, "frames/directory-link/inner", testUID()); !errors.Is(openErr, ErrEscape) {
		t.Fatalf("guest directory symlink: %v", openErr)
	}
	for name, want := range map[string]error{
		"hardlink": ErrLink, "symlink": ErrLink, "fifo": ErrNotRegular, "socket": ErrNotRegular,
		"../frames/regular": ErrEscape, "line\nbreak": ErrEscape, "\xff": ErrEscape, "missing": fs.ErrNotExist,
	} {
		if _, readErr := dir.ReadFile(t.Context(), name, 16); !errors.Is(readErr, want) {
			t.Errorf("%q: %v, want %v", name, readErr, want)
		}
	}
	ctx, cancel := context.WithCancel(t.Context())
	cancel()
	if _, readErr := dir.ReadFile(ctx, "missing", 16); !errors.Is(readErr, context.Canceled) {
		t.Fatalf("cancelled read: %v", readErr)
	}
}

func TestDirectoryRejectsMountAndWrongOwner(t *testing.T) {
	anchor := openAnchor(t, "/")
	if _, err := Open(t.Context(), anchor, "proc", 0); !errors.Is(err, ErrEscape) {
		t.Fatalf("mount crossing: %v", err)
	}
	_, anchor, _ = testDirectory(t)
	if _, err := Open(t.Context(), anchor, "frames", testUID()+1); !errors.Is(err, ErrOwner) {
		t.Fatalf("wrong owner: %v", err)
	}
}

func TestReadDir(t *testing.T) {
	root, _, dir := testDirectory(t)
	if err := os.Symlink("outside", filepath.Join(root, "link")); err != nil {
		t.Fatal(err)
	}
	names, err := dir.ReadDir(t.Context(), 1)
	if err != nil || len(names) != 1 || names[0] != "link" {
		t.Fatalf("listed names: %q, %v", names, err)
	}
	if writeErr := os.WriteFile(filepath.Join(root, "second"), nil, 0o600); writeErr != nil {
		t.Fatal(writeErr)
	}
	if _, listErr := dir.ReadDir(t.Context(), 1); !errors.Is(listErr, ErrTooLarge) {
		t.Fatalf("list accepted excess names: %v", listErr)
	}
	invalidName := "line\nbreak"
	if writeErr := os.WriteFile(filepath.Join(root, invalidName), nil, 0o600); writeErr != nil {
		t.Fatal(writeErr)
	}
	if _, listErr := dir.ReadDir(t.Context(), 3); !errors.Is(listErr, ErrEscape) {
		t.Fatalf("list accepted control characters: %v", listErr)
	}
}

func TestCopyRejectsChangedLength(t *testing.T) {
	for _, tc := range []struct {
		want        error
		data        string
		size, limit int64
	}{
		{ErrChanged, "x", 3, 8},
		{ErrChanged, "xxxx", 3, 8},
		{ErrTooLarge, "xxxx", 3, 3},
	} {
		if _, err := copyExact(t.Context(), strings.NewReader(tc.data), tc.size, tc.limit); !errors.Is(err, tc.want) {
			t.Errorf("copy of %q (inspection size %d and limit %d): %v", tc.data, tc.size, tc.limit, err)
		}
	}
}

func TestReopenBusy(t *testing.T) {
	_, err := reopenReadOnly(17, func(path string, flags int, mode uint32) (int, error) {
		want := syscall.O_RDONLY | syscall.O_NONBLOCK | syscall.O_NOCTTY | syscall.O_CLOEXEC
		if path != "/proc/self/fd/17" || flags != want || mode != 0 {
			t.Errorf("reopen(%q, %#x, %#o)", path, flags, mode)
		}
		return -1, syscall.EAGAIN
	})
	if !errors.Is(err, ErrBusy) {
		t.Fatalf("busy file: %v", err)
	}
}

func TestRecheckRejectsChangedMetadata(t *testing.T) {
	before := syscall.Stat_t{Size: 17, Mtim: syscall.Timespec{Sec: 123}, Nlink: 1}
	after := before
	after.Mtim.Nsec++
	if err := checkUnchanged(&before, &after, 17); !errors.Is(err, ErrChanged) {
		t.Fatalf("same-size rewrite: %v", err)
	}
	after.Size++
	if err := checkUnchanged(&before, &after, 17); !errors.Is(err, ErrTooLarge) {
		t.Fatalf("grew after copy: %v", err)
	}
}

// writeCheckpoint changes an ordinary test file once ReadFile has opened it
// and is about to copy. Context.Err is called first at entry, then between
// copy chunks. Run the writer independently and join it before copying.
type writeCheckpoint struct {
	context.Context //nolint:containedctx // test context wrapper
	start           func()
	checks          int
}

func (c *writeCheckpoint) Err() error {
	c.checks++
	if c.checks == 3 {
		c.start()
	}
	return c.Context.Err() //nolint:wrapcheck // context.Err must preserve its sentinel
}

func TestReadFileChecksConcurrentChanges(t *testing.T) {
	for _, tc := range []struct {
		want              error
		name, replacement string
	}{
		{ErrTooLarge, "grow", "12345"},
		{ErrChanged, "shrink", "12"},
		{ErrChanged, "rewrite", "abcd"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			root, _, dir := testDirectory(t)
			sample := filepath.Join(root, "file")
			const repetitions = 1 << 15
			original := strings.Repeat("1234", repetitions)
			replacement := strings.Repeat(tc.replacement, repetitions)
			if err := os.WriteFile(sample, []byte(original), 0o600); err != nil {
				t.Fatal(err)
			}
			old := time.Unix(1, 0)
			if err := os.Chtimes(sample, old, old); err != nil {
				t.Fatal(err)
			}
			start := make(chan struct{})
			done := make(chan error, 1)
			go func() {
				<-start
				done <- os.WriteFile(sample, []byte(replacement), 0o600)
			}()
			released := false
			t.Cleanup(func() {
				if !released {
					close(start)
					<-done
				}
			})
			ctx := &writeCheckpoint{Context: t.Context(), start: func() {
				released = true
				close(start)
				if err := <-done; err != nil {
					t.Fatal(err)
				}
			}}
			if _, err := dir.ReadFile(ctx, "file", int64(len(original))); !errors.Is(err, tc.want) {
				t.Fatalf("copy after %s: %v, want %v", tc.name, err, tc.want)
			}
		})
	}
}

func TestLookupIsBeneathPinnedDirectory(t *testing.T) {
	root, _, dir := testDirectory(t)
	parent := filepath.Dir(root)
	if err := os.WriteFile(filepath.Join(parent, "outside"), nil, 0o600); err != nil {
		t.Fatal(err)
	}
	fd, err := openAtFile(dir.file, "../outside", oPath)
	if fd >= 0 {
		_ = syscall.Close(fd)
	}
	if !errors.Is(err, ErrEscape) {
		t.Fatalf("anchored parent lookup: %v", err)
	}
}

func TestReadFileRejectsUnexpectedLeafOwner(t *testing.T) {
	root, _, dir := testDirectory(t)
	if err := os.WriteFile(filepath.Join(root, "file"), nil, 0o600); err != nil {
		t.Fatal(err)
	}
	// The inode is owned by the current UID. Supply a different expected
	// UID directly so this exercises the leaf check separately from Open.
	dir.uid = testUID() + 1
	if _, err := dir.ReadFile(t.Context(), "file", 1); !errors.Is(err, ErrOwner) {
		t.Fatalf("unexpected leaf owner: %v", err)
	}
}

func TestReopenedDescriptorIsNonblocking(t *testing.T) {
	path := filepath.Join(t.TempDir(), "file")
	if err := os.WriteFile(path, nil, 0o600); err != nil {
		t.Fatal(err)
	}
	pinned := openAnchor(t, path)
	fd, err := reopenReadOnly(int(pinned.Fd()), syscall.Open)
	if err != nil {
		t.Fatal(err)
	}
	defer syscall.Close(fd) //nolint:errcheck // temporary descriptor
	flags, _, errno := syscall.Syscall(syscall.SYS_FCNTL, uintptr(fd), syscall.F_GETFL, 0)
	if errno != 0 || flags&syscall.O_NONBLOCK == 0 {
		t.Fatalf("reopened descriptor flags: %#x, %v", flags, errno)
	}
}

func TestOpenAssignedPinsAnExistingMountWithoutChangingLookupRules(t *testing.T) {
	root, err := os.Open("/")
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = root.Close() }()
	proc, err := os.Open("/proc")
	if err != nil {
		t.Skipf("proc mount unavailable: %v", err)
	}
	defer func() { _ = proc.Close() }()
	st, err := proc.Stat()
	if err != nil {
		t.Fatal(err)
	}
	stat, ok := st.Sys().(*syscall.Stat_t)
	if !ok {
		t.Fatal("proc metadata unavailable")
	}
	rootInfo, statErr := root.Stat()
	if statErr != nil {
		t.Fatal(statErr)
	}
	rootStat, ok := rootInfo.Sys().(*syscall.Stat_t)
	if !ok || rootStat.Dev == stat.Dev {
		t.Skip("proc and root are on the same filesystem")
	}
	nested, err := Open(t.Context(), root, "proc", stat.Uid)
	if err == nil {
		_ = nested.Close()
		t.Fatal("ordinary lookup crossed into the proc mount")
	}
	if !errors.Is(err, ErrEscape) {
		t.Fatalf("ordinary lookup must reject the mount: %v", err)
	}
	assigned, err := OpenAssigned(t.Context(), proc, stat.Uid)
	if err != nil {
		t.Fatalf("verified mount root: %v", err)
	}
	defer func() { _ = assigned.Close() }()
	if _, err := assigned.ReadFile(t.Context(), "../version", 4096); !errors.Is(err, ErrEscape) {
		t.Fatalf("a pinned mount must still reject escaping names: %v", err)
	}
}
