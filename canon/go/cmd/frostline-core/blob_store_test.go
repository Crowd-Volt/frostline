package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"golang.org/x/sys/unix"

	"frostline/adapters/hostfacts"
	"frostline/api/wire"
	"frostline/service"
)

func testBlobStore(t testing.TB, free uint64) (*blobStore, *archiveBudget) {
	t.Helper()
	budget := &archiveBudget{team: hostfacts.Team{Says: func() bool { return false }}, probe: func(string) (archiveUsage, uint64, error) {
		return archiveUsage{bytes: archiveDiskFloor + free, inodes: archiveInodeFloor + 100000}, 4096, nil
	}}
	return newBlobStore(t.TempDir(), budget), budget
}

func digestOf(b []byte) blobDigest { return sha256.Sum256(b) }

func TestBlobPutResumesCommitsAndOpens(t *testing.T) {
	s, budget := testBlobStore(t, 1<<30)
	data := []byte("hello blob store")
	d := digestOf(data)
	st, err := s.put(t.Context(), "alice", 1000, d, int64(len(data)), 0, bytes.NewReader(data[:5]))
	if err != nil || st.Committed || st.Offset != 5 || st.state() != "partial" {
		t.Fatalf("first put: %+v %v", st, err)
	}
	// A restarted core finds the durable offset on disk.
	restarted := newBlobStore(s.state, budget)
	if st, err = restarted.stat(t.Context(), 1000, d); err != nil || st.Offset != 5 || st.Size != int64(len(data)) {
		t.Fatalf("stat after restart: %+v %v", st, err)
	}
	if st, err = restarted.put(t.Context(), "alice", 1000, d, int64(len(data)), 5, bytes.NewReader(data[5:])); err != nil || !st.Committed {
		t.Fatalf("final put: %+v %v", st, err)
	}
	f, err := restarted.open(1000, d)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = f.Close() }()
	got, _ := io.ReadAll(f)
	info, err := f.Stat()
	if err != nil {
		t.Fatal(err)
	}
	if !bytes.Equal(got, data) || info.Mode() != 0o400 {
		t.Fatalf("committed blob %q mode %v", got, info.Mode())
	}
	// Another member's store does not have it.
	if _, err := restarted.open(1001, d); !errors.Is(err, errBlobMissing) {
		t.Fatalf("another member opened the blob: %v", err)
	}
}

func TestBlobPutRefusals(t *testing.T) {
	s, _ := testBlobStore(t, 1<<30)
	data := []byte("0123456789")
	d := digestOf(data)
	if _, err := s.put(t.Context(), "a", 1, d, 10, 3, bytes.NewReader(data[3:])); !errors.Is(err, errBlobRange) {
		t.Errorf("a put past an absent blob: %v", err)
	}
	if _, err := s.put(t.Context(), "a", 1, d, 10, 0, bytes.NewReader(data[:4])); err != nil {
		t.Fatal(err)
	}
	if _, err := s.put(t.Context(), "a", 1, d, 10, 2, bytes.NewReader(data[2:])); !errors.Is(err, errBlobRange) {
		t.Errorf("a put behind the durable offset: %v", err)
	}
	if _, err := s.put(t.Context(), "a", 1, d, 10, 4, bytes.NewReader(append(data[4:], 'x'))); !errors.Is(err, errBlobInput) {
		t.Errorf("a put past the declared size: %v", err)
	}
	if _, err := s.put(t.Context(), "a", 1, d, -1, 0, bytes.NewReader(nil)); !errors.Is(err, errBlobInput) {
		t.Errorf("a negative size: %v", err)
	}
	if _, err := s.put(t.Context(), "a", 1, d, blobMaxBytes+1, 0, bytes.NewReader(nil)); !errors.Is(err, errBlobTooLarge) {
		t.Errorf("a size over the blob cap: %v", err)
	}
	if _, err := s.put(t.Context(), "a", 1, digestOf([]byte("x")), 10, -1, bytes.NewReader(nil)); !errors.Is(err, errBlobInput) {
		t.Errorf("a negative offset: %v", err)
	}
	// Bytes that do not hash to the digest are refused and the partial is dropped.
	bad := []byte("not these!")
	other := digestOf([]byte("other bytes"))
	if _, err := s.put(t.Context(), "a", 1, other, 10, 0, bytes.NewReader(bad)); !errors.Is(err, errBlobMismatch) {
		t.Errorf("mismatched content: %v", err)
	}
	if st, err := s.stat(t.Context(), 1, other); err != nil || st != (blobState{}) {
		t.Errorf("a mismatched partial survived: %+v %v", st, err)
	}
	// A committed blob takes no more writes.
	empty := digestOf(nil)
	if st, err := s.put(t.Context(), "a", 1, empty, 0, 0, bytes.NewReader(nil)); err != nil || !st.Committed {
		t.Fatalf("empty blob: %+v %v", st, err)
	}
	if _, err := s.put(t.Context(), "a", 1, empty, 0, 0, bytes.NewReader(nil)); !errors.Is(err, errBlobRange) {
		t.Errorf("a put on a committed blob: %v", err)
	}
	if _, err := s.put(t.Context(), "a", 1, other, 0, 0, bytes.NewReader(nil)); !errors.Is(err, errBlobMismatch) {
		t.Errorf("an empty blob under another digest: %v", err)
	}
}

