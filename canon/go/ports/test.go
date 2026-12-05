package ports

import (
	"context"
	"io"
)

// TestIn is one `test` as the host steps are asked for it: the call's words as the canonical command line the Python grammar
// parses, with every path already the core's own (the products copy it staged, the evidence folder it made).
type TestIn struct {
	Argv []string
}

// TestRunner is the host's part of `frostline test`: the XCTest runner of the device runtime. The verb decides what is asked,
// stages the caller's products, chooses the device and answers; each call is one step, run as the caller. A step that fails
// answers *StopFailure.
type TestRunner interface {
	// Check is the device gate the CLI makes before any command: nothing has changed when it refuses.
	Check(ctx context.Context, t RunAs, in *TestIn) error
	// List is the static test list of one products copy: no device.
	List(ctx context.Context, t RunAs, in *TestIn) (StopAnswer, error)
	// Run is the iterations of one products copy on the device: the run folder, the launches, the watch, the aggregate.
	Run(ctx context.Context, t RunAs, in *TestIn) (StopAnswer, error)
	// Headless is the logic-test route: what it said on stderr and its exit status.
	Headless(ctx context.Context, t RunAs, in *TestIn) (StopAnswer, error)
	// Spawn is `device spawn`: one simulator tool in the device's launch tree, answered as Headless is.
	Spawn(ctx context.Context, t RunAs, in *TestIn) (StopAnswer, error)
}

// TreeExtractor expands the tar a caller's folder arrived as into a private folder of the core's: regular files, folders and
// links only, every path inside the tree, bounded in entries, depth and bytes. spool writes the caller's descriptor once into the
// private file it is handed (wire.Quarantine), and that copy alone is read. Before anything is written out of it, admit is told
// how many files, folders and links it makes (the folders its paths only imply included): an error of admit's refuses the tree.
type TreeExtractor func(ctx context.Context, spool func(dst io.Writer, limit int64) (int64, error), limit int64, dst string,
	admit func(entries int) error) error
