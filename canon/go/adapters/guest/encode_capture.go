package guest

import (
	"bytes"
	"context"
	"fmt"
	"image"
	"image/png"
	"io"
	"time"

	"frostline/adapters/guest/validated"
	"frostline/domain/model"
)

// EncodeCapturePNG encodes a checked frame without exposing raw payloads to the
// artifact and receipt ports. capturedAt is the host capture receipt time.
func EncodeCapturePNG(ctx context.Context, pixels *validated.Validated[validated.RGBA], capturedAt time.Time,
	alpha bool) (validated.Validated[validated.PNG], error) {
	return EncodeUprightCapturePNG(ctx, pixels, capturedAt, alpha, model.Portrait)
}

// EncodeUprightCapturePNG encodes checked display pixels in interface orientation.
func EncodeUprightCapturePNG(ctx context.Context, pixels *validated.Validated[validated.RGBA], capturedAt time.Time,
	alpha bool, orientation model.Orientation) (validated.Validated[validated.PNG], error) {
	return encodeCaptureCrop(ctx, pixels, capturedAt, alpha, orientation, image.Rectangle{})
}

// EncodeCaptureCropPNG encodes the requested crop of a checked upright capture.
func EncodeCaptureCropPNG(ctx context.Context, pixels *validated.Validated[validated.RGBA], capturedAt time.Time,
	orientation model.Orientation, crop image.Rectangle) (validated.Validated[validated.PNG], error) {
	if crop.Empty() {
		return validated.Validated[validated.PNG]{}, ErrInvalidPixels
	}
	return encodeCaptureCrop(ctx, pixels, capturedAt, false, orientation, crop)
}

func encodeCaptureCrop(ctx context.Context, pixels *validated.Validated[validated.RGBA], capturedAt time.Time,
	alpha bool, orientation model.Orientation, crop image.Rectangle) (validated.Validated[validated.PNG], error) {
	if capturedAt.IsZero() {
		return validated.Validated[validated.PNG]{}, ErrInvalidPixels
	}
	rgba, err := CopyUprightPixels(pixels, orientation)
	if err != nil {
		return validated.Validated[validated.PNG]{}, err
	}
	if !alpha {
		for i := rgbaChannels - 1; i < len(rgba.Pix); i += rgbaChannels {
			rgba.Pix[i] = 255
		}
	}
	var frame image.Image = rgba
	if !crop.Empty() {
		if !crop.In(rgba.Bounds()) {
			return validated.Validated[validated.PNG]{}, ErrInvalidPixels
		}
		frame = rgba.SubImage(crop)
	}
	writer := boundedPNGWriter{ctx: ctx}
	encoder := png.Encoder{CompressionLevel: png.BestSpeed}
	if encodeErr := encoder.Encode(&writer, frame); encodeErr != nil {
		return validated.Validated[validated.PNG]{}, fmt.Errorf("encode capture PNG: %w", encodeErr)
	}
	encoded, err := withSRGB(writer.buffer.Bytes())
	if err != nil {
		return validated.Validated[validated.PNG]{}, err
	}
	snapshot := Snapshot{data: encoded, source: Source{
		Captured: capturedAt.UTC(), Size: int64(len(encoded)),
	}}
	source := snapshot.Source()
	return validated.MintPNG(frame.Bounds().Size(), &source, snapshot.Reader), nil
}

// CopyUprightPixels returns a private interface-oriented copy of checked pixels.
func CopyUprightPixels(pixels *validated.Validated[validated.RGBA], orientation model.Orientation) (*image.NRGBA, error) {
	if pixels == nil || !orientation.Valid() {
		return nil, ErrInvalidPixels
	}
	frame, ok := pixels.Value()
	if !ok {
		return nil, ErrInvalidPixels
	}
	size := frame.Size()
	if size.X < 1 || size.Y < 1 || size.X > maxCaptureBytes/rgbaChannels/size.Y {
		return nil, ErrInvalidPixels
	}
	rgba := image.NewNRGBA(image.Rectangle{Max: size})
	if _, err := io.ReadFull(frame.Reader(), rgba.Pix); err != nil {
		return nil, fmt.Errorf("read checked pixels: %w", err)
	}
	return uprightPixels(rgba, orientation), nil
}

func uprightPixels(src *image.NRGBA, orientation model.Orientation) *image.NRGBA {
	if orientation == model.Portrait {
		return src
	}
	size := src.Bounds().Size()
	geometry := model.Geometry{Width: int64(size.X), Height: int64(size.Y), Orientation: orientation}
	width, height := geometry.Bounds(model.SpaceInterface)
	dst := image.NewNRGBA(image.Rect(0, 0, int(width), int(height)))
	for y := range size.Y {
		for x := range size.X {
			var dx, dy int
			switch orientation {
			case model.Portrait:
				dx, dy = x, y
			case model.LandscapeRight:
				dx, dy = y, size.X-1-x
			case model.LandscapeLeft:
				dx, dy = size.Y-1-y, x
			case model.UpsideDown:
				dx, dy = size.X-1-x, size.Y-1-y
			}
			in, out := src.PixOffset(x, y), dst.PixOffset(dx, dy)
			copy(dst.Pix[out:out+rgbaChannels], src.Pix[in:in+rgbaChannels])
		}
	}
	return dst
}

// sRGBChunk tags a frame PNG as sRGB, rendering intent 0. The Mac simulator's screenshots carry this same chunk over sRGB pixels,
// with Display P3 colours clipped (MEASURED 12-08, iOS 26.5, p-video-colour), and the device's frames are the same sRGB pixels.
const sRGBChunk = "\x00\x00\x00\x01sRGB\x00\xae\xce\x1c\xe9"

// pngIHDREnd is where the first chunk after IHDR starts: the 8-byte signature, then IHDR's length, type, 13 bytes and CRC.
const pngIHDREnd = 8 + 8 + 13 + 4

// withSRGB returns encoded, a PNG that image/png wrote, with sRGBChunk right after its IHDR.
func withSRGB(encoded []byte) ([]byte, error) {
	if len(encoded) < pngIHDREnd || string(encoded[12:16]) != "IHDR" {
		return nil, fmt.Errorf("encode capture PNG: no IHDR at the start (%d bytes)", len(encoded))
	}
	if len(encoded)+len(sRGBChunk) > maxSnapshotBytes {
		return nil, ErrTooLarge
	}
	out := make([]byte, 0, len(encoded)+len(sRGBChunk))
	out = append(out, encoded[:pngIHDREnd]...)
	out = append(out, sRGBChunk...)
	return append(out, encoded[pngIHDREnd:]...), nil
}

type boundedPNGWriter struct {
	ctx    context.Context //nolint:containedctx // lives only for this synchronous encoding
	buffer bytes.Buffer
}

func (w *boundedPNGWriter) Write(data []byte) (int, error) {
	if err := w.ctx.Err(); err != nil {
		return 0, fmt.Errorf("write capture PNG: %w", err)
	}
	if len(data) > maxSnapshotBytes-w.buffer.Len() {
		return 0, ErrTooLarge
	}
	return w.buffer.Write(data) //nolint:wrapcheck // bytes.Buffer.Write never returns an error
}
