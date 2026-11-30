package main

import (
	"archive/tar"
	"bufio"
	"context"
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"time"

	"golang.org/x/sys/unix"
)

// Bundle dedupe on the member's store (design W2-serve §2 Q4, rev 2.5):
//
//	need MANIFEST      → the manifest's file entries whose blobs the store lacks; the present ones are pinned
//	assemble MANIFEST  → the tar of the tree, built from the store as a new committed blob
//
// An assembly is admitted against the archive ledger at the tar's exact size before a byte is written, and is written
// to <nonce>.<size>.asm under that file's lock, which the ledger charges like a partial upload. Every file is read
// through its sha256 in the one copying pass; a blob that does not match its name is dropped from the store and the
// assembly is refused with no output. The output is committed under its own digest like any upload.
const blobAsmSuffix = ".asm"

func asmName(nonce string, size int64) string {
	return nonce + "." + strconv.FormatInt(size, 10) + blobAsmSuffix
}

// parseAsm reads "<32 hex>.<size>.asm" in its one canonical spelling.
func parseAsm(name string) (int64, bool) {
	stem, ok := strings.CutSuffix(name, blobAsmSuffix)
	nonce, size, ok2 := strings.Cut(stem, ".")
	raw, err := hex.DecodeString(nonce)
	n, err2 := strconv.ParseInt(size, 10, 64)
	if !ok || !ok2 || err != nil || len(raw) != 16 || hex.EncodeToString(raw) != nonce || err2 != nil || n <= 0 ||
		n > blobMaxBytes || strconv.FormatInt(n, 10) != size {
		return 0, false
	}
	return n, true
}

// readManifest opens a committed manifest blob (which pins it), checks its bytes against its name and parses it. A blob
// too large to be a manifest is refused unread: it is some other upload (a tar, an IPA), not a corrupt manifest, so it is
// never dropped. A manifest is dropped only when its whole content fails its sha256.
func (s *blobStore) readManifest(ctx context.Context, uid uint32, d blobDigest) (bundleManifest, error) {
	f, err := s.open(uid, d)
	if err != nil {
		return bundleManifest{}, err
	}
	defer func() { _ = f.Close() }()
	info, err := f.Stat()
	if err != nil {
		return bundleManifest{}, fmt.Errorf("inspect manifest: %w", err)
	}
	if info.Size() > manifestMaxBytes {
		return bundleManifest{}, manifestError("larger than 16 MiB")
	}
	payload, err := io.ReadAll(io.LimitReader(cancelReader{ctx: ctx, r: f}, manifestMaxBytes+1))
	if err != nil {
		return bundleManifest{}, fmt.Errorf("read manifest: %w", err)
	}
	if int64(len(payload)) != info.Size() {
		return bundleManifest{}, fmt.Errorf("%w: the manifest changed while it was read", errBlobStore)
	}
	if blobDigest(sha256.Sum256(payload)) != d {
		mismatch := fmt.Errorf("%w: %s", errBlobMismatch, d)
		if dir, dirErr := s.dir(uid); dirErr == nil && s.dropCorrupt(dir, d, f) {
			return bundleManifest{}, writtenError{mismatch}
		}
		return bundleManifest{}, mismatch
	}
	return parseManifest(ctx, payload)
}

