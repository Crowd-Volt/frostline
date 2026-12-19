package hostfacts

import (
	"context"
	"encoding/json"
	"fmt"
	"time"

	"frostline/adapters/guest"
	"frostline/ports"
)

// The camera (`device camera set`, runtime/linux-camera): the core writes the picture as cameraInbox/01.EXT through the one door,
// then asks the app's observer "sensor-camera set CODE 01.EXT", which reads the file into the app's memory before it answers.
// The core removes the inbox after, answered or not; the app keeps no name of it.
const cameraInbox = "camera-in"

func (o observer) SetCamera(ctx context.Context, code string, picture *ports.MediaFile, wait time.Duration) (json.RawMessage, error) {
	if picture == nil {
		return o.Ask(ctx, "sensor-camera", "set "+code+" -", wait, true)
	}
	release, err := holdMediaBytes(picture.Size)
	if err != nil {
		return nil, ClassifyRead(err)
	}
	defer release()
	dir, err := OpenFrames(ctx, o.session.state, o.session.uid, &o.session.session)
	if err != nil {
		return nil, ClassifyRead(err)
	}
	defer func() { _ = dir.Close() }()
	return setCamera(ctx, dir, code, picture, func(argument string) (json.RawMessage, error) {
		return o.Ask(ctx, "sensor-camera", argument, wait, true)
	})
}

// setCamera writes the picture to the camera inbox in dir, sends ask the command that names it, and removes the inbox after,
// answered or not; the file written is emptied through its own descriptor, whatever name an app gave it.
func setCamera(ctx context.Context, dir *guest.Directory, code string, picture *ports.MediaFile,
	ask func(argument string) (json.RawMessage, error),
) (json.RawMessage, error) {
	name, written, err := fillCameraInbox(ctx, dir, picture)
	defer func() {
		_ = written.Release()
		_ = dir.RemoveFolder(context.WithoutCancel(ctx), cameraInbox, mediaInboxKeep)
	}()
	if err != nil {
		return nil, ClassifyRead(err)
	}
	return ask("set " + code + " " + name)
}

// fillCameraInbox clears a camera inbox a call left, checks the device has room for the picture, makes the inbox and writes the
// picture as 01.EXT, exactly its size. It returns the name and the file written, for the caller to Release (nil is nothing).
func fillCameraInbox(ctx context.Context, dir *guest.Directory, picture *ports.MediaFile) (string, *guest.Written, error) {
	if err := dir.RemoveFolder(ctx, cameraInbox, mediaInboxKeep); err != nil {
		return "", nil, fmt.Errorf("%w: %w", ports.ErrMediaInboxHeld, err)
	}
	free, err := dir.Free()
	if err != nil {
		return "", nil, err //nolint:wrapcheck // the guest folder's own error
	}
	if need := picture.Size + mediaRoomSpare; free < need {
		return "", nil, fmt.Errorf("%w: %d MiB free, %d MiB needed", ports.ErrMediaNoRoom, free>>20, need>>20)
	}
	inbox, err := dir.MakeFolder(ctx, cameraInbox)
	if err != nil {
		return "", nil, fmt.Errorf("make the camera inbox: %w", err)
	}
	defer func() { _ = inbox.Close() }()
	name := "01." + picture.Ext
	written, err := inbox.PublishFrom(ctx, name, picture.Body, picture.Size)
	if err != nil {
		return "", nil, fmt.Errorf("write %s to the camera inbox: %w", name, err)
	}
	return name, written, nil
}
