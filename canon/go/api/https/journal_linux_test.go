package https

import (
	"bytes"
	"context"
	"crypto/rand"
	"crypto/sha256"
	"errors"
	"slices"
	"sync"
	"testing"
	"time"
)

type memJournal struct {
	pending []PendingUpload
	ended   []Digest
	begun   int
	mu      sync.Mutex
}

func (j *memJournal) Pending() []PendingUpload {
	j.mu.Lock()
	defer j.mu.Unlock()
	return append([]PendingUpload(nil), j.pending...)
}

func (j *memJournal) Begin(g Grant, d Digest, total int64) {
	j.mu.Lock()
	defer j.mu.Unlock()
	j.begun++
	j.pending = append(j.pending, PendingUpload{At: time.Now(), Name: g.Name, Key: g.Key, Sha: d, Total: total})
}

func (j *memJournal) End(g Grant, d Digest) {
	j.mu.Lock()
	defer j.mu.Unlock()
	j.ended = append(j.ended, d)
	j.pending = slices.DeleteFunc(j.pending, func(p PendingUpload) bool { return p.Name == g.Name && p.Key == g.Key && p.Sha == d })
}

func partialOnTheBox(t *testing.T, grant Grant, j UploadJournal) (data []byte, d Digest, store *memBlobs) {
	t.Helper()
	data = make([]byte, MaxBlobRequest+100)
	if _, err := rand.Read(data); err != nil {
		t.Fatal(err)
	}
	d = Digest(sha256.Sum256(data))
	first := newHarness(t, &harnessOpts{grant: grant, journal: j})
	if _, err := first.client.put(context.Background(), tempFile(t, data), d, int64(len(data)), 0); err != nil {
		t.Fatal(err)
	}
	if st, _ := first.blobs.Stat(context.Background(), d); st.Offset != MaxBlobRequest || st.Committed {
		t.Fatalf("the first request left %+v", st)
	}
	return data, d, first.blobs
}

// Round 11b limit: a serve that restarted mid-upload saw its credential's own partial as someone else's and refused it for
// the partial's hour. With the journal the restarted serve gives the credential its partial back, and only that credential.
func TestARestartedServeReturnsAPartialToItsOwner(t *testing.T) {
	grant := Grant{Name: "x", Key: 7}
	j := &memJournal{}
	data, d, store := partialOnTheBox(t, grant, j)
	if j.begun != 1 {
		t.Fatalf("the journal saw %d requests", j.begun)
	}
	second := newHarness(t, &harnessOpts{grant: grant, store: store, journal: j})
	store.received = 0
	if got, err := second.client.Upload(context.Background(), tempFile(t, data)); err != nil || got != d {
		t.Fatalf("the owner's resume: %v %v", got, err)
	}
	if store.received != 100 {
		t.Fatalf("the resume sent %d bytes, want only the missing 100", store.received)
	}
	if len(j.ended) != 1 || j.ended[0] != d {
		t.Fatalf("the journal was told %v when the blob committed", j.ended)
	}
}

// The control: no journal, or a journal that names another credential (a different token, or another secret under the same
// name), leaves the partial refused, as before the journal.
func TestARestartedServeDoesNotGiveAPartialToAnotherCredential(t *testing.T) {
	for name, pending := range map[string]func(Digest) []PendingUpload{
		"no journal": func(Digest) []PendingUpload { return nil },
		"other token": func(d Digest) []PendingUpload {
			return []PendingUpload{{At: time.Now(), Name: "other", Key: 7, Sha: d, Total: MaxBlobRequest + 100}}
		},
		"same name": func(d Digest) []PendingUpload {
			return []PendingUpload{{At: time.Now(), Name: "x", Key: 8, Sha: d, Total: MaxBlobRequest + 100}}
		},
		"expired": func(d Digest) []PendingUpload {
			return []PendingUpload{{At: time.Now().Add(-2 * time.Hour), Name: "x", Key: 7, Sha: d, Total: MaxBlobRequest + 100}}
		},
		"zero size": func(d Digest) []PendingUpload { return []PendingUpload{{At: time.Now(), Name: "x", Key: 7, Sha: d}} },
		"from the future": func(d Digest) []PendingUpload {
			return []PendingUpload{{At: time.Now().Add(time.Hour), Name: "x", Key: 7, Sha: d, Total: MaxBlobRequest + 100}}
		},
	} {
		grant := Grant{Name: "x", Key: 7}
		data, d, store := partialOnTheBox(t, grant, nil)
		j := &memJournal{pending: pending(d)}
		second := newHarness(t, &harnessOpts{grant: grant, store: store, journal: j})
		store.received = 0
		_, err := second.client.Upload(context.Background(), tempFile(t, data))
		var remote *RemoteError
		if !errors.As(err, &remote) || remote.Kind != KindBlobRange || store.received != 0 {
			t.Errorf("%s: err %v, %d bytes reached the store", name, err, store.received)
		}
	}
}

// A restored partial that the core has since reaped is not an error: the resume is refused and the client starts again.
func TestARestoredPartialTheCoreReapedRestartsFromZero(t *testing.T) {
	grant := Grant{Name: "x", Key: 7}
	data := bytes.Repeat([]byte("abc"), 1000)
	d := Digest(sha256.Sum256(data))
	j := &memJournal{pending: []PendingUpload{{At: time.Now(), Name: "x", Key: 7, Sha: d, Total: int64(len(data))}}}
	h := newHarness(t, &harnessOpts{grant: grant, journal: j})
	if got, err := h.client.Upload(context.Background(), tempFile(t, data)); err != nil || got != d {
		t.Fatalf("%v %v", got, err)
	}
}
