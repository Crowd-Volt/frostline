package main

import (
	"bytes"
	"context"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	mathrand "math/rand"
	"runtime"

	"golang.org/x/sys/unix"

	"frostline/api/wire"
	"frostline/service"
)

// corpusTree is the S1b corpus case: a tree with every tar shape the assembler writes (directories, an empty
// directory, 0644 and 0755 files, an empty file, a symlink, a path over 100 bytes and a non-ASCII name, which both
// take PAX records, and "a" / "a.txt" / "a/b" for walk order). Recorded against callerio.Snapshot of the same tree on
// disk (#1405 at 991447d83, dirs 0755): 217600 bytes, sha256 corpusSnapshotSHA.
type corpusEntry struct {
	path, link string
	data       []byte
	mode       int64
	dir        bool
}

const corpusSnapshotSHA = "09ffb3cff83fd704c8c3919d3354c57115d64257a9d91389743409b489dcbf88"

func corpusTree() []corpusEntry {
	big := make([]byte, 200_003)
	for i := range big {
		big[i] = byte(i*7 + i>>9)
	}
	return []corpusEntry{
		{path: "Frameworks", dir: true},
		{path: "Frameworks/Empty", dir: true},
		{path: "Frameworks/lib.dylib", mode: 0o755, data: bytes.Repeat([]byte("lib\x00\x01"), 1000)},
		{path: "Info.plist", mode: 0o644, data: []byte("<plist/>")},
		{path: "a", dir: true},
		{path: "a/b", mode: 0o644, data: []byte("b")},
		{path: "a.txt", mode: 0o644, data: []byte("a-text")},
		{path: "current", link: "a/b"},
		{path: "d", dir: true},
		{path: "d/" + strings.Repeat("x", 150), mode: 0o644, data: []byte("long")},
		{path: "empty", mode: 0o644, data: []byte{}},
		{path: "main.jsbundle", mode: 0o644, data: big},
		{path: "résumé.js", mode: 0o644, data: []byte("js")},
	}
}

// manifestOf renders entries as manifest JSON (the client's job in S3).
func manifestOf(entries []corpusEntry) []byte {
	rows := make([]map[string]any, 0, len(entries))
	for _, e := range entries {
		switch {
		case e.dir:
			rows = append(rows, map[string]any{"path": e.path, "dir": true})
		case e.link != "":
			rows = append(rows, map[string]any{"path": e.path, "link": e.link})
		default:
			rows = append(rows, map[string]any{"path": e.path, "mode": e.mode, "size": len(e.data), "sha256": digestOf(e.data).String()})
		}
	}
	out, err := json.Marshal(map[string]any{"v": 1, "entries": rows})
	if err != nil {
		panic(err)
	}
	return out
}

func putBlob(t *testing.T, s *blobStore, uid uint32, data []byte) blobDigest {
	t.Helper()
	d := digestOf(data)
	if st, err := s.put(t.Context(), "alice", uid, d, int64(len(data)), 0, bytes.NewReader(data)); err != nil || !st.Committed {
		if !errors.Is(err, errBlobRange) { // already committed
			t.Fatalf("put %s: %+v %v", d, st, err)
		}
	}
	return d
}

func putCorpus(t *testing.T, s *blobStore, uid uint32, entries []corpusEntry) blobDigest {
	t.Helper()
	for _, e := range entries {
		if !e.dir && e.link == "" && len(e.data) > 0 {
			putBlob(t, s, uid, e.data)
		}
	}
	return putBlob(t, s, uid, manifestOf(entries))
}

func storeNames(t *testing.T, s *blobStore) []string {
	t.Helper()
	dir, err := s.dir(1000)
	if err != nil {
		t.Fatal(err)
	}
	entries, err := os.ReadDir(dir)
	if err != nil {
		t.Fatal(err)
	}
	var names []string
	for _, e := range entries {
		names = append(names, e.Name())
	}
	return names
}

func TestBlobAssembleMatchesTheSnapshotCorpus(t *testing.T) {
	s, _ := testBlobStore(t, 1<<30)
	md := putCorpus(t, s, 1000, corpusTree())
	out, size, err := s.assemble(t.Context(), "alice", 1000, md)
	if err != nil {
		t.Fatal(err)
	}
	if out.String() != corpusSnapshotSHA || size != 217600 {
		t.Fatalf("assembled %s (%d bytes), callerio.Snapshot wrote %s (217600)", out, size, corpusSnapshotSHA)
	}
	f, err := s.open(1000, out)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = f.Close() }()
	if info, statErr := f.Stat(); statErr != nil || info.Size() != size || info.Mode() != 0o400 {
		t.Fatalf("output blob %v", info)
	}
	for _, name := range storeNames(t, s) {
		if strings.HasSuffix(name, blobAsmSuffix) {
			t.Fatalf("assembly file left behind: %s", name)
		}
	}
	// Assembling again gives the same blob.
	if again, _, err := s.assemble(t.Context(), "alice", 1000, md); err != nil || again != out {
		t.Fatalf("second assembly %s %v", again, err)
	}
}

func TestBlobNeedReportsExactlyTheMissing(t *testing.T) {
	s, _ := testBlobStore(t, 1<<30)
	tree := corpusTree()
	tree = append(tree[:len(tree):len(tree)], corpusEntry{path: "same.js", mode: 0o644, data: []byte("b")}, // a second use of a/b's blob
		corpusEntry{path: "same2.js", mode: 0o644, data: []byte("a-text")}) // and of a.txt's, which is missing
	// Store a/b's and Info.plist's blobs; leave main.jsbundle as a partial upload.
	putBlob(t, s, 1000, []byte("b"))
	putBlob(t, s, 1000, []byte("<plist/>"))
	big := tree[11].data
	if _, err := s.put(t.Context(), "alice", 1000, digestOf(big), int64(len(big)), 0, bytes.NewReader(big[:100])); err != nil {
		t.Fatal(err)
	}
	md := putBlob(t, s, 1000, manifestOf(tree))
	dir, _ := s.dir(1000)
	old := time.Now().Add(-2 * blobPinTTL)
	if err := os.Chtimes(filepath.Join(dir, digestOf([]byte("b")).String()), old, old); err != nil {
		t.Fatal(err)
	}
	missing, err := s.need(t.Context(), 1000, md)
	if err != nil {
		t.Fatal(err)
	}
	// Indices: lib.dylib 2, a.txt 6, long 9, main.jsbundle 11 (partial), résumé.js 12; never the empty file (10), never a
	// second use of a blob, present (13) or missing (14), never a directory or link.
	if want := []int{2, 6, 9, 11, 12}; !slices.Equal(missing, want) {
		t.Fatalf("need %v, want %v", missing, want)
	}
	if info, err := os.Stat(filepath.Join(dir, digestOf([]byte("b")).String())); err != nil || time.Since(info.ModTime()) > time.Minute {
		t.Fatalf("need did not pin a present blob: %v %v", info.ModTime(), err)
	}
	// The handler answers the same indices.
	out, _ := blobHandler(s)(t.Context(), blobCall("need", md.String()))
	var r struct {
		Missing []int `json:"missing"`
	}
	if out.Err != nil || json.Unmarshal(out.Result, &r) != nil || !slices.Equal(r.Missing, missing) {
		t.Fatalf("handler need %+v %s", out, out.Result)
	}
	// Nothing missing is an empty list, not null.
	full := putCorpus(t, s, 2000, corpusTree())
	if out, _ := blobHandler(s)(t.Context(), func() *service.Request {
		c := blobCall("need", full.String())
		c.Principal.UID = 2000
		return c
	}()); out.Err != nil || string(out.Result) != `{"missing":[]}` {
		t.Fatalf("complete store: %+v %s", out, out.Result)
	}
	// A manifest the member does not hold is missing; another member's store does not count.
	if _, err := s.need(t.Context(), 3000, full); !errors.Is(err, errBlobMissing) {
		t.Fatalf("need on another member's manifest: %v", err)
	}
}

