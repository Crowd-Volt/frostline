// Package frames reads bounded display records and images.
package frames

import (
	"bytes"
	"context"
	"encoding/binary"
	"errors"
	"fmt"
	"frostline/adapters/guest/validated"
	"io"
	"math"

	"frostline/adapters/guest"
	"frostline/domain/model"
	"frostline/ports"
)

const (
	presentFile      = "display.present"
	presentSize      = 32
	presentPageLimit = 4096
	maxPNGBytes      = 32 << 20
)

// ErrInvalidPresent means the display page did not contain a stable, valid presentation record.
var ErrInvalidPresent = errors.New("invalid presentation record")

// Presentation carries a structurally valid record and its source.
type Presentation struct {
	Source guest.Source
	Record ports.Present
}

// ReadPresent reads the head of the display page twice and requires a matching,
// even sequence. The timestamp is in the display clock's domain.
func ReadPresent(ctx context.Context, dir *guest.Directory) (Presentation, error) {
	raw, source, err := readStableRecord(ctx, dir, 0, presentSize)
	if err != nil {
		return Presentation{}, err
	}
	record, err := decodePresent(raw)
	if err != nil {
		return Presentation{}, err
	}
	return Presentation{Source: source, Record: record}, nil
}

func readStableRecord(ctx context.Context, dir *guest.Directory, offset, size int) ([]byte, guest.Source, error) {
	first, err := dir.ReadFile(ctx, presentFile, presentPageLimit)
	if err != nil {
		return nil, guest.Source{}, fmt.Errorf("read display page: %w", err)
	}
	second, err := dir.ReadFile(ctx, presentFile, presentPageLimit)
	if err != nil {
		return nil, guest.Source{}, fmt.Errorf("reread display page: %w", err)
	}
	end := offset + size
	if first.Len() < end || second.Len() < end || first.Source().File != second.Source().File {
		return nil, guest.Source{}, ErrInvalidPresent
	}
	before, after := make([]byte, end), make([]byte, end)
	_, firstErr := io.ReadFull(first.Reader(), before)
	_, secondErr := io.ReadFull(second.Reader(), after)
	if firstErr != nil || secondErr != nil || !bytes.Equal(before[offset:], after[offset:]) {
		return nil, guest.Source{}, ErrInvalidPresent
	}
	return after[offset:], second.Source(), nil
}

func decodePresent(data []byte) (ports.Present, error) {
	if len(data) < presentSize || string(data[:4]) != "FLPR" || binary.LittleEndian.Uint32(data[4:8]) != 1 {
		return ports.Present{}, ErrInvalidPresent
	}
	seq := binary.LittleEndian.Uint64(data[8:16])
	count := binary.LittleEndian.Uint64(data[16:24])
	at := binary.LittleEndian.Uint64(data[24:32])
	if seq&1 != 0 || seq > math.MaxInt64 || count == 0 || count > math.MaxInt64 || at == 0 || at > math.MaxInt64 {
		return ports.Present{}, ErrInvalidPresent
	}
	return ports.Present{Sequence: int64(seq), Count: int64(count), At: model.MonotonicNS(at)}, nil
}

// ReadPNG reads and validates a compressed guest image.
func ReadPNG(ctx context.Context, dir *guest.Directory, name string) (validated.Validated[validated.PNG], error) {
	data, err := dir.ReadFile(ctx, name, maxPNGBytes)
	if err != nil {
		return validated.Validated[validated.PNG]{}, fmt.Errorf("read frame PNG: %w", err)
	}
	image, err := guest.ValidatePNG(ctx, &data)
	if err != nil {
		return validated.Validated[validated.PNG]{}, fmt.Errorf("validate frame PNG: %w", err)
	}
	return image, nil
}
