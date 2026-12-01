package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"math/rand"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"testing"
	"time"

	"golang.org/x/sys/unix"

	"frostline/api/wire"
	"frostline/domain/principal"
	"frostline/schema"
	"frostline/service"
	lifecycleverbs "frostline/service/verbs/lifecycle"
)

// The tests of REVIEW-1500-r1's findings (F1–F10), several built from its probes.

func lockFile(t *testing.T, path string) {
	t.Helper()
	f, err := os.Open(path) //nolint:gosec // test store
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = f.Close() })
	if err := unix.Flock(int(f.Fd()), unix.LOCK_EX); err != nil { //nolint:gosec // G115
		t.Fatal(err)
	}
}

// plant writes a file into member 1's store.
func plant(t *testing.T, s *blobStore, name string, data []byte, mode os.FileMode) string {
	t.Helper()
	dir, err := s.dir(1)
	if err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(dir, name)
	if err := os.WriteFile(path, data, mode); err != nil {
		t.Fatal(err)
	}
	s.changed(dir, name) // the ledger caches entries: a file made outside the store is named to it
	return path
}

// F1: a _blob put whose connection drops mid-body returns, and the partial's lock is released (the review's probe).
func TestBlobPutEndsWhenTheCallIsCancelled(t *testing.T) {
	if inOwnProcess(t) { // it takes the flock the cancelled put released
		return
	}
	s, _ := testBlobStore(t, 1<<30)
	data := bytes.Repeat([]byte{'z'}, 1<<20)
	d := digestOf(data)
	returned := make(chan service.Reply, 1)
	b := newBoxWith(t, false, time.Second, map[string]service.Handler{
		"mcp": func(ctx context.Context, c *service.Request) (service.Reply, error) {
			st, err := s.put(ctx, "a", 1, d, int64(len(data)), 0, c.Stdin)
			out := blobResult(st)
			if err != nil {
				out = blobRefusal(err)
			}
			returned <- out
			return out, nil
		},
	})
	w := dial(t, b.sock)
	must(t, w.Send(call("mcp", "", `{}`, nil)))
	if f, _, err := w.Recv(); err != nil {
		t.Fatal(err)
	} else if _, ok := f.(wire.Accepted); !ok {
		t.Fatalf("not accepted: %+v", f)
	}
	must(t, w.Send(wire.Stdin{B64: data[:4096]}))
	time.Sleep(200 * time.Millisecond)
	_ = w.Close() // serve dropped mid-upload
	select {
	case <-returned:
	case <-time.After(5 * time.Second):
		t.Fatal("the handler is still blocked 5 s after the disconnect")
	}
	if _, err := s.put(context.Background(), "a", 1, d, int64(len(data)), 4096, bytes.NewReader(data[4096:])); err != nil {
		t.Fatalf("a retry after the disconnect: %v", err)
	}
}

// F1: an upload that goes silent is cut off by the no-progress deadline and releases the lock.
func TestBlobPutStallReleasesTheLock(t *testing.T) {
	s, _ := testBlobStore(t, 1<<30)
	s.stall = 200 * time.Millisecond
	h := blobHandler(s)
	data := []byte("0123456789")
	pr, pw := io.Pipe()
	t.Cleanup(func() { _ = pw.Close() })
	go func() { _, _ = pw.Write(data[:3]) }() // then nothing
	c := blobCall("put", digestOf(data).String(), "--size", "10", "--offset", "0")
	c.Stdin = pr
	start := time.Now()
	out := within(t, h, c, 3*time.Second)
	var kind struct {
		Blob string `json:"blob"`
	}
	if out.Err == nil || json.Unmarshal(out.Err.Data, &kind) != nil || kind.Blob != string(wire.BlobInterrupted) ||
		time.Since(start) > 3*time.Second {
		t.Fatalf("after %v: %+v", time.Since(start), out.Err)
	}
	if st, err := s.put(t.Context(), "a", 1000, digestOf(data), 10, 3, bytes.NewReader(data[3:])); err != nil || !st.Committed {
		t.Fatalf("the stalled upload's lock was kept: %+v %v", st, err)
	}
	// An upload that never sends a byte is cut off too.
	silent, quiet := io.Pipe()
	t.Cleanup(func() { _ = quiet.Close() })
	c = blobCall("put", digestOf([]byte("never")).String(), "--size", "5", "--offset", "0")
	c.Stdin = silent
	start = time.Now()
	if out := within(t, h, c, 3*time.Second); out.Err == nil || time.Since(start) > 3*time.Second {
		t.Fatalf("a silent upload after %v: %+v", time.Since(start), out.Err)
	}
}

