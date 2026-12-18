package pinfile

import (
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"syscall"
	"testing"
	"time"
)

// writePinned writes an executable and its pin beside it.
func writePinned(t *testing.T, path string, body []byte) {
	t.Helper()
	written := os.WriteFile(path, body, 0o700) // #nosec G306 -- an executable test file
	if written != nil {
		t.Fatal(written)
	}
	sum := sha256.Sum256(body)
	if err := os.WriteFile(path+".sha256", []byte(hex.EncodeToString(sum[:])), 0o600); err != nil {
		t.Fatal(err)
	}
}

// SEC-3192 F8: the worker's file must not change while it is hashed, its status change time included (frostline_run.py
// compared st_ctime_ns too): a rewrite that puts the size and modification time back still moves the ctime.
func TestTheWorkerMustNotChangeWhileItIsHashed(t *testing.T) {
	goru := filepath.Join(t.TempDir(), "frostline-goru")
	if err := os.WriteFile(goru, []byte("worker"), 0o600); err != nil {
		t.Fatal(err)
	}
	before, err := os.Stat(goru)
	if err != nil {
		t.Fatal(err)
	}
	if changed(before, before) {
		t.Fatal("a file reads as changed against itself")
	}
	time.Sleep(20 * time.Millisecond) // past the filesystem's timestamp granularity
	if err = os.Chmod(goru, 0o400); err != nil {
		t.Fatal(err)
	}
	if err = os.Chtimes(goru, before.ModTime(), before.ModTime()); err != nil {
		t.Fatal(err)
	}
	after, err := os.Stat(goru)
	if err != nil {
		t.Fatal(err)
	}
	if after.Size() != before.Size() || !after.ModTime().Equal(before.ModTime()) {
		t.Fatalf("the stand-in rewrite moved the size or mtime: %v %v", after.Size(), after.ModTime())
	}
	if !changed(before, after) {
		t.Fatal("a file whose ctime moved reads as unchanged")
	}
}

// A pool's starts hash the worker once: the same file under the same pin is vouched for, and a rewrite in place (its size and
// modification time put back) is hashed again and refused.
func TestAWorkerIsHashedOnceUntilItsFileChanges(t *testing.T) {
	vouchForTestFiles(t)
	goru := filepath.Join(t.TempDir(), "frostline-goru")
	writePinned(t, goru, []byte("worker one"))
	base := Hashes()
	for range 3 {
		file, err := Open(goru, goru+".sha256")
		if err != nil {
			t.Fatal(err)
		}
		_ = file.Close()
	}
	if got := Hashes() - base; got != 1 {
		t.Fatalf("three starts hashed the worker %d times, want once", got)
	}
	before, err := os.Stat(goru)
	if err != nil {
		t.Fatal(err)
	}
	time.Sleep(20 * time.Millisecond)                     // past the filesystem's timestamp granularity
	err = os.WriteFile(goru, []byte("worker two"), 0o700) // #nosec G306 -- an executable test file
	if err != nil {
		t.Fatal(err)
	}
	if err = os.Chtimes(goru, before.ModTime(), before.ModTime()); err != nil {
		t.Fatal(err)
	}
	if file, err := Open(goru, goru+".sha256"); err == nil {
		_ = file.Close()
		t.Fatal("a worker rewritten in place passed on its old hash")
	}
}

// vouchForTestFiles lets the hash cache keep a test's own files: they are settled at once and need not be root's.
func vouchForTestFiles(t *testing.T) {
	t.Helper()
	settled, sealed := settledFor, sealedProgram
	settledFor, sealedProgram = 0, func(string, os.FileInfo) bool { return true }
	t.Cleanup(func() { settledFor, sealedProgram = settled, sealed })
}

// The cache keys a vouched file by its pin too: the same file under a new pin is hashed again, and refused if it no longer
// matches.
func TestAChangedPinIsHashedAgain(t *testing.T) {
	vouchForTestFiles(t)
	goru := filepath.Join(t.TempDir(), "frostline-goru")
	writePinned(t, goru, []byte("worker"))
	base := Hashes()
	file, err := Open(goru, goru+".sha256")
	if err != nil {
		t.Fatal(err)
	}
	_ = file.Close()
	other := sha256.Sum256([]byte("another worker"))
	if err = os.WriteFile(goru+".sha256", []byte(hex.EncodeToString(other[:])), 0o600); err != nil {
		t.Fatal(err)
	}
	if file, err := Open(goru, goru+".sha256"); err == nil {
		_ = file.Close()
		t.Fatal("a worker passed under a pin it does not match")
	}
	if got := Hashes() - base; got != 2 {
		t.Fatalf("hashed %d times, want 2 (the new pin must be checked)", got)
	}
}

