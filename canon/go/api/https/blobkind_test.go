package https

import (
	"net/http"
	"testing"

	"frostline/api/wire"
)

// Every core _blob refusal maps to a refusal the client knows, with the retry behaviour its kind needs.
func TestEveryBlobRefusalHasAnHTTPRefusal(t *testing.T) {
	want := map[wire.BlobRefusal]Kind{
		wire.BlobMissing: KindBlobMissing, wire.BlobMismatch: KindBlobMismatch, wire.BlobRange: KindBlobRange,
		wire.BlobInput: KindProtocol, wire.BlobSpace: KindSpace, wire.BlobInterrupted: KindUnavailable,
		wire.BlobStore: KindUnavailable,
	}
	for _, r := range wire.BlobRefusals {
		got := BlobRefusalKind(r)
		if got != want[r] || !got.known() {
			t.Errorf("%s -> %s, want %s", r, got, want[r])
		}
	}
	if len(want) != len(wire.BlobRefusals) {
		t.Fatal("the table misses a kind")
	}
	if status(KindSpace) != http.StatusInsufficientStorage {
		t.Fatal("space is not 507")
	}
}
