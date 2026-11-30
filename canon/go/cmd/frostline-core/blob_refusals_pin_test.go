package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"testing"

	"frostline/api/wire"
	"frostline/domain/room"
	"frostline/service"
)

// blobWant is the whole refusal: the call's exit code, the wire error's code, message and effect, and the data.blob kind
// serve turns into its HTTP refusal.
type blobWant struct {
	message string
	code    wire.Code
	kind    wire.BlobRefusal
	effect  wire.Effect
	exit    int
}

// checkBlobRefusal asserts the exact refusal shape: exit code, wire code, message, effect and data.blob; no result;
// the call counts as started (the handler ran).
func checkBlobRefusal(t *testing.T, what string, out service.Reply, want blobWant) { //nolint:gocritic // a reply is a value
	t.Helper()
	if out.Err == nil {
		t.Fatalf("%s: served: %+v %s", what, out, out.Result)
	}
	var data struct {
		Blob string `json:"blob"`
	}
	if out.Err.Data != nil {
		if err := json.Unmarshal(out.Err.Data, &data); err != nil {
			t.Fatalf("%s: data %s: %v", what, out.Err.Data, err)
		}
	}
	if out.Code != want.exit || out.Err.Code != want.code || out.Err.Message != want.message || out.Err.Effect != want.effect ||
		data.Blob != string(want.kind) || out.Result != nil || !out.Started {
		t.Fatalf("%s:\n got exit %d code %s message %q effect %s blob %q started %v result %s\nwant exit %d code %s message %q effect %s blob %q",
			what, out.Code, out.Err.Code, out.Err.Message, out.Err.Effect, data.Blob, out.Started, out.Result,
			want.exit, want.code, want.message, want.effect, want.kind)
	}
}