func TestBlobHandlerAssembles(t *testing.T) {
	s, _ := testBlobStore(t, 1<<30)
	md := putCorpus(t, s, 1000, corpusTree())
	out, _ := blobHandler(s)(t.Context(), blobCall("assemble", md.String()))
	if out.Err != nil || string(out.Result) != `{"sha":"`+corpusSnapshotSHA+`","size":217600}` {
		t.Fatalf("assemble %+v %s", out, out.Result)
	}
	// A blob missing at assembly is a blob_missing refusal naming it.
	tree := append(corpusTree(), corpusEntry{path: "zz.js", mode: 0o644, data: []byte("never uploaded")})
	md2 := putBlob(t, s, 1000, manifestOf(tree))
	out, _ = blobHandler(s)(t.Context(), blobCall("assemble", md2.String()))
	if out.Err == nil || !strings.Contains(out.Err.Message, digestOf([]byte("never uploaded")).String()) || blobKind(t, out) != wire.BlobMissing {
		t.Fatalf("missing blob: %+v", out.Err)
	}
	// An invalid manifest is an input refusal.
	bad := putBlob(t, s, 1000, []byte(`{"v":1,"entries":[{"path":"../x","dir":true}]}`))
	if out, _ = blobHandler(s)(t.Context(), blobCall("assemble", bad.String())); blobKind(t, out) != wire.BlobInput {
		t.Fatalf("invalid manifest: %+v", out.Err)
	}
	for _, args := range [][]string{{"need", md.String(), "--size", "1"}, {"assemble"}, {"assemble", md.String(), "x"}} {
		if _, err := parseBlobArgs(args); !errors.Is(err, errBlobInput) {
			t.Errorf("%v accepted", args)
		}
	}
}

func blobKind(t *testing.T, out service.Reply) wire.BlobRefusal { //nolint:gocritic // a reply is a value
	t.Helper()
	if out.Err == nil {
		t.Fatalf("no refusal: %s", out.Result)
	}
	var kind struct {
		Blob string `json:"blob"`
	}
	if err := json.Unmarshal(out.Err.Data, &kind); err != nil {
		t.Fatal(err)
	}
	return wire.BlobRefusal(kind.Blob)
}

// A blob whose bytes change under an assembly (or before it) is refused with no output, no assembly file left, and the
// corrupt blob dropped so the client's next need reports it.
func TestBlobAssembleRefusesAChangedBlob(t *testing.T) {
	for _, when := range []string{"before", "during"} {
		t.Run(when, func(t *testing.T) {
			s, _ := testBlobStore(t, 1<<30)
			tree := corpusTree()
			md := putCorpus(t, s, 1000, tree)
			dir, _ := s.dir(1000)
			victim := filepath.Join(dir, digestOf(tree[11].data).String())
			corrupt := func(path string) {
				if path != victim {
					return
				}
				if err := os.Chmod(path, 0o600); err != nil {
					t.Error(err)
				}
				if err := os.WriteFile(path, bytes.Repeat([]byte{'Z'}, len(tree[11].data)), 0o600); err != nil {
					t.Error(err)
				}
				if err := os.Chmod(path, 0o400); err != nil {
					t.Error(err)
				}
			}
			if when == "before" {
				corrupt(victim)
			} else {
				afterBlobOpenHook = corrupt
				t.Cleanup(func() { afterBlobOpenHook = nil })
			}
			before := storeNames(t, s)
			_, _, err := s.assemble(t.Context(), "alice", 1000, md)
			if !errors.Is(err, errBlobMismatch) {
				t.Fatalf("assemble over a changed blob: %v", err)
			}
			after := storeNames(t, s)
			if len(after) != len(before)-1 || slices.Contains(after, filepath.Base(victim)) {
				t.Fatalf("store before %v after %v: want only the corrupt blob gone and no output", before, after)
			}
			afterBlobOpenHook = nil
			if missing, err := s.need(t.Context(), 1000, md); err != nil || !slices.Equal(missing, []int{11}) {
				t.Fatalf("need after the drop: %v %v", missing, err)
			}
		})
	}
}

// The assembly is charged at its exact size before a byte is written, and is charged while it runs.
func TestBlobAssembleIsChargedFirst(t *testing.T) {
	tree := corpusTree()
	// Free space one byte short of the 217,600-byte tar plus its inode block, above the floor.
	s, budget := testBlobStore(t, 1<<30)
	md := putCorpus(t, s, 1000, tree)
	dir, _ := s.dir(1000)
	inputs, err := scanMember(t.Context(), dir, 4096, time.Now())
	if err != nil {
		t.Fatal(err)
	}
	free := uint64(217600 + 4096 - 1)
	budget.probe = func(string) (archiveUsage, uint64, error) {
		return archiveUsage{bytes: archiveDiskFloor + free, inodes: archiveInodeFloor + 100000}, 4096, nil
	}
	before := storeNames(t, s)
	if _, _, err = s.assemble(t.Context(), "alice", 1000, md); !errors.Is(err, errArchiveSpace) {
		t.Fatalf("assembly over the floor: %v", err)
	}
	if after := storeNames(t, s); !slices.Equal(before, after) {
		t.Fatalf("a refused assembly left %v (had %v)", after, before)
	}
	// With room, a scan while the assembly runs charges its whole size to the member and the box.
	budget.probe = func(string) (archiveUsage, uint64, error) {
		return archiveUsage{bytes: archiveDiskFloor + (1 << 30), inodes: archiveInodeFloor + 100000}, 4096, nil
	}
	var during memberBlobs
	afterBlobOpenHook = func(string) {
		if during.fresh {
			return
		}
		budget.mu.Lock()
		defer budget.mu.Unlock()
		during, err = scanMember(t.Context(), dir, 4096, time.Now())
	}
	t.Cleanup(func() { afterBlobOpenHook = nil })
	if _, _, err := s.assemble(t.Context(), "alice", 1000, md); err != nil {
		t.Fatal(err)
	}
	asmCharge := roundUp(217600, 4096) + 4096
	if during.owner.bytes-inputs.owner.bytes != asmCharge || len(during.files) != len(inputs.files)+1 {
		t.Fatalf("charge during assembly %+v, inputs %+v: want +%d bytes, +1 entry", during, inputs, asmCharge)
	}
}

