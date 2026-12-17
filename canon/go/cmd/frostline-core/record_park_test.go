package main

import (
	"bytes"
	"context"
	"errors"
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/domain/principal"
	"frostline/schema"
	"frostline/service"
)

// remoteStop is a record stop's call as the service hands it to the handler for a remote front: Artifact does what the
// service does with it, and counts what it announced.
type remoteStop struct {
	store *blobStore
	outs  []string
	sizes []int64
}

func (r *remoteStop) call(p principal.Principal) *service.Request {
	return &service.Request{
		Caller: service.Caller{Principal: p},
		Remote: true,
		Artifact: func(a wire.Artifact, f *os.File) error {
			if a.Out == "" {
				if a.Size <= wire.MaxInlineArtifact {
					return errors.New("an inline artifact in a test that parks")
				}
				out, err := r.store.parkArtifact(context.Background(), p.Account, p.UID, a.Size, f) // the service's Park hook
				if err != nil {
					return err
				}
				a.Out = out
			}
			r.outs = append(r.outs, a.Out)
			r.sizes = append(r.sizes, a.Size)
			return nil
		},
	}
}

// A recording near the box's free-space floor stops over a remote front (REVIEW-1666 item 3): the stop's archive moves into
// the member's store instead of being copied, so the ledger charges its bytes once. A copy would charge the take's archive and
// the blob, and the stop would fail with a space refusal where the local stop succeeds. A repeated stop announces the same
// blob and builds nothing. The ledger is mixed: an installed app and an earlier upload of the member sit beside the take.
func TestRecordStopOverARemoteFrontIsChargedOnce(t *testing.T) {
	const block = 4096
	data := randomBytes(t, 5<<20)      // over the 4 MiB inline limit
	archive := int64(len(data)) + 1536 // the tar: one header, the data, two end blocks
	state := t.TempDir()
	// Free space leaves room for half an archive above the floor: the stop's own archive is already on disk and is not asked
	// for again, but a copy of it would be.
	budget := &archiveBudget{probe: func(string) (archiveUsage, uint64, error) {
		return archiveUsage{bytes: archiveDiskFloor + uint64(archive/2), //nolint:gosec // G115: a positive test size
			inodes: archiveInodeFloor + 1_000_000}, block, nil
	}}
	store := newBlobStore(state, budget)
	caller := principal.Principal{Account: "alice", UID: uint32(os.Getuid())} //nolint:gosec // a uid
	path, yes := "/caller/take", true
	scope := writeRecordSessionFixture(t, state)
	earlier := randomBytes(t, 2<<20) // uploaded before the recording starts: an open take holds its whole reservation
	_, err := store.put(t.Context(), "alice", caller.UID, digestOf(earlier), int64(len(earlier)), 0, bytes.NewReader(earlier))
	must(t, err)
	rec, err := openRecordDirectory(state, caller, "dev", scope, &schema.RecordArgs{Out: &path, Background: &yes})
	if err != nil {
		t.Fatal(err)
	}
	defer rec.Close()
	rec.blobs = store
	must(t, os.WriteFile(filepath.Join(rec.path, "output", "screen.bin"), data, 0o600))
	app := randomBytes(t, 1<<20)
	must(t, os.MkdirAll(filepath.Join(state, "apps", "alice"), 0o700))
	must(t, os.WriteFile(filepath.Join(state, "apps", "alice", "pack.bin"), app, 0o600))

	stop := &remoteStop{store: store}
	if err = rec.Send(t.Context(), stop.call(caller)); err != nil {
		t.Fatalf("a remote stop near the floor: %v", err)
	}
	if len(stop.outs) != 1 || stop.sizes[0] != archive {
		t.Fatalf("announced %v sizes %v, want one output of %d bytes", stop.outs, stop.sizes, archive)
	}
	sum, err := parseBlobDigest(stop.outs[0])
	must(t, err)
	f, err := store.open(caller.UID, sum)
	must(t, err)
	got, err := io.ReadAll(f)
	_ = f.Close()
	if err != nil || digestOf(got) != sum || int64(len(got)) != archive {
		t.Fatalf("the parked archive: %d bytes, %v", len(got), err)
	}
	if _, statErr := os.Lstat(filepath.Join(rec.path, recordTarName)); !errors.Is(statErr, os.ErrNotExist) {
		t.Fatalf("the take still holds its own copy of the archive: %v", statErr)
	}
	// One charge: the take keeps its recorded output, the store keeps the archive and the earlier upload, and nothing is
	// counted twice.
	takes, err := recordingUsage(t.Context(), state, caller.UID, block)
	must(t, err)
	blobs, err := budget.blobs.usage(t.Context(), state, caller.UID, block, time.Now())
	must(t, err)
	apps, _, err := installedUsage(t.Context(), nil, filepath.Join(state, "apps"), "alice", block, archiveBoxBytes)
	must(t, err)
	stored := uint64(archive) + uint64(len(earlier)) //nolint:gosec // G115: a positive test size
	wantBlobs := stored + 4*block                    // each blob and the directory add a block
	wantTake := uint64(len(data)) + 16*block         // the output, its directories and the take's own files
	if blobs.owner.bytes < stored || blobs.owner.bytes > wantBlobs || takes.owner.bytes > wantTake || apps.bytes < uint64(len(app)) {
		t.Fatalf("ledger: blobs %d (want about %d), take %d (want at most %d), apps %d", blobs.owner.bytes, wantBlobs, takes.owner.bytes, wantTake, apps.bytes)
	}
	// A repeated stop announces the same blob and builds no second archive.
	if err = rec.Send(t.Context(), stop.call(caller)); err != nil {
		t.Fatalf("a repeated stop: %v", err)
	}
	if len(stop.outs) != 2 || stop.outs[1] != stop.outs[0] {
		t.Fatalf("a repeated stop announced %v", stop.outs)
	}
	entries, err := os.ReadDir(rec.path)
	must(t, err)
	for _, e := range entries {
		if e.Name() == recordTarName || strings.HasPrefix(e.Name(), ".artifact") {
			t.Fatalf("a repeated stop built another archive: %s", e.Name())
		}
	}
}

