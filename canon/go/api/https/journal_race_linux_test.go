package https

import (
	"bytes"
	"context"
	"crypto/rand"
	"crypto/sha256"
	"io"
	"log/slog"
	"testing"
	"time"
)

// REVIEW-1676-1678-1679, #1678 finding 1 (regression test). Serve once journaled Begin before the core accepted a byte, and
// ended it only on commit or a digest mismatch. A credential whose first write lost the race at offset 0 (another credential's partial
// got there first) keeps a journal line, and a restarted serve restores it as the OWNER of the other credential's
// partial: it then reads that partial's progress through HEAD and appends its own bytes to it, so the real owner's
// upload ends in a digest mismatch and is discarded.
func TestRaceLoserIsNotRestoredAsTheOwnerOfAnotherCredentialsPartial(t *testing.T) {
	data := make([]byte, 3000)
	if _, err := rand.Read(data); err != nil {
		t.Fatal(err)
	}
	d := Digest(sha256.Sum256(data))
	total := int64(len(data))
	victim, thief := Grant{Name: "admin", Key: 1}, Grant{Name: "agent", Key: 2}
	store := newMemBlobs(t)
	j := &memJournal{}
	first, err := NewServer(rvConfig(t, store, j))
	if err != nil {
		t.Fatal(err)
	}
	ctx := context.Background()

	// The thief opens its PUT at offset 0 first; its body is still in flight when the victim's first chunk lands.
	pr, pw := io.Pipe()
	lost := make(chan error, 1)
	go func() {
		_, werr := first.putBlob(ctx, thief, d, total, 0, pr, 1000)
		lost <- werr
	}()
	for deadline := time.Now().Add(5 * time.Second); ; time.Sleep(time.Millisecond) {
		if first.uploadState(thief, d).partial {
			break // the thief reserved the upload and its body is in flight
		}
		if time.Now().After(deadline) {
			t.Fatal("the thief's request never reserved the upload")
		}
	}
	if _, perr := first.putBlob(ctx, victim, d, total, 0, bytes.NewReader(data[:1000]), 1000); perr != nil {
		t.Fatalf("victim chunk 1: %v", perr)
	}
	_, _ = pw.Write(bytes.Repeat([]byte{'x'}, 1000))
	_ = pw.Close()
	if lerr := <-lost; lerr == nil {
		t.Fatal("the thief's racing write was accepted")
	}

	if first.uploadState(thief, d).partial {
		t.Fatal("the race loser kept its reservation and can read the victim's progress")
	}

	// Restart: the journal must not name the race loser, and the victim's journaled upload must resume.
	second, err := NewServer(rvConfig(t, store, j))
	if err != nil {
		t.Fatal(err)
	}
	if st := second.uploadState(thief, d); st.partial {
		t.Fatal("a restarted serve restored the race loser as the owner of the victim's partial")
	}
	if _, err := second.putBlob(ctx, thief, d, total, 1000, bytes.NewReader(bytes.Repeat([]byte{'x'}, 1000)), 1000); err == nil {
		t.Error("the race loser appended to the victim's partial after the restart")
	}
	if st := second.uploadState(victim, d); !st.partial {
		t.Fatal("the victim lost its upload across the restart")
	}
	if _, err := second.putBlob(ctx, victim, d, total, 1000, bytes.NewReader(data[1000:]), 2000); err != nil {
		t.Errorf("the victim's resume after the restart failed: %v", err)
	}
}

func rvConfig(t *testing.T, store *memBlobs, j UploadJournal) *Config {
	t.Helper()
	return &Config{Auth: fakeAuth{}, Policy: allowAll{}, Blobs: store, Core: &fakeCore{t: t}, Unpinned: true,
		Log: slog.New(slog.NewTextHandler(io.Discard, nil)), Journal: j}
}
