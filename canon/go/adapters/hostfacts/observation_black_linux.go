package hostfacts

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"image"
	"time"

	"frostline/adapters/ctrl"
	"frostline/adapters/guest"
	"frostline/domain/model"
)

// neverDrawn says whether a capture failed because the display has not drawn anything since the device started
// (the resident's "no-activity-record"; a display that stopped answering is another failure).
func neverDrawn(err error) bool {
	var remote *ctrl.RemoteError
	var data struct {
		Why string `json:"why"`
	}
	return errors.As(err, &remote) && remote != nil && remote.Code == "not-found" && json.Unmarshal(remote.Data, &data) == nil && data.Why == "no-activity-record"
}

// blackScreen is the picture of a screen on which nothing was ever drawn, for an app that runs without a window of its own: black, as on
// an iPhone. Only the host's own record makes it (ControlSession.NoWindow), so a display that fails is never passed off as a black one.
func (s *ObservationSession) blackScreen(ctx context.Context, opts ctrl.CaptureOptions) (ctrl.Capture, error) {
	scale := int64(1)
	if opts.Native {
		scale = int64(opts.Scale)
		if scale == 0 {
			scale = int64(s.session.AppScale)
		}
	}
	size := image.Pt(int(s.session.Geometry.Width*scale), int(s.session.Geometry.Height*scale))
	raw := make([]byte, size.X*size.Y*4)
	for i := 3; i < len(raw); i += 4 {
		raw[i] = 0xff
	}
	digest := sha256.Sum256(raw)
	pixels, err := guest.ValidatePixels(ctx, bytes.NewReader(raw), size, int64(len(raw)), guest.RGBA8, digest)
	if err != nil {
		return ctrl.Capture{}, fmt.Errorf("make the black screen: %w", err)
	}
	return ctrl.Capture{Pixels: pixels, Receipt: ctrl.CaptureReceipt{
		Device: model.DeviceID(s.session.ID), CapturedAt: time.Now().UTC(), Identity: s.identity, SHA256: digest, Scale: opts.Scale,
	}}, nil
}
