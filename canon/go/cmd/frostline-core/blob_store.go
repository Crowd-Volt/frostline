package main

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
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
	blobDirPrefix  = "blob-"
	blobPartSuffix = ".part"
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
	assembled  map[assembledKey]blobDigest // a manifest's last assembled output, reused while it is committed
	state      string
	uidBytes   uint64
	uidEntries int
	stall      time.Duration
	mu         sync.Mutex // guards assembled
}

type assembledKey struct {
	manifest blobDigest
	uid      uint32
}

func newBlobStore(state string, budget *archiveBudget) *blobStore {
	return &blobStore{state: state, budget: budget, now: time.Now, uidBytes: blobUIDBytes, uidEntries: blobUIDEntries,
		stall: blobStall}
}

// dir returns the member's store, creating it private on first use.
func (s *blobStore) dir(uid uint32) (string, error) {
	root, err := privateRoot(s.state)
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

// changed tells the ledger the member's store changed, so its next admission rescans it.
func (s *blobStore) changed(dir string) { s.budget.blobLedger().dirty(filepath.Base(dir)) }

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

// findPart returns the partial upload of d, if any, with its declared size.
func findPart(dir string, d blobDigest) (string, int64, error) {
	matches, err := filepath.Glob(filepath.Join(dir, d.String()+".*"+blobPartSuffix))
	if err != nil {
		return "", 0, fmt.Errorf("find partial blob: %w", err)
	}
	for _, m := range matches {
		if got, size, ok := parsePart(filepath.Base(m)); ok && got == d {
			return m, size, nil
		}
	}
	return "", 0, nil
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
	st, err := statIn(dir, d)
	if err == nil {
		st, err = s.settle(ctx, dir, d, st)
	}
	if err == nil && st.Committed {
		now := s.now()
		_ = os.Chtimes(filepath.Join(dir, d.String()), now, now) // a client that skips the upload uses it now: pin it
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
		return statIn(dir, d) // committed, reaped or replaced meanwhile
	}
	if err != nil {
		return blobState{}, err
	}
	defer func() { _ = f.Close() }()
	if info, statErr := f.Stat(); statErr != nil || info.Size() != st.Size {
		return statIn(dir, d)
	}
	if verifyErr := verify(ctx, f, d); verifyErr != nil {
		if !errors.Is(verifyErr, errBlobMismatch) {
			return blobState{}, verifyErr // cancelled or unreadable: the partial stays for the next settle
		}
		if rmErr := removeLocked(f, path); rmErr != nil {
			return blobState{}, rmErr
		}
		s.changed(dir)
		return blobState{}, nil
	}
	if commitErr := commit(f, path, filepath.Join(dir, d.String()), dir); commitErr != nil {
		return blobState{}, commitErr
	}
	s.changed(dir)
	return blobState{Offset: st.Size, Size: st.Size, Committed: true}, nil
}

func statIn(dir string, d blobDigest) (blobState, error) {
	if info, err := os.Lstat(filepath.Join(dir, d.String())); err == nil {
		if !info.Mode().IsRegular() {
			return blobState{}, errBlobStore
		}
		return blobState{Offset: info.Size(), Size: info.Size(), Committed: true}, nil
	} else if !errors.Is(err, fs.ErrNotExist) {
		return blobState{}, fmt.Errorf("inspect blob: %w", err)
	}
	part, size, err := findPart(dir, d)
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
	cur, err := statIn(dir, d)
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
// recently used unpinned blobs to keep the store within its share and its entry cap.
func (s *blobStore) admit(ctx context.Context, account string, uid uint32, dir string, d blobDigest, size int64) error {
	b := s.budget
	b.mu.Lock()
	defer b.mu.Unlock()
	if old, _, err := findPart(dir, d); err != nil {
		return err
	} else if old != "" {
		if err := removeUnlocked(old); err != nil {
			return err
		}
		s.changed(dir)
	}
	_, block, err := b.volume(s.state)
	if err != nil {
		return err
	}
	if evictErr := s.evict(dir, bytesOf(size), nil); evictErr != nil {
		return evictErr
	}
	if spaceErr := b.checkSpace(ctx, s.state, account, uid, block, archiveUsage{bytes: bytesOf(size) + block, inodes: 1}); spaceErr != nil {
		return spaceErr
	}
	f, err := os.OpenFile(filepath.Join(dir, partName(d, size)), os.O_WRONLY|os.O_CREATE|os.O_EXCL|syscall.O_NOFOLLOW, 0o600) //nolint:gosec // core-owned store
	if err != nil {
		return fmt.Errorf("create partial blob: %w", err)
	}
	s.changed(dir)
	if err := errors.Join(f.Sync(), f.Close(), syncDir(dir)); err != nil {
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

// append writes one request under the partial's lock, syncs it, and commits on the last byte.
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
	defer s.changed(dir)
	info, err := f.Stat()
	if err != nil {
		return blobState{}, fmt.Errorf("inspect partial blob: %w", err)
	}
	if info.Size() != offset {
		return blobState{Offset: info.Size(), Size: size}, errBlobRange
	}
	want := min(size-offset, blobPutBytes)
	n, err := io.Copy(io.NewOffsetWriter(f, offset), io.LimitReader(cancelReader{ctx: ctx, r: body}, want))
	if syncErr := f.Sync(); err == nil && syncErr != nil {
		err = fmt.Errorf("sync partial blob: %w", syncErr)
	}
	st := blobState{Offset: offset + n, Size: size}
	if err != nil {
		if n > 0 {
			return st, writtenError{fmt.Errorf("write partial blob: %w", err)}
		}
		return st, fmt.Errorf("write partial blob: %w", err)
	}
	if extra, _ := body.Read(make([]byte, 1)); extra != 0 {
		return st, writtenError{errBlobInput} // more than this request may carry; its prefix is durable
	}
	if st.Offset < size {
		return st, nil
	}
	if err := verify(ctx, f, d); err != nil {
		if !errors.Is(err, errBlobMismatch) {
			return st, writtenError{err} // cancelled or unreadable: the whole partial stays, and settle finishes it
		}
		if rmErr := removeLocked(f, path); rmErr != nil {
			return blobState{}, rmErr
		}
		return blobState{}, err
	}
	if err := commit(f, path, filepath.Join(dir, d.String()), dir); err != nil {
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
	if err := commit(f, tmp, filepath.Join(dir, d.String()), dir); err != nil {
		return blobState{}, err
	}
	s.changed(dir)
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

// commit seals the verified file read-only and renames it to its digest, if from still holds f's inode (the caller holds
// f's lock). A crash between the seal and the rename leaves a sealed whole partial, which settle finishes. Any racing
// commit of the same digest wrote the same bytes, so the last rename wins harmlessly.
func commit(f *os.File, from, to, dir string) error {
	if err := f.Chmod(0o400); err != nil {
		return fmt.Errorf("seal blob: %w", err)
	}
	if err := f.Sync(); err != nil {
		return fmt.Errorf("sync blob: %w", err)
	}
	if !sameInode(f, from) {
		return errBlobRange // the name no longer holds the verified file: nothing to commit
	}
	if err := os.Rename(from, to); err != nil {
		return fmt.Errorf("commit blob: %w", err)
	}
	return syncDir(dir)
}

func syncDir(dir string) error {
	f, err := os.Open(dir) //nolint:gosec // core-owned store
	if err != nil {
		return fmt.Errorf("sync blob store: %w", err)
	}
	return errors.Join(f.Sync(), f.Close())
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
	return f, nil
}

type blobEntry struct {
	mtime time.Time
	path  string
	size  int64
}

// evict removes the member's least recently used unpinned blobs until its unpinned bytes plus incoming fit its share and
// one more entry fits its cap. Pinned blobs are never evicted; when they alone exceed the share the upload is still
// admitted, charged to the archive share by checkSpace. Too many entries even after eviction is a space refusal. Open
// descriptors keep an evicted blob readable for a call already holding it.
func (s *blobStore) evict(dir string, incoming uint64, keep map[blobDigest]bool) error {
	entries, err := os.ReadDir(dir)
	if err != nil {
		return fmt.Errorf("list blob store: %w", err)
	}
	var unpinned []blobEntry
	used, count := incoming, len(entries)+1
	now := s.now()
	for _, e := range entries {
		d, perr := parseBlobDigest(e.Name())
		if perr != nil {
			// Partials are never evicted, but one idle past the TTL is reaped here, so it does not hold the entry cap
			// against its own member until some other admission's scan reaps it.
			if _, _, isPart := parsePart(e.Name()); isPart {
				if info, infoErr := e.Info(); infoErr == nil && now.Sub(info.ModTime()) > blobPartialTTL &&
					removeUnlocked(filepath.Join(dir, e.Name())) == nil {
					count--
					s.changed(dir)
				}
			}
			continue
		}
		info, infoErr := e.Info()
		if infoErr != nil || !info.Mode().IsRegular() {
			continue
		}
		if now.Sub(info.ModTime()) <= blobPinTTL || keep[d] {
			continue // pinned (uploaded or used within the hour), or an input of the admission itself
		}
		used += bytesOf(info.Size())
		unpinned = append(unpinned, blobEntry{path: filepath.Join(dir, e.Name()), size: info.Size(), mtime: info.ModTime()})
	}
	sort.Slice(unpinned, func(i, j int) bool { return unpinned[i].mtime.Before(unpinned[j].mtime) })
	for _, c := range unpinned {
		if used <= s.uidBytes && count <= s.uidEntries {
			break
		}
		if err := os.Remove(c.path); err != nil && !errors.Is(err, fs.ErrNotExist) {
			return fmt.Errorf("evict blob: %w", err)
		}
		used -= bytesOf(c.size)
		count--
		s.changed(dir)
	}
	if count > s.uidEntries {
		return errArchiveSpace
	}
	return nil
}

// blobCharges is what every member's store adds to the ledger.
type blobCharges struct {
	owner    archiveUsage // the caller's committed blobs and partial totals
	complete archiveUsage // every member's committed blobs and the written part of partials
	active   archiveUsage // every member's partials: bytes still to arrive
}

// memberBlobs is one member store's scan: its charges as owner, its part of the box, and what forces a rescan.
type memberBlobs struct {
	oldestPart time.Time // a partial ages out from here: rescan to reap it
	owner      archiveUsage
	complete   archiveUsage
	active     archiveUsage
	entries    int
	fresh      bool
}

// blobLedgerCache keeps each member store's last scan. Only this process changes the stores, and every change marks its
// store dirty, so an admission rescans only changed stores and stores with a partial due for reaping: one member's
// admission never walks every other member's entries.
type blobLedgerCache struct {
	members map[string]*memberBlobs
	mu      sync.Mutex
}

func (l *blobLedgerCache) dirty(store string) {
	l.mu.Lock()
	defer l.mu.Unlock()
	if m := l.members[store]; m != nil {
		m.fresh = false
	}
}

// usage returns every member store's charges, rescanning only what changed. It reaps partials idle for blobPartialTTL,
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
	if l.members == nil {
		l.members = make(map[string]*memberBlobs)
	}
	seen := map[string]bool{}
	for _, store := range stores {
		if !strings.HasPrefix(store.Name(), blobDirPrefix) {
			continue
		}
		if !store.IsDir() {
			return charges, errBlobStore
		}
		seen[store.Name()] = true
		m := l.members[store.Name()]
		if m == nil || !m.fresh || (!m.oldestPart.IsZero() && now.Sub(m.oldestPart) > blobPartialTTL) {
			scanned, err := scanMember(ctx, filepath.Join(root, store.Name()), block, now)
			if err != nil {
				return charges, err
			}
			m = &scanned
			l.members[store.Name()] = m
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

// scanMember charges one member store. A partial whose name vanished between the listing and its stat was committed or
// removed meanwhile: its committed name is charged if present, so a commit in flight is not missed.
func scanMember(ctx context.Context, dir string, block uint64, now time.Time) (memberBlobs, error) {
	entries, err := os.ReadDir(dir)
	if err != nil {
		return memberBlobs{}, fmt.Errorf("list blob store: %w", err)
	}
	return scanEntries(ctx, dir, entries, block, now)
}

// scanEntries charges a listing of one member store; entries may be stale by the time each is examined.
func scanEntries(ctx context.Context, dir string, entries []fs.DirEntry, block uint64, now time.Time) (memberBlobs, error) {
	m := memberBlobs{fresh: true}
	counted := map[string]bool{}
	for _, e := range entries {
		if err := ctx.Err(); err != nil {
			return m, fmt.Errorf("account for blobs: %w", err)
		}
		name := e.Name()
		d, size, isPart := parsePart(name)
		if asmSize, isAsm := parseAsm(name); isAsm {
			m.chargeAssembly(dir, e, asmSize, block)
			continue
		}
		if !isPart {
			if _, perr := parseBlobDigest(name); perr != nil {
				continue // an empty blob's commit in flight (.empty-*), never charged: it holds no bytes
			}
		}
		info, infoErr := e.Info()
		if infoErr != nil && isPart {
			committed := d.String()
			if !counted[committed] {
				if ci, cerr := os.Lstat(filepath.Join(dir, committed)); cerr == nil && ci.Mode().IsRegular() {
					m.chargeCommitted(ci.Size(), block)
					counted[committed] = true
				}
			}
			continue
		}
		if infoErr != nil || !info.Mode().IsRegular() {
			continue
		}
		m.entries++
		if !isPart {
			if !counted[name] {
				m.chargeCommitted(info.Size(), block)
				counted[name] = true
			}
			continue
		}
		if now.Sub(info.ModTime()) > blobPartialTTL && removeUnlocked(filepath.Join(dir, name)) == nil {
			m.entries--
			continue // reaped: an abandoned upload holds no space
		}
		if m.oldestPart.IsZero() || info.ModTime().Before(m.oldestPart) {
			m.oldestPart = info.ModTime()
		}
		written := archiveUsage{bytes: roundUp(bytesOf(info.Size()), block) + block, inodes: 1}
		m.complete = m.complete.plus(written)
		m.active = m.active.plus(archiveUsage{bytes: roundUp(bytesOf(size-info.Size()), block)})
		m.owner = m.owner.plus(archiveUsage{bytes: roundUp(bytesOf(size), block) + block, inodes: 1})
	}
	return m, nil
}

// chargeAssembly charges an assembly in progress at its admitted size, like a partial upload. An assembly nobody holds
// locked was left by a crash (assembly does not resume) and is reaped at once.
func (m *memberBlobs) chargeAssembly(dir string, e fs.DirEntry, size int64, block uint64) {
	info, err := e.Info()
	if err != nil || !info.Mode().IsRegular() {
		return // committed or removed meanwhile
	}
	if removeUnlocked(filepath.Join(dir, e.Name())) == nil {
		return
	}
	m.entries++
	m.complete = m.complete.plus(archiveUsage{bytes: roundUp(bytesOf(info.Size()), block) + block, inodes: 1})
	m.active = m.active.plus(archiveUsage{bytes: roundUp(bytesOf(size-info.Size()), block)})
	m.owner = m.owner.plus(archiveUsage{bytes: roundUp(bytesOf(size), block) + block, inodes: 1})
}

func (m *memberBlobs) chargeCommitted(size int64, block uint64) {
	usage := archiveUsage{bytes: roundUp(bytesOf(size), block) + block, inodes: 1}
	m.complete = m.complete.plus(usage)
	m.owner = m.owner.plus(usage)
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
