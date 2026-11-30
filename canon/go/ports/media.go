package ports

import (
	"context"
	"encoding/json"
	"time"

	"frostline/domain/model"
)

// MediaNode is the part of a screen node the motion export's labels need: what it says and where it is, in display points.
type MediaNode struct {
	Label, Text, ID string
	Frame           []float64
}

// Media is a live device's capture side: the app's own observer commands, its screen's labels, and the frames folder the
// capture files live in.
type Media interface {
	// Owner is the session run's owner.
	Owner() model.Owner
	// TimeScale is how many times longer than the app's own time a host second lasts (1: real time).
	TimeScale() int64
	// Command sends the app's observer a text command and returns its JSON answer.
	Command(ctx context.Context, verb, argument string, wait time.Duration) (json.RawMessage, error)
	// Nodes is the nodes of the screen as the observer reports them.
	Nodes(ctx context.Context) ([]MediaNode, error)
	// Remove deletes one plain file of the device's frames folder.
	Remove(ctx context.Context, name string) error
	// Close ends the session's hold on the device's folders.
	Close()
}

// MediaOpener opens the media side of a device, or says why it cannot be read (a *ReadError).
type MediaOpener func(ctx context.Context, device model.DeviceID) (Media, error)
