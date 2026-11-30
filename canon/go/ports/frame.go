package ports

import (
	"context"
	"encoding/json"

	"frostline/domain/model"
)

// Aliveness is what can be told of a device's runner: it holds an exclusive lock on its time page for its whole life.
type Aliveness int

// The three answers of Frame.Alive.
const (
	AliveUnknown Aliveness = iota
	AliveYes
	AliveNo
)

// Frame is a live device's frame-step control: its host-owned control folder (the runner's requests, commands, statuses,
// replies, step log and frames) and the one file of the frames folder that says DisplayHost can step. Names are file names in
// the folder, never paths: the adapter opens each one without following a link.
type Frame interface {
	// Owner is the session run's owner.
	Owner() model.Owner
	// HasLaunch says the session names the launch run whose control folder this is.
	HasLaunch() bool
	// HasControl says the control folder is there and private to the host user.
	HasControl() bool
	// DisplayStep says the device's frames folder holds display.step: DisplayHost can freeze and step.
	DisplayStep(ctx context.Context) (bool, error)
	// Read is a small file of the control folder; an absent one matches fs.ErrNotExist.
	Read(name string, limit int) ([]byte, error)
	// Exists says a name is in the control folder (a link is not followed).
	Exists(name string) bool
	// ModTime is a file's change time in nanoseconds.
	ModTime(name string) (int64, bool)
	// Create writes a new private file; one already there matches fs.ErrExist.
	Create(name string, data []byte) error
	// Link makes the name `to` a second name of `from`; one already there matches fs.ErrExist.
	Link(from, to string) error
	// Rename moves a file over its destination.
	Rename(from, to string) error
	// Remove deletes a file; an absent one matches fs.ErrNotExist.
	Remove(name string) error
	// Lock takes an exclusive lock on a file of the folder (made when absent) for as long as release is not called; the kernel
	// drops it when the core dies. busy: another holder has it.
	Lock(name string) (release func(), busy bool, err error)
	// Alive says whether the runner lives.
	Alive() Aliveness
	// Hold is the status of the freeze or take that holds the device clock now, as the runner wrote it.
	Hold() (json.RawMessage, bool)
	// PNG is the PNG of frame k in the freeze's frame folder: nil unless a regular file of bounded size with the PNG magic.
	PNG(id string, k int) []byte
	// Close ends the hold on the device's folders.
	Close()
}

// FrameOpener opens the frame control of a device, or says why it cannot be read (a *ReadError).
type FrameOpener func(ctx context.Context, device model.DeviceID) (Frame, error)