// need answers which file entries (by index in the manifest, first entry per digest) have no committed blob, and pins
// the blobs that are there so an eviction cannot take them before the assembly. A whole partial is settled first (rev
// 2.3), and one under a live upload is missing. Indices keep the answer bounded (50,000 entries fit one exit frame).
func (s *blobStore) need(ctx context.Context, uid uint32, md blobDigest) ([]int, error) {
	m, err := s.readManifest(ctx, uid, md)
	if err != nil {
		return nil, err
	}
	dir, err := s.dir(uid)
	if err != nil {
		return nil, err
	}
	// One listing of the store answers every entry; only a digest with a partial goes through statIn and settle.
	listing, err := os.ReadDir(dir)
	if err != nil {
		return nil, fmt.Errorf("list blob store: %w", err)
	}
	committed, partial := map[blobDigest]bool{}, map[blobDigest]bool{}
	for _, de := range listing {
		if d, perr := parseBlobDigest(de.Name()); perr == nil {
			committed[d] = true
		} else if d, _, isPart := parsePart(de.Name()); isPart {
			partial[d] = true
		}
	}
	missing, pinned := []int{}, []string{}
	seen := map[blobDigest]bool{}
	now := s.now()
	for i, e := range m.entries {
		if e.kind != manifestFile || e.size == 0 || seen[e.digest] {
			continue
		}
		seen[e.digest] = true
		if ctxErr := ctx.Err(); ctxErr != nil {
			return nil, fmt.Errorf("need: %w", ctxErr)
		}
		var st blobState
		var statErr error
		switch {
		case committed[e.digest]:
			st, statErr = statCommitted(dir, e.digest)
		case partial[e.digest]:
			st, statErr = s.statIn(ctx, dir, e.digest)
			if statErr == nil {
				st, statErr = s.settle(ctx, dir, e.digest, st)
			}
		}
		switch {
		case errors.Is(statErr, errBlobBusy):
			missing = append(missing, i) // an upload is writing it
			continue
		case statErr != nil:
			return nil, statErr
		case !st.Committed:
			missing = append(missing, i) // absent, or gone since the listing
			continue
		case st.Size != e.size:
			return nil, manifestError("entry %d: the stored blob of its sha256 has another size", i)
		}
		_ = os.Chtimes(filepath.Join(dir, e.digest.String()), now, now) // pin; a failure only ages the blob
		pinned = append(pinned, e.digest.String())
	}
	if len(pinned) > 0 {
		s.changed(dir, pinned...)
	}
	return missing, nil
}

// statCommitted reads a committed blob's state from its name alone; a name gone since the listing is absent.
func statCommitted(dir string, d blobDigest) (blobState, error) {
	info, err := os.Lstat(filepath.Join(dir, d.String()))
	switch {
	case errors.Is(err, fs.ErrNotExist):
		return blobState{}, nil
	case err != nil:
		return blobState{}, fmt.Errorf("inspect blob: %w", err)
	case !info.Mode().IsRegular():
		return blobState{}, errBlobStore
	}
	return blobState{Offset: info.Size(), Size: info.Size(), Committed: true}, nil
}

// assemble builds the manifest's tar from the member's store and commits it as a blob of its own.
func (s *blobStore) assemble(ctx context.Context, account string, uid uint32, md blobDigest) (blobDigest, int64, error) {
	m, err := s.readManifest(ctx, uid, md)
	if err != nil {
		return blobDigest{}, 0, err
	}
	dir, err := s.dir(uid)
	if err != nil {
		return blobDigest{}, 0, err
	}
	if out, ok := s.reuseAssembly(dir, uid, md, m.tarSize); ok {
		return out, m.tarSize, nil
	}
	inputs := inputDigests(m)
	s.pinInputs(dir, inputs)
	f, path, err := s.admitAssembly(ctx, account, uid, dir, m.tarSize, inputs)
	if err != nil {
		return blobDigest{}, 0, err
	}
	defer func() { _ = f.Close() }()
	var out blobDigest
	defer func() { s.changed(dir, filepath.Base(path), out.String()) }()
	out, err = s.writeTar(ctx, uid, dir, f, m)
	if err == nil {
		err = commit(f, path, filepath.Join(dir, out.String()))
	}
	if err == nil {
		err = syncDir(dir) // the client is told "committed" only once the output's name is durable
	}
	if err != nil {
		if rmErr := removeLocked(f, path); rmErr != nil {
			err = errors.Join(err, rmErr)
		}
		return blobDigest{}, 0, err
	}
	s.recordAssembly(uid, md, out)
	return out, m.tarSize, nil
}

// maxAssembled bounds the remembered manifest -> output pairs; past it the memory starts over.
const maxAssembled = 4096

// reuseAssembly returns the manifest's earlier output while it is still committed at the manifest's size, and pins it.
// The tar is a pure function of the manifest, so a repeated assemble rewrites nothing (REVIEW-1552-r1 L2).
func (s *blobStore) reuseAssembly(dir string, uid uint32, md blobDigest, size int64) (blobDigest, bool) {
	s.mu.Lock()
	out, ok := s.assembled[assembledKey{uid: uid, manifest: md}]
	s.mu.Unlock()
	if !ok {
		return blobDigest{}, false
	}
	st, err := statCommitted(dir, out)
	if err != nil || !st.Committed || st.Size != size {
		return blobDigest{}, false
	}
	// The name may be a later put's (an evicted output uploaded again), which syncs only the file: sync the directory
	// before answering "committed", as the assembly that made it did (REVIEW-1571-r1 Q1 nit).
	if syncDir(dir) != nil {
		return blobDigest{}, false
	}
	now := s.now()
	_ = os.Chtimes(filepath.Join(dir, out.String()), now, now) // the client uses it now: pin it
	s.changed(dir, out.String())
	return out, true
}