// F3: lockAt never locks an inode that left its name between the open and the lock.
func TestBlobLockRefusesAReplacedInode(t *testing.T) {
	s, _ := testBlobStore(t, 1<<30)
	data := []byte("0123456789")
	d := digestOf(data)
	if _, err := s.put(t.Context(), "a", 1, d, 10, 0, bytes.NewReader(data[:4])); err != nil {
		t.Fatal(err)
	}
	afterOpenHook = func(path string) { // the reaper removes it and a second uploader recreates it
		_ = os.Remove(path)
		_ = os.WriteFile(path, []byte("xy"), 0o600)
	}
	defer func() { afterOpenHook = nil }()
	// A request that does not finish the blob: without the check it would report a durable offset that no file holds.
	if st, err := s.put(t.Context(), "a", 1, d, 10, 4, bytes.NewReader(data[4:6])); !errors.Is(err, errBlobRange) {
		t.Fatalf("a write through a replaced inode: %+v %v", st, err)
	}
	afterOpenHook = nil
	if st, _ := s.stat(t.Context(), 1, d); st.Offset != 2 || st.Committed {
		t.Fatalf("the new partial was written through the old inode: %+v", st)
	}
}

// F2: a whole partial sealed 0400 by a crash between the commit's chmod and rename is settled, replaced or reaped.
func TestBlobSealedPartialIsRecovered(t *testing.T) {
	if os.Geteuid() == 0 {
		t.Skip("root bypasses modes")
	}
	s, budget := testBlobStore(t, 1<<30)
	good := []byte("sealed but not renamed")
	plant(t, s, partName(digestOf(good), int64(len(good))), good, 0o400)
	if st, err := s.stat(t.Context(), 1, digestOf(good)); err != nil || !st.Committed {
		t.Fatalf("a sealed matching partial: %+v %v", st, err)
	}
	bad := digestOf([]byte("something else entirely!"))
	plant(t, s, partName(bad, int64(len(good))), good, 0o400)
	if st, err := s.stat(t.Context(), 1, bad); err != nil || st != (blobState{}) {
		t.Fatalf("a sealed mismatched partial: %+v %v", st, err)
	}
	// A sealed partial that is not whole cannot happen in practice, but a stale one is still replaced and reaped.
	stale := digestOf([]byte("stale"))
	path := plant(t, s, partName(stale, 50), []byte("abc"), 0o400)
	if _, err := s.put(t.Context(), "a", 1, stale, 5, 0, bytes.NewReader([]byte("stale"))); err != nil {
		t.Fatalf("replacing a sealed stale partial: %v", err)
	}
	if _, err := os.Lstat(path); !errors.Is(err, os.ErrNotExist) {
		t.Fatal("the sealed stale partial is still there")
	}
	old := plant(t, s, partName(digestOf([]byte("old")), 50), []byte("abc"), 0o400)
	aged := time.Now().Add(-3 * blobPartialTTL)
	_ = os.Chtimes(old, aged, aged)
	budget.blobLedger().dirty(blobDirPrefix + "1")
	hold := take(t)(budget.reserve(t.Context(), s.state, "a", 1, 1, -1))
	budget.release(hold)
	if _, err := os.Lstat(old); !errors.Is(err, os.ErrNotExist) {
		t.Fatal("the reaper kept a sealed abandoned partial")
	}
}