// An assembly file nobody holds (a crashed core) is reaped by the next scan; a held one is charged and kept.
func TestBlobAssemblyLeftByACrashIsReaped(t *testing.T) {
	s, _ := testBlobStore(t, 1<<30)
	dir, _ := s.dir(1000)
	left := filepath.Join(dir, asmName(strings.Repeat("ab", 16), 1<<20))
	held := filepath.Join(dir, asmName(strings.Repeat("cd", 16), 1<<20))
	for _, p := range []string{left, held} {
		if err := os.WriteFile(p, make([]byte, 4096), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	f, err := os.Open(held) //nolint:gosec // test store
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = f.Close() }()
	if err = unix.Flock(int(f.Fd()), unix.LOCK_EX); err != nil { //nolint:gosec // a descriptor
		t.Fatal(err)
	}
	m, err := scanMember(t.Context(), dir, 4096, time.Now())
	if err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(left); !os.IsNotExist(err) {
		t.Fatalf("crashed assembly kept: %v", err)
	}
	if _, err := os.Stat(held); err != nil || len(m.files) != 1 || m.owner.bytes != (1<<20)+4096 || m.active.bytes != (1<<20)-4096 {
		t.Fatalf("held assembly: %v %+v", err, m)
	}
	for _, name := range []string{"ab.1.asm", strings.Repeat("AB", 16) + ".1.asm", strings.Repeat("ab", 16) + ".01.asm",
		strings.Repeat("ab", 16) + ".0.asm", strings.Repeat("ab", 16) + fmt.Sprintf(".%d.asm", int64(blobMaxBytes)+1)} {
		if _, ok := parseAsm(name); ok {
			t.Errorf("parseAsm accepted %q", name)
		}
	}
}

// need pins what it found, so an eviction for another upload cannot take an assembly's inputs; an input unpinned and
// evicted meanwhile is a missing refusal, never a partial tree.
func TestBlobAssembleAndEviction(t *testing.T) {
	s, _ := testBlobStore(t, 1<<30)
	tree := corpusTree()
	md := putCorpus(t, s, 1000, tree)
	dir, _ := s.dir(1000)
	old := time.Now().Add(-2 * blobPinTTL)
	age := func() {
		entries, _ := os.ReadDir(dir)
		for _, e := range entries {
			_ = os.Chtimes(filepath.Join(dir, e.Name()), old, old)
		}
	}
	s.uidBytes = 1 // every unpinned blob is evicted by the next admission
	age()
	if _, err := s.need(t.Context(), 1000, md); err != nil {
		t.Fatal(err)
	}
	putBlob(t, s, 1000, []byte("another upload"))
	if _, _, err := s.assemble(t.Context(), "alice", 1000, md); err != nil {
		t.Fatalf("pinned inputs: %v", err)
	}
	age()
	_ = os.Chtimes(filepath.Join(dir, md.String()), time.Now(), time.Now()) // the manifest itself is fresh
	putBlob(t, s, 1000, []byte("a third upload"))
	if _, _, err := s.assemble(t.Context(), "alice", 1000, md); !errors.Is(err, errBlobMissing) {
		t.Fatalf("evicted inputs: %v", err)
	}
	// Concurrent assemblies and uploads (run under -race): every assembly either commits the corpus tar or is refused
	// as missing, and none leaves an assembly file.
	s.uidBytes = blobUIDBytes
	md = putCorpus(t, s, 1000, tree)
	var wg sync.WaitGroup
	errs := make(chan error, 16)
	for i := range 8 {
		wg.Add(2)
		go func() {
			defer wg.Done()
			out, _, err := s.assemble(t.Context(), "alice", 1000, md)
			if err == nil && out.String() != corpusSnapshotSHA {
				err = fmt.Errorf("assembled %s", out)
			}
			errs <- err
		}()
		go func() {
			defer wg.Done()
			data := fmt.Appendf(nil, "upload %d", i)
			_, err := s.put(t.Context(), "alice", 1000, digestOf(data), int64(len(data)), 0, bytes.NewReader(data))
			errs <- err
		}()
	}
	wg.Wait()
	close(errs)
	for err := range errs {
		if err != nil {
			t.Error(err)
		}
	}
	for _, name := range storeNames(t, s) {
		if strings.HasSuffix(name, blobAsmSuffix) {
			t.Fatalf("assembly file left: %s", name)
		}
	}
}

// The manifest guard table: each rule refuses on its own, before any blob is read or byte charged.
func TestManifestGuards(t *testing.T) {
	sha := func(s string) string { return digestOf([]byte(s)).String() }
	quote := func(s string) string {
		b, err := json.Marshal(s)
		if err != nil {
			t.Fatal(err)
		}
		return string(b)
	}
	file := func(path string) string {
		return fmt.Sprintf(`{"path":%s,"mode":420,"size":1,"sha256":%q}`, quote(path), sha("x"))
	}
	wrap := func(entries ...string) string { return `{"v":1,"entries":[` + strings.Join(entries, ",") + `]}` }
	deep := strings.TrimSuffix(strings.Repeat("d/", 33), "/")
	var deepDirs []string
	for i := 1; i < 33; i++ {
		deepDirs = append(deepDirs, fmt.Sprintf(`{"path":%q,"dir":true}`, strings.TrimSuffix(strings.Repeat("d/", i), "/")))
	}
	var longDirs []string
	long := strings.Repeat("n", 255)
	for i := 1; i <= 16; i++ {
		longDirs = append(longDirs, fmt.Sprintf(`{"path":%q,"dir":true}`, strings.TrimSuffix(strings.Repeat(long+"/", i), "/")))
	}
	many := make([]string, manifestMaxEntries+1)
	for i := range many {
		many[i] = fmt.Sprintf(`{"path":"f%06d","dir":true}`, i)
	}
	cases := map[string]string{
		"not json":           `{"v":1,`,
		"duplicate key":      `{"v":1,"v":1,"entries":[{"path":"a","dir":true}]}`,
		"unknown top member": `{"v":1,"entries":[{"path":"a","dir":true}],"x":0}`,
		"version 2":          `{"v":2,"entries":[{"path":"a","dir":true}]}`,
		"version string":     `{"v":"1","entries":[{"path":"a","dir":true}]}`,
		"version float":      `{"v":1.0,"entries":[{"path":"a","dir":true}]}`,
		"entries object":     `{"v":1,"entries":{}}`,
		"no entries":         wrap(),
		"too many entries":   wrap(many...),
		"entry not object":   wrap(`"a"`),
		"unknown member":     wrap(`{"path":"a","dir":true,"uid":0}`),
		"owner on a file":    wrap(fmt.Sprintf(`{"path":"a","mode":420,"size":1,"sha256":%q,"uid":0}`, sha("x"))),
		"device":             wrap(`{"path":"a","type":"char","major":1,"minor":3}`),
		"null member":        wrap(`{"path":"a","link":null}`),
		"null path":          wrap(`{"path":null,"dir":true}`),
		"null size":          wrap(fmt.Sprintf(`{"path":"a","mode":420,"size":null,"sha256":%q}`, hex.EncodeToString(emptyDigest[:]))),
		"dir false":          wrap(`{"path":"a","dir":false}`),
		"dir and link":       wrap(`{"path":"a","dir":true,"link":"b"}`),
		"setuid mode":        wrap(fmt.Sprintf(`{"path":"a","mode":2541,"size":1,"sha256":%q}`, sha("x"))),
		"0600 mode":          wrap(fmt.Sprintf(`{"path":"a","mode":384,"size":1,"sha256":%q}`, sha("x"))),
		"negative size":      wrap(fmt.Sprintf(`{"path":"a","mode":420,"size":-1,"sha256":%q}`, sha("x"))),
		"float size":         wrap(fmt.Sprintf(`{"path":"a","mode":420,"size":1.5,"sha256":%q}`, sha("x"))),
		"string size":        wrap(fmt.Sprintf(`{"path":"a","mode":420,"size":"1","sha256":%q}`, sha("x"))),
		"upper sha":          wrap(fmt.Sprintf(`{"path":"a","mode":420,"size":1,"sha256":%q}`, strings.ToUpper(sha("x")))),
		"short sha":          wrap(`{"path":"a","mode":420,"size":1,"sha256":"abcd"}`),
		"empty file sha":     wrap(fmt.Sprintf(`{"path":"a","mode":420,"size":0,"sha256":%q}`, sha("x"))),
		"one sha two sizes":  wrap(file("a"), fmt.Sprintf(`{"path":"b","mode":420,"size":2,"sha256":%q}`, sha("x"))),
		"absolute":           wrap(file("/a")),
		"dotdot":             wrap(file("..")),
		"inner dotdot":       wrap(`{"path":"a","dir":true}`, file("a/../b")),
		"dot":                wrap(file(".")),
		"leading dot part":   wrap(`{"path":"a","dir":true}`, file("a/./b")),
		"empty part":         wrap(`{"path":"a","dir":true}`, file("a//b")),
		"trailing slash":     wrap(`{"path":"a/","dir":true}`),
		"empty path":         wrap(file("")),
		"backslash":          wrap(file(`a\b`)),
		"control char":       wrap(file("a\u0001")),
		"newline":            wrap(file("a\nb")),
		"delete char":        wrap(file("a\u007f")),
		"long name":          wrap(file(strings.Repeat("n", 256))),
		"long path":          wrap(append(longDirs, file(strings.Repeat(long+"/", 16)+long))...),
		"too deep":           wrap(append(deepDirs, file(deep))...),
		"out of order":       wrap(file("b"), file("a")),
		"walk order":         wrap(file("a.txt"), `{"path":"a","dir":true}`),
		"repeated":           wrap(file("a"), file("a")),
		"parent unlisted":    wrap(file("a/b")),
		"parent is a file":   wrap(file("a"), file("a/b")),
		"parent is a link":   wrap(`{"path":"a","link":"b"}`, file("a/b")),
		"case collision":     wrap(file("A"), file("a")),
		"fold collision":     wrap(file("K"), file("K")), // KELVIN SIGN folds to k
		"simple-fold only":   wrap(file("s"), file("ſ")), // LONG S: folds to s, but strings.ToLower keeps it
		"absolute link":      wrap(`{"path":"a","link":"/etc/passwd"}`),
		"empty link":         wrap(`{"path":"a","link":""}`),
		"escaping link":      wrap(`{"path":"a","link":"../x"}`),
		"deep escape":        wrap(`{"path":"d","dir":true}`, `{"path":"d/a","link":"../../x"}`),
		"escape via link":    wrap(`{"path":"d","dir":true}`, `{"path":"d/up","link":".."}`, `{"path":"e","link":"d/up/.."}`),
		"escape by case":     wrap(`{"path":"D","dir":true}`, `{"path":"D/up","link":".."}`, `{"path":"e","link":"d/up/.."}`),
		"link loop":          wrap(`{"path":"a","link":"b"}`, `{"path":"b","link":"a"}`),
		"backslash link":     wrap(`{"path":"a","link":"..\\x"}`),
		"control link":       wrap(`{"path":"a","link":"x\u0000"}`),
		"too large":          wrap(fmt.Sprintf(`{"path":"a","mode":420,"size":%d,"sha256":%q}`, int64(3)<<30, sha("a")), fmt.Sprintf(`{"path":"b","mode":420,"size":%d,"sha256":%q}`, int64(3)<<30, sha("b"))),
		"invalid utf8":       "{\"v\":1,\"entries\":[{\"path\":\"\xff\",\"dir\":true}]}",
		"oversize":           wrap(`{"path":"a","dir":true}`) + strings.Repeat(" ", manifestMaxBytes),
	}
	for name, payload := range cases {
		if _, err := parseManifest(t.Context(), []byte(payload)); !errors.Is(err, errBlobInput) && !errors.Is(err, errBlobTooLarge) {
			t.Errorf("%s: accepted (%v)", name, err)
		}
	}
	// What the rules allow: links that stay inside (also through other links), 32 levels, and a tree in walk order.
	for name, payload := range map[string]string{
		"inner link":        wrap(`{"path":"d","dir":true}`, `{"path":"d/a","link":"../x"}`),
		"link through link": wrap(`{"path":"d","dir":true}`, `{"path":"d/e","dir":true}`, `{"path":"d/e/up","link":".."}`, `{"path":"l","link":"d/e/up/.."}`),
		"dangling link":     wrap(`{"path":"a","link":"nowhere"}`),
		"32 levels":         wrap(deepDirs...),
		"4096-byte path":    wrap(longDirs...),
		"empty file":        wrap(fmt.Sprintf(`{"path":"a","mode":493,"size":0,"sha256":%q}`, hex.EncodeToString(emptyDigest[:]))),
		"corpus":            string(manifestOf(corpusTree())),
	} {
		if _, err := parseManifest(t.Context(), []byte(payload)); err != nil {
			t.Errorf("%s: %v", name, err)
		}
	}
}

func TestWalkLessIsTheWalkOrder(t *testing.T) {
	t.Parallel()
	ordered := []string{"A", "a", "a/b", "a/b/c", "a/c", "a.txt", "a0", "b"}
	for i := range ordered {
		for j := range ordered {
			if walkLess(ordered[i], ordered[j]) != (i < j) {
				t.Errorf("walkLess(%q, %q) = %v", ordered[i], ordered[j], i >= j)
			}
		}
	}
}

// The assembled tar's exact size is known before a byte is written: it equals what the tar writer produces for long,
// non-ASCII and ustar-sized names alike.
func TestManifestSizeIsExact(t *testing.T) {
	tree := corpusTree()
	tree = append(tree, corpusEntry{path: "zz", link: strings.Repeat("y", 200)},
		corpusEntry{path: "z" + strings.Repeat("é", 80), mode: 0o755, data: make([]byte, 511)})
	m, err := parseManifest(t.Context(), manifestOf(tree))
	if err != nil {
		t.Fatal(err)
	}
	s, _ := testBlobStore(t, 1<<30)
	md := putCorpus(t, s, 1000, tree)
	_, size, err := s.assemble(t.Context(), "alice", 1000, md)
	if err != nil || size != m.tarSize {
		t.Fatalf("assembled %d bytes, manifest said %d: %v", size, m.tarSize, err)
	}
	f, err := s.open(1000, digestOf(nil))
	if err == nil {
		_ = f.Close()
		t.Fatal("an empty file needed no blob, but one was stored")
	}
}

// need settles a whole partial left by a crash (rev 2.3) and reports a partial under a live upload as missing.
func TestBlobNeedSettlesAndSkipsALiveUpload(t *testing.T) {
	s, _ := testBlobStore(t, 1<<30)
	tree := corpusTree()
	md := putCorpus(t, s, 1000, tree)
	dir, _ := s.dir(1000)
	for _, i := range []int{3, 6} { // Info.plist, a.txt: drop the committed blob, plant a whole partial instead
		d := digestOf(tree[i].data)
		if err := os.Remove(filepath.Join(dir, d.String())); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(dir, partName(d, int64(len(tree[i].data)))), tree[i].data, 0o600); err != nil {
			t.Fatal(err)
		}
		s.changed(dir, d.String(), partName(d, int64(len(tree[i].data)))) // made outside the store: named to the ledger
	}
	live, err := os.Open(filepath.Join(dir, partName(digestOf(tree[3].data), int64(len(tree[3].data))))) //nolint:gosec // test store
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = live.Close() }()
	if err = unix.Flock(int(live.Fd()), unix.LOCK_EX); err != nil { //nolint:gosec // a descriptor
		t.Fatal(err)
	}
	missing, err := s.need(t.Context(), 1000, md)
	if err != nil || !slices.Equal(missing, []int{3}) {
		t.Fatalf("need %v %v: want only the partial under a live upload", missing, err)
	}
	if st, _ := s.statIn(t.Context(), dir, digestOf(tree[6].data)); !st.Committed {
		t.Fatalf("need did not settle the whole partial: %+v", st)
	}
}

