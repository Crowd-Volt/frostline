package hostfacts

import (
	"context"
	"encoding/binary"
	"os"
	"path/filepath"
	"testing"
	"time"

	"frostline/adapters/guest"
)

func TestFramesAreLeasedWhileTheDemandPagesBeatMoves(t *testing.T) {
	t.Parallel()
	root := t.TempDir()
	frames := filepath.Join(root, "frames")
	if err := os.Mkdir(frames, 0o700); err != nil {
		t.Fatal(err)
	}
	anchor, err := os.Open(root) //nolint:gosec // a test folder
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = anchor.Close() }()
	dir, err := guest.Open(context.Background(), anchor, "frames", uint32(os.Getuid())) //nolint:gosec // a uid
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = dir.Close() }()
	write := func(beat uint64) {
		page := make([]byte, 256)
		binary.LittleEndian.PutUint32(page, demandMagic)
		binary.LittleEndian.PutUint64(page[demandBeat:], beat)
		if err := os.WriteFile(filepath.Join(frames, demandPage), page, 0o600); err != nil {
			t.Error(err)
		}
	}
	if beatMoves(t.Context(), dir, time.Millisecond) {
		t.Fatal("a device with no demand page was leased")
	}
	write(7)
	if beatMoves(t.Context(), dir, 20*time.Millisecond) {
		t.Fatal("a still beat was leased")
	}
	// A lease holder beats over and over (at least every half second, frostline_demand.py), in place. A single beat at a
	// fixed 100 ms failed under a loaded check: when beatMoves' first read came after it, both reads saw the same beat.
	// The beat is rewritten in place, as the holder's page is: a truncating rewrite reads as no page at all.
	page, perr := os.OpenFile(filepath.Join(frames, demandPage), os.O_WRONLY, 0) //nolint:gosec // a test folder
	if perr != nil {
		t.Fatal(perr)
	}
	defer func() { _ = page.Close() }()
	stop, done := make(chan struct{}), make(chan struct{})
	go func() {
		defer close(done)
		for beat := uint64(8); ; beat++ {
			if _, err := page.WriteAt(binary.LittleEndian.AppendUint64(nil, beat), demandBeat); err != nil {
				t.Error(err)
				return
			}
			select {
			case <-stop:
				return
			case <-time.After(20 * time.Millisecond):
			}
		}
	}()
	moved := beatMoves(t.Context(), dir, 600*time.Millisecond)
	close(stop)
	<-done
	if !moved {
		t.Fatal("a moving beat was not leased")
	}
}
