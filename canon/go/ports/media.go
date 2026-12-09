package ports

import (
	"context"
	"encoding/json"
	"time"

	"frostline/domain/model"
)

// Media is a live device's capture side: the app's own observer commands (status's capture state, frame stepping).
type Media interface {
	// TimeScale is how many times longer than the app's own time a host second lasts (1: real time).
	TimeScale() int64
	// Command sends the app's observer a text command and returns its JSON answer.
	Command(ctx context.Context, verb, argument string, wait time.Duration) (json.RawMessage, error)
	// Close ends the session's hold on the device's folders.
	Close()
}

// MediaOpener opens the media side of a device, or says why it cannot be read (a *ReadError).
type MediaOpener func(ctx context.Context, device model.DeviceID) (Media, error)
