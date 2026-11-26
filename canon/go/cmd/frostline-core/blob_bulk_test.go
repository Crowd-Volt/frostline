package main

import (
	"bytes"
	"crypto/rand"
	"errors"
	"fmt"
	"io"
	"maps"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"
)

func putWhole(t testing.TB, s *blobStore, uid uint32, data []byte) {
	t.Helper()
	for off := int64(0); ; {
		end := min(int64(len(data)), off+blobPutBytes)
		st, err := s.put(t.Context(), "a", uid, digestOf(data), int64(len(data)), off, bytes.NewReader(data[off:end]))
		if err != nil {
			t.Fatalf("put %d bytes at %d: %v", len(data), off, err)
		}
		if st.Committed {
			return
		}
		off = st.Offset
	}
}

func scans(b *archiveBudget) int {
	b.blobs.mu.Lock()
	defer b.blobs.mu.Unlock()
	return b.blobs.scans
}

// A bulk upload walks the member's store once (its first admission), not once or twice per admission: each later
// admission re-examines only the entries that changed.
func TestBlobBulkPutWalksTheStoreOnce(t *testing.T) {
	s, budget := testBlobStore(t, 1<<30)
	for i := range 200 {
		putWhole(t, s, 1, []byte(fmt.Sprintf("blob %d", i)))
	}
	if n := scans(budget); n != 1 {
		t.Fatalf("%d whole-store walks for 200 admissions, want 1", n)
	}
	// Another member's admissions do not walk this member's store again either.
	for i := range 20 {
		putWhole(t, s, 2, []byte(fmt.Sprintf("other %d", i)))
	}
	if n := scans(budget); n != 2 {
		t.Fatalf("%d whole-store walks after a second member's first admission, want 2", n)
	}
}

// A single-request blob costs one sync, of the sealed file (root's ruling A: no directory sync after the rename); a blob
// of two requests adds the first request's file and directory syncs, which make its acknowledged offset resumable.
func TestBlobSyncsPerBlob(t *testing.T) {
	s, _ := testBlobStore(t, 1<<30)
	var mu sync.Mutex
	var synced []string
	syncHook = func(path string) { mu.Lock(); synced = append(synced, filepath.Base(path)); mu.Unlock() }
	t.Cleanup(func() { syncHook = nil })
	small := []byte("one request")
	putWhole(t, s, 1, small)
	dir, _ := s.dir(1)
	if want := []string{partName(digestOf(small), int64(len(small)))}; !equalStrings(synced, want) {
		t.Fatalf("syncs for a one-request blob: %v, want %v", synced, want)
	}
	synced = nil
	big := make([]byte, blobPutBytes+1)
	if _, err := rand.Read(big); err != nil {
		t.Fatal(err)
	}
	putWhole(t, s, 1, big)
	part, store := partName(digestOf(big), int64(len(big))), filepath.Base(dir)
	if want := []string{part, store, part}; !equalStrings(synced, want) {
		t.Fatalf("syncs for a two-request blob: %v, want %v", synced, want)
	}
}

func equalStrings(a, b []string) bool { return strings.Join(a, "\n") == strings.Join(b, "\n") }

// Eviction plans from the cache but re-checks each candidate on disk: a blob pinned or replaced after the cache saw it is
// kept, and the next candidate goes instead.
func TestBlobEvictRechecksCandidates(t *testing.T) {
	for _, tc := range []struct {
		change func(t *testing.T, path string)
		name   string
	}{
		{name: "pinned", change: func(t *testing.T, path string) {
			now := time.Now()
			must(t, os.Chtimes(path, now, now))
		}},
		{name: "replaced", change: func(t *testing.T, path string) {
			tmp := path + ".new"
			must(t, os.WriteFile(tmp, []byte("blob a"), 0o400))
			old := time.Now().Add(-4 * blobPinTTL)
			must(t, os.Chtimes(tmp, old, old))
			must(t, os.Rename(tmp, path))
		}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			s, budget := testBlobStore(t, 1<<30)
			a, b := []byte("blob a"), []byte("blob b")
			putWhole(t, s, 1, a)
			putWhole(t, s, 1, b)
			dir, _ := s.dir(1)
			for i, blob := range [][]byte{a, b} { // both unpinned, a the older
				when := time.Now().Add(-time.Duration(3-i) * blobPinTTL)
				must(t, os.Chtimes(filepath.Join(dir, digestOf(blob).String()), when, when))
				s.changed(dir, digestOf(blob).String())
			}
			budget.mu.Lock()
			_, err := budget.blobs.usage(t.Context(), s.state, 1, 4096, time.Now()) // the cache sees both unpinned
			budget.mu.Unlock()
			must(t, err)
			tc.change(t, filepath.Join(dir, digestOf(a).String())) // behind the cache's back
			s.uidBytes = 12                                        // the incoming 6 bytes need one 6-byte blob to go
			putWhole(t, s, 1, []byte("blob c"))
			if _, err := os.Lstat(filepath.Join(dir, digestOf(a).String())); err != nil {
				t.Fatalf("the %s blob was evicted: %v", tc.name, err)
			}
			if _, err := os.Lstat(filepath.Join(dir, digestOf(b).String())); err == nil {
				t.Fatal("the next candidate was kept: the store is over its share")
			}
		})
	}
}

