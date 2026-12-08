package hostfacts

import (
	"encoding/binary"
	"os"
	"path/filepath"
	"testing"

	"frostline/domain/model"
)

// The tap's settle reads the display's activity record with ActivityReader, the observer's own reader: the pinned frames' record,
// within the session's display bounds (review of #2362). The page layout is the display's (activity at 192, as frames writes it).
func TestActivityReaderReadsThePinnedRecord(t *testing.T) {
	t.Parallel()
	state := t.TempDir()
	frames := filepath.Join(state, "frames")
	if err := os.Mkdir(frames, 0o700); err != nil {
		t.Fatal(err)
	}
	session := ControlSession{Frames: model.NewGuestPath(frames), Geometry: model.Geometry{Width: 402, Height: 874}}
	read := ActivityReader(state, uint32(os.Getuid()), &session) //nolint:gosec // uid
	if _, ok := read(t.Context()); ok {
		t.Fatal("no record read as one")
	}
	page := make([]byte, 4096)
	act := page[192:]
	copy(act, "FLAC")
	binary.LittleEndian.PutUint32(act[4:], 1)
	binary.LittleEndian.PutUint64(act[16:], 7)
	binary.LittleEndian.PutUint64(act[24:], 5_000_000_000)
	for i, v := range []uint32{0, 300, 100, 100} {
		binary.LittleEndian.PutUint32(act[32+4*i:], v)
	}
	if err := os.WriteFile(filepath.Join(frames, "display.present"), page, 0o600); err != nil {
		t.Fatal(err)
	}
	got, ok := read(t.Context())
	if !ok || got.Count != 7 || got.Damage == nil || got.Damage.Y != 300 || got.Damage.Height != 100 {
		t.Fatalf("read %+v, %v", got, ok)
	}
	session.Geometry.Height = 350 // the box now falls outside the display: refused, not clipped
	if _, ok = read(t.Context()); ok {
		t.Fatal("a box outside the display read as one")
	}
}
