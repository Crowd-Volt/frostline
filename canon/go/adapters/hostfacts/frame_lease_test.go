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
	done := make(chan struct{})
	go func() {
		defer close(done)
		time.Sleep(100 * time.Millisecond)
		write(8)
	}()
	moved := beatMoves(t.Context(), dir, 600*time.Millisecond)
	<-done
	if !moved {
		t.Fatal("a moving beat was not leased")
	}
}