// The per-entry cache equals a fresh walk, entry by entry, after random puts, pins, stats, evictions and clock steps by
// several members (R8 extended).
func TestBlobLedgerEntriesMatchAFreshScan(t *testing.T) {
	s, budget := testBlobStore(t, 100<<30)
	s.uidBytes, s.uidEntries = 50000, 12
	clock := time.Now()
	s.now = func() time.Time { return clock }
	budget.clock = s.now
	blobs := make([][]byte, 30)
	for i := range blobs {
		blobs[i] = bytes.Repeat([]byte{byte(i)}, 1+(i*7919)%20000)
	}
	for step := range 600 {
		uid := uint32(1 + step%3) //nolint:gosec // small
		data := blobs[(step*31+step/7)%len(blobs)]
		switch step % 5 {
		case 0, 1:
			st, _ := s.stat(t.Context(), uid, digestOf(data))
			end := min(int64(len(data)), st.Offset+int64(1+step*13%len(data)))
			if st.Size != int64(len(data)) {
				st.Offset, end = 0, min(int64(len(data)), int64(1+step*13%len(data)))
			}
			_, _ = s.put(t.Context(), "a", uid, digestOf(data), int64(len(data)), st.Offset, bytes.NewReader(data[st.Offset:end]))
		case 2:
			if f, err := s.open(uid, digestOf(data)); err == nil {
				_ = f.Close()
			}
		case 3:
			_, _ = s.stat(t.Context(), uid, digestOf(data))
		case 4:
			clock = clock.Add(time.Duration(step%50) * time.Minute)
		}
		budget.mu.Lock()
		cached, err := budget.blobs.usage(t.Context(), s.state, uid, 4096, clock)
		var fresh blobLedgerCache
		want, err2 := fresh.usage(t.Context(), s.state, uid, 4096, clock)
		budget.blobs.mu.Lock()
		for name, m := range budget.blobs.members {
			f := fresh.members[name]
			if f == nil || !maps.Equal(m.files, f.files) || !maps.Equal(m.parts, f.parts) {
				t.Errorf("step %d: store %s cached entries differ from a fresh walk", step, name)
			}
		}
		budget.blobs.mu.Unlock()
		budget.mu.Unlock()
		if err != nil || err2 != nil || cached != want {
			t.Fatalf("step %d: cached %+v != fresh %+v (%v %v)", step, cached, want, err, err2)
		}
		if t.Failed() {
			t.FailNow()
		}
	}
}

// BenchmarkBlobFirstPush stores n new small blobs, as a first push does, through the real put path (admission, ledger,
// eviction plan, write, verify, commit, syncs). Recorded on dev-box (ZFS at 95%, 2026-11-25, two runs): 4.67 and
// 4.88 ms per blob, nearly all of it the two syncs (about 2.8 ms each there); before S1c the walks alone made it O(n).
func BenchmarkBlobFirstPush(b *testing.B) {
	const n = 3022
	data := make([][]byte, n)
	for i := range data {
		data[i] = []byte(fmt.Sprintf("file %d %s", i, strings.Repeat("x", 4000)))
	}
	for b.Loop() {
		b.StopTimer()
		s, _ := testBlobStore(b, 1<<30)
		b.StartTimer()
		for _, d := range data {
			putWhole(b, s, 1, d)
		}
	}
	b.ReportMetric(float64(b.Elapsed().Microseconds())/float64(b.N*n), "µs/blob")
}