// A stale partial with a wrong total does not block the digest: a write from the start replaces it.
func TestBlobStalePartialIsReplacedFromTheStart(t *testing.T) {
	s, _ := testBlobStore(t, 1<<30)
	data := []byte("five!")
	d := digestOf(data)
	if _, err := s.put(t.Context(), "a", 1, d, 50, 0, bytes.NewReader([]byte("wrong"))); err != nil {
		t.Fatal(err)
	}
	if _, err := s.put(t.Context(), "a", 1, d, 5, 2, bytes.NewReader(data[2:])); !errors.Is(err, errBlobRange) {
		t.Fatalf("a mid-blob write under another total: %v", err)
	}
	if st, err := s.stat(t.Context(), 1, d); err != nil || st.Size != 50 || st.Offset != 5 {
		t.Fatalf("a refused mid-blob write touched the stale partial: %+v %v", st, err)
	}
	if st, err := s.put(t.Context(), "a", 1, d, 5, 0, bytes.NewReader(data)); err != nil || !st.Committed {
		t.Fatalf("a write from the start did not replace the stale partial: %+v %v", st, err)
	}
	dir, _ := s.dir(1)
	if parts, _ := filepath.Glob(filepath.Join(dir, "*"+blobPartSuffix)); len(parts) != 0 {
		t.Fatalf("partials left: %v", parts)
	}
}

// Two uploads of one blob never interleave: the second is told to re-read the state.
func TestBlobConcurrentPutIsBusy(t *testing.T) {
	s, _ := testBlobStore(t, 1<<30)
	data := []byte("0123456789")
	d := digestOf(data)
	if _, err := s.put(t.Context(), "a", 1, d, 10, 0, bytes.NewReader(data[:2])); err != nil {
		t.Fatal(err)
	}
	dir, _ := s.dir(1)
	f, err := os.OpenFile(filepath.Join(dir, partName(d, 10)), os.O_RDWR, 0) //nolint:gosec // test store
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = f.Close() }()
	if err := unix.Flock(int(f.Fd()), unix.LOCK_EX); err != nil { //nolint:gosec // G115
		t.Fatal(err)
	}
	if _, err := s.put(t.Context(), "a", 1, d, 10, 2, bytes.NewReader(data[2:])); !errors.Is(err, errBlobBusy) {
		t.Fatalf("a put during another upload: %v", err)
	}
	if _, err := s.put(t.Context(), "a", 1, d, 20, 0, bytes.NewReader(nil)); !errors.Is(err, errBlobBusy) {
		t.Fatalf("replacing a partial under upload: %v", err)
	}
}

