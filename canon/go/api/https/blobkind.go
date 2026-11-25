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

// BlobError is a core _blob refusal carried out of a BlobStore. Serve answers it with BlobRefusalKind(Refusal), so a
// refused admission stays space (507) and a malformed request stays protocol. It matches the sentinels of the blob kinds.
type BlobError struct {
	Refusal wire.BlobRefusal
	Message string
}

func (e *BlobError) Error() string {
	return "blob store refused (" + string(e.Refusal) + "): " + e.Message
}

// Is matches ErrBlobMissing, ErrDigestMismatch and ErrBlobRange for those refusals.
func (e *BlobError) Is(target error) bool {
	switch e.Refusal {
	case wire.BlobMissing:
		return target == ErrBlobMissing
	case wire.BlobMismatch:
		return target == ErrDigestMismatch
	case wire.BlobRange:
		return target == ErrBlobRange
	case wire.BlobInput, wire.BlobSpace, wire.BlobInterrupted, wire.BlobStore:
		return false
	}
	return false
}