// TestBlobRefusalMappingPinned lists every branch of blobRefusal (blob_handler.go:157), the function that turns a store
// error into the wire refusal, with its exit code, wire code, message and effect. TestBlobRefusalKindsAndCodes already
// pins the kind and wire code of busy, space, stall and missing; every other row, and every row's exit code, message and
// effect, is newly pinned.
func TestBlobRefusalMappingPinned(t *testing.T) {
	usage := func(message string, kind wire.BlobRefusal) blobWant {
		return blobWant{exit: 2, code: wire.CodeUsage, message: message, kind: kind, effect: wire.EffectNone}
	}
	interrupted := func(message string) blobWant {
		return blobWant{exit: 5, code: wire.CodeDeadline, message: message, kind: wire.BlobInterrupted, effect: wire.EffectUnknown}
	}
	failed := blobWant{exit: 20, code: wire.CodeDeviceFailure, message: "the blob store failed", kind: wire.BlobStore, effect: wire.EffectUnknown}
	for _, tc := range []struct {
		err  error
		name string
		want blobWant
	}{
		// :164
		{name: "missing", err: errBlobMissing, want: usage("blob is not committed", wire.BlobMissing)},
		// :166
		{name: "mismatch", err: errBlobMismatch, want: usage("blob does not match its sha256", wire.BlobMismatch)},
		// :168
		{name: "range", err: errBlobRange, want: usage("upload range does not continue the blob", wire.BlobRange)},
		// :170 another upload holds the blob: busy, exit 4, the client re-reads the state
		{name: "busy", err: errBlobBusy, want: blobWant{exit: 4, code: wire.CodeBusy, message: "another upload of this blob is in progress", kind: wire.BlobRange, effect: wire.EffectNone}},
		// :172
		{name: "input", err: errBlobInput, want: usage("invalid blob request", wire.BlobInput)},
		{name: "too large", err: errBlobTooLarge, want: usage("a blob is at most 4 GiB", wire.BlobInput)},
		// :174 the archive ledger or the member's entry cap: denied
		{name: "space", err: errArchiveSpace, want: blobWant{exit: 2, code: wire.CodeDenied, message: "archive would exceed caller or box storage limits", kind: wire.BlobSpace, effect: wire.EffectNone}},
		// :176 the call or the upload ended mid-write: deadline, exit 5, a durable prefix may remain
		{name: "unexpected EOF", err: io.ErrUnexpectedEOF, want: interrupted("unexpected EOF")},
		{name: "cancelled", err: context.Canceled, want: interrupted("context canceled")},
		{name: "deadline", err: context.DeadlineExceeded, want: interrupted("context deadline exceeded")},
		{name: "stall", err: errBlobStall, want: interrupted("the upload stalled: no byte arrived within 30 s")},
		// :179 anything else hides its text: the store failed, exit 20
		{name: "store not private", err: errBlobStore, want: failed},
		{name: "unclassified", err: errors.New("disk on fire"), want: failed},
		{name: "wrapped store error", err: fmt.Errorf("open blob: %w", os.ErrPermission), want: failed},
		// a wrapped refusal keeps its wrapper's text (assemble names the digest, a manifest names its fault)
		{name: "wrapped mismatch keeps its text", err: fmt.Errorf("%w: abc", errBlobMismatch), want: usage("blob does not match its sha256: abc", wire.BlobMismatch)},
		{name: "wrapped missing keeps its text", err: fmt.Errorf("%w: abc", errBlobMissing), want: usage("blob is not committed: abc", wire.BlobMissing)},
		{name: "manifest fault is input", err: errManifest, want: usage("invalid blob request: invalid bundle manifest", wire.BlobInput)},
		{name: "wrapped busy", err: fmt.Errorf("lock: %w", errBlobBusy), want: blobWant{exit: 4, code: wire.CodeBusy, message: "lock: another upload of this blob is in progress", kind: wire.BlobRange, effect: wire.EffectNone}},
		// :159 a refusal after the store changed has an unknown effect, whatever its class
		{name: "written, range", err: writtenError{errBlobRange}, want: blobWant{exit: 2, code: wire.CodeUsage, message: "upload range does not continue the blob", kind: wire.BlobRange, effect: wire.EffectUnknown}},
		{name: "written, input", err: writtenError{errBlobInput}, want: blobWant{exit: 2, code: wire.CodeUsage, message: "invalid blob request", kind: wire.BlobInput, effect: wire.EffectUnknown}},
		{name: "written, mismatch", err: writtenError{fmt.Errorf("%w: abc", errBlobMismatch)}, want: blobWant{exit: 2, code: wire.CodeUsage, message: "blob does not match its sha256: abc", kind: wire.BlobMismatch, effect: wire.EffectUnknown}},
		{name: "written, cancelled", err: writtenError{context.Canceled}, want: interrupted("context canceled")},
		{name: "written, unclassified", err: writtenError{errors.New("write partial blob: no space")}, want: failed},
		// the first refusal of a joined error decides, in the order of the switch
		{name: "joined missing and stall", err: errors.Join(errBlobMissing, errBlobStall), want: usage("blob is not committed\nthe upload stalled: no byte arrived within 30 s", wire.BlobMissing)},
	} {
		t.Run(tc.name, func(t *testing.T) {
			checkBlobRefusal(t, tc.err.Error(), blobRefusal(tc.err), tc.want)
		})
	}
}

// TestBlobExitCodesPinned lists exitForBlob (blob_handler.go:187) for every wire code, none of which any test asserted.
func TestBlobExitCodesPinned(t *testing.T) {
	want := map[wire.Code]int{
		wire.CodeBusy: 4, wire.CodeDeadline: 5, wire.CodeNoSession: 3, wire.CodeDeviceFailure: 20, wire.CodeOutcomeUnknown: 20,
		wire.CodeUsage: 2, wire.CodeDenied: 2, wire.CodeStaleSession: 2, wire.CodeEvidenceUnavailable: 2, wire.CodeServiceRestarting: 2,
		wire.Code("not a code"): 2, // :200 the fallthrough
	}
	for _, c := range wire.Codes {
		if _, ok := want[c]; !ok {
			t.Errorf("wire code %q has no pinned exit code; add it", c)
		}
	}
	for c, exit := range want {
		if got := exitForBlob(c); got != exit {
			t.Errorf("exitForBlob(%q) = %d, want %d", c, got, exit)
		}
	}
}