// A parked output is held against eviction while its call runs, however long, and pinned for the pin window from the call's
// end (REVIEW-1666 item 4); before that, a long call's early output aged out of its 1 h pin and was evicted under pressure.
func TestParkedOutputIsHeldWhileItsCallRuns(t *testing.T) {
	s, _ := testBlobStore(t, 1<<30)
	data := randomBytes(t, 1<<20)
	d, err := s.park(t.Context(), "alice", 1000, bytes.NewReader(data), int64(len(data)))
	must(t, err)
	dir, err := s.dir(1000)
	must(t, err)
	blob := filepath.Join(dir, d.String())
	old := time.Now().Add(-3 * blobPinTTL) // the call has run for three pin windows
	must(t, os.Chtimes(blob, old, old))
	s.changed(dir, d.String())
	s.uidBytes = 1 // every unpinned blob is evicted
	must(t, s.evict(t.Context(), dir, 1, nil))
	if _, statErr := os.Lstat(blob); statErr != nil {
		t.Fatalf("a parked output of a running call was evicted: %v", statErr)
	}
	s.releaseParked(1000, []string{d.String()}) // the call ends
	must(t, s.evict(t.Context(), dir, 1, nil))
	info, statErr := os.Lstat(blob)
	if statErr != nil || time.Since(info.ModTime()) > time.Minute {
		t.Fatalf("the pin window did not restart at the call's end: %v", statErr)
	}
	must(t, os.Chtimes(blob, old, old)) // an hour after the call ended and nobody fetched it
	s.changed(dir, d.String())
	must(t, s.evict(t.Context(), dir, 1, nil))
	if _, statErr = os.Lstat(blob); !errors.Is(statErr, os.ErrNotExist) {
		t.Fatalf("a released output is never evicted: %v", statErr)
	}
}
