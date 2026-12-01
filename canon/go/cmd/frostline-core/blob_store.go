package main

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"frostline/adapters/workspace"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"

	"golang.org/x/sys/unix"
)

// The member blob store (design W2-serve §2 rev 2.1–2.4, ruling 23). Remote uploads land here, in the core's private I/O
// root, never in serve's home. Its bytes are part of the one archive ledger: checkSpace counts every member's committed
// blobs and partial uploads, so HTTP uploads and resident ingestion (add, push-file, recordings) cannot together cross the
// floor, the box limit or a member's archive share.
//
// Layout: $STATE/core-io/blob-<uid>/ (0700, the service account), holding
//   - <sha256>             a committed blob, 0400, its content verified;
//   - <sha256>.<size>.part a partial upload of a declared total; its length is the durable offset;
//   - <nonce>.<size>.asm   a bundle assembly in progress (blob_assemble.go), held under its lock.
//
// The directory is the ledger: a partial or an assembly is charged at its declared total from admission until it commits
// or is reaped, across core restarts and serve crashes. Committed blobs are charged at their size.
//
// Bounds (rev 2.4): one blob is at most blobMaxBytes, the core's archive cap, so every accepted blob is usable. A member's
// store keeps at most blobUIDBytes of unpinned blobs: a blob uploaded or used within blobPinTTL is pinned (a call's
// inputs stay from their upload until the core holds their descriptors), and pinned bytes are bounded only by the archive
// share checkSpace enforces. A member holds at most blobUIDEntries entries.
//
// Every change to what a name holds (append, unlink, rename) is made under the flock of the inode that is verified to be
// at that name, after the lock is taken and again just before the change. Recovery (settle, replace, reap) opens a
// partial read-only, so it also handles a partial sealed 0400 by a crash between the commit's chmod and its rename.
const (
	blobUIDBytes   = 4 << 30 // unpinned bytes one member's store keeps
	blobMaxBytes   = 4 << 30 // one blob: maxArchiveBytes (S2 MaxBlob)
	blobUIDEntries = 10_000  // entries one member's store holds
	blobPutBytes   = 8 << 20 // one put call (S2 MaxBlobRequest)
	blobPartialTTL = time.Hour
	blobPinTTL     = time.Hour
	blobStall      = 30 * time.Second // longest a put's input may go without a byte (S2 Limits.Body)
	// blobRescanEvery bounds the ledger cache's age: each member store is walked whole at least this often.
	blobRescanEvery = 10 * time.Minute
	blobDirPrefix   = "blob-"
	blobPartSuffix  = ".part"
)

// The blob refusals. Serve maps each data.blob kind to an HTTP refusal (api/https BlobRefusalKind).
var (
	errBlobMissing  = errors.New("blob is not committed")
	errBlobMismatch = errors.New("blob does not match its sha256")
	errBlobRange    = errors.New("upload range does not continue the blob")
	errBlobBusy     = errors.New("another upload of this blob is in progress")
	errBlobInput    = errors.New("invalid blob request")
	errBlobTooLarge = errors.New("a blob is at most 4 GiB")
	errBlobStall    = errors.New("the upload stalled: no byte arrived within 30 s")
	errBlobStore    = errors.New("the blob store is not private to the service account")
)

// writtenError marks a refusal returned after the request changed the store (bytes made durable, or a corrupt blob
// dropped): its effect is not none.
type writtenError struct{ error }

func (w writtenError) Unwrap() error { return w.error }

type blobDigest [sha256.Size]byte

func parseBlobDigest(s string) (blobDigest, error) {
	var d blobDigest
	if len(s) != 2*len(d) || strings.ToLower(s) != s {
		return d, errBlobInput
	}
	if _, err := hex.Decode(d[:], []byte(s)); err != nil {
		return d, errBlobInput
	}
	return d, nil
}

func (d blobDigest) String() string { return hex.EncodeToString(d[:]) }

// blobState is what the store holds of one blob, the wire's absent, partial or committed.
type blobState struct {
	Offset    int64 `json:"offset"`
	Size      int64 `json:"size"`
	Committed bool  `json:"-"`
}

func (s blobState) state() string {
	switch {
	case s.Committed:
		return "committed"
	case s.Size > 0 || s.Offset > 0:
		return "partial"
	}
	return "absent"
}

// blobStore serves one box's member stores. Admission of a new partial runs under the archive ledger's mutex.
type blobStore struct {
	budget     *archiveBudget
	now        func() time.Time
	assembled  map[assembledKey]blobDigest
	held       map[heldKey]heldEntry
	state      string
	uidBytes   uint64
	uidEntries int
	stall      time.Duration
	mu         sync.Mutex
	heldMu     sync.Mutex
}

type assembledKey struct {
	manifest blobDigest
	uid      uint32
}

