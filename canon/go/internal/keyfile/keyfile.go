// Package keyfile keeps a core's small secret keys: one file each, beside the core's other secrets in its 0700 control
// directory, holding the key's random bytes as one base64 line. The client-manifest signer and the invite store share it.
package keyfile

import (
	"crypto/rand"
	"encoding/base64"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"time"
)

// ErrDamaged is a key file that is there, private and small, but holds no key of the size asked for. Nothing repairs it:
// the caller says what deleting it costs.
var ErrDamaged = errors.New("is damaged")

// maxFile bounds what a key file may hold: a 32-byte key is 45 bytes of base64 and a newline.
const maxFile = 256

// tmpRand is the random part of a temp file's name, in bytes (hex in the name).
const tmpRand = 6

// staleAfter is how old a temp file must be before Load removes it: a creator links its temp file within moments of making
// it, so an older one is what a crash between the link and the cleanup left.
const staleAfter = time.Minute

// Load returns the size-byte key kept at path, making it from fresh random bytes when there is none. A second opener that
// makes it at the same moment loses the link and reads the winner's key. The file must be a regular file, not a link, this
// account's and closed to group and others; anything else is refused, never replaced. Temp files a crash left beside it are
// removed.
func Load(path string, size int) ([]byte, error) {
	key, err := read(path, size)
	if errors.Is(err, os.ErrNotExist) {
		if key, err = create(path, size); errors.Is(err, os.ErrExist) {
			key, err = read(path, size) // another opener made it first
		}
	}
	if err != nil {
		return nil, err
	}
	removeStale(path, time.Now())
	return key, nil
}

// create makes the key file: written and synced under a fresh private name, then linked into place, so the file is never seen
// half written (by a second opener or after a crash). link(2) does not follow or replace what is at path: an existing file or
// link there is os.ErrExist.
func create(path string, size int) ([]byte, error) {
	key := make([]byte, size+tmpRand)
	if _, err := rand.Read(key); err != nil {
		return nil, fmt.Errorf("%s: %w", path, err)
	}
	tmp := path + "." + hex.EncodeToString(key[size:]) + ".tmp"
	key = key[:size]
	f, err := os.OpenFile(tmp, os.O_WRONLY|os.O_CREATE|os.O_EXCL|syscall.O_NOFOLLOW, 0o600) // #nosec G304 -- the core's own control directory
	if err != nil {
		return nil, err //nolint:wrapcheck // the path is in it
	}
	defer func() { _ = os.Remove(tmp) }()
	_, err = f.WriteString(base64.StdEncoding.EncodeToString(key) + "\n")
	if err == nil {
		err = f.Sync()
	}
	if cerr := f.Close(); err == nil {
		err = cerr
	}
	if err == nil {
		err = os.Link(tmp, path)
	}
	if err != nil {
		return nil, err //nolint:wrapcheck // callers test for ErrExist; the path is in it
	}
	if d, derr := os.Open(filepath.Dir(path)); derr == nil { // the link itself survives a crash
		_ = d.Sync()
		_ = d.Close()
	}
	return key, nil
}

// read reads the key file: a small regular file, not a link, this account's and closed to group and others, checked on the
// open file.
func read(path string, size int) ([]byte, error) {
	f, err := os.OpenFile(path, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0) // #nosec G304 -- the core's own control directory
	if err != nil {
		return nil, err //nolint:wrapcheck // callers test for ErrNotExist; the path is in it
	}
	defer func() { _ = f.Close() }()
	info, err := f.Stat()
	if err != nil || !info.Mode().IsRegular() || info.Size() > maxFile {
		return nil, fmt.Errorf("%s is not a small regular file", path)
	}
	if st, ok := info.Sys().(*syscall.Stat_t); !ok || int(st.Uid) != os.Geteuid() || info.Mode().Perm()&0o077 != 0 { //nolint:gosec // G115: a uid
		return nil, fmt.Errorf("%s must be this account's and closed to everyone else (mode 0600)", path)
	}
	data, err := io.ReadAll(io.LimitReader(f, maxFile))
	if err != nil {
		return nil, fmt.Errorf("%s: %w", path, err)
	}
	key, err := base64.StdEncoding.DecodeString(strings.TrimSpace(string(data)))
	if err != nil || len(key) != size {
		return nil, fmt.Errorf("%s %w", path, ErrDamaged)
	}
	return key, nil
}

// removeStale removes the temp files create left beside path when a crash came between its link and its cleanup: each is a
// second name for the key. Only names create makes, older than staleAfter, regular files of this account are removed;
// a failure leaves them for the next Load.
func removeStale(path string, now time.Time) {
	dir, base := filepath.Split(path)
	entries, err := os.ReadDir(filepath.Clean(dir))
	if err != nil {
		return
	}
	for _, e := range entries {
		mid, ok := strings.CutPrefix(e.Name(), base+".")
		if ok {
			mid, ok = strings.CutSuffix(mid, ".tmp")
		}
		if !ok || len(mid) != 2*tmpRand {
			continue
		}
		if _, herr := hex.DecodeString(mid); herr != nil {
			continue
		}
		info, ierr := e.Info() // lstat: a link is not a regular file
		if ierr != nil || !info.Mode().IsRegular() || now.Sub(info.ModTime()) < staleAfter {
			continue
		}
		if st, sok := info.Sys().(*syscall.Stat_t); !sok || int(st.Uid) != os.Geteuid() { //nolint:gosec // G115: a uid
			continue
		}
		_ = os.Remove(filepath.Join(filepath.Clean(dir), e.Name()))
	}
}
