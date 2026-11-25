package wire

// BlobRefusal is the data.blob value of a _blob refusal (an Error's Data: {"blob": KIND}). The core's _blob handler sets
// it; serve maps each kind to an HTTP refusal (api/https BlobRefusalKind).
type BlobRefusal string

// The _blob refusal kinds.
const (
	BlobMissing     BlobRefusal = "missing"     // not committed
	BlobMismatch    BlobRefusal = "mismatch"    // the bytes do not hash to the digest
	BlobRange       BlobRefusal = "range"       // the write does not continue the blob, or another upload holds it
	BlobInput       BlobRefusal = "input"       // a malformed request, or a blob over the size cap
	BlobSpace       BlobRefusal = "space"       // the archive ledger or the member's entry cap refused it
	BlobInterrupted BlobRefusal = "interrupted" // the upload stalled or the call ended mid-write; retryable
	BlobStore       BlobRefusal = "store"       // the store failed
)

// BlobRefusals lists every kind.
var BlobRefusals = [...]BlobRefusal{BlobMissing, BlobMismatch, BlobRange, BlobInput, BlobSpace, BlobInterrupted, BlobStore}
