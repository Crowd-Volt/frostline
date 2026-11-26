package main

import (
	"context"
	"crypto/sha256"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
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
// store and returns the digest the artifact frame announces.
func (s *blobStore) parkArtifact(ctx context.Context, account string, uid uint32, size int64, src *os.File) (string, error) {
	stop := context.AfterFunc(ctx, func() { _ = src.Close() }) // wakes a read blocked on a pipe
	defer stop()
	d, err := s.park(ctx, account, uid, src, size)
	if err != nil {
		return "", err
	}
	return d.String(), nil
}
