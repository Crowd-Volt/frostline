package ports

import (
	"context"
	"io"
)

// PushEntry is one thing the caller sent to push: a file, or a folder with everything in it. Name is what the caller calls it.
type PushEntry struct {
	Name string
	Dir  bool
}

// PushInput is what the caller sent `push-file`: one regular file (Tree false), a tar of one folder named Name (Tree, Name set),
// or a tar of several sources (Tree, Name empty: the stdin form).
type PushInput struct {
	// Copy writes the input once into dst, at most limit bytes: the only read of the caller's descriptor or stream.
	Copy func(dst io.Writer, limit int64) (int64, error)
	// Grow asks the archive budget for room for bytes about to be unpacked (nil: nothing is counted).
	Grow func(bytes int64) error
	Name string
	Tree bool
}

// PushTarget says where one entry goes: Rel is a path inside the app's home.
type PushTarget struct {
	Entry string
	Rel   string
	Dir   bool
}

// PushHomes are the homes a push writes: the saved copy under the device's app data (Store is the app's folder there; its
// home is Store/home) and the running session's home (Live is the session's prefix; "" when no session runs the app).
type PushHomes struct {
	Store string
	Live  string
}

// PushWrote is what one entry came to in the last home written: its files and bytes, and which homes took it.
type PushWrote struct {
	Files, Bytes   int64
	Saved, Running bool
}

// AppFiles puts a caller's files into an app's home (frostline_core.cmd_push_file).
type AppFiles interface {
	// Store is the app's folder in the saved app data of a data key ("" when the key or the bundle id cannot name one).
	Store(key, bundle string) string
	// Stage takes the caller's input once into private staging and finds what it holds. Nothing is written to a home.
	Stage(ctx context.Context, in PushInput) (PushStaged, error)
}

// PushStaged is one input unpacked in a private folder; it is published once or closed.
type PushStaged interface {
	// Entries are the sources the input holds: the regular files at its top, then its folders by name.
	Entries() []PushEntry
	// Publish checks every destination against the kind of thing already there, then writes each entry to the saved home, and to
	// the running one when the homes name it: a file by one rename, a folder by one swap, so a reader sees all of it or none.
	// The saved home is written under the app's saved-data lock.
	Publish(ctx context.Context, homes PushHomes, targets []PushTarget) ([]PushWrote, error)
	// Close removes everything staged.
	Close() error
}
