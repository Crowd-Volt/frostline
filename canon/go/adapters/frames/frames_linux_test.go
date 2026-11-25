package frames

import (
	"encoding/binary"
	"errors"
	"math"
	"testing"
)

func TestDecodePresent(t *testing.T) {
	var data [presentSize]byte
	copy(data[:], "FLPR")
	binary.LittleEndian.PutUint32(data[4:8], 1)
	binary.LittleEndian.PutUint64(data[8:16], 8)
	binary.LittleEndian.PutUint64(data[16:24], 9)
	binary.LittleEndian.PutUint64(data[24:32], 42)
	record, err := decodePresent(data[:])
	if err != nil || record.Sequence != 8 || record.Count != 9 || record.At != 42 {
		t.Fatalf("present: %+v, %v", record, err)
	}
	if _, decodeErr := decodePresent(data[:31]); !errors.Is(decodeErr, ErrInvalidPresent) {
		t.Fatalf("short record: %v", decodeErr)
	}
	binary.LittleEndian.PutUint64(data[8:16], 9)
	if _, decodeErr := decodePresent(data[:]); !errors.Is(decodeErr, ErrInvalidPresent) {
		t.Fatalf("odd sequence: %v", decodeErr)
	}
	binary.LittleEndian.PutUint64(data[8:16], 8)
	binary.LittleEndian.PutUint64(data[24:32], math.MaxUint64)
	if _, decodeErr := decodePresent(data[:]); !errors.Is(decodeErr, ErrInvalidPresent) {
		t.Fatalf("overflowing clock: %v", decodeErr)
	}
}