func newBlobStore(state string, budget *archiveBudget) *blobStore {
	return &blobStore{state: state, budget: budget, now: time.Now, uidBytes: blobUIDBytes, uidEntries: blobUIDEntries,
		held:  make(map[heldKey]heldEntry),
		stall: blobStall}
}

// dir returns the member's store, creating it private on first use.
func (s *blobStore) dir(uid uint32) (string, error) {
	root, err := (&workspace.Space{State: s.state}).Root()
	if err != nil {
		return "", err
	}
	dir := filepath.Join(root, blobDirPrefix+strconv.FormatUint(uint64(uid), 10))
	if mkErr := os.Mkdir(dir, 0o700); mkErr != nil && !errors.Is(mkErr, fs.ErrExist) {
		return "", fmt.Errorf("create blob store: %w", mkErr)
	}
	info, err := os.Lstat(dir)
	if err != nil {
		return "", fmt.Errorf("inspect blob store: %w", err)
	}
	if !privateTakeMode(info, os.ModeDir|0o700) {
		return "", errBlobStore
	}
	return dir, nil
}

// changed tells the ledger which entries of the member's store changed, so its next admission re-examines just those.
// A change that names no entry makes the next admission rescan the whole store.
func (s *blobStore) changed(dir string, names ...string) {
	s.budget.blobLedger().dirty(filepath.Base(dir), names...)
}

func partName(d blobDigest, size int64) string {
	return d.String() + "." + strconv.FormatInt(size, 10) + blobPartSuffix
}

// parsePart reads "<sha>.<size>.part" in its one canonical spelling.
func parsePart(name string) (blobDigest, int64, bool) {
	stem, ok := strings.CutSuffix(name, blobPartSuffix)
	sum, size, ok2 := strings.Cut(stem, ".")
	d, err := parseBlobDigest(sum)
	n, err2 := strconv.ParseInt(size, 10, 64)
	if !ok || !ok2 || err != nil || err2 != nil || n <= 0 || n > blobMaxBytes || strconv.FormatInt(n, 10) != size {
		return blobDigest{}, 0, false
	}
	return d, n, true
}

// sameInode reports whether f is still the file at path: the check every change makes under f's lock.
func sameInode(f *os.File, path string) bool {
	held, err := f.Stat()
	if err != nil {
		return false
	}
	now, err := os.Lstat(path)
	if err != nil {
		return false
	}
	a, ok := held.Sys().(*syscall.Stat_t)
	b, ok2 := now.Sys().(*syscall.Stat_t)
	return ok && ok2 && a.Dev == b.Dev && a.Ino == b.Ino
}

// afterOpenHook runs between lockAt's open and its lock (tests replace the file there to race it).
var afterOpenHook func(path string)

// lockAt opens path (read-only when sealed may be true, else read-write), takes its lock without waiting and verifies the
// locked inode is the one at path. A held lock is errBlobBusy; a vanished or replaced file is fs.ErrNotExist.
func lockAt(path string, flag int) (*os.File, error) {
	f, err := os.OpenFile(path, flag|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0) //nolint:gosec // core-owned store
	if err != nil {
		return nil, err //nolint:wrapcheck // callers test fs.ErrNotExist and wrap
	}
	if afterOpenHook != nil {
		afterOpenHook(path)
	}
	if lockErr := unix.Flock(int(f.Fd()), unix.LOCK_EX|unix.LOCK_NB); lockErr != nil { //nolint:gosec // G115: a descriptor
		_ = f.Close()
		return nil, errBlobBusy
	}
	if !sameInode(f, path) {
		_ = f.Close()
		return nil, fs.ErrNotExist // unlinked or replaced between the open and the lock
	}
	return f, nil
}

// stat reports a blob of the member's store. It never reports a whole blob as partial (design rev 2.3): see settle.
func (s *blobStore) stat(ctx context.Context, uid uint32, d blobDigest) (blobState, error) {
	dir, err := s.dir(uid)
	if err != nil {
		return blobState{}, err
	}
	st, err := s.statIn(ctx, dir, d)
	if err == nil {
		st, err = s.settle(ctx, dir, d, st)
	}
	if err == nil && st.Committed {
		now := s.now()
		_ = os.Chtimes(filepath.Join(dir, d.String()), now, now) // a client that skips the upload uses it now: pin it
		s.changed(dir, d.String())
	}
	return st, err
}