// F3: a writer holding a dead inode (the partial was reaped and recreated under it) cannot commit over the new partial.
func TestBlobCommitNeedsTheInodeAtThePath(t *testing.T) {
	s, _ := testBlobStore(t, 1<<30)
	data := []byte("0123456789")
	d := digestOf(data)
	if _, err := s.put(t.Context(), "a", 1, d, 10, 0, bytes.NewReader(data[:4])); err != nil {
		t.Fatal(err)
	}
	dir, _ := s.dir(1)
	path := filepath.Join(dir, partName(d, 10))
	fa, err := os.OpenFile(path, os.O_RDWR, 0) //nolint:gosec // test store
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = fa.Close() }()
	if err := removeUnlocked(path); err != nil { // the reaper, or a stale replace
		t.Fatal(err)
	}
	if _, err := s.put(t.Context(), "a", 1, d, 10, 0, bytes.NewReader(data[:2])); err != nil { // a second uploader
		t.Fatal(err)
	}
	if err := unix.Flock(int(fa.Fd()), unix.LOCK_EX|unix.LOCK_NB); err != nil { //nolint:gosec // G115
		t.Fatal(err)
	}
	if _, err := fa.WriteAt(data[4:], 4); err != nil {
		t.Fatal(err)
	}
	if err := commit(fa, path, filepath.Join(dir, d.String())); !errors.Is(err, errBlobRange) {
		t.Fatalf("a commit of a dead inode: %v", err)
	}
	if st, err := s.stat(t.Context(), 1, d); err != nil || st.Committed || st.Offset != 2 {
		t.Fatalf("the new partial was disturbed: %+v %v", st, err)
	}
	if removeLocked(fa, path) != nil {
		t.Fatal("removeLocked failed")
	}
	if st, _ := s.stat(t.Context(), 1, d); st.Offset != 2 {
		t.Fatal("removing through a dead inode removed the new partial")
	}
}

// F4: one call's two inputs of half the member's cap each (2 GiB, here at 1/1024) both stay (uploads pin), and a blob over the
// blob cap is refused up front.
func TestBlobPinnedInputsStayAndOversizeIsRefused(t *testing.T) {
	const (
		gib = 1 << 30
		mib = 1 << 20
	)
	s, _ := testBlobStore(t, 1000*gib)
	s.uidBytes = blobUIDBytes >> 10
	sparseBlob(t, s, 1, "slot1", 2*mib) // committed just now: pinned
	if _, err := s.put(t.Context(), "a", 1, digestOf([]byte("slot2")), 2*mib, 0, bytes.NewReader(nil)); err != nil {
		t.Fatal(err)
	}
	if st, _ := s.stat(t.Context(), 1, digestOf([]byte("slot1"))); !st.Committed {
		t.Fatal("admitting the second input evicted the first")
	}
	if _, err := s.put(t.Context(), "a", 1, digestOf([]byte("big")), blobMaxBytes+1, 0, bytes.NewReader(nil)); !errors.Is(err, errBlobTooLarge) {
		t.Fatalf("a blob over the cap: %v", err)
	}
	out := blobRefusal(errBlobTooLarge)
	var kind struct {
		Blob string `json:"blob"`
	}
	if json.Unmarshal(out.Err.Data, &kind) != nil || kind.Blob != string(wire.BlobInput) {
		t.Fatalf("oversize refusal: %+v", out.Err)
	}
}

// F5: a member's entries are capped, and another member's admission does not rescan an unchanged store.
func TestBlobEntryCapAndBoundedAdmission(t *testing.T) {
	s, budget := testBlobStore(t, 1<<30)
	s.uidEntries = 3
	for i := range 3 {
		b := []byte{byte('a' + i)}
		if _, err := s.put(t.Context(), "a", 1, digestOf(b), 1, 0, bytes.NewReader(b)); err != nil {
			t.Fatal(err)
		}
	}
	if _, err := s.put(t.Context(), "a", 1, digestOf([]byte("d")), 1, 0, bytes.NewReader([]byte("d"))); !errors.Is(err, errArchiveSpace) {
		t.Fatalf("a fourth entry over the cap: %v", err)
	}
	// Another member's store of many entries is scanned once; later admissions reuse that scan.
	dir, _ := s.dir(2)
	for i := range 20000 {
		d := digestOf([]byte("entry" + strings.Repeat("x", i%7) + string(rune(i))))
		if err := os.WriteFile(filepath.Join(dir, d.String()), []byte{1}, 0o400); err != nil {
			t.Fatal(err)
		}
	}
	hold := take(t)(budget.reserve(t.Context(), s.state, "c", 3, 1, -1))
	budget.release(hold)
	start := time.Now()
	hold = take(t)(budget.reserve(t.Context(), s.state, "c", 3, 1, -1))
	budget.release(hold)
	if took := time.Since(start); took > 100*time.Millisecond {
		t.Fatalf("an admission rescanned an unchanged store of 20000 entries: %v", took)
	}
}