// Ruling 23: HTTP uploads and resident ingestion share one ledger. A mixed burst never crosses the free-space floor, and an
// abandoned upload (serve killed mid-upload) releases its charge when it is reaped.
func TestBlobAndResidentUploadsShareOneLedger(t *testing.T) {
	const gib = 1 << 30
	s, budget := testBlobStore(t, 3*gib)
	now := time.Now()
	budget.clock = func() time.Time { return now }
	a, b := digestOf([]byte("a")), digestOf([]byte("b"))
	// A remote upload of 2 GiB is admitted: its whole total is charged though no byte has arrived.
	if _, err := s.put(t.Context(), "alice", 1000, a, 2*gib, 0, bytes.NewReader(nil)); err != nil {
		t.Fatalf("first upload: %v", err)
	}
	// A second member's 2 GiB upload would cross the floor.
	if _, err := s.put(t.Context(), "bob", 1001, b, 2*gib, 0, bytes.NewReader(nil)); !errors.Is(err, errArchiveSpace) {
		t.Fatalf("second upload crossed the floor: %v", err)
	}
	// Resident ingestion sees the same charge: an add of 600 MiB (twice that staged) does not fit, one of 400 MiB does.
	if _, err := budget.reserve(t.Context(), s.state, "carol", 1002, 600<<20, -1); !errors.Is(err, errArchiveSpace) {
		t.Fatalf("a resident add crossed the floor beside an upload: %v", err)
	}
	hold, err := budget.reserve(t.Context(), s.state, "carol", 1002, 400<<20, -1)
	if err != nil {
		t.Fatalf("a resident add that fits: %v", err)
	}
	// And the resident reservation now holds back uploads: 1 GiB no longer fits either.
	if _, err := s.put(t.Context(), "bob", 1001, b, gib, 0, bytes.NewReader(nil)); !errors.Is(err, errArchiveSpace) {
		t.Fatalf("an upload crossed the floor beside a resident add: %v", err)
	}
	budget.release(hold)
	// Serve died mid-upload: after the partial TTL the abandoned upload is reaped and its space returns.
	now = now.Add(2 * blobPartialTTL)
	dir, _ := s.dir(1000)
	if err := os.Chtimes(filepath.Join(dir, partName(a, 2*gib)), now.Add(-2*blobPartialTTL), now.Add(-2*blobPartialTTL)); err != nil {
		t.Fatal(err)
	}
	if _, err := s.put(t.Context(), "bob", 1001, b, 2*gib, 0, bytes.NewReader(nil)); err != nil {
		t.Fatalf("an abandoned upload still holds its space: %v", err)
	}
	if st, _ := s.stat(t.Context(), 1000, a); st != (blobState{}) {
		t.Fatalf("the abandoned partial was not reaped: %+v", st)
	}
}

// Unpinned committed blobs leave least recently used first, only as far as the share needs.
func TestBlobStoreEvictsLeastRecentlyUsed(t *testing.T) {
	s, _ := testBlobStore(t, 1<<30)
	blobs := make([][]byte, 3)
	for i := range blobs {
		blobs[i] = bytes.Repeat([]byte{byte('a' + i)}, 40)
	}
	commit := func(b []byte) {
		t.Helper()
		if _, err := s.put(t.Context(), "a", 1, digestOf(b), 40, 0, bytes.NewReader(b)); err != nil {
			t.Fatal(err)
		}
	}
	age := func(b []byte, by time.Duration) {
		dir, _ := s.dir(1)
		when := time.Now().Add(-by)
		_ = os.Chtimes(filepath.Join(dir, digestOf(b).String()), when, when)
		s.changed(dir, digestOf(b).String()) // the ledger caches entries: a change outside the store must be named
	}
	commit(blobs[0])
	commit(blobs[1])
	age(blobs[0], 3*blobPinTTL) // both unpinned, blob 0 the older
	age(blobs[1], 2*blobPinTTL)
	s.uidBytes = 100 // the incoming 40 bytes and both 40-byte blobs need one to go
	commit(blobs[2])
	if st, _ := s.stat(t.Context(), 1, digestOf(blobs[0])); st.Committed {
		t.Fatal("the least recently used blob was kept")
	}
	if st, _ := s.stat(t.Context(), 1, digestOf(blobs[1])); !st.Committed {
		t.Fatal("a more recently used blob was evicted while the older one was enough")
	}
}

// Using a blob pins it: eviction takes the other.
func TestBlobUsePinsAgainstEviction(t *testing.T) {
	s, _ := testBlobStore(t, 1<<30)
	blobs := make([][]byte, 3)
	for i := range blobs {
		blobs[i] = bytes.Repeat([]byte{byte('a' + i)}, 40)
	}
	dir, _ := s.dir(1)
	for _, b := range blobs[:2] {
		if _, err := s.put(t.Context(), "a", 1, digestOf(b), 40, 0, bytes.NewReader(b)); err != nil {
			t.Fatal(err)
		}
	}
	for i, by := range []time.Duration{3 * blobPinTTL, 2 * blobPinTTL} {
		when := time.Now().Add(-by)
		_ = os.Chtimes(filepath.Join(dir, digestOf(blobs[i]).String()), when, when)
	}
	f, err := s.open(1, digestOf(blobs[0])) // blob 0, the oldest, is used now
	if err != nil {
		t.Fatal(err)
	}
	_ = f.Close()
	s.uidBytes = 79
	if _, err := s.put(t.Context(), "a", 1, digestOf(blobs[2]), 40, 0, bytes.NewReader(blobs[2])); err != nil {
		t.Fatal(err)
	}
	if st, _ := s.stat(t.Context(), 1, digestOf(blobs[0])); !st.Committed {
		t.Fatal("a blob just used was evicted")
	}
}

