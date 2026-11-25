package https

import "frostline/api/wire"

// BlobRefusalKind maps a core _blob refusal (wire.Error data.blob) to the refusal serve sends: missing, mismatch and range
// keep their blob kinds; a malformed or oversized request is protocol; a refused admission is space (507, not retried);
// an interrupted upload or a store failure is unavailable (503, retried after re-reading the state).
func BlobRefusalKind(r wire.BlobRefusal) Kind {
	switch r {
	case wire.BlobMissing:
		return KindBlobMissing
	case wire.BlobMismatch:
		return KindBlobMismatch
	case wire.BlobRange:
		return KindBlobRange
	case wire.BlobInput:
		return KindProtocol
	case wire.BlobSpace:
		return KindSpace
	case wire.BlobInterrupted, wire.BlobStore:
		return KindUnavailable
	}
	return KindUnavailable
}