// F6: a refusal after bytes became durable reports an unknown effect, not none (the review's probe, inverted).
func TestBlobRefusalAfterAWriteHasAnEffect(t *testing.T) {
	s, _ := testBlobStore(t, 1<<30)
	h := blobHandler(s)
	body := bytes.Repeat([]byte{'x'}, blobPutBytes+1)
	d := digestOf(bytes.Repeat([]byte{'x'}, 2*blobPutBytes))
	c := blobCall("put", d.String(), "--size", "16777216", "--offset", "0")
	c.Stdin = bytes.NewReader(body)
	out, _ := h(t.Context(), c)
	st, _ := s.stat(t.Context(), 1000, d)
	if out.Err == nil || out.Err.Effect == wire.EffectNone || st.Offset == 0 {
		t.Fatalf("refusal %+v with durable offset %d", out.Err, st.Offset)
	}
}

// F7: a listing taken before a commit still charges the committed blob once.
func TestBlobScanChargesABlobCommittedMidScan(t *testing.T) {
	s, _ := testBlobStore(t, 1<<30)
	data := bytes.Repeat([]byte("c"), 10000)
	d := digestOf(data)
	part := plant(t, s, partName(d, int64(len(data))), data, 0o600)
	dir := filepath.Dir(part)
	entries, err := os.ReadDir(dir)
	if err != nil {
		t.Fatal(err)
	}
	if rerr := os.Rename(part, filepath.Join(dir, d.String())); rerr != nil { // the commit lands after the listing
		t.Fatal(rerr)
	}
	m, err := scanEntries(t.Context(), dir, entries, 4096, time.Now())
	if err != nil || m.owner.bytes == 0 || m.complete.bytes == 0 {
		t.Fatalf("a blob committed mid-scan was not charged: %+v %v", m, err)
	}
}

// F8: get refuses a non-regular file and does not follow a symlink.
func TestBlobOpenRefusesNonRegularAndSymlinks(t *testing.T) {
	s, _ := testBlobStore(t, 1<<30)
	dir, _ := s.dir(1)
	fifo := digestOf([]byte("fifo"))
	if err := syscall.Mkfifo(filepath.Join(dir, fifo.String()), 0o400); err != nil {
		t.Fatal(err)
	}
	done := make(chan error, 1)
	go func() {
		f, err := s.open(1, fifo)
		if f != nil {
			_ = f.Close()
		}
		done <- err
	}()
	select {
	case err := <-done:
		if !errors.Is(err, errBlobStore) {
			t.Fatalf("a FIFO blob: %v", err)
		}
	case <-time.After(3 * time.Second):
		t.Fatal("get blocked on a FIFO")
	}
	target := plant(t, s, "target", []byte("t"), 0o400)
	link := digestOf([]byte("link"))
	if err := os.Symlink(target, filepath.Join(dir, link.String())); err != nil {
		t.Fatal(err)
	}
	if f, err := s.open(1, link); err == nil {
		_ = f.Close()
		t.Fatal("get followed a symlink")
	}
}

// F9: recovery never races a live writer; the remaining store and handler guards.
func TestBlobRecoveryLeavesALiveWriterAlone(t *testing.T) {
	s, budget := testBlobStore(t, 1<<30)
	old := plant(t, s, partName(digestOf([]byte("live")), 50), []byte("abc"), 0o600)
	aged := time.Now().Add(-3 * blobPartialTTL)
	_ = os.Chtimes(old, aged, aged)
	lockFile(t, old)
	budget.blobLedger().dirty(blobDirPrefix + "1")
	hold := take(t)(budget.reserve(t.Context(), s.state, "a", 1, 1, -1))
	budget.release(hold)
	if _, err := os.Lstat(old); err != nil {
		t.Fatal("the reaper removed a partial under a live writer's lock")
	}
	whole := []byte("whole and locked")
	path := plant(t, s, partName(digestOf(whole), int64(len(whole))), whole, 0o600)
	lockFile(t, path)
	if _, err := s.stat(t.Context(), 1, digestOf(whole)); !errors.Is(err, errBlobBusy) {
		t.Fatalf("settle took a whole partial from its live writer: %v", err)
	}
}