// settle finishes a partial whose bytes are all there: a crash between the last byte and the commit leaves one, possibly
// already sealed 0400. It is verified and committed, or dropped if it does not match, so the resume protocol never sees a
// whole uncommitted blob. A partial under a live writer's lock is that writer's to finish.
func (s *blobStore) settle(ctx context.Context, dir string, d blobDigest, st blobState) (blobState, error) {
	if st.Committed || st.Size == 0 || st.Offset != st.Size {
		return st, nil
	}
	path := filepath.Join(dir, partName(d, st.Size))
	f, err := lockAt(path, os.O_RDONLY)
	if errors.Is(err, fs.ErrNotExist) {
		return s.statIn(ctx, dir, d) // committed, reaped or replaced meanwhile
	}
	if err != nil {
		return blobState{}, err
	}
	defer func() { _ = f.Close() }()
	if info, statErr := f.Stat(); statErr != nil || info.Size() != st.Size {
		return s.statIn(ctx, dir, d)
	}
	if verifyErr := verify(ctx, f, d); verifyErr != nil {
		if !errors.Is(verifyErr, errBlobMismatch) {
			return blobState{}, verifyErr // cancelled or unreadable: the partial stays for the next settle
		}
		if rmErr := removeLocked(f, path); rmErr != nil {
			return blobState{}, rmErr
		}
		s.changed(dir, filepath.Base(path))
		return blobState{}, nil
	}
	if commitErr := commit(f, path, filepath.Join(dir, d.String())); commitErr != nil {
		return blobState{}, commitErr
	}
	s.changed(dir, filepath.Base(path), d.String())
	return blobState{Offset: st.Size, Size: st.Size, Committed: true}, nil
}

// statIn reads d's state: its committed blob, or its partial upload (found through the ledger's cache) and how much of
// it is written.
func (s *blobStore) statIn(ctx context.Context, dir string, d blobDigest) (blobState, error) {
	if info, err := os.Lstat(filepath.Join(dir, d.String())); err == nil {
		if !info.Mode().IsRegular() {
			return blobState{}, errBlobStore
		}
		return blobState{Offset: info.Size(), Size: info.Size(), Committed: true}, nil
	} else if !errors.Is(err, fs.ErrNotExist) {
		return blobState{}, fmt.Errorf("inspect blob: %w", err)
	}
	part, size, err := s.budget.blobLedger().findPart(ctx, dir, d, s.now())
	if err != nil || part == "" {
		return blobState{}, err
	}
	info, err := os.Lstat(part)
	if err != nil {
		if errors.Is(err, fs.ErrNotExist) {
			return blobState{}, nil // committed or reaped meanwhile
		}
		return blobState{}, fmt.Errorf("inspect partial blob: %w", err)
	}
	if !info.Mode().IsRegular() || info.Size() > size {
		return blobState{}, errBlobStore
	}
	return blobState{Offset: info.Size(), Size: size}, nil
}

// put appends body at offset of a blob of the given total size. A new partial is admitted against the archive ledger first,
// a write at offset 0 with a different total replaces a stale partial, and the last byte verifies and commits. The state
// returned is durable (fsynced). A failed put may leave a durable prefix; the caller re-reads the state.
func (s *blobStore) put(ctx context.Context, account string, uid uint32, d blobDigest, size, offset int64, body io.Reader) (blobState, error) {
	switch {
	case size > blobMaxBytes:
		return blobState{}, errBlobTooLarge
	case size < 0 || offset < 0 || offset > size || body == nil:
		return blobState{}, errBlobInput
	}
	dir, err := s.dir(uid)
	if err != nil {
		return blobState{}, err
	}
	cur, err := s.statIn(ctx, dir, d)
	if err == nil {
		cur, err = s.settle(ctx, dir, d, cur)
	}
	if err != nil {
		return blobState{}, err
	}
	if cur.Committed {
		return cur, errBlobRange
	}
	if size == 0 {
		return s.commitEmpty(dir, d, body)
	}
	if cur.Size != size {
		// No partial, or a stale one with another total: only a write from the start may (re)create it.
		if offset != 0 {
			return cur, errBlobRange
		}
		if err := s.admit(ctx, account, uid, dir, d, size); err != nil {
			return blobState{}, err
		}
	}
	return s.append(ctx, dir, d, size, offset, body)
}

// admit charges a new partial to the ledger and creates it. It replaces a stale partial of d and evicts the member's least
// recently used unpinned blobs to keep the store within its share and its entry cap. The new, empty partial is not synced:
// a crash that loses it loses nothing a client was told is durable, and the request's own write syncs what it acknowledges.
func (s *blobStore) admit(ctx context.Context, account string, uid uint32, dir string, d blobDigest, size int64) error {
	b := s.budget
	b.mu.Lock()
	defer b.mu.Unlock()
	if old, _, err := b.blobs.findPart(ctx, dir, d, s.now()); err != nil {
		return err
	} else if old != "" {
		if err := removeUnlocked(old); err != nil {
			return err
		}
		s.changed(dir, filepath.Base(old))
	}
	_, block, err := b.volume(s.state)
	if err != nil {
		return err
	}
	if evictErr := s.evict(ctx, dir, bytesOf(size), nil); evictErr != nil {
		return evictErr
	}
	if spaceErr := b.checkSpace(ctx, s.state, account, uid, block, archiveUsage{bytes: bytesOf(size) + block, inodes: 1}, false); spaceErr != nil {
		return spaceErr
	}
	name := partName(d, size)
	f, err := os.OpenFile(filepath.Join(dir, name), os.O_WRONLY|os.O_CREATE|os.O_EXCL|syscall.O_NOFOLLOW, 0o600) //nolint:gosec // core-owned store
	if errors.Is(err, fs.ErrExist) {
		s.changed(dir, name) // a partial the cache had not seen yet: the client re-reads the state and resumes it
		return errBlobRange
	}
	if err != nil {
		return fmt.Errorf("create partial blob: %w", err)
	}
	s.changed(dir, name)
	if err := f.Close(); err != nil {
		return fmt.Errorf("create partial blob: %w", err)
	}
	return nil
}