type blobArgs []string

func (a blobArgs) Argv() []string { return a }
func (blobArgs) Sub() string      { return "" }
func (blobArgs) Flags() []string  { return nil }
func (blobArgs) String() string   { return "" }
func blobCall(args ...string) *service.Request {
	c := &service.Request{Args: blobArgs(args), Verb: "_blob", Stdout: io.Discard, Stderr: io.Discard}
	c.Principal.UID, c.Principal.Account = 1000, "alice"
	return c
}

func TestParseBlobArgs(t *testing.T) {
	t.Parallel()
	sha := strings.Repeat("ab", 32)
	for _, ok := range [][]string{{"stat", sha}, {"get", sha}, {"put", sha, "--size", "10", "--offset", "0"}, {"put", sha, "--offset=3", "--size=10"}} {
		if _, err := parseBlobArgs(ok); err != nil {
			t.Errorf("%v: %v", ok, err)
		}
	}
	for _, bad := range [][]string{{}, {"stat"}, {"drop", sha}, {"stat", "AB"}, {"stat", sha, "--size", "1"}, {"put", sha, "--size", "10"},
		{"put", sha, "--size", "-1", "--offset", "0"}, {"put", sha, "--size", "1", "--size", "1", "--offset", "0"},
		{"put", sha, "--size", "01", "--offset", "0"}, {"put", sha, "--size"}, {"stat", sha, "extra"}} {
		if _, err := parseBlobArgs(bad); !errors.Is(err, errBlobInput) {
			t.Errorf("%v accepted", bad)
		}
	}
}

func TestBlobHandlerRoundTrip(t *testing.T) {
	s, _ := testBlobStore(t, 1<<30)
	h := blobHandler(s)
	data := []byte("handler bytes")
	sha := digestOf(data).String()
	state := func(out service.Reply, _ error) string {
		t.Helper()
		var r struct {
			State  string `json:"state"`
			Offset int64  `json:"offset"`
		}
		if out.Err != nil || json.Unmarshal(out.Result, &r) != nil {
			t.Fatalf("outcome %+v", out)
		}
		return r.State
	}
	if got := state(h(t.Context(), blobCall("stat", sha))); got != "absent" {
		t.Fatalf("stat %s", got)
	}
	put := blobCall("put", sha, "--size", "13", "--offset", "0")
	put.Stdin = bytes.NewReader(data)
	if got := state(h(t.Context(), put)); got != "committed" {
		t.Fatalf("put %s", got)
	}
	get := blobCall("get", sha)
	var sent []byte
	get.Artifact = func(a wire.Artifact, f *os.File) error {
		if a.Size != 13 || a.Kind != wire.ArtifactFile {
			t.Errorf("artifact %+v", a)
		}
		var err error
		sent, err = io.ReadAll(f)
		return err
	}
	if out, _ := h(t.Context(), get); out.Code != 0 || !bytes.Equal(sent, data) {
		t.Fatalf("get %+v sent %q", out, sent)
	}
	// Refusals carry their kind for serve.
	for args, kind := range map[string]string{
		"get " + strings.Repeat("cd", 32):                          "missing",
		"put " + sha + " --size 13 --offset 0":                     "range",
		"stat nothex":                                              "input",
		"put " + strings.Repeat("ef", 32) + " --size 3 --offset 0": "mismatch",
	} {
		c := blobCall(strings.Fields(args)...)
		c.Stdin = strings.NewReader("abc")
		out, _ := h(t.Context(), c)
		var d struct {
			Blob string `json:"blob"`
		}
		if out.Err == nil || json.Unmarshal(out.Err.Data, &d) != nil || d.Blob != kind || out.Code == 0 {
			t.Errorf("%s: want %s, got %+v", args, kind, out)
		}
	}
}