// A change the cache was never told about (none happens in production: only the core writes the store) skews the
// ledger for at most blobRescanEvery.
func TestBlobLedgerRescansWithinTheBound(t *testing.T) {
	s, budget := testBlobStore(t, 1<<30)
	clock := time.Now()
	s.now = func() time.Time { return clock }
	putWhole(t, s, 1, []byte("known"))
	dir, _ := s.dir(1)
	hidden := []byte("hidden")
	must(t, os.WriteFile(filepath.Join(dir, digestOf(hidden).String()), hidden, 0o400)) // not named to the ledger
	usage := func() archiveUsage {
		budget.mu.Lock()
		defer budget.mu.Unlock()
		c, err := budget.blobs.usage(t.Context(), s.state, 1, 4096, clock)
		must(t, err)
		return c.owner
	}
	before := usage()
	clock = clock.Add(blobRescanEvery + time.Second)
	if after := usage(); after.inodes != before.inodes+1 {
		t.Fatalf("after the rescan bound: %+v, before %+v: the unnamed blob is still not charged", after, before)
	}
}

// A partial the cache has not seen yet is never overwritten by a new admission: the put answers "re-read the state", and
// the next stat finds and resumes it.
func TestBlobAdmitDoesNotClobberAnUnseenPartial(t *testing.T) {
	s, _ := testBlobStore(t, 1<<30)
	putWhole(t, s, 1, []byte("warm the cache"))
	dir, _ := s.dir(1)
	data := []byte("resume me")
	d := digestOf(data)
	must(t, os.WriteFile(filepath.Join(dir, partName(d, int64(len(data)))), data[:4], 0o600)) // not named to the ledger
	if _, err := s.put(t.Context(), "a", 1, d, int64(len(data)), 0, bytes.NewReader(data)); !errors.Is(err, errBlobRange) {
		t.Fatalf("an admission over an unseen partial: %v", err)
	}
	if st, err := s.stat(t.Context(), 1, d); err != nil || st.Offset != 4 || st.Size != int64(len(data)) {
		t.Fatalf("the unseen partial after the refused admission: %+v %v", st, err)
	}
}

// A change that names no entry makes the next admission walk the whole store.
func TestBlobNamelessChangeRescans(t *testing.T) {
	s, budget := testBlobStore(t, 1<<30)
	putWhole(t, s, 1, []byte("known"))
	dir, _ := s.dir(1)
	hidden := []byte("hidden")
	must(t, os.WriteFile(filepath.Join(dir, digestOf(hidden).String()), hidden, 0o400))
	s.changed(dir)
	budget.mu.Lock()
	c, err := budget.blobs.usage(t.Context(), s.state, 1, 4096, time.Now())
	budget.mu.Unlock()
	if err != nil || c.owner.inodes != 2 {
		t.Fatalf("after a nameless change: %+v %v, want both blobs charged", c.owner, err)
	}
}

// Pinned bytes do not count toward the share eviction enforces: a store whose pinned blobs fill most of its share evicts
// no unpinned blob while the unpinned ones and the incoming fit.
func TestBlobPinnedBytesDoNotForceEviction(t *testing.T) {
	s, _ := testBlobStore(t, 1<<30)
	s.uidBytes = 100
	pinned := bytes.Repeat([]byte("p"), 80)
	old1, old2 := bytes.Repeat([]byte("1"), 10), bytes.Repeat([]byte("2"), 10)
	for _, b := range [][]byte{pinned, old1, old2} {
		putWhole(t, s, 1, b)
	}
	dir, _ := s.dir(1)
	when := time.Now().Add(-2 * blobPinTTL)
	for _, b := range [][]byte{old1, old2} {
		must(t, os.Chtimes(filepath.Join(dir, digestOf(b).String()), when, when))
		s.changed(dir, digestOf(b).String())
	}
	putWhole(t, s, 1, bytes.Repeat([]byte("n"), 10)) // unpinned 20 + incoming 10 fit the 100-byte share
	for _, b := range [][]byte{old1, old2} {
		if _, err := os.Lstat(filepath.Join(dir, digestOf(b).String())); err != nil {
			t.Fatalf("an unpinned blob was evicted, as if the 80 pinned bytes counted toward the share: %v", err)
		}
	}
}

// The digest -> partial index follows the store: a partial is indexed while it is written and gone once it commits.
func TestBlobPartialIndexFollowsCommits(t *testing.T) {
	s, budget := testBlobStore(t, 1<<30)
	data := []byte("written in two requests")
	d := digestOf(data)
	indexed := func() bool {
		budget.mu.Lock()
		defer budget.mu.Unlock()
		_, err := budget.blobs.usage(t.Context(), s.state, 1, 4096, time.Now())
		must(t, err)
		budget.blobs.mu.Lock()
		defer budget.blobs.mu.Unlock()
		_, ok := budget.blobs.members[blobDirPrefix+"1"].parts[d]
		return ok
	}
	if _, err := s.put(t.Context(), "a", 1, d, int64(len(data)), 0, bytes.NewReader(data[:5])); err != nil {
		t.Fatal(err)
	}
	if !indexed() {
		t.Fatal("a partial being written is not indexed")
	}
	if st, err := s.put(t.Context(), "a", 1, d, int64(len(data)), 5, bytes.NewReader(data[5:])); err != nil || !st.Committed {
		t.Fatalf("the second request: %+v %v", st, err)
	}
	if indexed() {
		t.Fatal("a committed blob is still indexed as a partial")
	}
}

