package ctrl

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"image"
	"io"
	"time"

	"frostline/adapters/guest"
	"frostline/adapters/guest/validated"
	"frostline/domain/model"
	"frostline/internal/strictjson"
)

// renderMediaMost bounds a receipt's render_media: seconds of CLOCK_MONOTONIC, below a century of uptime. It is the resident
// worker's bound too, and live.py's and the page's: a lower one here alone would fail every capture of a device whose guest
// writes a value between the two. canon/ci/tests/test_render_media_bound.py pins all four to one number.
const renderMediaMost = 3.2e9

// ErrCaptureUnavailable means frame.capture is unsupported by this endpoint.
var ErrCaptureUnavailable = errors.New("resident frame capture unavailable")

// CaptureExchange sends one request and accepts one checked sealed memfd.
// The transport is supplied when frame.capture is available in the kit.
type CaptureExchange func(context.Context, string, json.RawMessage) (json.RawMessage, io.ReadCloser, error)

// CaptureReceipt binds pixel evidence to the host session and time of acquisition.
type CaptureReceipt struct {
	Device     model.DeviceID
	CapturedAt time.Time
	Identity   Identity
	Monotonic  model.MonotonicNS
	SHA256     [sha256.Size]byte
	Scale      uint8
	// RenderMedia is the media time DisplayHost rendered the copied frame for (seconds of the host's CLOCK_MONOTONIC, FLS1's
	// media clock), as its present record says: guest-reported, 0 when the reply has none.
	RenderMedia float64
}

// Capture is the checked pixel reply to frame.capture.
type Capture struct {
	Pixels  validated.Validated[validated.RGBA]
	Receipt CaptureReceipt
}

type captureReply struct {
	Format  guest.PixelFormat `json:"format"`
	Receipt struct {
		Kind        string            `json:"kind"`
		Device      model.DeviceID    `json:"device"`
		Session     SessionKey        `json:"session"`
		Epoch       Epoch             `json:"epoch"`
		Digest      string            `json:"sha256"`
		Lane        string            `json:"lane"`
		Generation  Generation        `json:"generation"`
		Request     uint64            `json:"request"`
		Served      uint64            `json:"served"`
		UnixNS      int64             `json:"host_unix_ns"`
		MonotonicNS model.MonotonicNS `json:"host_mono_ns"`
		Scale       uint8             `json:"scale"`
		RenderMedia float64           `json:"render_media"`
	} `json:"receipt"`
	Width  int   `json:"width"`
	Height int   `json:"height"`
	Bytes  int64 `json:"bytes"`
}

// CaptureOptions selects the presented or the native lane. Native scale 0
// uses the app scale.
type CaptureOptions struct {
	TimeoutMS uint16
	Scale     uint8
	Native    bool
	// Held says the host holds the device clock still: DisplayHost renders at a step only, so the standing frame is
	// copied and no fresh one is requested. Never with Native.
	Held bool
}

// CaptureFrame requests a fresh display frame in the expected generation.
func CaptureFrame(ctx context.Context, exchange CaptureExchange, expected Identity, device model.DeviceID, opts CaptureOptions) (Capture, error) {
	if exchange == nil {
		return Capture{}, ErrCaptureUnavailable
	}
	if opts.TimeoutMS < 1 || opts.TimeoutMS > 5000 || opts.Scale > 3 ||
		!opts.Native && opts.Scale != 0 || opts.Held && opts.Native || expected.Version != 2 || expected.Generation == 0 || expected.Epoch == "" {
		return Capture{}, ErrProtocol
	}
	type native struct {
		Scale uint8 `json:"scale"`
	}
	var nativeOptions *native
	if opts.Native {
		nativeOptions = &native{Scale: opts.Scale}
	}
	params, err := json.Marshal(struct {
		Native     *native    `json:"native,omitempty"`
		Epoch      Epoch      `json:"epoch"`
		Generation Generation `json:"generation"`
		TimeoutMS  uint16     `json:"timeout_ms"`
		Held       bool       `json:"held,omitempty"`
	}{Epoch: expected.Epoch, Generation: expected.Generation, TimeoutMS: opts.TimeoutMS, Native: nativeOptions, Held: opts.Held})
	if err != nil {
		return Capture{}, fmt.Errorf("encode frame capture: %w", err)
	}
	raw, file, err := exchange(ctx, "frame.capture", params)
	if file != nil {
		defer file.Close() //nolint:errcheck // private capture reader
	}
	if err != nil {
		return Capture{}, err
	}
	if file == nil {
		return Capture{}, ErrProtocol
	}
	return decodeCapture(ctx, raw, file, expected, device, opts)
}

func decodeCapture(ctx context.Context, raw []byte, r io.Reader, expected Identity, device model.DeviceID, opts CaptureOptions) (Capture, error) {
	var reply captureReply
	if len(raw) > maxReply || strictjson.Validate(raw) != nil || json.Unmarshal(raw, &reply) != nil || reply.Receipt.Kind != "frostline.capture/1" ||
		reply.Receipt.UnixNS <= 0 || reply.Receipt.MonotonicNS <= 0 || reply.Receipt.Served-reply.Receipt.Request >= 1<<63 ||
		reply.Receipt.RenderMedia < 0 || reply.Receipt.RenderMedia >= renderMediaMost || (opts.Native && reply.Receipt.RenderMedia != 0) {
		return Capture{}, ErrProtocol
	}
	if reply.Receipt.Device != device || reply.Receipt.Session != expected.Session || reply.Receipt.Epoch != expected.Epoch ||
		reply.Receipt.Generation != expected.Generation {
		return Capture{}, ErrStale
	}
	if opts.Native {
		// The receipt repeats the scale that was asked for, 0 being the app's own (CTRL-SPEC.md, frame.capture native).
		if reply.Format != guest.BGRA8 || reply.Receipt.Lane != "native" || reply.Receipt.Scale != opts.Scale ||
			reply.Receipt.Request == 0 || reply.Receipt.Request >= 1<<53 || reply.Receipt.Request != reply.Receipt.Served {
			return Capture{}, ErrProtocol
		}
	} else if reply.Format != guest.RGBA8 || reply.Receipt.Lane != "presented" || reply.Receipt.Scale != 0 {
		return Capture{}, ErrProtocol
	}
	capture := Capture{Receipt: CaptureReceipt{
		CapturedAt: time.Unix(0, reply.Receipt.UnixNS).UTC(), Identity: expected, Device: device,
		Monotonic: reply.Receipt.MonotonicNS, Scale: reply.Receipt.Scale, RenderMedia: reply.Receipt.RenderMedia,
	}}
	if len(reply.Receipt.Digest) != hex.EncodedLen(len(capture.Receipt.SHA256)) {
		return Capture{}, ErrProtocol
	}
	if _, err := hex.Decode(capture.Receipt.SHA256[:], []byte(reply.Receipt.Digest)); err != nil {
		return Capture{}, ErrProtocol
	}
	pixels, err := guest.ValidatePixels(ctx, r, image.Pt(reply.Width, reply.Height), reply.Bytes, reply.Format, capture.Receipt.SHA256)
	if err != nil {
		return Capture{}, fmt.Errorf("check frame capture: %w", err)
	}
	capture.Pixels = pixels
	return capture, nil
}
