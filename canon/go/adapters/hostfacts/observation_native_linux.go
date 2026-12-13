//go:build linux

package hostfacts

import (
	"context"
	"fmt"
	"io"

	"frostline/adapters/ctrl"
	"frostline/adapters/guest"
	"frostline/domain/model"
)

// PNGCapturer takes a checked PNG of the screen, as ObservationSession does.
type PNGCapturer interface {
	CapturePNG(context.Context, ctrl.CaptureOptions, bool) (PNGSample, error)
}

// NativeScreen is the screen rendered at the app's own scale, the picture `look --out PATH --scale native` saves, and that
// scale. The caller read its tree with the screen at orient: a screen that turned since is another screen.
func NativeScreen(ctx context.Context, session PNGCapturer, orient model.Orientation) ([]byte, uint8, error) {
	sample, err := session.CapturePNG(ctx, ctrl.CaptureOptions{Native: true, TimeoutMS: 5000}, false)
	if err != nil {
		return nil, 0, fmt.Errorf("capture native screen: %w", err)
	}
	if sample.Orientation != orient {
		return nil, 0, ctrl.ErrStale
	}
	png, valid := sample.Image.Value()
	if !valid {
		return nil, 0, guest.ErrInvalidPixels
	}
	data, err := io.ReadAll(png.Reader())
	if err != nil {
		return nil, 0, fmt.Errorf("read checked native PNG: %w", err)
	}
	return data, sample.Receipt.Scale, nil
}
