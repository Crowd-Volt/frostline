package ports

// ScratchKind is what a private scratch folder holds. The adapter names a folder for its kind, so the sweep of a stopped core's
// leftovers is one list of kinds, not a list of prefixes that each caller chose.
type ScratchKind string

// The kinds of scratch folder.
const (
	// ScratchArchive holds an uploaded archive or a folder the core stages for one call (add, flow).
	ScratchArchive ScratchKind = "archive"
	// ScratchPush holds the files a push-file call unpacks before they are put in an app's home.
	ScratchPush ScratchKind = "push"
	// ScratchReport is swept only: an older core made such folders for the doctor a report ran, and none is made now.
	ScratchReport ScratchKind = "report"
	// ScratchHeadless holds what a headless test run stages: the guarded worker and the device read the products where they are, so
	// unlike every other kind it is made outside the private root the namespace guard hides (STATE/headless-io).
	ScratchHeadless ScratchKind = "headless"
	// ScratchTest holds the products a `test` call stages for the runner.
	ScratchTest ScratchKind = "test"
	// ScratchShot holds a screenshot the core hands back.
	ScratchShot ScratchKind = "shot"
	// ScratchGesture is swept only: an older kit made such folders and none is made now.
	ScratchGesture ScratchKind = "gesture"
	// ScratchTake holds a recording's directory while it is made and before it is published under its key.
	ScratchTake ScratchKind = "take"
)

// Kinds are every scratch kind, for the sweep.
var Kinds = []ScratchKind{ScratchArchive, ScratchPush, ScratchReport, ScratchHeadless, ScratchTest, ScratchShot, ScratchGesture, ScratchTake} //nolint:gochecknoglobals // a fixed list

// Workspace is where the core makes the private folders it stages a call's files in: only the core can read or write them, and a
// stopped core leaves none behind. It is the one maker of such folders; nothing else creates a directory under the private root.
type Workspace interface {
	// Scratch makes a private folder for one call's staging of kind. The caller removes it when the call ends; a core that stopped
	// first is swept at the next start.
	Scratch(kind ScratchKind) (dir string, err error)
	// Root is the private root every scratch folder is made in, for the stores that keep their own folders beside them (parked blobs,
	// recordings). It is checked to be the core's own: a directory only it can reach.
	Root() (string, error)
	// Sweep removes every scratch folder a stopped core left.
	Sweep() error
}
