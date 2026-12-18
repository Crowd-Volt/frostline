// Package pinfile opens a kit program to execute (the Code Mode worker, the type check's compiler) and checks the very file it
// opened against the kit's pin, hashing each file once while it stays the same file.
package pinfile

import (
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"sync"
	"sync/atomic"
	"syscall"
	"time"
)

// The ways Open refuses a program, each after the program's name ("frostline-goru digest pin is unavailable").
var (
	ErrPinUnavailable = errors.New("digest pin is unavailable")
	ErrPinInvalid     = errors.New("digest pin is invalid")
	ErrNotExecutable  = errors.New("must be a regular executable")
	ErrMismatch       = errors.New("digest does not match the kit pin")
)

var digest = regexp.MustCompile(`^[0-9a-f]{64}$`)

// Open opens the program at path, never through a link, and checks the opened file against the sha256 in the pin file
// pinPath. The caller executes that descriptor, so what was checked is what runs.
//
// A program is hashed once: the same file under the same pin is not hashed again. The same file is the same device, inode,
// size, and modification and status change times. Those do not bound who may change it: a write through a mapping made before
// the hash moves none of them. What bounds the cache is ownership: only a program that root owns, in folders root
// owns, none of them writable by group or other (as install.sh leaves the kit), is vouched for; any other program is hashed on
// every open, as is a file changed in the last second, so a write in the same filesystem timestamp tick as a hash cannot hide.
func Open(path, pinPath string) (file *os.File, err error) {
	name := filepath.Base(path)
	pin, err := readPin(pinPath)
	if err != nil {
		return nil, fmt.Errorf("%s %w", name, ErrPinUnavailable)
	}
	want := strings.TrimSpace(string(pin))
	if !digest.MatchString(want) {
		return nil, fmt.Errorf("%s %w", name, ErrPinInvalid)
	}
	file, err = os.OpenFile(path, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_CLOEXEC, 0) // #nosec G304 -- the kit's program
	if err != nil {
		return nil, fmt.Errorf("%s: %w", name, err)
	}
	defer func() {
		if err != nil {
			_ = file.Close()
			file = nil
		}
	}()
	before, err := file.Stat()
	if err != nil {
		return file, err
	}
	if !before.Mode().IsRegular() || before.Mode().Perm()&0o111 == 0 {
		return file, fmt.Errorf("%s %w", name, ErrNotExecutable)
	}
	identity, settled := identityOf(before)
	settled = settled && sealedProgram(path, before)
	if settled && vouched.has(path, identity, want) {
		return file, nil
	}
	hashes.Add(1)
	sum := sha256.New()
	if _, err = io.Copy(sum, file); err != nil {
		return file, err
	}
	hashed(path)
	after, err := file.Stat()
	if err != nil {
		return file, err
	}
	if hex.EncodeToString(sum.Sum(nil)) != want || changed(before, after) {
		return file, fmt.Errorf("%s %w", name, ErrMismatch)
	}
	if settled {
		vouched.set(path, identity, want)
	}
	return file, nil
}

// Hashes is how many programs Open hashed in this process, the opens the cache did not answer.
func Hashes() int64 { return hashes.Load() }

type fileIdentity struct {
	device, inode uint64
	size          int64
	modified      syscall.Timespec
	changed       syscall.Timespec
}

// hashed runs after a program's hash, before its second stat: a test changes the file there.
var hashed = func(string) {} //nolint:gochecknoglobals // a test's seam

// settledFor is how long a file must be unchanged before its hash is kept.
var settledFor = time.Second //nolint:gochecknoglobals // a test shortens it

var hashes atomic.Int64 //nolint:gochecknoglobals // a counter of this process's hashes