func TestBlobStoreGuards(t *testing.T) {
	s, _ := testBlobStore(t, 1<<30)
	// put settles a whole partial before writing.
	whole := []byte("already whole")
	plant(t, s, partName(digestOf(whole), int64(len(whole))), whole, 0o600)
	if _, err := s.put(t.Context(), "a", 1, digestOf(whole), int64(len(whole)), 0, bytes.NewReader(whole)); !errors.Is(err, errBlobRange) {
		t.Fatalf("put on a whole partial: %v", err)
	}
	dir, _ := s.dir(1)
	if _, err := os.Lstat(filepath.Join(dir, digestOf(whole).String())); err != nil {
		t.Fatal("put did not settle the whole partial")
	}
	// The empty blob takes no bytes.
	if _, err := s.put(t.Context(), "a", 1, digestOf(nil), 0, 0, bytes.NewReader([]byte("x"))); !errors.Is(err, errBlobInput) {
		t.Fatalf("an empty blob with a byte: %v", err)
	}
	// A partial name in a non-canonical spelling is not a partial.
	odd := digestOf([]byte("odd"))
	plant(t, s, odd.String()+".010.part", []byte("x"), 0o600)
	if st, err := s.stat(t.Context(), 1, odd); err != nil || st != (blobState{}) {
		t.Fatalf("a non-canonical partial name: %+v %v", st, err)
	}
	// A committed name that is not a regular file is refused.
	notfile := digestOf([]byte("dir"))
	if err := os.Mkdir(filepath.Join(dir, notfile.String()), 0o700); err != nil {
		t.Fatal(err)
	}
	if _, err := s.stat(t.Context(), 1, notfile); !errors.Is(err, errBlobStore) {
		t.Fatalf("a directory at a committed name: %v", err)
	}
	// A partial holding more than its declared size is refused.
	over := digestOf([]byte("over"))
	plant(t, s, partName(over, 3), []byte("toolong"), 0o600)
	if _, err := s.stat(t.Context(), 1, over); !errors.Is(err, errBlobStore) {
		t.Fatalf("a partial over its size: %v", err)
	}
	// A mismatch drops its partial at once, whatever stat would later settle.
	wrong := digestOf([]byte("the right bytes"))
	if _, err := s.put(t.Context(), "a", 1, wrong, 15, 0, bytes.NewReader([]byte("the wrong bytes"))); !errors.Is(err, errBlobMismatch) {
		t.Fatalf("a mismatched upload: %v", err)
	}
	if parts, _ := filepath.Glob(filepath.Join(dir, wrong.String()+".*")); len(parts) != 0 {
		t.Fatalf("the mismatched partial was kept: %v", parts)
	}
}

func TestBlobRefusalKindsAndCodes(t *testing.T) {
	for err, want := range map[error]struct {
		kind wire.BlobRefusal
		code wire.Code
	}{
		errBlobBusy:     {wire.BlobRange, wire.CodeBusy},
		errArchiveSpace: {wire.BlobSpace, wire.CodeDenied},
		errBlobStall:    {wire.BlobInterrupted, wire.CodeDeadline},
		errBlobMissing:  {wire.BlobMissing, wire.CodeUsage},
	} {
		out := blobRefusal(err)
		var kind struct {
			Blob string `json:"blob"`
		}
		if out.Err == nil || json.Unmarshal(out.Err.Data, &kind) != nil || kind.Blob != string(want.kind) || out.Err.Code != want.code {
			t.Errorf("%v -> %+v", err, out.Err)
		}
	}
}

