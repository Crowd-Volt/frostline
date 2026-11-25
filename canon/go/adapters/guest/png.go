package guest

import (
	"context"
	"errors"
	"fmt"
	"frostline/adapters/guest/validated"
	"image"
	"image/png"
	"io"
)

const (
	maxPNGDimension = 8192
	maxPNGPixels    = 16 << 20
)

// ErrInvalidPNG means the guest did not supply a valid bounded PNG.
var ErrInvalidPNG = errors.New("invalid guest PNG")

// ValidatePNG checks a PNG without changing its encoded bytes.
func ValidatePNG(ctx context.Context, data *Snapshot) (validated.Validated[validated.PNG], error) {
	if data == nil {
		return validated.Validated[validated.PNG]{}, ErrInvalidPNG
	}
	config, err := png.DecodeConfig(data.Reader())
	if err != nil || config.Width < 1 || config.Height < 1 || config.Width > maxPNGDimension ||
		config.Height > maxPNGDimension || config.Width*config.Height > maxPNGPixels {
		return validated.Validated[validated.PNG]{}, ErrInvalidPNG
	}
	reader := data.Reader()
	if _, decodeErr := png.Decode(reader); decodeErr != nil {
		return validated.Validated[validated.PNG]{}, ErrInvalidPNG
	}
	var trailing [1]byte
	if n, readErr := reader.Read(trailing[:]); n != 0 || !errors.Is(readErr, io.EOF) {
		return validated.Validated[validated.PNG]{}, ErrInvalidPNG
	}
	if ctxErr := ctx.Err(); ctxErr != nil {
		return validated.Validated[validated.PNG]{}, fmt.Errorf("decode frame PNG: %w", ctxErr)
	}
	source := data.Source()
	return validated.MintPNG(image.Pt(config.Width, config.Height), &source, data.Reader), nil
}