// removeUnlocked removes a partial nobody is writing; a partial under an upload's lock is busy. It opens read-only, so a
// partial sealed by a crashed commit is removable too.
func removeUnlocked(path string) error {
	f, err := lockAt(path, os.O_RDONLY)
	if errors.Is(err, fs.ErrNotExist) {
		return nil
	}
	if err != nil {
		if errors.Is(err, errBlobBusy) {
			return errBlobBusy
		}
		return fmt.Errorf("open partial blob: %w", err)
	}
	defer func() { _ = f.Close() }()
	return removeLocked(f, path)
}

// removeLocked unlinks path if it still holds f's inode; the caller holds f's lock.
func removeLocked(f *os.File, path string) error {
	if !sameInode(f, path) {
		return nil // replaced meanwhile: the new file is not ours to remove
	}
	if err := os.Remove(path); err != nil && !errors.Is(err, fs.ErrNotExist) {
		return fmt.Errorf("remove partial blob: %w", err)
	}
	return nil
}

// append writes one request under the partial's lock and commits on the last byte. A request that completes the blob is
// verified, then sealed, synced once and renamed: one sync. A request that leaves the blob partial syncs what it
// acknowledges, and on its first write also the directory entry that names it, so a large upload resumes after a crash.
func (s *blobStore) append(ctx context.Context, dir string, d blobDigest, size, offset int64, body io.Reader) (blobState, error) {
	path := filepath.Join(dir, partName(d, size))
	f, err := lockAt(path, os.O_RDWR)
	switch {
	case errors.Is(err, fs.ErrNotExist), errors.Is(err, fs.ErrPermission):
		return blobState{}, errBlobRange // reaped, replaced, committed or sealed meanwhile: re-read the state
	case err != nil:
		return blobState{}, err
	}
	defer func() { _ = f.Close() }()
	defer s.changed(dir, filepath.Base(path), d.String())
	info, err := f.Stat()
	if err != nil {
		return blobState{}, fmt.Errorf("inspect partial blob: %w", err)
	}
	if info.Size() != offset {
		return blobState{Offset: info.Size(), Size: size}, errBlobRange
	}
	want := min(size-offset, blobPutBytes)
	n, err := io.Copy(io.NewOffsetWriter(f, offset), io.LimitReader(cancelReader{ctx: ctx, r: body}, want))
	st := blobState{Offset: offset + n, Size: size}
	extra := 0
	if err == nil {
		extra, _ = body.Read(make([]byte, 1))
	}
	if err != nil || extra != 0 || st.Offset < size {
		// The blob stays partial: make the written prefix durable before it is reported.
		syncErr := syncFile(f)
		if syncErr == nil && offset == 0 && n > 0 {
			syncErr = syncDir(dir)
		}
		if err == nil && syncErr != nil {
			err = fmt.Errorf("sync partial blob: %w", syncErr)
		}
	}
	if err != nil {
		if n > 0 {
			return st, writtenError{fmt.Errorf("write partial blob: %w", err)}
		}
		return st, fmt.Errorf("write partial blob: %w", err)
	}
	if extra != 0 {
		return st, writtenError{errBlobInput} // more than this request may carry; its prefix is durable
	}
	if st.Offset < size {
		return st, nil
	}
	if err := verify(ctx, f, d); err != nil {
		if !errors.Is(err, errBlobMismatch) {
			// Cancelled or unreadable: the whole partial stays, and settle finishes it. It is not synced; after a crash
			// settle finds it short or mismatched and drops it, and the client resumes from the state it reads.
			return st, writtenError{err}
		}
		if rmErr := removeLocked(f, path); rmErr != nil {
			return blobState{}, rmErr
		}
		return blobState{}, err
	}
	if err := commit(f, path, filepath.Join(dir, d.String())); err != nil {
		return blobState{}, err
	}
	return blobState{Offset: size, Size: size, Committed: true}, nil
}