// Only a worker root alone can change is vouched for: a file the
// test user owns, settled or not, is hashed on every start, and a root-owned tool in root's folders is sealed.
func TestOnlyARootSealedWorkerIsVouchedFor(t *testing.T) {
	settled := settledFor
	settledFor = 0
	t.Cleanup(func() { settledFor = settled })
	goru := filepath.Join(t.TempDir(), "frostline-goru")
	writePinned(t, goru, []byte("worker"))
	base := Hashes()
	for range 2 {
		file, err := Open(goru, goru+".sha256")
		if err != nil {
			t.Fatal(err)
		}
		_ = file.Close()
	}
	if got := Hashes() - base; got != 2 {
		t.Fatalf("a worker the user owns was hashed %d times in two starts, want 2", got)
	}
	info, err := os.Stat(goru)
	if err != nil {
		t.Fatal(err)
	}
	if os.Getuid() != 0 && sealedProgram(goru, info) {
		t.Fatal("a worker the test user owns counts as sealed")
	}
	tool, err := exec.LookPath("sh")
	if err != nil {
		t.Skip("no sh")
	}
	if info, err = os.Stat(tool); err != nil {
		t.Fatal(err)
	}
	if st, ok := info.Sys().(*syscall.Stat_t); !ok || st.Uid != 0 || st.Mode&0o022 != 0 {
		t.Skipf("%s is not root-sealed on this box", tool)
	}
	if !sealedProgram(tool, info) {
		t.Fatalf("%s, root's in root's folders, is not sealed", tool)
	}
	if sealedFolders(filepath.Dir(goru)) {
		t.Fatal("the test's own folder counts as root's alone")
	}
	if os.Getuid() == 0 { // only root can make a root-owned worker in a folder others may write
		err = os.Chmod(goru, 0o755) // #nosec G302 -- an executable test file
		if err != nil {
			t.Fatal(err)
		}
		if info, err = os.Stat(goru); err != nil || sealedProgram(goru, info) {
			t.Fatal("a root-owned worker under an open folder counts as sealed")
		}
	}
	if folder, err := os.Stat(filepath.Dir(tool)); err != nil || sealedProgram(tool, folder) {
		t.Fatal("a path whose file is not the opened one counts as sealed")
	}
	for _, st := range []syscall.Stat_t{{Uid: 1000, Mode: 0o755}, {Mode: 0o775}, {Mode: 0o757}} {
		if rootOnly(&st) {
			t.Errorf("uid %d mode %o counts as root's alone", st.Uid, st.Mode)
		}
	}
	if !rootOnly(&syscall.Stat_t{Mode: 0o755}) {
		t.Error("root's 0755 does not count as root's alone")
	}
}

// A file changed in the last second is hashed on every start: a write in the timestamp tick of a hash cannot hide.
func TestAJustWrittenWorkerIsHashedEveryTime(t *testing.T) {
	sealed := sealedProgram
	sealedProgram = func(string, os.FileInfo) bool { return true }
	t.Cleanup(func() { sealedProgram = sealed })
	goru := filepath.Join(t.TempDir(), "frostline-goru")
	writePinned(t, goru, []byte("worker"))
	base := Hashes()
	for range 2 {
		file, err := Open(goru, goru+".sha256")
		if err != nil {
			t.Fatal(err)
		}
		_ = file.Close()
	}
	if got := Hashes() - base; got != 2 {
		t.Fatalf("hashed %d times, want 2", got)
	}
}

// The cache keeps a program per path (the worker and the compiler do not evict each other), and at most maxVouched of them.
func TestTheCacheKeepsEachProgramUpToItsBound(t *testing.T) {
	v := &vouchedFiles{files: map[string]vouchedFile{}}
	id := fileIdentity{inode: 1}
	v.set("/kit/goru", id, "a")
	v.set("/kit/tsc", fileIdentity{inode: 2}, "b")
	if !v.has("/kit/goru", id, "a") || !v.has("/kit/tsc", fileIdentity{inode: 2}, "b") || v.has("/kit/tsc", id, "a") {
		t.Fatal("two programs evicted each other or one passed as the other")
	}
	for i := range maxVouched {
		v.set("/other/"+string(rune('a'+i)), id, "c")
	}
	if len(v.files) > maxVouched {
		t.Fatalf("%d programs kept, want at most %d", len(v.files), maxVouched)
	}
}

// folderInfo is a folder's stat as lstat would answer it.
type folderInfo struct {
	os.FileInfo
	st syscall.Stat_t
}

func (f *folderInfo) IsDir() bool { return true }
func (f *folderInfo) Sys() any    { return &f.st }

// SEC-3432 FU-1: every folder above a program is root's alone, not only the one it is in: a root-owned folder under one its
// owner's group or others can write is not sealed (the writer can rename it away and put another in its place).
func TestEveryFolderAboveTheProgramIsSealed(t *testing.T) {
	was := lstat
	t.Cleanup(func() { lstat = was })
	for _, tc := range []struct {
		open   string // the folder that is not root's alone, "" for none
		sealed bool
	}{{"", true}, {"/opt/kits", false}, {"/opt", false}, {"/", false}, {"/opt/kits/k1/stack", false}} {
		lstat = func(dir string) (os.FileInfo, error) {
			info := &folderInfo{st: syscall.Stat_t{Uid: 0, Mode: syscall.S_IFDIR | 0o755}}
			if dir == tc.open {
				info.st.Mode |= 0o002
			}
			return info, nil
		}
		if got := sealedFolders("/opt/kits/k1/stack"); got != tc.sealed {
			t.Errorf("open %q: sealed %v, want %v", tc.open, got, tc.sealed)
		}
	}
	lstat = func(dir string) (os.FileInfo, error) {
		info := &folderInfo{st: syscall.Stat_t{Uid: 0, Mode: syscall.S_IFDIR | 0o755}}
		if dir == "/opt" {
			info.st.Uid = 1000
		}
		return info, nil
	}
	if sealedFolders("/opt/kits/k1") {
		t.Error("a folder another user owns above the program counts as sealed")
	}
}

