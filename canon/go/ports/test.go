package ports

import (
	"context"
	"io"

	"frostline/domain/model"
)

// TestIn is one `test` as the host steps are asked for it: the call's words as the canonical command line the Python grammar
// parses, with every path already the core's own (the products copy it staged, the evidence folder it made).
type TestIn struct {
	Argv []string
}

// Tree is the device a call run in an up device's launch tree runs on: its prefix, or, when there is no device to run on, what
// the call says (Said, on its stderr) and its exit status, as the call itself would have answered.
type Tree struct {
	Prefix model.GuestPath
	Said   string
	Exit   int
}

// TestRunner is the host's part of `frostline test`: the XCTest runner of the device runtime. The verb decides what is asked,
// stages the caller's products, chooses the device and answers; each call is one step, run as the caller. A step that fails
// answers *StopFailure.
type TestRunner interface {
	// Check is the device gate the CLI makes before any command: nothing has changed when it refuses.
	Check(ctx context.Context, t RunAs, in *TestIn) error
	// Tree is the device a call run in an up device's launch tree runs on, behind the same gate as Check: in is a headless test's
	// words, whose --up starts the device first when none is up; none for device spawn. Its prefix is where the call is staged.
	Tree(ctx context.Context, t RunAs, in *TestIn) (Tree, error)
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