// F10: a concurrent burst of remote uploads and resident adds beside a recording never crosses the floor (ruling 23).
func TestBlobMixedConcurrentBurstHoldsTheFloor(t *testing.T) {
	const gib = 1 << 30
	room := uint64(14 * gib)
	s, budget := testBlobStore(t, room)
	// A recording in progress: a real take with its worker's lock held, as record_cleanup_test makes one.
	scope := writeRecordSessionFixture(t, s.state)
	out, yes, whole := "/caller/take", true, int64(lifecycleverbs.TakeCapMB)
	args := &schema.RecordArgs{Out: &out, Background: &yes, MaxMb: &whole} // a take that may be as big as the artifact
	take, err := openRecordDirectory(s.state, principal.Principal{Account: "rec", UID: 3000}, "dev", scope, args)
	if err != nil {
		t.Fatal(err)
	}
	worker, err := take.take.Open("worker.lock")
	must(t, err)
	t.Cleanup(func() { _ = worker.Close() })
	must(t, syscall.Flock(int(worker.Fd()), syscall.LOCK_SH)) //nolint:gosec // G115
	take.Close()
	var mu sync.Mutex
	var admitted uint64
	var wg sync.WaitGroup
	for i := range 8 {
		wg.Go(func() {
			d := digestOf([]byte{byte(i), 'r'})
			if _, err := s.put(context.Background(), "m", uint32(1000+i), d, gib, 0, bytes.NewReader(nil)); err == nil { //nolint:gosec // G115
				mu.Lock()
				admitted += gib
				mu.Unlock()
			}
		})
		wg.Go(func() {
			if _, err := budget.reserve(context.Background(), s.state, "l", uint32(2000+i), 400<<20, -1); err == nil { //nolint:gosec // G115
				mu.Lock()
				admitted += 2 * (400 << 20)
				mu.Unlock()
			}
		})
	}
	wg.Wait()
	recording := holding(takeSize(args), 4096).bytes
	if admitted == 0 || admitted+recording > room {
		t.Fatalf("admitted %d bytes beside a %d-byte recording with %d of room above the floor", admitted, recording, room)
	}
}

// within runs a handler call and fails the test, instead of hanging it, if the call does not return in time.
func within(t *testing.T, h service.Handler, c *service.Request, limit time.Duration) service.Reply {
	t.Helper()
	done := make(chan service.Reply, 1)
	go func() { out, _ := h(t.Context(), c); done <- out }()
	select {
	case out := <-done:
		return out
	case <-time.After(limit):
		t.Fatalf("the call did not return within %v", limit)
		return service.Reply{}
	}
}

// r2 B1: a cancel or deadline while the last byte's hash runs keeps the whole durable upload, and so does a stat whose
// settle is cancelled; only a real mismatch drops a partial.
type cancelOnEOF struct {
	r      io.Reader
	cancel context.CancelFunc
}

func (c cancelOnEOF) Read(p []byte) (int, error) {
	n, err := c.r.Read(p)
	if errors.Is(err, io.EOF) {
		c.cancel()
	}
	return n, err //nolint:wrapcheck // the source's own errors
}

func TestBlobCancelDuringVerifyKeepsTheUpload(t *testing.T) {
	s, _ := testBlobStore(t, 1<<30)
	data := bytes.Repeat([]byte("v"), 4<<20)
	d := digestOf(data)
	size := int64(len(data))
	if _, err := s.put(t.Context(), "a", 1, d, size, 0, bytes.NewReader(data[:size-1])); err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithCancel(t.Context())
	_, err := s.put(ctx, "a", 1, d, size, size-1, cancelOnEOF{r: bytes.NewReader(data[size-1:]), cancel: cancel})
	if !errors.Is(err, context.Canceled) || blobRefusal(err).Err.Effect != wire.EffectUnknown {
		t.Fatalf("a put cancelled while hashing: %v", err)
	}
	if st, statErr := s.stat(t.Context(), 1, d); statErr != nil || !st.Committed {
		t.Fatalf("the whole upload was lost: %+v %v", st, statErr)
	}
	// settle: a whole partial (a crash before the commit), stat with an ended ctx.
	other := bytes.Repeat([]byte("w"), 4<<20)
	od := digestOf(other)
	path := plant(t, s, partName(od, int64(len(other))), other, 0o600)
	_, _ = s.stat(t.Context(), 1, digestOf([]byte("warm"))) // the ledger examines the planted name now, not under the ended ctx
	ended, stop := context.WithCancel(t.Context())
	stop()
	if _, statErr := s.stat(ended, 1, od); !errors.Is(statErr, context.Canceled) {
		t.Fatalf("a cancelled settle answered: %v", statErr)
	}
	if _, statErr := os.Stat(path); statErr != nil {
		t.Fatalf("a cancelled settle dropped the partial: %v", statErr)
	}
	if st, statErr := s.stat(t.Context(), 1, od); statErr != nil || !st.Committed {
		t.Fatalf("the next stat did not settle it: %+v %v", st, statErr)
	}
}