// A manifest that names a stored blob with another size is refused as input, and the (good) blob is kept.
func TestBlobManifestThatMisstatesASize(t *testing.T) {
	s, _ := testBlobStore(t, 1<<30)
	d := putBlob(t, s, 1000, []byte("b"))
	md := putBlob(t, s, 1000, []byte(fmt.Sprintf(`{"v":1,"entries":[{"path":"a","mode":420,"size":5,"sha256":%q}]}`, d)))
	if _, err := s.need(t.Context(), 1000, md); !errors.Is(err, errBlobInput) {
		t.Fatalf("need: %v", err)
	}
	if _, _, err := s.assemble(t.Context(), "alice", 1000, md); !errors.Is(err, errBlobInput) {
		t.Fatalf("assemble: %v", err)
	}
	if st, _ := s.stat(t.Context(), 1000, d); !st.Committed {
		t.Fatal("a good blob was dropped for a manifest's wrong size")
	}
}

// The empty digest with a size above 0 never assembles bytes: the HTTPS guard skips that digest (an empty file has no blob to
// hold), so the core must refuse it, whether or not the member's store holds an empty blob.
func TestBlobManifestGivesTheEmptyDigestASize(t *testing.T) {
	s, _ := testBlobStore(t, 1<<30)
	md := putBlob(t, s, 1000, []byte(fmt.Sprintf(`{"v":1,"entries":[{"path":"a","mode":420,"size":5,"sha256":%q}]}`, emptyDigest)))
	if missing, err := s.need(t.Context(), 1000, md); err != nil || !slices.Equal(missing, []int{0}) {
		t.Fatalf("need with no empty blob stored: %v %v", missing, err)
	}
	if _, _, err := s.assemble(t.Context(), "alice", 1000, md); !errors.Is(err, errBlobMissing) {
		t.Fatalf("assemble with no empty blob stored: %v", err)
	}
	putBlob(t, s, 1000, nil)
	if _, err := s.need(t.Context(), 1000, md); !errors.Is(err, errBlobInput) {
		t.Fatalf("need with an empty blob stored: %v", err)
	}
	if _, _, err := s.assemble(t.Context(), "alice", 1000, md); !errors.Is(err, errBlobInput) {
		t.Fatalf("assemble with an empty blob stored: %v", err)
	}
}

