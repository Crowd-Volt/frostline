package main

import (
	"context"
	"crypto/sha256"
	"errors"
	"fmt"
	"io"
	"maps"
	"os"
	"path/filepath"
	"time"
)

// Output parking (design W2-serve §2, rev 2.2): a remote call's artifact over the inline limit is copied into the caller's
// own blob store as a committed blob and announced by its digest; the laptop fetches it with GET /v2/out. The parked bytes
// are admitted against the archive ledger at their announced size before the first byte is written, exactly like an
// assembly (one .asm file under its flock), and the file is verified to be that long and no longer. The committed blob is
// pinned for the store's pin window like any fresh use, then ages out through the ordinary eviction: a parked output is
// never a second kind of state to reap.

// errParkSize is a source that is shorter or longer than its artifact announced.
var errParkSize = errors.New("the artifact is not the size it announced")

// park copies size bytes of src into the member's store and returns the digest of what it copied. src must end exactly
// there. A cancelled context stops the copy (the caller closes src to wake a blocked read).
func (s *blobStore) park(ctx context.Context, account string, uid uint32, src io.Reader, size int64) (blobDigest, error) {
	if size <= 0 || size > blobMaxBytes {
		return blobDigest{}, fmt.Errorf("%w: %d bytes", errBlobTooLarge, size)
	}
	dir, err := s.dir(uid)
	if err != nil {
		return blobDigest{}, err
	}
	f, path, err := s.admitAssembly(ctx, account, uid, dir, size, nil)
	if err != nil {
		return blobDigest{}, err
	}
	defer func() { _ = f.Close() }()
	var out blobDigest
	defer func() { s.changed(dir, filepath.Base(path), out.String()) }()
	out, err = copyParked(ctx, f, src, size)
	if err == nil {
		err = commit(f, path, filepath.Join(dir, out.String()))
	}
	if err == nil {
		err = syncDir(dir) // the announcement names the blob only once its name is durable
	}
	if err != nil {
		if rmErr := removeLocked(f, path); rmErr != nil {
			err = errors.Join(err, rmErr)
		}
		return blobDigest{}, err
	}
	s.hold(dir, out)
	return out, nil
}

func copyParked(ctx context.Context, dst *os.File, src io.Reader, size int64) (blobDigest, error) {
	h := sha256.New()
	n, err := io.Copy(io.MultiWriter(cancelWriter{ctx: ctx, dst: dst}, h), io.LimitReader(src, size))
	if err != nil {
		return blobDigest{}, fmt.Errorf("park output: %w", err)
	}
	if n != size {
		return blobDigest{}, errParkSize
	}
	var probe [1]byte
	if m, perr := src.Read(probe[:]); m != 0 || (perr != nil && !errors.Is(perr, io.EOF)) {
		if m != 0 {
			return blobDigest{}, errParkSize
		}
		return blobDigest{}, fmt.Errorf("park output: %w", perr)
	}
	return blobDigest(h.Sum(nil)), nil
}

// parkArtifact is the service's hook for a remote call's large artifact: it parks the descriptor's bytes in the caller's
// store and returns the digest the artifact frame announces. This is how a remote `look --out` over the inline limit (4 MiB)
// reaches disk although the core handed it over in a sealed memory file. The store runs no per-call proof
// (workspace.CheckNamespaces): its bytes are private because every device tree is masked over the private root and held in
// a Landlock domain, which also refuses the way around the mask, /proc/<pid>/root of a process outside the domain.
func (s *blobStore) parkArtifact(ctx context.Context, account string, uid uint32, size int64, src *os.File) (string, error) {
	stop := context.AfterFunc(ctx, func() { _ = src.Close() }) // wakes a read blocked on a pipe
	defer stop()
	d, err := s.park(ctx, account, uid, src, size)
	if err != nil {
		return "", err
	}
	return d.String(), nil
}

// A parked output is held against eviction for as long as the call that announced it runs, and keeps the ordinary pin
// window after the call ends (REVIEW-1666 item 4): the pin is 1 h from the call's end, not 1 h from parking, so an output
// made early in a long call is still there when the client fetches it. The hold lives in memory beside the store; it is
// released by the service when the call ends (releaseParked). A hold nobody released (a bug, never a crash: a restart drops
// all holds and the 1 h pin window still protects what was parked in it) lapses after blobHoldCap.
const blobHoldCap = 24 * time.Hour

type heldKey struct {
	dir string
	d   blobDigest
}