func (s *blobStore) commitEmpty(dir string, d blobDigest, body io.Reader) (blobState, error) {
	if extra, _ := body.Read(make([]byte, 1)); extra != 0 {
		return blobState{}, errBlobInput
	}
	if d != sha256.Sum256(nil) {
		return blobState{}, errBlobMismatch
	}
	f, err := os.CreateTemp(dir, ".empty-*") // never a blob or partial name; one per caller, so concurrent puts both commit
	if err != nil {
		return blobState{}, fmt.Errorf("create empty blob: %w", err)
	}
	tmp := f.Name()
	defer func() {
		_ = f.Close()
		_ = os.Remove(tmp) // gone after a commit; left only by a failed one
	}()
	if err := commit(f, tmp, filepath.Join(dir, d.String())); err != nil {
		return blobState{}, err
	}
	s.changed(dir, d.String())
	return blobState{Committed: true}, nil
}

func verify(ctx context.Context, f *os.File, d blobDigest) error {
	h := sha256.New()
	if _, err := io.Copy(h, cancelReader{ctx: ctx, r: io.NewSectionReader(f, 0, 1<<62)}); err != nil {
		return fmt.Errorf("hash blob: %w", err)
	}
	if blobDigest(h.Sum(nil)) != d {
		return errBlobMismatch
	}
	return nil
}

// commit seals the verified file read-only, syncs it once and renames it to its digest, if from still holds f's inode
// (the caller holds f's lock). The directory is not synced (root's ruling A on S1c): the bytes are durable before the
// name, so a crash can only lose the rename or the name. A lost rename leaves a sealed whole partial, which settle
// verifies and commits; a lost name leaves the blob absent, and need asks for it again. Neither yields wrong bytes. An
// assembly syncs the directory itself before it answers. Any racing commit of the same digest wrote the same bytes, so
// the last rename wins harmlessly.
func commit(f *os.File, from, to string) error {
	if err := f.Chmod(0o400); err != nil {
		return fmt.Errorf("seal blob: %w", err)
	}
	if err := syncFile(f); err != nil {
		return fmt.Errorf("sync blob: %w", err)
	}
	if !sameInode(f, from) {
		return errBlobRange // the name no longer holds the verified file: nothing to commit
	}
	if err := os.Rename(from, to); err != nil {
		return fmt.Errorf("commit blob: %w", err)
	}
	return nil
}

// syncHook sees every sync the store makes (tests count them).
var syncHook func(path string)

func syncFile(f *os.File) error {
	if syncHook != nil {
		syncHook(f.Name())
	}
	return f.Sync() //nolint:wrapcheck // callers wrap
}

func syncDir(dir string) error {
	f, err := os.Open(dir) //nolint:gosec // core-owned store
	if err != nil {
		return fmt.Errorf("sync blob store: %w", err)
	}
	return errors.Join(syncFile(f), f.Close())
}

// open returns a committed blob read-only and marks it recently used (which pins it).
func (s *blobStore) open(uid uint32, d blobDigest) (*os.File, error) {
	dir, err := s.dir(uid)
	if err != nil {
		return nil, err
	}
	path := filepath.Join(dir, d.String())
	f, err := os.OpenFile(path, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0) //nolint:gosec // core-owned store
	if errors.Is(err, fs.ErrNotExist) {
		return nil, errBlobMissing
	}
	if err != nil {
		return nil, fmt.Errorf("open blob: %w", err)
	}
	info, err := f.Stat()
	if err != nil || !info.Mode().IsRegular() || !privateTakeMode(info, 0o400) {
		_ = f.Close()
		return nil, errBlobStore
	}
	now := s.now()
	_ = os.Chtimes(path, now, now) // recency and pin for eviction; a failure only ages the blob
	s.changed(dir, d.String())
	return f, nil
}

// evict removes the member's least recently used unpinned blobs until its unpinned bytes plus incoming fit its share and
// one more entry fits its cap. It plans from the ledger's per-entry cache (no directory walk) and re-checks each candidate
// on disk before removing it: a blob pinned or replaced since the cache saw it is kept. Pinned blobs are never evicted;
// when they alone exceed the share the upload is still admitted, charged to the archive share by checkSpace. Too many
// entries even after eviction is a space refusal. Open descriptors keep an evicted blob readable for a call already
// holding it. The caller holds the archive ledger's mutex.
func (s *blobStore) evict(ctx context.Context, dir string, incoming uint64, keep map[blobDigest]bool) error {
	now := s.now()
	keep = s.withHeld(dir, now, keep) // a parked output of a call still running is never a candidate
	plan, err := s.budget.blobLedger().evictPlan(ctx, dir, now, incoming, s.uidBytes, s.uidEntries, keep)
	if err != nil {
		return err
	}
	used, count := plan.used, plan.count
	for _, c := range plan.candidates {
		if used <= s.uidBytes && count <= s.uidEntries {
			break
		}
		path := filepath.Join(dir, c.name)
		info, statErr := os.Lstat(path)
		switch {
		case errors.Is(statErr, fs.ErrNotExist):
			used, count = used-bytesOf(c.size), count-1 // gone meanwhile
			continue
		case statErr != nil, !info.Mode().IsRegular(), inode(info) != c.ino, now.Sub(info.ModTime()) <= blobPinTTL:
			continue // replaced or pinned since the cache saw it: not ours to evict
		}
		if rmErr := os.Remove(path); rmErr != nil && !errors.Is(rmErr, fs.ErrNotExist) {
			return fmt.Errorf("evict blob: %w", rmErr)
		}
		used, count = used-bytesOf(c.size), count-1
		s.changed(dir, c.name)
	}
	if count > s.uidEntries {
		return errArchiveSpace
	}
	return nil
}