func (s *blobStore) recordAssembly(uid uint32, md, out blobDigest) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.assembled == nil || len(s.assembled) >= maxAssembled {
		s.assembled = map[assembledKey]blobDigest{}
	}
	s.assembled[assembledKey{uid: uid, manifest: md}] = out
}

// inputDigests is the set of distinct blobs a manifest reads.
func inputDigests(m bundleManifest) map[blobDigest]bool {
	set := map[blobDigest]bool{}
	for _, e := range m.entries {
		if e.kind == manifestFile && e.size > 0 {
			set[e.digest] = true
		}
	}
	return set
}

// touchBlob marks a blob as just used (tests replace it to show what the keep-set alone protects).
var touchBlob = func(path string, t time.Time) error { return os.Chtimes(path, t, t) }

// pinInputs marks the manifest's present inputs as just used, once each, outside the box-wide admission mutex
// (REVIEW-1552-r3 B4): one listing of the member's store (at most blobUIDEntries names) bounds the work by the store, not
// by the manifest, and absent inputs cost nothing. The assembly's own admission also keeps its inputs from eviction.
func (s *blobStore) pinInputs(dir string, inputs map[blobDigest]bool) {
	listing, err := os.ReadDir(dir)
	if err != nil {
		return // pins only refresh recency; the admission's keep-set still protects the inputs
	}
	now := s.now()
	var pinned []string
	for _, de := range listing {
		if d, perr := parseBlobDigest(de.Name()); perr == nil && inputs[d] {
			_ = touchBlob(filepath.Join(dir, de.Name()), now) // a failure only ages the blob
			pinned = append(pinned, de.Name())
		}
	}
	if len(pinned) > 0 {
		s.changed(dir, pinned...)
	}
}

// admitAssembly charges the output's exact size to the ledger and creates its file, locked, in one step. The create and
// the flock happen under the ledger cache's mutex too: every scan that can reap an .asm (the cache's whole-store walk,
// reached from stat, put and need without the ledger's mutex) holds that one, so no scan sees the file unlocked
// (REVIEW-1571-r1 B1). Lock order: the ledger's mutex, then the cache's.
func (s *blobStore) admitAssembly(ctx context.Context, account string, uid uint32, dir string, size int64,
	inputs map[blobDigest]bool,
) (*os.File, string, error) {
	b := s.budget
	b.mu.Lock()
	defer b.mu.Unlock()
	_, block, err := b.volume(s.state)
	if err != nil {
		return nil, "", err
	}
	if evictErr := s.evict(ctx, dir, bytesOf(size), inputs); evictErr != nil { // never this assembly's own inputs
		return nil, "", evictErr
	}
	if spaceErr := b.checkSpace(ctx, s.state, account, uid, block, archiveUsage{bytes: bytesOf(size) + block, inodes: 1}, false); spaceErr != nil {
		return nil, "", spaceErr
	}
	var nonce [16]byte
	if _, randErr := rand.Read(nonce[:]); randErr != nil {
		return nil, "", fmt.Errorf("name assembly: %w", randErr)
	}
	path := filepath.Join(dir, asmName(hex.EncodeToString(nonce[:]), size))
	f, err := createLocked(b.blobLedger(), path)
	if err != nil {
		return nil, "", err
	}
	s.changed(dir, filepath.Base(path))
	return f, path, nil
}

// afterAssemblyCreateHook runs between an assembly file's create and its flock (tests race a rescan there).
var afterAssemblyCreateHook func(path string)

// createLocked creates path exclusively and flocks it while holding the cache's mutex, so no store walk sees it unlocked.
func createLocked(l *blobLedgerCache, path string) (*os.File, error) {
	l.mu.Lock()
	defer l.mu.Unlock()
	f, err := os.OpenFile(path, os.O_RDWR|os.O_CREATE|os.O_EXCL|syscall.O_NOFOLLOW, 0o600) //nolint:gosec // core-owned store
	if err != nil {
		return nil, fmt.Errorf("create assembly: %w", err)
	}
	if afterAssemblyCreateHook != nil {
		afterAssemblyCreateHook(path)
	}
	if lockErr := unix.Flock(int(f.Fd()), unix.LOCK_EX|unix.LOCK_NB); lockErr != nil { //nolint:gosec // G115: a descriptor
		_ = os.Remove(path)
		_ = f.Close()
		return nil, fmt.Errorf("lock assembly: %w", lockErr)
	}
	return f, nil
}