// A store directory or a blob another account could reach is refused, never repaired.
func TestBlobStoreRefusesLooseModes(t *testing.T) {
	s, _ := testBlobStore(t, 1<<30)
	root, err := privateRoot(s.state)
	if err != nil {
		t.Fatal(err)
	}
	loose := filepath.Join(root, blobDirPrefix+"1001")
	if err := os.Mkdir(loose, 0o755); err != nil { //nolint:gosec // G301: the refusal under test
		t.Fatal(err)
	}
	if _, err := s.stat(t.Context(), 1001, digestOf(nil)); !errors.Is(err, errBlobStore) {
		t.Fatalf("a group-readable store was used: %v", err)
	}
	data := []byte("sealed")
	if _, err := s.put(t.Context(), "a", 1, digestOf(data), 6, 0, bytes.NewReader(data)); err != nil {
		t.Fatal(err)
	}
	dir, _ := s.dir(1)
	if err := os.Chmod(filepath.Join(dir, digestOf(data).String()), 0o644); err != nil { //nolint:gosec // G302: under test
		t.Fatal(err)
	}
	if f, err := s.open(1, digestOf(data)); !errors.Is(err, errBlobStore) {
		if f != nil {
			_ = f.Close()
		}
		t.Fatalf("a blob whose mode changed was served: %v", err)
	}
}

// sparseBlob plants a committed blob of the given apparent size without writing it: the ledger counts sizes.
func sparseBlob(t *testing.T, s *blobStore, uid uint32, name string, size int64) {
	t.Helper()
	dir, err := s.dir(uid)
	if err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(dir, digestOf([]byte(name)).String())
	f, err := os.OpenFile(path, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0o400) //nolint:gosec // test store
	if err != nil {
		t.Fatal(err)
	}
	if err := errors.Join(f.Truncate(size), f.Close()); err != nil {
		t.Fatal(err)
	}
}

// Committed blobs count against the box and against their own member's share on every admission.
func TestCommittedBlobsCountAgainstTheBoxAndTheOwner(t *testing.T) {
	const (
		gib = 1 << 30
		mib = 1 << 20
		add = 8 << 10 // a resident add of 8 KiB reserves about 2 MiB, mostly its inodes
	)
	s, budget := testBlobStore(t, 1000*gib)
	budget.uidLimit = testUIDBytes
	sparseBlob(t, s, 1001, "others", testBoxBytes-mib)
	if _, err := budget.reserve(t.Context(), s.state, "carol", 1002, add, -1); !errors.Is(err, errArchiveSpace) {
		t.Fatalf("a resident add crossed the box limit beside committed blobs: %v", err)
	}
	s2, budget2 := testBlobStore(t, 1000*gib)
	budget2.uidLimit = testUIDBytes
	sparseBlob(t, s2, 1000, "mine", testUIDBytes-mib/2)
	if _, err := budget2.reserve(t.Context(), s2.state, "alice", 1000, add, -1); !errors.Is(err, errArchiveSpace) {
		t.Fatalf("a member's add crossed its share beside its own blobs: %v", err)
	}
	if _, err := budget2.reserve(t.Context(), s2.state, "bob", 1001, add, -1); err != nil {
		t.Fatalf("another member was charged for alice's blobs: %v", err)
	}
}

// Design rev 2.3: a whole partial left by a crash before its commit is committed when it matches, dropped when it does not.
func TestBlobWholePartialIsSettled(t *testing.T) {
	s, _ := testBlobStore(t, 1<<30)
	dir, err := s.dir(1)
	if err != nil {
		t.Fatal(err)
	}
	good, bad := []byte("all the bytes"), []byte("wrong content")
	for _, plant := range []struct {
		body []byte
		d    blobDigest
	}{{good, digestOf(good)}, {bad, digestOf([]byte("other bytes!!"))}} {
		path := filepath.Join(dir, partName(plant.d, int64(len(plant.body))))
		if err := os.WriteFile(path, plant.body, 0o600); err != nil {
			t.Fatal(err)
		}
	}
	if st, err := s.stat(t.Context(), 1, digestOf(good)); err != nil || !st.Committed {
		t.Fatalf("a whole matching partial: %+v %v", st, err)
	}
	if st, err := s.stat(t.Context(), 1, digestOf([]byte("other bytes!!"))); err != nil || st != (blobState{}) {
		t.Fatalf("a whole mismatched partial: %+v %v", st, err)
	}
	if parts, _ := filepath.Glob(filepath.Join(dir, "*"+blobPartSuffix)); len(parts) != 0 {
		t.Fatalf("partials left: %v", parts)
	}
}
