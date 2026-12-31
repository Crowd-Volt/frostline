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
	presentScreen    = 48 // where the record says how large the picture is: width, then height, 4 bytes each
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

// ReadScreen reads how large the picture beside the record is, in points: on a phone with two screens it is the lit one's. It does not
// ask that the record stands still: the display holds the sequence odd for as long as it copies a picture, and only a fold changes the
// size. Asked for that, a phone that had been folded was now and then as large as the screen it was started with: a tap that had landed was
// told that its session had changed (1 of 24). What is read in the middle of a fold is the width of one screen and the height of the other: neither's.
func ReadScreen(ctx context.Context, dir *guest.Directory) (width, height int64, err error) {
	page, err := dir.ReadFile(ctx, presentFile, presentPageLimit)
	if err != nil {
		return 0, 0, fmt.Errorf("read the size of the picture: %w", err)
	}
	raw := make([]byte, presentScreen+8)
	if _, err = io.ReadFull(page.Reader(), raw); err != nil || string(raw[:4]) != "FLPR" || binary.LittleEndian.Uint32(raw[4:8]) != 1 {
		return 0, 0, ErrInvalidPresent
	}
	return int64(binary.LittleEndian.Uint32(raw[presentScreen:])), int64(binary.LittleEndian.Uint32(raw[presentScreen+4:])), nil
}

// recordReads is how often a record that changed while it was read is read again. In the quarter second after an input the display
// writes one every 2 ms, and a caller without the count waits by the clock instead of for the next frame (a tap: 67 ms).
const recordReads = 4

// readStableRecord reads one record of the display page (magic, version and sequence, then its fields) as the display left it.
func readStableRecord(ctx context.Context, dir *guest.Directory, offset, size int) ([]byte, guest.Source, error) {
	return untorn(func() ([]byte, guest.Source, error) { return readRecordTwice(ctx, dir, offset, size) })
}

// untorn is what read says once it has not met the display writing the record, or what its last try says.
func untorn(read func() ([]byte, guest.Source, error)) ([]byte, guest.Source, error) {
	for reads := 1; ; reads++ {
		record, source, err := read()
		torn := errors.Is(err, errRecordChanged) || err == nil && binary.LittleEndian.Uint64(record[8:16])&1 != 0
		if !torn || reads == recordReads {
			return record, source, err
		}
	}
}

// errRecordChanged: the display wrote the record between two reads of it.
var errRecordChanged = fmt.Errorf("%w: it changed while it was read", ErrInvalidPresent)

func readRecordTwice(ctx context.Context, dir *guest.Directory, offset, size int) ([]byte, guest.Source, error) {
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
	if firstErr != nil || secondErr != nil {
		return nil, guest.Source{}, ErrInvalidPresent
	}
	if !bytes.Equal(before[offset:], after[offset:]) {
		return nil, guest.Source{}, errRecordChanged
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