// A manifest blob whose bytes no longer match its name is refused and dropped.
func TestBlobCorruptManifestIsRefused(t *testing.T) {
	s, _ := testBlobStore(t, 1<<30)
	payload := manifestOf(corpusTree())
	md := putBlob(t, s, 1000, payload)
	dir, _ := s.dir(1000)
	path := filepath.Join(dir, md.String())
	if err := errors.Join(os.Chmod(path, 0o600), os.WriteFile(path, bytes.ToUpper(payload), 0o600), os.Chmod(path, 0o400)); err != nil {
		t.Fatal(err)
	}
	_, err := s.need(t.Context(), 1000, md)
	if !errors.Is(err, errBlobMismatch) || blobRefusal(err).Err.Effect != wire.EffectUnknown {
		t.Fatalf("need over a corrupt manifest (dropped, so the store changed): %v", err)
	}
	if _, err := os.Stat(path); !os.IsNotExist(err) {
		t.Fatalf("corrupt manifest kept: %v", err)
	}
}

// A corrupt blob is dropped only if its name still holds the inode that failed: a good copy committed meanwhile stays.
func TestBlobDropKeepsAReplacedBlob(t *testing.T) {
	s, _ := testBlobStore(t, 1<<30)
	tree := corpusTree()
	md := putCorpus(t, s, 1000, tree)
	dir, _ := s.dir(1000)
	data := tree[11].data
	victim := filepath.Join(dir, digestOf(data).String())
	afterBlobOpenHook = func(path string) {
		if path != victim {
			return
		}
		if err := os.Chmod(path, 0o600); err != nil {
			t.Error(err)
		}
		w, err := os.OpenFile(path, os.O_WRONLY, 0) //nolint:gosec // test store
		if err != nil {
			t.Error(err)
			return
		}
		defer func() { _ = w.Close() }()
		tmp := filepath.Join(dir, "good.tmp")
		if err = errors.Join(os.WriteFile(tmp, data, 0o400), os.Rename(tmp, path)); err != nil {
			t.Error(err)
		}
		if _, err = w.WriteAt([]byte("ZZZZ"), 0); err != nil {
			t.Error(err)
		}
	}
	t.Cleanup(func() { afterBlobOpenHook = nil })
	if _, _, err := s.assemble(t.Context(), "alice", 1000, md); !errors.Is(err, errBlobMismatch) {
		t.Fatalf("assemble over a blob changed in place: %v", err)
	}
	afterBlobOpenHook = nil
	if st, err := s.stat(t.Context(), 1000, digestOf(data)); err != nil || !st.Committed {
		t.Fatalf("the good copy at the name was dropped: %+v %v", st, err)
	}
}

// validate_link's hop bound: a chain of 40 links resolves, 41 is refused.
func TestManifestLinkHops(t *testing.T) {
	t.Parallel()
	chain := func(n int) []byte {
		var rows []string
		for i := range n {
			target := fmt.Sprintf("l%02d", i+1)
			if i == n-1 {
				target = "x"
			}
			rows = append(rows, fmt.Sprintf(`{"path":"l%02d","link":%q}`, i, target))
		}
		return []byte(`{"v":1,"entries":[` + strings.Join(rows, ",") + `]}`)
	}
	if _, err := parseManifest(t.Context(), chain(manifestLinkHops)); err != nil {
		t.Fatalf("40 hops: %v", err)
	}
	if _, err := parseManifest(t.Context(), chain(manifestLinkHops+1)); !errors.Is(err, errBlobInput) {
		t.Fatalf("41 hops: %v", err)
	}
}

// The writer checks the tar it wrote is exactly the size it was charged for.
func TestBlobAssemblySizeIsChecked(t *testing.T) {
	s, _ := testBlobStore(t, 1<<30)
	putCorpus(t, s, 1000, corpusTree())
	m, err := parseManifest(t.Context(), manifestOf(corpusTree()))
	if err != nil {
		t.Fatal(err)
	}
	m.tarSize++
	dir, _ := s.dir(1000)
	f, err := os.CreateTemp(t.TempDir(), "asm")
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = f.Close() }()
	if _, err = s.writeTar(t.Context(), 1000, dir, f, m); !errors.Is(err, errAssembleSize) {
		t.Fatalf("a short tar: %v", err)
	}
}

// An assembly is one more entry: at the cap with every blob pinned it is a space refusal, and leaves nothing.
func TestBlobAssemblyCountsAgainstTheEntryCap(t *testing.T) {
	s, _ := testBlobStore(t, 1<<30)
	md := putCorpus(t, s, 1000, corpusTree())
	before := storeNames(t, s)
	s.uidEntries = len(before)
	if _, _, err := s.assemble(t.Context(), "alice", 1000, md); !errors.Is(err, errArchiveSpace) {
		t.Fatalf("assembly at the entry cap: %v", err)
	}
	if after := storeNames(t, s); !slices.Equal(before, after) {
		t.Fatalf("store changed: %v", after)
	}
}

// End to end through core.sock as a team member: the schema decoder, the member grant and the Go handler, for put
// (bytes as stdin frames), need and assemble, landing in the caller's own store.
func TestBlobVerbEndToEndAsAMember(t *testing.T) {
	if inOwnProcess(t) { // its store steps take flocks that earlier steps released
		return
	}
	s, _ := testBlobStore(t, 1<<30)
	b := newBoxWith(t, time.Second, map[string]service.Handler{"_blob": blobHandler(s)})
	uid, _ := me(t)
	run := func(args string, stdin []byte) reply {
		t.Helper()
		c := call("_blob", "", args, nil)
		w := dial(t, b.sock)
		must(t, w.Send(c))
		if stdin != nil {
			if len(stdin) > 0 {
				must(t, w.Send(wire.Stdin{B64: stdin}))
			}
			must(t, w.Send(wire.StdinEOF{}))
		}
		r := collect(t, w)
		if r.exit == nil {
			t.Fatalf("%s: no exit (%q)", args, r.errText)
		}
		return r
	}
	tree := corpusTree()
	upload := func(data []byte) {
		r := run(fmt.Sprintf(`{"action":"put","sha":%q,"size":%d,"offset":0}`, digestOf(data), len(data)), data)
		if r.exit.Code != 0 || !strings.Contains(string(r.exit.Result), `"committed"`) {
			t.Fatalf("put: %+v %s", r.exit, r.exit.Result)
		}
	}
	manifest := manifestOf(tree)
	upload(manifest)
	md := digestOf(manifest).String()
	r := run(`{"action":"need","sha":"`+md+`"}`, nil)
	if r.exit.Code != 0 || string(r.exit.Result) != `{"missing":[2,3,5,6,9,11,12]}` {
		t.Fatalf("need: %+v %s", r.exit, r.exit.Result)
	}
	for _, i := range []int{2, 3, 5, 6, 9, 11, 12} {
		upload(tree[i].data)
	}
	r = run(`{"action":"assemble","sha":"`+md+`"}`, nil)
	if r.exit.Code != 0 || string(r.exit.Result) != `{"sha":"`+corpusSnapshotSHA+`","size":217600}` {
		t.Fatalf("assemble: %+v %s", r.exit, r.exit.Result)
	}
	if st, err := s.stat(t.Context(), uid, mustDigest(t, corpusSnapshotSHA)); err != nil || !st.Committed {
		t.Fatalf("the tar is not in the caller's own store: %+v %v", st, err)
	}
}