// An assembly syncs its output once and then the directory, before it answers "committed": a committed assembly
// survives a crash (ruling A, condition 1).
func TestBlobAssemblySyncsItsName(t *testing.T) {
	s, _ := testBlobStore(t, 1<<30)
	md := putCorpus(t, s, 1000, corpusTree())
	var synced []string
	syncHook = func(path string) { synced = append(synced, filepath.Base(path)) }
	t.Cleanup(func() { syncHook = nil })
	if _, _, err := s.assemble(t.Context(), "alice", 1000, md); err != nil {
		t.Fatal(err)
	}
	dir, _ := s.dir(1000)
	if len(synced) != 2 || !strings.HasSuffix(synced[0], blobAsmSuffix) || synced[1] != filepath.Base(dir) {
		t.Fatalf("assembly syncs %v, want its .asm file then the store directory", synced)
	}
	// A reused assembly answers "committed" only after the directory is synced again: its name may be a later put's.
	synced = nil
	if _, _, err := s.assemble(t.Context(), "alice", 1000, md); err != nil {
		t.Fatal(err)
	}
	if len(synced) != 1 || synced[0] != filepath.Base(dir) {
		t.Fatalf("reused assembly syncs %v, want the store directory", synced)
	}
}

// The crash model of ruling A. The bytes are synced before the name, and the directory is not synced after the rename,
// so a power loss leaves one of these states for a blob whose put was acknowledged. A new process (empty ledger)
// recovers each without ever serving wrong bytes: whole partials are verified and committed, a lost name reads as absent
// and need asks for it again, and a torn partial is dropped or resumed.
func TestBlobCrashModel(t *testing.T) {
	data := []byte("acknowledged before the crash")
	d := digestOf(data)
	size := int64(len(data))
	for _, tc := range []struct {
		plant     func(t *testing.T, dir string)
		name      string
		committed bool // after recovery; otherwise absent or partial, and need lists it
	}{
		// Killed between the sync and the rename, or after a rename the directory never made durable: both leave the
		// synced whole partial under its partial name (one state, REVIEW-1571-r1 Q5).
		{name: "the rename not made or lost: the synced whole partial", committed: true,
			plant: func(t *testing.T, dir string) {
				must(t, os.WriteFile(filepath.Join(dir, partName(d, size)), data, 0o400))
			}},
		{name: "the rename kept", committed: true,
			plant: func(t *testing.T, dir string) { must(t, os.WriteFile(filepath.Join(dir, d.String()), data, 0o400)) }},
		{name: "killed before the new partial's name reached disk: nothing left",
			plant: func(t *testing.T, dir string) {}},
		{name: "killed mid-write of an unsynced request: a short partial",
			plant: func(t *testing.T, dir string) {
				must(t, os.WriteFile(filepath.Join(dir, partName(d, size)), data[:7], 0o600))
			}},
		{name: "killed mid-write of an unsynced request: whole length, zeroed tail",
			plant: func(t *testing.T, dir string) {
				torn := append(append([]byte{}, data[:7]...), make([]byte, len(data)-7)...)
				must(t, os.WriteFile(filepath.Join(dir, partName(d, size)), torn, 0o600))
			}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			s, _ := testBlobStore(t, 1<<30) // the restarted core: nothing cached
			manifest := manifestOf([]corpusEntry{{path: "f", mode: 0o644, data: data}})
			md := putBlob(t, s, 1000, manifest)
			dir, _ := s.dir(1000)
			tc.plant(t, dir)
			s.changed(dir) // planted behind the ledger's back, as a crash leaves it before the restart
			missing, err := s.need(t.Context(), 1000, md)
			must(t, err)
			st, err := s.stat(t.Context(), 1000, d)
			must(t, err)
			if st.Committed != tc.committed || (len(missing) == 0) != tc.committed {
				t.Fatalf("recovered %+v, need %v: want committed=%v", st, missing, tc.committed)
			}
			if st.Committed {
				f, err := s.open(1000, d)
				must(t, err)
				got, _ := io.ReadAll(f)
				_ = f.Close()
				if !bytes.Equal(got, data) {
					t.Fatalf("a recovered blob serves %q", got)
				}
				return
			}
			// The client re-sends what need asked for, from the durable offset it reads.
			if _, err := s.put(t.Context(), "a", 1000, d, size, st.Offset, bytes.NewReader(data[st.Offset:])); err != nil {
				t.Fatalf("resuming at %d: %v", st.Offset, err)
			}
			if st, err := s.stat(t.Context(), 1000, d); err != nil || !st.Committed {
				t.Fatalf("after the re-upload: %+v %v", st, err)
			}
		})
	}
}