func inode(info fs.FileInfo) uint64 {
	if st, ok := info.Sys().(*syscall.Stat_t); ok {
		return st.Ino
	}
	return 0
}

// blobCharges is what every member's store adds to the ledger.
type blobCharges struct {
	owner    archiveUsage // the caller's committed blobs and partial totals
	complete archiveUsage // every member's committed blobs and the written part of partials
	active   archiveUsage // every member's partials: bytes still to arrive
}

const (
	entryBlob = iota + 1 // a committed blob
	entryPart            // a partial upload
	entryAsm             // an assembly in progress
)

// cachedEntry is what the ledger knows of one store entry, as its last lstat saw it.
type cachedEntry struct {
	mtime    time.Time
	ino      uint64
	size     int64 // bytes on disk
	declared int64 // a partial's or an assembly's total
	kind     int
}

// memberBlobs is one member store's cache: an entry per file, the partial of each digest, the names changed since they
// were examined, and the charges summed at block.
type memberBlobs struct {
	files    map[string]cachedEntry
	parts    map[blobDigest]string // the partial upload of each digest that has one
	stale    map[string]struct{}
	scanned  time.Time // the last whole-store walk
	owner    archiveUsage
	complete archiveUsage
	active   archiveUsage
	block    uint64 // the block size the charges were summed at
	fresh    bool   // false: a change named no entry, so the next refresh rescans the whole store
	summed   bool   // the charges match files at block
}

func newMemberBlobs() memberBlobs {
	return memberBlobs{files: map[string]cachedEntry{}, parts: map[blobDigest]string{}, stale: map[string]struct{}{},
		fresh: true}
}

func (m *memberBlobs) set(name string, e cachedEntry) {
	m.files[name] = e
	if d, _, isPart := parsePart(name); isPart {
		m.parts[d] = name
	}
	m.summed = false
}

func (m *memberBlobs) del(name string) {
	delete(m.files, name)
	if d, _, isPart := parsePart(name); isPart && m.parts[d] == name {
		delete(m.parts, d) // admit removes a stale partial before it creates one: a digest has at most one
	}
	m.summed = false
}

// blobLedgerCache keeps each member store's entries. Only this process changes the stores, and every change names the
// entries it touched, so an admission re-examines only those: one admission never walks its own store, let alone every
// other member's. A store is walked whole on first use, after a change that named no entry, and at least every
// blobRescanEvery. That walk also reaps partials idle past blobPartialTTL (each named re-examination does too), and it
// bounds how long any change the cache missed can skew the ledger.
type blobLedgerCache struct {
	members map[string]*memberBlobs
	scans   int // whole-store walks so far (tests check that admissions do not walk)
	mu      sync.Mutex
}

func (l *blobLedgerCache) dirty(store string, names ...string) {
	l.mu.Lock()
	defer l.mu.Unlock()
	m := l.members[store]
	switch {
	case m == nil:
	case len(names) == 0:
		m.fresh = false
	default:
		for _, name := range names {
			m.stale[name] = struct{}{}
		}
	}
}

// refresh brings one member's cache up to date; the caller holds l.mu.
func (l *blobLedgerCache) refresh(ctx context.Context, dir string, now time.Time) (*memberBlobs, error) {
	if l.members == nil {
		l.members = make(map[string]*memberBlobs)
	}
	store := filepath.Base(dir)
	m := l.members[store]
	if m == nil || !m.fresh || now.Sub(m.scanned) > blobRescanEvery {
		l.scans++
		scanned, err := scanMember(ctx, dir, 0, now)
		if err != nil {
			return nil, err
		}
		scanned.scanned = now
		l.members[store] = &scanned
		return &scanned, nil
	}
	if len(m.stale) == 0 {
		return m, nil
	}
	for name := range m.stale {
		if err := ctx.Err(); err != nil {
			return nil, fmt.Errorf("account for blobs: %w", err)
		}
		info, err := os.Lstat(filepath.Join(dir, name))
		e, ok := cachedEntry{}, false
		if err == nil {
			e, ok = examine(dir, name, info, now)
		}
		if ok {
			m.set(name, e)
		} else {
			m.del(name)
		}
	}
	clear(m.stale)
	return m, nil
}