func mustDigest(t *testing.T, s string) blobDigest {
	t.Helper()
	d, err := parseBlobDigest(s)
	if err != nil {
		t.Fatal(err)
	}
	return d
}

// A cancelled assembly never drops an input blob: only a sha256 mismatch does (the REVIEW-1500-r2 B1 rule).
func TestBlobCancelledAssemblyKeepsItsInputs(t *testing.T) {
	s, _ := testBlobStore(t, 1<<30)
	tree := corpusTree()
	md := putCorpus(t, s, 1000, tree)
	// A blob stored at another size than the manifest names (so the size path verifies it), with the call ended.
	dir, _ := s.dir(1000)
	victim := filepath.Join(dir, digestOf(tree[11].data).String())
	if err := errors.Join(os.Chmod(victim, 0o600), os.Truncate(victim, 1000), os.Chmod(victim, 0o400)); err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithCancel(t.Context())
	afterBlobOpenHook = func(path string) {
		if path == victim {
			cancel()
		}
	}
	t.Cleanup(func() { afterBlobOpenHook = nil })
	if _, _, err := s.assemble(ctx, "alice", 1000, md); !errors.Is(err, context.Canceled) {
		t.Fatalf("a cancelled assembly: %v", err)
	}
	if _, err := os.Stat(victim); err != nil {
		t.Fatalf("a cancelled assembly dropped an input: %v", err)
	}
}

// linkBomb is REVIEW-1552-r1 R2: 40 links that each walk k components down and back up before naming the next, and
// cheap links into the chain. Resolving each link on its own was quadratic: 200 cheap links took a minute.
func linkBomb(cheap, k int) []byte {
	rows := make([]map[string]any, 0, 40+cheap)
	for i := range 40 {
		next := fmt.Sprintf("H%02d", i+1)
		if i == 39 {
			next = "x"
		}
		rows = append(rows, map[string]any{"path": fmt.Sprintf("H%02d", i), "link": strings.Repeat("a/", k) + strings.Repeat("../", k) + next})
	}
	for i := range cheap {
		rows = append(rows, map[string]any{"path": fmt.Sprintf("c%06d", i), "link": "H01"})
	}
	out, _ := json.Marshal(map[string]any{"v": 1, "entries": rows}) //nolint:errchkjson // strings only
	return out
}

// Link resolution is linear in the manifest (each link's target is walked once), and parsing stops with its context.
// The bound is on the components walked, not on the time taken, which on a loaded box under -race passed any limit
// that still meant something.
func TestManifestLinkBombIsLinear(t *testing.T) {
	walkedOnce := func(payload []byte) {
		t.Helper()
		m, err := parseManifest(t.Context(), payload)
		if err != nil {
			t.Fatalf("a manifest of %d bytes (40 links of 40 hops in all) is valid: %v", len(payload), err)
		}
		components := 0
		for _, e := range m.entries {
			if e.kind == manifestLink {
				components += strings.Count(e.link, "/") + 1
			}
		}
		if m.linkSteps != components {
			t.Fatalf("resolving the links of a %d-entry manifest walked %d components, its targets hold %d: a target was walked more than once",
				len(m.entries), m.linkSteps, components)
		}
	}
	// The small bomb first: resolving each of its links on its own is slow but ends, so that regression fails here by count.
	walkedOnce(linkBomb(200, 816))
	full := linkBomb(manifestMaxEntries-40, 816)
	walkedOnce(full)
	ctx, cancel := context.WithCancel(t.Context())
	cancel()
	if _, err := parseManifest(ctx, full); !errors.Is(err, context.Canceled) {
		t.Fatalf("a cancelled parse: %v", err)
	}
	// The chain closed into a loop is refused, through the memo too.
	loop := strings.Replace(string(linkBomb(10, 1)), `../x"`, `../H00"`, 1)
	if _, err := parseManifest(t.Context(), []byte(loop)); !errors.Is(err, errBlobInput) {
		t.Fatalf("a chain that loops back: %v", err)
	}
}

// REVIEW-1552-r1 B2/R3: a committed blob too large to be a manifest is refused unread and never dropped.
func TestBlobOversizedManifestIsNotDropped(t *testing.T) {
	s, _ := testBlobStore(t, 1<<34)
	big := bytes.Repeat([]byte("Z"), manifestMaxBytes+4096)
	d := digestOf(big)
	for off := 0; off < len(big); off += blobPutBytes {
		end := min(off+blobPutBytes, len(big))
		if _, err := s.put(t.Context(), "alice", 1000, d, int64(len(big)), int64(off), bytes.NewReader(big[off:end])); err != nil {
			t.Fatal(err)
		}
	}
	for _, call := range []func() error{
		func() error { _, err := s.need(t.Context(), 1000, d); return err },
		func() error { _, _, err := s.assemble(t.Context(), "alice", 1000, d); return err },
	} {
		if err := call(); !errors.Is(err, errBlobInput) || errors.Is(err, errBlobMismatch) {
			t.Fatalf("a 16 MiB + 4 KiB blob named as a manifest: %v", err)
		}
	}
	if st, err := s.stat(t.Context(), 1000, d); err != nil || !st.Committed {
		t.Fatalf("the blob after being named as a manifest: %+v %v", st, err)
	}
}

// REVIEW-1552-r1 S2/R5: an assembly pins its inputs before its own admission evicts for room, so inputs uploaded more
// than an hour ago (or a skipped need) are not evicted by the assembly about to read them.
func TestBlobAssemblePinsItsInputs(t *testing.T) {
	s, _ := testBlobStore(t, 1<<34)
	s.uidBytes = 3 << 20
	a, b := bytes.Repeat([]byte("a"), 1<<20), bytes.Repeat([]byte("b"), 1<<20)
	md := putCorpus(t, s, 1000, []corpusEntry{{path: "x", mode: 0o644, data: a}, {path: "y", mode: 0o644, data: b}})
	dir, _ := s.dir(1000)
	old := time.Now().Add(-2 * blobPinTTL)
	for _, d := range []blobDigest{digestOf(a), digestOf(b)} {
		must(t, os.Chtimes(filepath.Join(dir, d.String()), old, old))
	}
	s.changed(dir)
	if _, _, err := s.assemble(t.Context(), "alice", 1000, md); err != nil {
		t.Fatalf("an assembly whose inputs are unpinned and fill the share: %v", err)
	}
}

// need checks its context between entries (L4): a call cancelled after its manifest was read stops.
func TestBlobNeedStopsWithItsContext(t *testing.T) {
	s, _ := testBlobStore(t, 1<<30)
	md := putCorpus(t, s, 1000, corpusTree())
	ctx, cancel := context.WithCancel(t.Context())
	defer cancel()
	calls := 0
	s.now = func() time.Time { // the manifest's open pins it (first call); need then reads its own clock (second)
		if calls++; calls == 2 {
			cancel()
		}
		return time.Now()
	}
	if _, err := s.need(ctx, 1000, md); !errors.Is(err, context.Canceled) {
		t.Fatalf("need cancelled after reading its manifest: %v", err)
	}
}

// errAfter is a context whose Err reports cancellation from its second call on.
type errAfter struct {
	context.Context //nolint:containedctx // a test context
	calls           atomic.Int32
}

func (c *errAfter) Err() error {
	if c.calls.Add(1) > 1 {
		return context.Canceled
	}
	return nil
}