// writeTar writes the manifest's tar into f in one pass, checking each file against its sha256, and returns the tar's
// digest. The tar is exactly the manifest's size.
func (s *blobStore) writeTar(ctx context.Context, uid uint32, dir string, f *os.File, m bundleManifest) (blobDigest, error) {
	h := sha256.New()
	var n countWriter
	buf := bufio.NewWriterSize(io.MultiWriter(cancelWriter{ctx: ctx, dst: f}, h, &n), 1<<20)
	tw := tar.NewWriter(buf)
	for i := range m.entries {
		e := &m.entries[i]
		if err := tw.WriteHeader(tarHeader(e)); err != nil {
			return blobDigest{}, fmt.Errorf("write assembly: %w", err)
		}
		if e.kind == manifestFile && e.size > 0 {
			if err := s.copyBlob(ctx, uid, dir, tw, e); err != nil {
				return blobDigest{}, err
			}
		}
	}
	if err := errors.Join(tw.Close(), buf.Flush()); err != nil {
		return blobDigest{}, fmt.Errorf("write assembly: %w", err)
	}
	if n.n != m.tarSize {
		return blobDigest{}, errAssembleSize
	}
	return blobDigest(h.Sum(nil)), nil // commit syncs it
}

// copyBlob copies one committed blob into the tar through its sha256. A blob whose bytes do not match its name is
// dropped from the store (the client's next need reports it missing) and the assembly fails.
func (s *blobStore) copyBlob(ctx context.Context, uid uint32, dir string, w io.Writer, e *manifestEntry) error {
	src, err := s.open(uid, e.digest)
	if errors.Is(err, errBlobMissing) {
		return fmt.Errorf("%w: %s", errBlobMissing, e.digest)
	}
	if err != nil {
		return err
	}
	defer func() { _ = src.Close() }()
	if afterBlobOpenHook != nil {
		afterBlobOpenHook(src.Name())
	}
	info, err := src.Stat()
	if err != nil {
		return fmt.Errorf("inspect blob: %w", err)
	}
	if info.Size() != e.size {
		verifyErr := verify(ctx, src, e.digest)
		switch {
		case verifyErr == nil:
			return manifestError("%q: the stored blob of its sha256 has another size", e.path)
		case !errors.Is(verifyErr, errBlobMismatch):
			return verifyErr // cancelled or unreadable: the blob is not known to be corrupt
		}
		return s.corrupt(dir, e.digest, src)
	}
	h := sha256.New()
	copied, err := io.Copy(w, io.TeeReader(io.NewSectionReader(cancelReaderAt{ctx: ctx, r: src}, 0, e.size), h))
	if err != nil {
		return fmt.Errorf("copy blob into assembly: %w", err)
	}
	if copied != e.size || blobDigest(h.Sum(nil)) != e.digest {
		return s.corrupt(dir, e.digest, src)
	}
	return nil
}

// afterBlobOpenHook runs after an assembly opens an input blob (tests change the blob there).
var afterBlobOpenHook func(path string)

// corrupt drops a blob that failed its sha256 and returns the mismatch refusal; its effect is unknown when the store
// changed.
func (s *blobStore) corrupt(dir string, d blobDigest, f *os.File) error {
	mismatch := fmt.Errorf("%w: %s", errBlobMismatch, d)
	if s.dropCorrupt(dir, d, f) {
		return writtenError{mismatch}
	}
	return mismatch
}

// dropCorrupt removes a committed blob that failed its sha256, if its name still holds the inode that failed, and
// reports whether it did.
func (s *blobStore) dropCorrupt(dir string, d blobDigest, f *os.File) bool {
	path := filepath.Join(dir, d.String())
	if !sameInode(f, path) {
		return false
	}
	if err := os.Remove(path); err != nil && !errors.Is(err, fs.ErrNotExist) {
		return false
	}
	s.changed(dir, d.String())
	return true
}

// cancelReaderAt stops a positioned read when ctx ends.
type cancelReaderAt struct {
	ctx context.Context
	r   io.ReaderAt
}

func (c cancelReaderAt) ReadAt(p []byte, off int64) (int, error) {
	if err := c.ctx.Err(); err != nil {
		return 0, fmt.Errorf("read blob: %w", err)
	}
	return c.r.ReadAt(p, off) //nolint:wrapcheck // the file's own errors
}
