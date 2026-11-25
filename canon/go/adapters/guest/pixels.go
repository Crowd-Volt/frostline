package guest

import (
	"context"
	"crypto/sha256"
	"errors"
	"fmt"
	"image"
	"io"

	"frostline/adapters/guest/validated"
)

const (
	maxCaptureBytes = 64 << 20
	rgbaChannels    = 4
)

// ErrInvalidPixels means the transferred frame disagreed with its capture receipt.
var ErrInvalidPixels = errors.New("invalid captured pixels")

// PixelFormat names the channel order recorded in a capture receipt.
type PixelFormat string

const (
	// RGBA8 stores red, green, blue, and alpha in that order.
	RGBA8 PixelFormat = "rgba8"
	// BGRA8 swaps the red and blue channels in the resident attachment.
	BGRA8 PixelFormat = "bgra8"
)

// ValidatePixels checks the original digest before normalizing the channel order.
func ValidatePixels(ctx context.Context, r io.Reader, size image.Point, length int64, format PixelFormat, digest [sha256.Size]byte) (validated.Validated[validated.RGBA], error) {
	if format != RGBA8 && format != BGRA8 {
		return validated.Validated[validated.RGBA]{}, ErrInvalidPixels
	}
	if size.X < 1 || size.Y < 1 || size.X > maxCaptureBytes/rgbaChannels/size.Y ||
		int64(size.X*size.Y*rgbaChannels) != length {
		return validated.Validated[validated.RGBA]{}, ErrInvalidPixels
	}
	data, err := copyExact(ctx, r, length, length)
	if err != nil {
		return validated.Validated[validated.RGBA]{}, fmt.Errorf("copy captured pixels: %w", err)
	}
	if sha256.Sum256(data) != digest {
		return validated.Validated[validated.RGBA]{}, ErrInvalidPixels
	}
	if format == BGRA8 {
		for i := 0; i < len(data); i += rgbaChannels {
			data[i], data[i+2] = data[i+2], data[i]
		}
	}
	snapshot := Snapshot{data: data}
	return validated.MintRGBA(size, snapshot.Reader), nil
}