// Both phases of a parse stop with the call's context: the entry loop (a manifest with no links), and the link checks
// (a context that ends after the entry loop's one check of a manifest under 1,024 entries).
func TestManifestParseStopsInEachPhase(t *testing.T) {
	t.Parallel()
	dirs := make([]string, 2000)
	for i := range dirs {
		dirs[i] = fmt.Sprintf(`{"path":"d%05d","dir":true}`, i)
	}
	ended, cancel := context.WithCancel(t.Context())
	cancel()
	if _, err := parseManifest(ended, []byte(`{"v":1,"entries":[`+strings.Join(dirs, ",")+`]}`)); !errors.Is(err, context.Canceled) {
		t.Fatalf("a cancelled parse of entries only: %v", err)
	}
	links := linkBomb(500, 1)
	if _, err := parseManifest(&errAfter{Context: t.Context()}, links); !errors.Is(err, context.Canceled) {
		t.Fatalf("a parse whose context ends before the link checks: %v", err)
	}
}

// REVIEW-1552-r1 L2: assembling the same manifest again returns the committed output without reading an input or
// writing a byte; once that output is gone, it is assembled again.
func TestBlobAssembleReusesItsOutput(t *testing.T) {
	s, _ := testBlobStore(t, 1<<30)
	md := putCorpus(t, s, 1000, corpusTree())
	first, size, err := s.assemble(t.Context(), "alice", 1000, md)
	must(t, err)
	opened := 0
	afterBlobOpenHook = func(string) { opened++ }
	t.Cleanup(func() { afterBlobOpenHook = nil })
	again, againSize, err := s.assemble(t.Context(), "alice", 1000, md)
	if err != nil || again != first || againSize != size || opened != 0 {
		t.Fatalf("a repeated assembly: %s %d %v, %d inputs read (want %s, none read)", again, againSize, err, opened, first)
	}
	dir, _ := s.dir(1000)
	must(t, os.Remove(filepath.Join(dir, first.String())))
	s.changed(dir)
	rebuilt, _, err := s.assemble(t.Context(), "alice", 1000, md)
	if err != nil || rebuilt != first || opened == 0 {
		t.Fatalf("an assembly whose earlier output is gone: %s %v, %d inputs read", rebuilt, err, opened)
	}
}

// An assembly's admission evicts unpinned blobs to fit its own size within the member's share (the L4 mutant
// evict(dir, 0) survived before).
func TestBlobAssemblyEvictsForRoom(t *testing.T) {
	s, _ := testBlobStore(t, 1<<34)
	md := putCorpus(t, s, 1000, corpusTree()) // inputs just uploaded: pinned; the tar is 217,600 bytes
	old := bytes.Repeat([]byte("o"), 2<<20)
	putBlob(t, s, 1000, old)
	dir, _ := s.dir(1000)
	aged := time.Now().Add(-2 * blobPinTTL)
	must(t, os.Chtimes(filepath.Join(dir, digestOf(old).String()), aged, aged))
	s.changed(dir)
	s.uidBytes = 2<<20 + 100<<10 // the old blob fits alone, not with the tar
	if _, _, err := s.assemble(t.Context(), "alice", 1000, md); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Lstat(filepath.Join(dir, digestOf(old).String())); !errors.Is(err, fs.ErrNotExist) {
		t.Fatalf("the unpinned 2 MiB blob was kept although the tar needs its room: %v", err)
	}
}

// BenchmarkBlobNeed answers a 50,000-file manifest against a store of 9,990 blobs (near the 10,000-entry cap): one listing
// of the store, then one lstat per present digest. Recorded on dev-box (ZFS, 2026-11-25, two runs): 1.22 and 1.41 s
// per call, manifest read and parse included; a glob per missing digest made it about 520 s (13 ms each, REVIEW-1552-r1 R4).
func BenchmarkBlobNeed(b *testing.B) {
	s, _ := testBlobStore(b, 1<<34)
	dir, err := s.dir(1000)
	if err != nil {
		b.Fatal(err)
	}
	rows := make([]string, 50_000)
	for i := range rows {
		data := []byte(fmt.Sprintf("file %d", i))
		d := digestOf(data)
		if i < 9_990 {
			if err := os.WriteFile(filepath.Join(dir, d.String()), data, 0o400); err != nil {
				b.Fatal(err)
			}
		}
		rows[i] = fmt.Sprintf(`{"path":"f%06d","mode":420,"size":%d,"sha256":%q}`, i, len(data), d.String())
	}
	payload := []byte(`{"v":1,"entries":[` + strings.Join(rows, ",") + `]}`)
	md := digestOf(payload)
	if st, err := s.put(b.Context(), "a", 1000, md, int64(len(payload)), 0, bytes.NewReader(payload)); err != nil || !st.Committed {
		b.Fatalf("the %d-byte manifest in one request: %+v %v", len(payload), st, err) // under blobPutBytes
	}
	for b.Loop() {
		missing, err := s.need(b.Context(), 1000, md)
		if err != nil || len(missing) != 50_000-9_990 {
			b.Fatalf("need: %d missing, %v", len(missing), err)
		}
	}
}

// oracleResolve is the r1 head's string resolver (validate_link's shape, per link, no memo): the differential oracle for
// the memoised trie walk.
func oracleResolve(path string, links map[string]string) error {
	pending := strings.Split(path, "/")
	var parts []string
	hops := 0
	for len(pending) > 0 {
		part := pending[0]
		pending = pending[1:]
		switch part {
		case "", ".":
			continue
		case "..":
			if len(parts) == 0 {
				return errManifest
			}
			parts = parts[:len(parts)-1]
			continue
		}
		key := part
		if len(parts) > 0 {
			key = strings.Join(parts, "/") + "/" + part
		}
		target, isLink := links[foldPath(key)]
		if !isLink {
			parts = append(parts, part)
			continue
		}
		if hops++; hops > manifestLinkHops {
			return errManifest
		}
		pending = append(strings.Split(target, "/"), pending...)
	}
	return nil
}

// The memoised walk (phantom depth, no node inserted) accepts and refuses exactly what the per-link string resolver
// does, over random trees with links through links, "..", ".", empty parts, case variants and missing names.
func TestManifestLinksMatchTheOracle(t *testing.T) {
	t.Parallel()
	rng := mathrand.New(mathrand.NewSource(1552)) //nolint:gosec // a reproducible sequence
	names := []string{"a", "b", "A", "c"}
	parts := []string{"a", "b", "A", "B", "c", "x", "..", ".", "", "l", "L", "m"}
	accepted, refused := 0, 0
	for range 20_000 {
		var rows []string
		links := map[string]string{}
		dirs := []string{""}
		var paths []string
		for range 1 + rng.Intn(6) {
			parent := dirs[rng.Intn(len(dirs))]
			name := names[rng.Intn(len(names))]
			if rng.Intn(3) == 0 {
				name = []string{"l", "m"}[rng.Intn(2)]
			}
			p := name
			if parent != "" {
				p = parent + "/" + name
			}
			paths = append(paths, p)
			if name == "l" || name == "m" {
				target := []string{parts[rng.Intn(len(parts))]}
				for range rng.Intn(5) {
					target = append(target, parts[rng.Intn(len(parts))])
				}
				if target[0] == "" {
					target[0] = "." // relative: an absolute target is refused before any link resolves
				}
				links[p] = strings.Join(target, "/")
			} else {
				dirs = append(dirs, p)
			}
		}
		slices.SortFunc(paths, func(a, b string) int {
			if walkLess(a, b) {
				return -1
			}
			return 1
		})
		paths = slices.Compact(paths)
		folded := map[string]string{}
		for _, p := range paths {
			if l, ok := links[p]; ok {
				rows = append(rows, fmt.Sprintf(`{"path":%q,"link":%q}`, p, l))
				folded[foldPath(p)] = l
			} else {
				rows = append(rows, fmt.Sprintf(`{"path":%q,"dir":true}`, p))
			}
		}
		_, err := parseManifest(t.Context(), []byte(`{"v":1,"entries":[`+strings.Join(rows, ",")+`]}`))
		if errors.Is(err, errManifest) && !strings.Contains(err.Error(), "link") {
			continue // refused for its paths (case collisions, a file under a link), before any link is resolved
		}
		var want error
		for p := range folded {
			if want = oracleResolve(p, folded); want != nil {
				break
			}
		}
		if (err == nil) != (want == nil) {
			t.Fatalf("manifest %v: walk %v, oracle %v", rows, err, want)
		}
		if err == nil {
			accepted++
		} else {
			refused++
		}
	}
	if accepted < 1000 || refused < 1000 {
		t.Fatalf("a weak sample: %d accepted, %d refused", accepted, refused)
	}
}