// findPart returns the partial upload of d in the member's store, if any, with its declared size, from the cache.
func (l *blobLedgerCache) findPart(ctx context.Context, dir string, d blobDigest, now time.Time) (string, int64, error) {
	l.mu.Lock()
	defer l.mu.Unlock()
	m, err := l.refresh(ctx, dir, now)
	if err != nil {
		return "", 0, err
	}
	name, ok := m.parts[d]
	if !ok {
		return "", 0, nil
	}
	return filepath.Join(dir, name), m.files[name].declared, nil
}

// usage returns every member store's charges, re-examining only what changed. It reaps partials idle for blobPartialTTL,
// which releases their charge.
func (l *blobLedgerCache) usage(ctx context.Context, state string, uid uint32, block uint64, now time.Time) (blobCharges, error) {
	var charges blobCharges
	root := filepath.Join(state, "core-io")
	stores, err := os.ReadDir(root)
	if errors.Is(err, fs.ErrNotExist) {
		return charges, nil
	}
	if err != nil {
		return charges, fmt.Errorf("list blob stores: %w", err)
	}
	own := blobDirPrefix + strconv.FormatUint(uint64(uid), 10)
	l.mu.Lock()
	defer l.mu.Unlock()
	seen := map[string]bool{}
	for _, store := range stores {
		if !strings.HasPrefix(store.Name(), blobDirPrefix) {
			continue
		}
		if !store.IsDir() {
			return charges, errBlobStore
		}
		seen[store.Name()] = true
		m, err := l.refresh(ctx, filepath.Join(root, store.Name()), now)
		if err != nil {
			return charges, err
		}
		if !m.summed || m.block != block {
			m.sum(block)
		}
		charges.complete = charges.complete.plus(m.complete)
		charges.active = charges.active.plus(m.active)
		if store.Name() == own {
			charges.owner = m.owner
		}
	}
	for name := range l.members {
		if !seen[name] {
			delete(l.members, name)
		}
	}
	return charges, nil
}

// evictCandidate is an unpinned committed blob as the cache last saw it.
type evictCandidate struct {
	mtime time.Time
	name  string
	ino   uint64
	size  int64
}

type evictPlan struct {
	candidates []evictCandidate // oldest first; listed only when the store is over its share or its entry cap
	used       uint64           // unpinned bytes plus incoming
	count      int              // entries plus the incoming one
}

// evictPlan sizes one member's store from its cache.
func (l *blobLedgerCache) evictPlan(ctx context.Context, dir string, now time.Time, incoming, share uint64, maxEntries int,
	keep map[blobDigest]bool,
) (evictPlan, error) {
	l.mu.Lock()
	defer l.mu.Unlock()
	m, err := l.refresh(ctx, dir, now)
	if err != nil {
		return evictPlan{}, err
	}
	plan := evictPlan{used: incoming, count: len(m.files) + 1}
	unpinned := func(name string, e cachedEntry) bool {
		if e.kind != entryBlob || now.Sub(e.mtime) <= blobPinTTL {
			return false
		}
		if len(keep) > 0 { // an input of the admission itself is never a candidate
			if d, err := parseBlobDigest(name); err == nil && keep[d] {
				return false
			}
		}
		return true
	}
	for name, e := range m.files {
		if unpinned(name, e) {
			plan.used += bytesOf(e.size)
		}
	}
	if plan.used <= share && plan.count <= maxEntries {
		return plan, nil
	}
	for name, e := range m.files {
		if unpinned(name, e) {
			plan.candidates = append(plan.candidates, evictCandidate{name: name, size: e.size, mtime: e.mtime, ino: e.ino})
		}
	}
	sort.Slice(plan.candidates, func(i, j int) bool { return plan.candidates[i].mtime.Before(plan.candidates[j].mtime) })
	return plan, nil
}

// scanMember walks one member store and sums its charges at block. A partial whose name vanished between the listing and its stat was committed or
// removed meanwhile: its committed name is examined instead, so a commit in flight is not missed.
func scanMember(ctx context.Context, dir string, block uint64, now time.Time) (memberBlobs, error) {
	entries, err := os.ReadDir(dir)
	if err != nil {
		return memberBlobs{}, fmt.Errorf("list blob store: %w", err)
	}
	return scanEntries(ctx, dir, entries, block, now)
}

// scanEntries charges a listing of one member store; entries may be stale by the time each is examined.
func scanEntries(ctx context.Context, dir string, entries []fs.DirEntry, block uint64, now time.Time) (memberBlobs, error) {
	m := newMemberBlobs()
	for _, de := range entries {
		if err := ctx.Err(); err != nil {
			return m, fmt.Errorf("account for blobs: %w", err)
		}
		name := de.Name()
		info, err := de.Info()
		if err != nil {
			if d, _, isPart := parsePart(name); isPart {
				name = d.String()
				info, err = os.Lstat(filepath.Join(dir, name))
			}
		}
		if err != nil || info == nil {
			continue
		}
		if e, ok := examine(dir, name, info, now); ok {
			m.set(name, e)
		}
	}
	m.sum(block)
	return m, nil
}