type heldEntry struct {
	since time.Time
	n     int
}

func (s *blobStore) hold(dir string, d blobDigest) {
	s.heldMu.Lock()
	defer s.heldMu.Unlock()
	e := s.held[heldKey{dir, d}]
	s.held[heldKey{dir, d}] = heldEntry{n: e.n + 1, since: s.now()}
}

// holdFor holds a blob of the member's store that a handler announces again.
func (s *blobStore) holdFor(uid uint32, d blobDigest) error {
	dir, err := s.dir(uid)
	if err != nil {
		return err
	}
	s.hold(dir, d)
	return nil
}

// withHeld returns keep plus the digests held in dir, as a new map when it adds any.
func (s *blobStore) withHeld(dir string, now time.Time, keep map[blobDigest]bool) map[blobDigest]bool {
	s.heldMu.Lock()
	defer s.heldMu.Unlock()
	var out map[blobDigest]bool
	for k, e := range s.held {
		if k.dir != dir || now.Sub(e.since) > blobHoldCap {
			continue
		}
		if out == nil {
			out = make(map[blobDigest]bool, len(keep)+1)
			maps.Copy(out, keep)
		}
		out[k.d] = true
	}
	if out == nil {
		return keep
	}
	return out
}

// releaseParked ends the holds a finished call took and starts each blob's pin window from now: the blob's use time is set
// first, so there is no moment when it is neither held nor pinned.
func (s *blobStore) releaseParked(uid uint32, shas []string) {
	dir, err := s.dir(uid)
	if err != nil {
		return
	}
	now := s.now()
	for _, sha := range shas {
		d, perr := parseBlobDigest(sha)
		if perr != nil {
			continue
		}
		_ = os.Chtimes(filepath.Join(dir, d.String()), now, now) // a missing blob is nothing to pin
		s.changed(dir, d.String())
		s.heldMu.Lock()
		k := heldKey{dir, d}
		if e := s.held[k]; e.n > 1 {
			s.held[k] = heldEntry{n: e.n - 1, since: e.since}
		} else {
			delete(s.held, k)
		}
		s.heldMu.Unlock()
	}
}

// adopt makes a finished regular file of the core's own (a recording's archive) the member's committed blob by renaming it
// into the store, so the bytes are neither copied nor charged a second time (REVIEW-1666 item 3): the ledger counts the file
// once, in the store, from the instant of the rename, which runs under the archive mutex so no admission can see both names.
// f is open on path. The digest is read from the file first; a rename that fails (the take and the store on different
// filesystems) leaves the file where it was, still the caller's to copy. It bypasses the store's per-member caps (uidBytes,
// uidEntries): the archive ledger still bounds the total, but a member that stops several large takes within the pin window
// can sit above its blob share until they age, and its next uploads pay for that.
func (s *blobStore) adopt(ctx context.Context, uid uint32, f *os.File, path string, size int64) (blobDigest, error) {
	if size <= 0 || size > blobMaxBytes {
		return blobDigest{}, fmt.Errorf("%w: %d bytes", errBlobTooLarge, size)
	}
	dir, err := s.dir(uid)
	if err != nil {
		return blobDigest{}, err
	}
	h := sha256.New()
	if n, copyErr := io.Copy(cancelWriter{ctx: ctx, dst: h}, io.NewSectionReader(f, 0, size+1)); copyErr != nil || n != size {
		return blobDigest{}, errors.Join(errParkSize, copyErr)
	}
	d := blobDigest(h.Sum(nil))
	b := s.budget
	b.mu.Lock()
	defer b.mu.Unlock()
	if !sameInode(f, path) {
		return blobDigest{}, errBlobRange // the name no longer holds the file that was hashed
	}
	if err = f.Chmod(0o400); err != nil {
		return blobDigest{}, fmt.Errorf("seal blob: %w", err)
	}
	to := filepath.Join(dir, d.String())
	if err = os.Rename(path, to); err != nil {
		_ = f.Chmod(0o600) // still the take's own file
		return blobDigest{}, fmt.Errorf("adopt blob: %w", err)
	}
	now := s.now()
	_ = os.Chtimes(to, now, now)
	s.changed(dir, d.String())
	s.hold(dir, d)
	if err = syncDir(dir); err != nil {
		s.releaseParked(uid, []string{d.String()}) // the name is not durable, so nothing is announced: no hold to keep
		return blobDigest{}, err
	}
	return d, nil
}