func identityOf(info os.FileInfo) (fileIdentity, bool) {
	st, ok := info.Sys().(*syscall.Stat_t)
	if !ok {
		return fileIdentity{}, false
	}
	id := fileIdentity{device: st.Dev, inode: st.Ino, size: st.Size, modified: st.Mtim, changed: st.Ctim}
	return id, time.Since(time.Unix(st.Ctim.Unix())) > settledFor && time.Since(time.Unix(st.Mtim.Unix())) > settledFor
}

// sealedOwner must own the program and every folder above it for its hash to be kept: root.
const sealedOwner = 0

// sealedProgram reports a program that only root can change: the file at path (which info, the opened file's stat, must still
// be), every folder above its real path, and the file itself are owned by root and not writable by group or other.
var sealedProgram = func(path string, info os.FileInfo) bool { //nolint:gochecknoglobals // a test vouches for its own files
	opened, ok := info.Sys().(*syscall.Stat_t)
	if !ok || !rootOnly(opened) {
		return false
	}
	path, err := filepath.Abs(path)
	if err == nil {
		path, err = filepath.EvalSymlinks(path)
	}
	if err != nil {
		return false
	}
	if found, err := os.Lstat(path); err != nil || !os.SameFile(found, info) {
		return false
	}
	return sealedFolders(filepath.Dir(path))
}

// sealedFolders reports a real path (no symlink in it) whose folders, dir and every one above it, are root's alone.
func sealedFolders(dir string) bool {
	for ; ; dir = filepath.Dir(dir) {
		folder, err := lstat(dir)
		if err != nil || !folder.IsDir() {
			return false
		}
		if st, ok := folder.Sys().(*syscall.Stat_t); !ok || !rootOnly(st) {
			return false
		}
		if dir == filepath.Dir(dir) {
			return true
		}
	}
}

// lstat is os.Lstat; a test stands in folders root owns.
var lstat = os.Lstat //nolint:gochecknoglobals // a test's seam

func rootOnly(st *syscall.Stat_t) bool { return st.Uid == sealedOwner && st.Mode&0o022 == 0 }

// maxVouched bounds the vouched programs: a kit has few, and an upgrade's new kit only adds its own.
const maxVouched = 16

// vouched is each program's last file verified against its pin, by path.
var vouched = &vouchedFiles{files: map[string]vouchedFile{}} //nolint:gochecknoglobals // one per process

type vouchedFile struct {
	pin      string
	identity fileIdentity
}

type vouchedFiles struct {
	files map[string]vouchedFile
	mu    sync.Mutex
}

func (v *vouchedFiles) has(path string, identity fileIdentity, pin string) bool {
	v.mu.Lock()
	defer v.mu.Unlock()
	known, ok := v.files[path]
	return ok && known.pin != "" && known.pin == pin && known.identity == identity
}

func (v *vouchedFiles) set(path string, identity fileIdentity, pin string) {
	v.mu.Lock()
	defer v.mu.Unlock()
	if _, ok := v.files[path]; !ok && len(v.files) >= maxVouched {
		clear(v.files)
	}
	v.files[path] = vouchedFile{identity: identity, pin: pin}
}

// changed reports a file that changed between two stats of it: its size, its modification time or its status change time
// (frostline_run.py compared st_size, st_mtime_ns and st_ctime_ns: a write that restores the mtime still moves the ctime).
func changed(before, after os.FileInfo) bool {
	if before.Size() != after.Size() || !before.ModTime().Equal(after.ModTime()) {
		return true
	}
	was, wasStat := before.Sys().(*syscall.Stat_t)
	now, nowStat := after.Sys().(*syscall.Stat_t)
	return !wasStat || !nowStat || was.Ctim != now.Ctim
}

// readPin reads the kit's pin itself, never through a link (a pin elsewhere would vouch for any program).
func readPin(path string) ([]byte, error) {
	pin, err := os.OpenFile(path, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_CLOEXEC, 0) // #nosec G304 -- the kit's own pin
	if err != nil {
		return nil, err
	}
	defer func() { _ = pin.Close() }()
	return io.ReadAll(io.LimitReader(pin, 256))
}