// r2 S1: the stall deadline counts only waits on the client. Every byte is already there while another admission holds
// the ledger for longer than the deadline: the put commits.
func TestBlobStallCountsOnlyClientSilence(t *testing.T) {
	if inOwnProcess(t) { // its second put takes a flock-guarded store
		return
	}
	s, budget := testBlobStore(t, 1<<30)
	s.stall = time.Second // wide margins: the slow client below sends every 0.4 x stall, so compile load cannot flake it
	h := blobHandler(s)
	data := bytes.Repeat([]byte("q"), 256<<10)
	c := blobCall("put", digestOf(data).String(), "--size", strconv.Itoa(len(data)), "--offset", "0")
	c.Stdin = bytes.NewReader(data)
	budget.mu.Lock()
	go func() { time.Sleep(3 * time.Second); budget.mu.Unlock() }()
	if out := within(t, h, c, 10*time.Second); out.Err != nil {
		t.Fatalf("back-pressure counted as silence: %+v", out.Err)
	}
	// A slow but honest client (a byte every 0.4 x stall) completes.
	slow := []byte("slowly")
	pr, pw := io.Pipe()
	go func() {
		for i := range slow {
			time.Sleep(400 * time.Millisecond)
			_, _ = pw.Write(slow[i : i+1])
		}
		_ = pw.Close()
	}()
	c = blobCall("put", digestOf(slow).String(), "--size", strconv.Itoa(len(slow)), "--offset", "0")
	c.Stdin = pr
	if out := within(t, h, c, 10*time.Second); out.Err != nil {
		t.Fatalf("a slow honest client: %+v", out.Err)
	}
}

// r2 S2: an admission that fits only once eviction has made room is admitted in the same call: eviction marks the
// ledger's cached scan stale before the space check reads it.
func TestBlobEvictionMakesRoomInTheSameAdmission(t *testing.T) {
	const (
		gib = 1 << 30
		mib = 1 << 20
	)
	s, budget := testBlobStore(t, 1000*gib)
	budget.uidLimit, s.uidBytes = testUIDBytes, blobUIDBytes>>10
	sparseBlob(t, s, 1, "old cache", 19*mib)
	dir, _ := s.dir(1)
	old := time.Now().Add(-2 * blobPinTTL)
	must(t, os.Chtimes(filepath.Join(dir, digestOf([]byte("old cache")).String()), old, old))
	hold := take(t)(budget.reserve(t.Context(), s.state, "a", 1, 1, -1)) // the ledger caches the member's 19 MiB
	budget.release(hold)
	if _, err := s.put(t.Context(), "a", 1, digestOf([]byte("new")), 2*mib, 0, bytes.NewReader(nil)); err != nil {
		t.Fatalf("an admission that fits after eviction: %v", err)
	}
}

