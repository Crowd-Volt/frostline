package ports

import "context"

// SceneSource is one reader of a device's scene stream (docs/scene/FLS1.md): whole FLS1 frames as the device's scene tap wrote
// them (u32 BE length, tag, payload), a HELLO before each SNAPSHOT, SNAPSHOT/COMMIT seq contiguous from 1 for this reader. The
// bytes come from the guest: the reader bounds the framing, and its caller decodes every frame as untrusted.
type SceneSource interface {
	// Next is the next whole frame. It waits while the device has no scene yet and returns ctx's error when ctx ends.
	Next(ctx context.Context) ([]byte, error)
	// Resync asks the tap for a fresh SNAPSHOT and drops frames until its HELLO. why is what Why then says.
	Resync(ctx context.Context, why string)
	// Why says why the stream started over at the last HELLO that Next returned: what this reader had asked for, "" when it had
	// not asked (another reader did, or the tap itself).
	Why() string
	// RowsAhead asks the app's lists to make their rows that many points above and below the screen, until it is called again or the
	// reader is closed; 0 leaves them as they are.
	RowsAhead(ctx context.Context, points int)
	// Close ends the reader and its demand on the device: the tap stops within its lease.
	Close() error
}