// The crash model of an assembly, derived from its sync order (REVIEW-1571-r1 Q5). The test first records the syncs an
// assembly makes: its .asm file, then the store directory, and only then the answer. A crash can therefore leave each
// name either at or after its last sync, which is these states: a torn .asm (killed before the file sync), a whole
// .asm (killed after it but before the rename reached disk, or with the rename lost), or the output under its name
// (the directory sync done). A restarted core (empty cache, empty reuse map) never serves a wrong output: a leftover
// .asm, whole or torn, is reaped on sight because assemblies do not resume, the output is absent, and assembling again
// gives the same blob; a kept output is committed and serves the corpus bytes.
func TestBlobAssemblyCrashModel(t *testing.T) {
	src, _ := testBlobStore(t, 1<<30)
	md := putCorpus(t, src, 1000, corpusTree())
	var synced []string
	syncHook = func(path string) { synced = append(synced, filepath.Base(path)) }
	out, size, err := src.assemble(t.Context(), "alice", 1000, md)
	syncHook = nil
	must(t, err)
	srcDir, _ := src.dir(1000)
	if len(synced) != 2 || !strings.HasSuffix(synced[0], blobAsmSuffix) || synced[1] != filepath.Base(srcDir) {
		t.Fatalf("assembly syncs %v: the states below assume the .asm file, then the directory", synced)
	}
	tarBytes, err := os.ReadFile(filepath.Join(srcDir, out.String())) //nolint:gosec // test store
	must(t, err)
	asm := asmName(strings.Repeat("ab", 16), size)
	for _, tc := range []struct {
		plant func(t *testing.T, dir string)
		name  string
		kept  bool
	}{
		{name: "killed before the file sync: a torn .asm", plant: func(t *testing.T, dir string) {
			torn := append(append([]byte{}, tarBytes[:len(tarBytes)/2]...), make([]byte, len(tarBytes)-len(tarBytes)/2)...)
			must(t, os.WriteFile(filepath.Join(dir, asm), torn, 0o600))
		}},
		{name: "the rename not made or lost: a whole .asm", plant: func(t *testing.T, dir string) {
			must(t, os.WriteFile(filepath.Join(dir, asm), tarBytes, 0o600))
		}},
		{name: "the directory synced: the output kept", kept: true, plant: func(t *testing.T, dir string) {
			must(t, os.WriteFile(filepath.Join(dir, out.String()), tarBytes, 0o400))
		}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			s, _ := testBlobStore(t, 1<<30) // the restarted core
			putCorpus(t, s, 1000, corpusTree())
			dir, _ := s.dir(1000)
			tc.plant(t, dir)
			s.changed(dir)
			st, err := s.stat(t.Context(), 1000, out)
			must(t, err)
			if st.Committed != tc.kept {
				t.Fatalf("output after restart: %+v, want committed=%v", st, tc.kept)
			}
			for _, name := range storeNames(t, s) {
				if strings.HasSuffix(name, blobAsmSuffix) {
					t.Fatalf("a crashed assembly was kept: %s", name)
				}
			}
			again, _, err := s.assemble(t.Context(), "alice", 1000, md)
			if err != nil || again != out {
				t.Fatalf("assembling again: %s %v", again, err)
			}
			f, err := s.open(1000, out)
			must(t, err)
			got, _ := io.ReadAll(f)
			_ = f.Close()
			if !bytes.Equal(got, tarBytes) {
				t.Fatal("the recovered output differs from the assembly")
			}
		})
	}
}

// A simple-fold-only pair (s and LONG S) is refused as a case collision, by the namespace check itself and not by the
// tree-size backstop behind it.
func TestManifestFoldCollisionIsNamed(t *testing.T) {
	t.Parallel()
	_, err := parseManifest(t.Context(), []byte(`{"v":1,"entries":[{"path":"s","dir":true},{"path":"ſ","dir":true}]}`))
	if !errors.Is(err, errBlobInput) || !strings.Contains(err.Error(), "differ only in case") {
		t.Fatalf("s and LONG S: %v", err)
	}
}