// examine charges one store entry, or reports that it holds nothing: not a store name, not a regular file, an abandoned
// partial idle past the TTL (reaped here), or an assembly nobody holds (left by a crash, since assembly does not resume;
// reaped here).
func examine(dir, name string, info fs.FileInfo, now time.Time) (cachedEntry, bool) {
	if !info.Mode().IsRegular() {
		return cachedEntry{}, false
	}
	e := cachedEntry{mtime: info.ModTime(), ino: inode(info), size: info.Size()}
	if asmSize, isAsm := parseAsm(name); isAsm {
		if removeUnlocked(filepath.Join(dir, name)) == nil {
			return cachedEntry{}, false
		}
		e.kind, e.declared = entryAsm, asmSize
	} else if _, partSize, isPart := parsePart(name); isPart {
		if now.Sub(info.ModTime()) > blobPartialTTL && removeUnlocked(filepath.Join(dir, name)) == nil {
			return cachedEntry{}, false // reaped: an abandoned upload holds no space
		}
		e.kind, e.declared = entryPart, partSize
	} else if _, err := parseBlobDigest(name); err == nil {
		e.kind = entryBlob
	} else {
		return cachedEntry{}, false // an empty blob's commit in flight (.empty-*), never charged: it holds no bytes
	}
	return e, true
}

// sum charges the member's entries at block. A committed blob is charged at its size (as owner and as part of the box);
// a partial or an assembly at its total as owner, its written part as part of the box, and its remaining part as bytes
// still to arrive.
func (m *memberBlobs) sum(block uint64) {
	m.owner, m.complete, m.active = archiveUsage{}, archiveUsage{}, archiveUsage{}
	m.block, m.summed = block, true
	for _, e := range m.files {
		written := archiveUsage{bytes: roundUp(bytesOf(e.size), block) + block, inodes: 1}
		m.complete = m.complete.plus(written)
		if e.kind == entryBlob {
			m.owner = m.owner.plus(written)
			continue
		}
		m.active = m.active.plus(archiveUsage{bytes: roundUp(bytesOf(e.declared-e.size), block)})
		m.owner = m.owner.plus(archiveUsage{bytes: roundUp(bytesOf(e.declared), block) + block, inodes: 1})
	}
}

// bytesOf converts a size; a negative one counts as nothing.
func bytesOf(n int64) uint64 {
	if n < 0 {
		return 0
	}
	return uint64(n) //nolint:gosec // non-negative
}

func roundUp(n, block uint64) uint64 {
	if block == 0 {
		return n
	}
	return (n + block - 1) / block * block
}

// cancelReader stops a copy when ctx ends.
type cancelReader struct {
	ctx context.Context //nolint:containedctx // scoped to one copy
	r   io.Reader
}

func (c cancelReader) Read(p []byte) (int, error) {
	if err := c.ctx.Err(); err != nil {
		return 0, err //nolint:wrapcheck // the context's own error
	}
	return c.r.Read(p) //nolint:wrapcheck // a reader passes its source's errors through
}

// stallReader passes reads through until the source sends no byte within stall, or ctx ends; then the read fails. Only
// time spent waiting on the source counts: the core's own back-pressure does not. The source is read
// on a goroutine, because a blocked Read cannot be interrupted otherwise; the goroutine ends when the source does (the
// service closes a call's stdin when the call ends).
type stallReader struct {
	out   *io.PipeReader
	timer *time.Timer
}

func newStallReader(ctx context.Context, src io.Reader, stall time.Duration) *stallReader {
	pr, pw := io.Pipe()
	r := &stallReader{out: pr}
	r.timer = time.AfterFunc(stall, func() { _ = pw.CloseWithError(errBlobStall) })
	stop := context.AfterFunc(ctx, func() { _ = pw.CloseWithError(ctx.Err()) })
	go func() {
		defer stop()
		buf := make([]byte, 64<<10)
		for {
			r.timer.Reset(stall)
			n, err := src.Read(buf)
			r.timer.Stop() // the core not reading yet (the ledger, eviction, a settle) is not client silence
			if n > 0 {
				if _, werr := pw.Write(buf[:n]); werr != nil {
					return
				}
			}
			if err != nil {
				_ = pw.CloseWithError(err) // io.EOF ends the reader cleanly
				return
			}
		}
	}()
	return r
}

func (r *stallReader) Read(p []byte) (int, error) { return r.out.Read(p) } //nolint:wrapcheck // the source's errors

// Close stops the reader; a goroutine still blocked in the source ends with it.
func (r *stallReader) Close() error {
	r.timer.Stop()
	return r.out.Close() //nolint:wrapcheck // closing a pipe end only fails on a second close
}