// SEC-3432 FU-2: a program that changes while it is hashed is refused, even when its bytes end as the pin says: the identity
// kept would be that of the file before the change.
func TestAProgramRewrittenDuringItsHashIsRefused(t *testing.T) {
	vouchForTestFiles(t)
	program := filepath.Join(t.TempDir(), "tsc")
	body := []byte("#!/bin/sh\nexit 0\n")
	writePinned(t, program, body)
	was := hashed
	t.Cleanup(func() { hashed = was })
	hashed = func(path string) {
		// The same bytes, rewritten in place, stamped a day back: the change shows whatever the filesystem's timestamp
		// granularity, and the size alone would not show it.
		rewritten := os.WriteFile(path, body, 0o700) // #nosec G306 -- the test's own program, the same bytes
		if rewritten != nil {
			t.Error(rewritten)
		}
		dayBack := time.Now().Add(-24 * time.Hour)
		if err := os.Chtimes(path, dayBack, dayBack); err != nil {
			t.Error(err)
		}
	}
	if file, err := Open(program, program+".sha256"); !errors.Is(err, ErrMismatch) {
		if file != nil {
			_ = file.Close()
		}
		t.Fatalf("a program rewritten during its hash: %v", err)
	}
	hashed = was
	file, err := Open(program, program+".sha256")
	if err != nil {
		t.Fatalf("the same program, unchanged: %v", err)
	}
	_ = file.Close()
}

// SEC-3432 FU-3: a program that is a link is refused, never followed, and so is one that is not executable.
func TestALinkedOrPlainProgramIsRefused(t *testing.T) {
	folder := t.TempDir()
	target := filepath.Join(folder, "target")
	writePinned(t, target, []byte("#!/bin/sh\n"))
	link := filepath.Join(folder, "tsc")
	if err := os.Symlink(target, link); err != nil {
		t.Fatal(err)
	}
	if file, err := Open(link, target+".sha256"); !errors.Is(err, syscall.ELOOP) {
		if file != nil {
			_ = file.Close()
		}
		t.Errorf("a linked program: %v", err)
	}
	plain := filepath.Join(folder, "plain")
	writePinned(t, plain, []byte("#!/bin/sh\n"))
	if err := os.Chmod(plain, 0o600); err != nil {
		t.Fatal(err)
	}
	if file, err := Open(plain, plain+".sha256"); !errors.Is(err, ErrNotExecutable) {
		if file != nil {
			_ = file.Close()
		}
		t.Errorf("a program that is not executable: %v", err)
	}
}

// SEC-3432 FU-3: a sealed program changed within settledFor is hashed on every open and never kept: a write in the same
// timestamp tick as the hash could otherwise hide behind the kept identity.
func TestAnUnsettledSealedProgramIsNeverKept(t *testing.T) {
	settled, sealed := settledFor, sealedProgram
	settledFor, sealedProgram = time.Hour, func(string, os.FileInfo) bool { return true }
	t.Cleanup(func() { settledFor, sealedProgram = settled, sealed })
	program := filepath.Join(t.TempDir(), "tsc")
	writePinned(t, program, []byte("#!/bin/sh\n"))
	before := Hashes()
	for range 2 {
		file, err := Open(program, program+".sha256")
		if err != nil {
			t.Fatal(err)
		}
		_ = file.Close()
	}
	if got := Hashes() - before; got != 2 {
		t.Errorf("%d hashes of an unsettled program in two opens, want 2", got)
	}
	vouched.mu.Lock()
	_, kept := vouched.files[program]
	vouched.mu.Unlock()
	if kept {
		t.Error("an unsettled program was kept")
	}
}

// SEC-3432: the identity a kept hash is tied to includes the inode: another file with the same device, size and times is not
// the one vouched for.
func TestTheIdentityIncludesTheInode(t *testing.T) {
	stat := syscall.Stat_t{Dev: 1, Ino: 10, Size: 5, Mtim: syscall.Timespec{Sec: 1}, Ctim: syscall.Timespec{Sec: 1}}
	one, _ := identityOf(&folderInfo{st: stat})
	stat.Ino = 11
	other, _ := identityOf(&folderInfo{st: stat})
	if one == other {
		t.Fatal("two inodes have one identity")
	}
	files := &vouchedFiles{files: map[string]vouchedFile{}}
	files.set("/k/tsc", one, "pin")
	if files.has("/k/tsc", other, "pin") || !files.has("/k/tsc", one, "pin") {
		t.Error("the kept hash answers for another inode")
	}
}
