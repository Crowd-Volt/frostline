package frames

import (
	"encoding/binary"
	"errors"
	"math"
	"testing"

	"frostline/adapters/guest"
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

// A record the display writes while it is read is read again, a few times and no more: a tap that is refused the count waits by the
// clock for a frame that is already there.
func TestARecordCaughtBeingWrittenIsReadAgain(t *testing.T) {
	record := func(seq uint64) []byte {
		raw := make([]byte, activitySize)
		binary.LittleEndian.PutUint64(raw[8:16], seq)
		return raw
	}
	other := errors.New("no such file")
	for _, c := range []struct { //nolint:govet // read order
		name  string
		steps []error // nil: the record, with an odd sequence but for the last step
		reads int
		err   error
	}{
		{"whole at once", []error{nil}, 1, nil},
		{"changed, then half written, then whole", []error{errRecordChanged, nil, nil}, 3, nil},
		{"always changing", []error{errRecordChanged, errRecordChanged, errRecordChanged, errRecordChanged, nil}, recordReads, ErrInvalidPresent},
		{"no page", []error{other, nil}, 1, other},
	} {
		reads := 0
		raw, _, err := untorn(func() ([]byte, guest.Source, error) {
			reads++
			seq := uint64(3)
			if reads == len(c.steps) {
				seq = 4
			}
			return record(seq), guest.Source{}, c.steps[reads-1]
		})
		if reads != c.reads || !errors.Is(err, c.err) || err == nil && binary.LittleEndian.Uint64(raw[8:16]) != 4 {
			t.Errorf("%s: %d reads, %v; want %d, %v", c.name, reads, err, c.reads, c.err)
		}
	}
}