// r2 R8, kept as an invariant: the ledger's cached usage equals a fresh scan after random operations by several members.
func TestBlobLedgerCacheMatchesAFreshScan(t *testing.T) {
	s, budget := testBlobStore(t, 100<<30)
	rng := rand.New(rand.NewSource(7)) //nolint:gosec // a reproducible test sequence
	blobs := make([][]byte, 40)
	for i := range blobs {
		blobs[i] = bytes.Repeat([]byte{byte(i)}, 1+rng.Intn(20000))
	}
	s.uidBytes = 60000
	clock := time.Now()
	s.now = func() time.Time { return clock }
	budget.clock = s.now
	for step := range 400 {
		uid := uint32(1 + rng.Intn(3)) //nolint:gosec // small
		data := blobs[rng.Intn(40)]
		d := digestOf(data)
		switch rng.Intn(6) {
		case 0, 1, 2:
			st, _ := s.stat(t.Context(), uid, d)
			end := st.Offset + int64(1+rng.Intn(len(data)))
			if st.Size != int64(len(data)) {
				st.Offset = 0
				end = int64(1 + rng.Intn(len(data)))
			}
			end = min(end, int64(len(data)))
			_, _ = s.put(t.Context(), "a", uid, d, int64(len(data)), st.Offset, bytes.NewReader(data[st.Offset:end]))
		case 3:
			if f, err := s.open(uid, d); err == nil {
				_ = f.Close()
			}
		case 4:
			clock = clock.Add(time.Duration(rng.Intn(40)) * time.Minute)
		case 5:
			h, _ := budget.reserve(t.Context(), s.state, "r", 50, 1, -1)
			budget.release(h)
		}
		budget.mu.Lock()
		cached, err := budget.blobs.usage(t.Context(), s.state, uid, 4096, clock)
		var fresh blobLedgerCache
		want, err2 := fresh.usage(t.Context(), s.state, uid, 4096, clock)
		budget.mu.Unlock()
		if err != nil || err2 != nil || cached != want {
			t.Fatalf("step %d: cached %+v != fresh %+v (%v %v)", step, cached, want, err, err2)
		}
	}
}

// r2 L1: partials idle past the TTL do not hold the entry cap against their own member.
func TestBlobIdlePartialsDoNotHoldTheEntryCap(t *testing.T) {
	s, _ := testBlobStore(t, 1<<30)
	s.uidEntries = 3
	old := time.Now().Add(-2 * blobPartialTTL)
	for i := range 3 {
		must(t, os.Chtimes(plant(t, s, partName(digestOf([]byte{byte(i)}), 100), []byte("x"), 0o600), old, old))
	}
	b := []byte("new")
	if st, err := s.put(t.Context(), "a", 1, digestOf(b), 3, 0, bytes.NewReader(b)); err != nil || !st.Committed {
		t.Fatalf("own admission at the cap with three idle partials: %+v %v", st, err)
	}
}

// r2 L2: a stat that finds a committed blob pins it, so a client that skips the upload does not lose it to the next
// slot's eviction.
func TestBlobStatPinsACommittedBlob(t *testing.T) {
	s, _ := testBlobStore(t, 1000<<30)
	s.uidBytes = blobUIDBytes >> 10
	sparseBlob(t, s, 1, "cached", 3<<20)
	dir, _ := s.dir(1)
	old := time.Now().Add(-2 * blobPinTTL)
	must(t, os.Chtimes(filepath.Join(dir, digestOf([]byte("cached")).String()), old, old))
	if st, _ := s.stat(t.Context(), 1, digestOf([]byte("cached"))); !st.Committed {
		t.Fatal("setup")
	}
	if _, err := s.put(t.Context(), "a", 1, digestOf([]byte("slot2")), 2<<20, 0, bytes.NewReader(nil)); err != nil {
		t.Fatal(err)
	}
	if st, _ := s.stat(t.Context(), 1, digestOf([]byte("cached"))); !st.Committed {
		t.Fatal("a blob the client found committed was evicted by its next slot")
	}
}

// r2 L6: concurrent puts of the empty blob all commit.
func TestBlobConcurrentEmptyPuts(t *testing.T) {
	s, _ := testBlobStore(t, 1<<30)
	errs := make(chan error, 8)
	for range 8 {
		go func() {
			st, err := s.put(t.Context(), "a", 1, digestOf(nil), 0, 0, bytes.NewReader(nil))
			if err == nil && !st.Committed {
				err = errors.New("not committed")
			}
			errs <- err
		}()
	}
	for range 8 {
		if err := <-errs; err != nil && !errors.Is(err, errBlobRange) { // range: committed by another meanwhile
			t.Error(err)
		}
	}
	entries, _ := os.ReadDir(filepath.Dir(plant(t, s, "probe", nil, 0o600)))
	for _, e := range entries {
		if strings.HasPrefix(e.Name(), ".empty-") {
			t.Errorf("left %s", e.Name())
		}
	}
}
