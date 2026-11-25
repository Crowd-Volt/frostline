package frames

import (
	"encoding/binary"
	"errors"
	"testing"
)

func TestDecodeActivity(t *testing.T) {
	var page [activitySize]byte
	copy(page[:], "FLAC")
	binary.LittleEndian.PutUint32(page[4:8], 1)
	binary.LittleEndian.PutUint64(page[8:16], 2)
	binary.LittleEndian.PutUint64(page[16:24], 4)
	binary.LittleEndian.PutUint64(page[24:32], 10)
	binary.LittleEndian.PutUint32(page[32:36], 7)
	binary.LittleEndian.PutUint32(page[36:40], 1)
	binary.LittleEndian.PutUint32(page[40:44], 3)
	binary.LittleEndian.PutUint32(page[44:48], 5)
	binary.LittleEndian.PutUint64(page[48:56], 41)
	record, err := decodeActivity(page[:], 10, 10)
	if err != nil || record.At != 10 || record.Served != 41 || record.Evidence.Count != 4 ||
		record.Evidence.Damage == nil || record.Evidence.Damage.X != 7 || record.Evidence.Damage.Width != 3 {
		t.Fatalf("activity = %+v, %v", record, err)
	}
	if _, decodeErr := decodeActivity(page[:], 9, 10); !errors.Is(decodeErr, ErrInvalidPresent) {
		t.Fatalf("out-of-bounds activity: %v", decodeErr)
	}
}
