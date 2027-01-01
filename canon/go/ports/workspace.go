package ports

import (
	"archive/tar"
	"context"

	"frostline/domain/model"
)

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
	// ScratchDevice holds what a test run stages for the devices it starts to read where it is (the products and the --same-path
	// folders), so unlike every other kind it is made outside the private root the namespace guard hides (STATE/device-io). A call
	// that runs in an up device's launch tree stages in that device's own folder instead (Workspace.Staging).
	ScratchDevice ScratchKind = "device"
	// ScratchTest holds what a `test` call keeps from the device: the runner's evidence on its way back to the caller.
	ScratchTest ScratchKind = "test"
	// ScratchShot is swept only: an older core staged a screenshot in such a folder; one is handed back in a sealed memory file now.
	ScratchShot ScratchKind = "shot"
	// ScratchGesture is swept only: an older kit made such folders and none is made now.
	ScratchGesture ScratchKind = "gesture"
	// ScratchTake holds a recording's directory while it is made and before it is published under its key.
	ScratchTake ScratchKind = "take"
)

// Kinds are every scratch kind, for the sweep.
var Kinds = []ScratchKind{ScratchArchive, ScratchPush, ScratchReport, ScratchDevice, ScratchTest, ScratchShot, ScratchGesture, ScratchTake} //nolint:gochecknoglobals // a fixed list

// Workspace is where the core makes the private folders it stages a call's files in: only the core can read or write them, and a
// stopped core leaves none behind. It is the one maker of such folders; nothing else creates a directory under the private root.
type Workspace interface {
	// Scratch makes a private folder for one call's staging of kind. The caller removes it when the call ends; a core that stopped
	// first is swept at the next start.
	Scratch(kind ScratchKind) (dir string, err error)
	// Staging makes the folder one call stages for the launch tree of the up device whose prefix is prefix (STATE/dn-XXXXXXXX/p):
	// below io/ in the device's own folder, beside the prefix, where the tree sees it. The caller removes it when the call ends;
	// the device's teardown removes the folder that holds it, and a core that stopped first is swept at the next start.
	Staging(prefix model.GuestPath) (dir string, err error)
	// Root is the private root every scratch folder is made in, for the stores that keep their own folders beside them (parked blobs,
	// recordings). It is checked to be the core's own: a directory only it can reach.
	Root() (string, error)
	// Sweep removes every scratch folder a stopped core left.
	Sweep() error
	// Stamp records the files of the folders a run may write (test --same-path-rw) as they are before it.
	Stamp(dirs []string) (Written, error)
}

// HostRefusal is a workspace the box's own setup will not let the core check (a /proc mounted with hidepid, for one). Message names
// the cause and the administrator's fix, and is what a verb that needed the workspace answers in place of its own words for it.
type HostRefusal struct{ Message string }

func (e *HostRefusal) Error() string { return e.Message }

// HostBusy is a private workspace the core would not make just now, for what another device of the account was doing at that moment:
// nothing is wrong with the call or its device, and the same call may be let through a little later. Err is the refusal itself.
type HostBusy struct{ Err error }

func (e *HostBusy) Error() string { return e.Err.Error() }

func (e *HostBusy) Unwrap() error { return e.Err }

// PrivateError is a failure of the host's part of a call whose detail can name the core's private folders: What says what failed in
// the caller's words and names none, Err is the detail, which only the core's own log (the account's journal) is given.
type PrivateError struct {
	Err  error
	What string
}

func (e *PrivateError) Error() string { return e.What + ": " + e.Err.Error() }

func (e *PrivateError) Unwrap() error { return e.Err }

// Written is what a run adds to or changes in the folders Stamp recorded. The device writes them: nothing outside them is
// ever read, and only plain files of one name are.
type Written interface {
	// Add writes those files into out as prefix/N/..., N being the folder's place among Stamp's. It answers how many it
	// wrote, and names the ones it left out, each with why.
	Add(ctx context.Context, out *tar.Writer, prefix string) (files int, skipped []string, err error)
}
