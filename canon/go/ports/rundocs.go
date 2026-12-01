package ports

import "context"

// RunDocKind names the one document a run keeps per kind in the core's store. A run's folder is the run's artifacts and
// evidence; what the core itself keeps about a run, and reads back, is a document of the store, never a file a device (which
// can read the state tree) could swap.
type RunDocKind string

// RunDocReader reads those documents.
type RunDocReader interface {
	// RunDoc is the run's document of that kind, found false when it has none.
	RunDoc(ctx context.Context, run string, kind RunDocKind) (doc []byte, found bool, err error)
}

// RunDocBook is the core's store of those documents.
type RunDocBook interface {
	RunDocReader
	// PutRunDoc replaces the run's document of that kind with a JSON object.
	PutRunDoc(ctx context.Context, run string, kind RunDocKind, doc []byte) error
}

// The run document kinds.
const (
	// RunLastAction is what the screen showed before the run's last input, as salted fingerprints (`wait-for --new`, the typed
	// echo filter): a JSON object, replaced whole by every input.
	RunLastAction RunDocKind = "last_action"
	// RunHeldKeys is the keys a `key` call holds down between calls.
	RunHeldKeys RunDocKind = "held_keys"
)
