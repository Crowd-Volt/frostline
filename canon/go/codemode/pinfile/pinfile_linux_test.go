package pinfile

import (
	"crypto/sha256"
	"encoding/hex"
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