// TestBlobHandlerRefusalsPinned drives blobHandler with a real store and lists every refusal the handler gives for a
// call (parse, put, stat, get, need, assemble), with the exact exit code, wire code, message, effect and data.blob.
// Existing coverage: TestParseBlobArgs asserts that parseBlobArgs returns errBlobInput for most parse rows (not the
// handler's outcome); TestBlobHandlerRoundTrip asserts only the kind of get-missing, put-range, stat-input and
// put-mismatch; the assemble tests assert the kind of a few. Everything else, and every exit code, message and effect, is
// newly pinned. Each row names the line that refuses (blob_handler.go, blob_store.go, blob_assemble.go,
// blob_manifest.go).
func TestBlobHandlerRefusalsPinned(t *testing.T) {
	good := []byte("hello blob")
	goodSHA := digestOf(good).String()
	other := digestOf([]byte("never stored")).String()
	empty := digestOf(nil).String()
	input := blobWant{exit: 2, code: wire.CodeUsage, message: "invalid blob request", kind: wire.BlobInput, effect: wire.EffectNone}
	rng := blobWant{exit: 2, code: wire.CodeUsage, message: "upload range does not continue the blob", kind: wire.BlobRange, effect: wire.EffectNone}
	missing := blobWant{exit: 2, code: wire.CodeUsage, message: "blob is not committed", kind: wire.BlobMissing, effect: wire.EffectNone}
	mismatch := blobWant{exit: 2, code: wire.CodeUsage, message: "blob does not match its sha256", kind: wire.BlobMismatch, effect: wire.EffectNone}
	storeFailed := blobWant{exit: 20, code: wire.CodeDeviceFailure, message: "the blob store failed", kind: wire.BlobStore, effect: wire.EffectUnknown}
	spaceOut := blobWant{exit: 2, code: wire.CodeDenied, message: "archive would exceed caller or box storage limits", kind: wire.BlobSpace, effect: wire.EffectNone}
	// the archive budget's own refusal says which limit and how to free it, after the sentence clients already know
	shortOfDisk := func(free string) blobWant {
		w := spaceOut
		w.message += ": the box is short of disk: " + free + " is free, this call and the others in progress need their room and 10.0 GiB must stay " +
			"free after them. Next: " + room.AdminDiskNext
		return w
	}
	manifestFault := func(detail string) blobWant {
		return blobWant{exit: 2, code: wire.CodeUsage, message: "invalid blob request: invalid bundle manifest: " + detail, kind: wire.BlobInput, effect: wire.EffectNone}
	}
	// manifest names a one-file tree whose blob is data with the stated sha and size.
	manifest := func(sha string, size int) string {
		return `{"v":1,"entries":[{"path":"f","mode":420,"size":` + strconv.Itoa(size) + `,"sha256":"` + sha + `"}]}`
	}
	// plantAs writes a committed-looking blob of the member (uid 1000) with the given bytes under another digest's name.
	plantAs := func(t *testing.T, s *blobStore, name string, data []byte) {
		t.Helper()
		dir, err := s.dir(1000)
		must(t, err)
		must(t, os.WriteFile(filepath.Join(dir, name), data, 0o400))
		s.changed(dir, name)
	}
	storeManifest := func(body string) func(*testing.T, *blobStore, *archiveBudget) {
		return func(t *testing.T, s *blobStore, _ *archiveBudget) { putBlob(t, s, 1000, []byte(body)) }
	}
	for _, tc := range []struct {
		setup    func(*testing.T, *blobStore, *archiveBudget)
		artifact func(wire.Artifact, *os.File) error
		name     string
		stdin    string
		args     []string
		want     blobWant
		free     uint64 // spare bytes in the ledger's volume; 0 means 1 GiB
		noStdin  bool
		noSink   bool // a get with no artifact sink
	}{
		// blob_handler.go:120 the call is not ACTION SHA
		{name: "parse: no arguments", args: nil, want: input},
		{name: "parse: only an action", args: []string{"stat"}, want: input},
		{name: "parse: three positionals", args: []string{"stat", goodSHA, "extra"}, want: input},
		// :142 an action the verb does not know
		{name: "parse: unknown action", args: []string{"drop", goodSHA}, want: input},
		{name: "parse: action in capitals", args: []string{"STAT", goodSHA}, want: input},
		// blob_store.go:81,84 the digest is not 64 lowercase hex digits
		{name: "parse: uppercase digest", args: []string{"stat", strings.ToUpper(goodSHA)}, want: input},
		{name: "parse: short digest", args: []string{"stat", goodSHA[:63]}, want: input},
		{name: "parse: long digest", args: []string{"stat", goodSHA + "0"}, want: input},
		{name: "parse: non-hex digest", args: []string{"stat", strings.Repeat("g", 64)}, want: input},
		{name: "parse: digest is an option", args: []string{"get", "--" + goodSHA[2:]}, want: input},
		// :138 put's flags on the other actions
		{name: "parse: stat with --size", args: []string{"stat", goodSHA, "--size", "1"}, want: input},
		{name: "parse: get with --offset", args: []string{"get", goodSHA, "--offset=0"}, want: input},
		{name: "parse: need with --size", args: []string{"need", goodSHA, "--size", "0"}, want: input},
		{name: "parse: assemble with --offset", args: []string{"assemble", goodSHA, "--offset", "0"}, want: input},
		// :133 put needs both numbers
		{name: "parse: put without --offset", args: []string{"put", goodSHA, "--size", "10"}, want: input},
		{name: "parse: put without --size", args: []string{"put", goodSHA, "--offset", "0"}, want: input},
		{name: "parse: put with neither", args: []string{"put", goodSHA}, want: input},
		// :108,:115 a flag's value
		{name: "parse: --size without a value", args: []string{"put", goodSHA, "--size"}, want: input},
		{name: "parse: --offset ends the line", args: []string{"put", goodSHA, "--size", "1", "--offset"}, want: input},
		{name: "parse: negative size", args: []string{"put", goodSHA, "--size", "-1", "--offset", "0"}, want: input},
		{name: "parse: size with a leading zero", args: []string{"put", goodSHA, "--size", "01", "--offset", "0"}, want: input},
		{name: "parse: size with a plus", args: []string{"put", goodSHA, "--size", "+1", "--offset", "0"}, want: input},
		{name: "parse: size not a number", args: []string{"put", goodSHA, "--size", "abc", "--offset", "0"}, want: input},
		{name: "parse: empty inline size", args: []string{"put", goodSHA, "--size=", "--offset", "0"}, want: input},
		{name: "parse: size beyond int64", args: []string{"put", goodSHA, "--size", "9223372036854775808", "--offset", "0"}, want: input},
		{name: "parse: size repeated", args: []string{"put", goodSHA, "--size", "1", "--size", "1", "--offset", "0"}, want: input},
		{name: "parse: offset repeated", args: []string{"put", goodSHA, "--size", "1", "--offset=0", "--offset", "0"}, want: input},
		// blob_store.go:301 a blob over 4 GiB, before any store is touched
		{name: "put: size over 4 GiB", args: []string{"put", goodSHA, "--size", strconv.FormatInt(blobMaxBytes+1, 10), "--offset", "0"},
			want: blobWant{exit: 2, code: wire.CodeUsage, message: "a blob is at most 4 GiB", kind: wire.BlobInput, effect: wire.EffectNone}},
		// :303 an offset past the end
		{name: "put: offset beyond size", args: []string{"put", goodSHA, "--size", "3", "--offset", "4"}, want: input},
		// :318 a blob already committed is not uploaded again
		{name: "put: blob already committed", args: []string{"put", goodSHA, "--size", "10", "--offset", "0"}, stdin: "hello blob",
			setup: func(t *testing.T, s *blobStore, _ *archiveBudget) { putBlob(t, s, 1000, good) }, want: rng},
		// :326 a write past the start with no partial to continue
		{name: "put: offset with no partial", args: []string{"put", goodSHA, "--size", "10", "--offset", "5"}, stdin: "blob", want: rng},
		// :326 the partial has another total size: only a write from the start may replace it
		{name: "put: partial of another total", args: []string{"put", goodSHA, "--size", "10", "--offset", "3"}, stdin: "lo blob",
			setup: func(t *testing.T, s *blobStore, _ *archiveBudget) {
				if _, err := s.put(t.Context(), "alice", 1000, digestOf(good), 11, 0, bytes.NewReader(good[:3])); err != nil {
					t.Fatal(err)
				}
			}, want: rng},
		// :423 the partial is not where the client thinks it is
		{name: "put: offset behind the partial", args: []string{"put", goodSHA, "--size", "10", "--offset", "2"}, stdin: "llo blob",
			setup: func(t *testing.T, s *blobStore, _ *archiveBudget) {
				if _, err := s.put(t.Context(), "alice", 1000, digestOf(good), 10, 0, bytes.NewReader(good[:5])); err != nil {
					t.Fatal(err)
				}
			}, want: rng},
		// :455 the last byte arrives and the bytes are not the blob: mismatch, the partial is dropped
		{name: "put: bytes do not match the digest", args: []string{"put", goodSHA, "--size", "10", "--offset", "0"}, stdin: "HELLO BLOB", want: mismatch},
		// :449 more bytes than the request may carry: refused, but the prefix is durable
		{name: "put: more bytes than the size", args: []string{"put", goodSHA, "--size", "10", "--offset", "0"}, stdin: "hello blob and more",
			want: blobWant{exit: 2, code: wire.CodeUsage, message: "invalid blob request", kind: wire.BlobInput, effect: wire.EffectUnknown}},
		// :473 an empty blob with a body, and :476 an empty blob under another digest
		{name: "put: empty blob with a body", args: []string{"put", empty, "--size", "0", "--offset", "0"}, stdin: "x", want: input},
		{name: "put: empty blob under another digest", args: []string{"put", goodSHA, "--size", "0", "--offset", "0"}, want: mismatch},
		// :357 the archive ledger has no room for the partial
		{name: "put: no room in the archive", args: []string{"put", goodSHA, "--size", "10", "--offset", "0"}, stdin: "hello blob", free: 1, want: shortOfDisk("10.0 GiB")},
		// :604 the member's entry cap, after eviction
		{name: "put: member entry cap", args: []string{"put", goodSHA, "--size", "10", "--offset", "0"}, stdin: "hello blob",
			setup: func(t *testing.T, s *blobStore, _ *archiveBudget) {
				s.uidEntries = 2
				for _, b := range []string{"one", "two"} {
					putBlob(t, s, 1000, []byte(b))
				}
			}, want: spaceOut},
		// :205 another upload holds the partial: busy, exit 4
		{name: "put: another upload holds the blob", args: []string{"put", goodSHA, "--size", "10", "--offset", "5"}, stdin: " blob",
			setup: func(t *testing.T, s *blobStore, _ *archiveBudget) {
				if _, err := s.put(t.Context(), "alice", 1000, digestOf(good), 10, 0, bytes.NewReader(good[:5])); err != nil {
					t.Fatal(err)
				}
				dir, err := s.dir(1000)
				must(t, err)
				lockFile(t, filepath.Join(dir, partName(digestOf(good), 10)))
			}, want: blobWant{exit: 4, code: wire.CodeBusy, message: "another upload of this blob is in progress", kind: wire.BlobRange, effect: wire.EffectNone}},
		// :148 the member's store is not private
		{name: "stat: store directory is group-readable", args: []string{"stat", goodSHA}, want: storeFailed,
			setup: func(t *testing.T, s *blobStore, _ *archiveBudget) {
				root, err := privateRoot(s.state)
				must(t, err)
				must(t, os.Mkdir(filepath.Join(root, blobDirPrefix+"1000"), 0o755)) //nolint:gosec // G301: the refusal under test
			}},
		{name: "put: store directory is group-readable", args: []string{"put", goodSHA, "--size", "10", "--offset", "0"}, stdin: "hello blob", want: storeFailed,
			setup: func(t *testing.T, s *blobStore, _ *archiveBudget) {
				root, err := privateRoot(s.state)
				must(t, err)
				must(t, os.Mkdir(filepath.Join(root, blobDirPrefix+"1000"), 0o755)) //nolint:gosec // G301: the refusal under test
			}},
		// :273 a partial that is not a regular file of the announced size (stat reads it)
		{name: "stat: partial larger than its name says", args: []string{"stat", goodSHA}, want: storeFailed,
			setup: func(t *testing.T, s *blobStore, _ *archiveBudget) {
				plantAs(t, s, partName(digestOf(good), 4), good)
			}},
		// :554 get of a blob that is not committed
		{name: "get: not committed", args: []string{"get", other}, want: missing},
		// :562 get of a blob whose mode another account could reach
		{name: "get: blob mode changed", args: []string{"get", goodSHA}, want: storeFailed,
			setup: func(t *testing.T, s *blobStore, _ *archiveBudget) {
				putBlob(t, s, 1000, good)
				dir, err := s.dir(1000)
				must(t, err)
				must(t, os.Chmod(filepath.Join(dir, goodSHA), 0o644)) //nolint:gosec // G302: the refusal under test
			}},
		// blob_handler.go:76 a get whose call has no artifact sink
		{name: "get: no artifact sink", args: []string{"get", goodSHA}, noSink: true, want: storeFailed,
			setup: func(t *testing.T, s *blobStore, _ *archiveBudget) { putBlob(t, s, 1000, good) }},
		// :80 a get whose artifact could not be sent: exit 20, no data.blob, started
		{name: "get: artifact send fails", args: []string{"get", goodSHA}, artifact: func(wire.Artifact, *os.File) error { return errors.New("peer went away") },
			setup: func(t *testing.T, s *blobStore, _ *archiveBudget) { putBlob(t, s, 1000, good) },
			want:  blobWant{exit: 20, code: wire.CodeDeviceFailure, message: "the blob could not be sent", effect: wire.EffectNone}},
		// blob_assemble.go:89 need and assemble of a manifest that is not committed
		{name: "need: manifest not committed", args: []string{"need", other}, want: missing},
		{name: "assemble: manifest not committed", args: []string{"assemble", other}, want: missing},
		// :61 a blob too large to be a manifest is refused unread
		{name: "need: blob over 16 MiB", args: []string{"need", digestOf([]byte("huge")).String()},
			setup: func(t *testing.T, s *blobStore, _ *archiveBudget) { sparseBlob(t, s, 1000, "huge", manifestMaxBytes+1) },
			want:  manifestFault("larger than 16 MiB")},
		// :76 a manifest whose bytes are not its name: refused, dropped, so the effect is unknown
		{name: "need: manifest bytes do not match", args: []string{"need", digestOf([]byte("claimed")).String()},
			setup: func(t *testing.T, s *blobStore, _ *archiveBudget) {
				plantAs(t, s, digestOf([]byte("claimed")).String(), []byte("actual"))
			},
			want: blobWant{exit: 2, code: wire.CodeUsage, message: "blob does not match its sha256: " + digestOf([]byte("claimed")).String(),
				kind: wire.BlobMismatch, effect: wire.EffectUnknown}},
		// blob_manifest.go:55 manifest faults, each through need and through assemble
		{name: "need: manifest is not JSON", args: []string{"need", digestOf([]byte("not json")).String()},
			setup: storeManifest("not json"), want: manifestFault("invalid JSON payload")},
		{name: "assemble: manifest version 2", args: []string{"assemble", digestOf([]byte(`{"v":2,"entries":[{"path":"d","dir":true}]}`)).String()},
			setup: storeManifest(`{"v":2,"entries":[{"path":"d","dir":true}]}`), want: manifestFault("v must be 1")},
		{name: "need: manifest with no entries", args: []string{"need", digestOf([]byte(`{"v":1,"entries":[]}`)).String()},
			setup: storeManifest(`{"v":1,"entries":[]}`), want: manifestFault("a manifest holds 1 to 50000 entries")},
		{name: "assemble: entry escapes the tree", args: []string{"assemble", digestOf([]byte(`{"v":1,"entries":[{"path":"../x","dir":true}]}`)).String()},
			setup: storeManifest(`{"v":1,"entries":[{"path":"../x","dir":true}]}`),
			// the entry prefix wraps the manifest error, so the message does not start with the usual text (blob_manifest.go:93)
			want: blobWant{exit: 2, code: wire.CodeUsage, message: "entry 0: invalid blob request: invalid bundle manifest: invalid path \"../x\"", kind: wire.BlobInput, effect: wire.EffectNone}},
		// :131 a stored blob of the digest has another size than the manifest says
		{name: "need: stored blob has another size", args: []string{"need", digestOf([]byte(manifest(digestOf([]byte("abc")).String(), 5))).String()},
			setup: func(t *testing.T, s *blobStore, _ *archiveBudget) {
				putBlob(t, s, 1000, []byte("abc"))
				putBlob(t, s, 1000, []byte(manifest(digestOf([]byte("abc")).String(), 5)))
			}, want: manifestFault("entry 0: the stored blob of its sha256 has another size")},
		// blob_manifest.go:123 a tree larger than a blob
		{name: "assemble: tree larger than a blob", args: []string{"assemble", digestOf([]byte(manifest(other, blobMaxBytes))).String()},
			setup: storeManifest(manifest(other, blobMaxBytes)),
			want:  blobWant{exit: 2, code: wire.CodeUsage, message: "a blob is at most 4 GiB: the assembled tree is larger than a blob", kind: wire.BlobInput, effect: wire.EffectNone}},
		// blob_assemble.go:363 an input blob that is not committed
		{name: "assemble: input blob missing", args: []string{"assemble", digestOf([]byte(manifest(goodSHA, len(good)))).String()},
			setup: storeManifest(manifest(goodSHA, len(good))),
			want:  blobWant{exit: 2, code: wire.CodeUsage, message: "blob is not committed: " + goodSHA, kind: wire.BlobMissing, effect: wire.EffectNone}},
		// :404 an input blob whose bytes are not its name: refused and dropped
		{name: "assemble: input blob corrupt", args: []string{"assemble", digestOf([]byte(manifest(goodSHA, len(good)))).String()},
			setup: func(t *testing.T, s *blobStore, _ *archiveBudget) {
				plantAs(t, s, goodSHA, []byte("HELLO BLOB"))
				putBlob(t, s, 1000, []byte(manifest(goodSHA, len(good))))
			},
			want: blobWant{exit: 2, code: wire.CodeUsage, message: "blob does not match its sha256: " + goodSHA, kind: wire.BlobMismatch, effect: wire.EffectUnknown}},
		// :294 the assembly does not fit the archive ledger
		{name: "assemble: no room in the archive", args: []string{"assemble", digestOf([]byte(manifest(goodSHA, len(good)))).String()},
			setup: func(t *testing.T, s *blobStore, b *archiveBudget) {
				putBlob(t, s, 1000, good)
				putBlob(t, s, 1000, []byte(manifest(goodSHA, len(good))))
				b.probe = func(string) (archiveUsage, uint64, error) {
					return archiveUsage{bytes: archiveDiskFloor, inodes: archiveInodeFloor + 100000}, 4096, nil
				}
			}, want: shortOfDisk("10.0 GiB")},
	} {
		t.Run(tc.name, func(t *testing.T) {
			free := tc.free
			if free == 0 {
				free = 1 << 30
			}
			s, budget := testBlobStore(t, free)
			if tc.setup != nil {
				tc.setup(t, s, budget)
			}
			c := blobCall(tc.args...)
			if tc.stdin != "" || len(tc.args) > 0 && tc.args[0] == "put" {
				c.Stdin = strings.NewReader(tc.stdin)
			}
			if len(tc.args) > 0 && tc.args[0] == "get" && !tc.noSink {
				c.Artifact = func(wire.Artifact, *os.File) error { return nil }
				if tc.artifact != nil {
					c.Artifact = tc.artifact
				}
			}
			out, _ := blobHandler(s)(t.Context(), c)
			checkBlobRefusal(t, strings.Join(tc.args, " "), out, tc.want)
		})
	}
}