// nodeBomb is REVIEW-1552-r2 R10: links whose 4096-byte targets name nothing in the manifest, each in its own subtree.
// bombBytes is the node bomb's size, and the file manifest's it is held to. Both allocations grow with the size, so a quarter of
// manifestMaxBytes shows what the whole does (the walk it replaced allocated about 125 times the file manifest's); two whole
// manifests cost the race run 43 s (2026-12-11).
const bombBytes = manifestMaxBytes / 4

func nodeBomb() []byte {
	var rows []string
	target := func(i int) string {
		head := fmt.Sprintf("u%d/", i)
		return head + strings.TrimSuffix(strings.Repeat("a/", (manifestPathMax-len(head))/2), "/")
	}
	size := 0
	for i := 0; size < bombBytes-8192; i++ {
		row := fmt.Sprintf(`{"path":"l%05d","link":%q}`, i, target(i))
		rows = append(rows, row)
		size += len(row) + 1
	}
	return []byte(`{"v":1,"entries":[` + strings.Join(rows, ",") + `]}`)
}

// B3: resolving links that walk through names the manifest lacks allocates nothing per component (no trie node). The
// node bomb allocates no more than an honest file manifest of the same size (JSON decoding dominates both); the
// inserting walk it replaces allocated about 2 GB for it.
func TestManifestNodeBombStaysSmall(t *testing.T) {
	if inOwnProcess(t) { // it measures this process's allocations
		return
	}
	sha := digestOf([]byte("x")).String()
	var rows []string
	for size := 0; len(rows) < 49_000 && size < bombBytes-8192; {
		row := fmt.Sprintf(`{"path":"f%05d%s","mode":420,"size":1,"sha256":%q}`, len(rows), strings.Repeat("n", 240), sha)
		rows = append(rows, row)
		size += len(row) + 1
	}
	allocOf := func(m []byte) uint64 {
		var before, after runtime.MemStats
		runtime.GC()
		runtime.ReadMemStats(&before)
		if _, err := parseManifest(t.Context(), m); err != nil {
			t.Fatalf("a valid %d-byte manifest: %v", len(m), err)
		}
		runtime.ReadMemStats(&after)
		return after.TotalAlloc - before.TotalAlloc
	}
	baseline := allocOf([]byte(`{"v":1,"entries":[` + strings.Join(rows, ",") + `]}`))
	bomb := nodeBomb()
	got := allocOf(bomb)
	t.Logf("node bomb %d bytes: %d allocated; file baseline: %d", len(bomb), got, baseline)
	if got > baseline*3/2 {
		t.Fatalf("the node bomb allocated %d bytes, over 1.5x the %d of a file manifest of its size", got, baseline)
	}
}

// REVIEW-1552-r3 B4: the admission's mutex is box-wide, so an assembly pins its inputs outside it, and a manifest of 50,000
// inputs costs the mutex no more than one of a few. Both are counted, not timed, so a loaded host cannot fail them: a
// runner that deschedules a goroutine holding the mutex stretches every wait, never the work done under it (#2625, and a
// full check pool on 12-13). Nothing else in this test takes the mutex, so a TryLock that fails in a pin means the assembly
// holds it, and the same probe inside the admission must see it held. The work the admission does is counted in heap
// objects from the last pin to the admission's create: per manifest entry it would be at least 50,000 (an Lstat each), while
// the store-bounded work (the volume probe, the eviction plan over this store's two blobs, the space check) is a few hundred.
func TestBlobAssemblyPinsOutsideTheAdmissionLockAndDoesNoPerInputWorkUnderIt(t *testing.T) {
	s, budget := testBlobStore(t, 1<<34)
	present := []byte("the one present input")
	putBlob(t, s, 1000, present)
	rows := []string{fmt.Sprintf(`{"path":"a","mode":420,"size":%d,"sha256":%q}`, len(present), digestOf(present).String())}
	for i := range 49_999 {
		rows = append(rows, fmt.Sprintf(`{"path":"f%05d","mode":420,"size":1,"sha256":%q}`, i, digestOf([]byte(fmt.Sprint(i))).String()))
	}
	md := putBlob(t, s, 1000, []byte(`{"v":1,"entries":[`+strings.Join(rows, ",")+`]}`))
	held := func() bool {
		if budget.mu.TryLock() {
			budget.mu.Unlock()
			return false
		}
		return true
	}
	mallocs := func() uint64 {
		var m runtime.MemStats
		runtime.ReadMemStats(&m)
		return m.Mallocs
	}
	var touches, pinsUnderMutex, admissions, pinsBeforeAdmission int
	var heldInAdmission bool
	var afterPins, admitted uint64
	touchBlob = func(path string, at time.Time) error {
		touches++
		if held() {
			pinsUnderMutex++
		}
		afterPins = mallocs()
		return os.Chtimes(path, at, at)
	}
	afterAssemblyCreateHook = func(string) {
		admitted = mallocs()
		admissions++
		pinsBeforeAdmission = touches
		heldInAdmission = held()
	}
	t.Cleanup(func() {
		touchBlob = func(path string, at time.Time) error { return os.Chtimes(path, at, at) }
		afterAssemblyCreateHook = nil
	})
	if _, _, err := s.assemble(t.Context(), "alice", 1000, md); err == nil {
		t.Fatal("an assembly with absent inputs succeeded")
	}
	if touches != 1 || pinsUnderMutex != 0 {
		t.Fatalf("%d inputs touched (want 1, the present one), %d of them under the admission mutex (want none)", touches, pinsUnderMutex)
	}
	if admissions != 1 || pinsBeforeAdmission != 1 || !heldInAdmission {
		t.Fatalf("admissions %d (want 1), pins before it %d (want 1), mutex held in it %v (want true)",
			admissions, pinsBeforeAdmission, heldInAdmission)
	}
	work := admitted - afterPins
	t.Logf("heap objects from the last pin to the admission's create: %d", work)
	if work > 10_000 {
		t.Fatalf("the admission allocated %d heap objects for a 50,000-input manifest; its work under the mutex grows with the manifest", work)
	}
}

// The admission never evicts the assembly's own inputs, even when pinning them did nothing (a failed touch).
func TestBlobAssemblyKeepsItsInputsWithoutPins(t *testing.T) {
	touchBlob = func(string, time.Time) error { return nil }
	t.Cleanup(func() { touchBlob = func(path string, at time.Time) error { return os.Chtimes(path, at, at) } })
	s, _ := testBlobStore(t, 1<<34)
	s.uidBytes = 3 << 20
	a, b := bytes.Repeat([]byte("a"), 1<<20), bytes.Repeat([]byte("b"), 1<<20)
	md := putCorpus(t, s, 1000, []corpusEntry{{path: "x", mode: 0o644, data: a}, {path: "y", mode: 0o644, data: b}})
	dir, _ := s.dir(1000)
	old := time.Now().Add(-2 * blobPinTTL)
	for _, d := range []blobDigest{digestOf(a), digestOf(b)} {
		must(t, os.Chtimes(filepath.Join(dir, d.String()), old, old))
	}
	s.changed(dir)
	if _, _, err := s.assemble(t.Context(), "alice", 1000, md); err != nil {
		t.Fatalf("an assembly whose unpinned inputs fill the share: %v", err)
	}
}
