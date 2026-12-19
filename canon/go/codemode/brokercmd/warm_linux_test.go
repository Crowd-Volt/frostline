package brokercmd

import (
	"errors"
	"testing"
	"time"

	"frostline/codemode/typecheck"
)

// SEC-3449 FU-2: a session's first compile holds a checker place: with both held, Prepare waits its bound and starts nothing.
func TestPrepareTakesACheckerPlace(t *testing.T) {
	folder := t.TempDir()
	t.Setenv("XDG_RUNTIME_DIR", folder)
	for range checkers {
		release, err := takePlace(t.Context(), folder, time.Second)
		if err != nil {
			t.Fatal(err)
		}
		t.Cleanup(release)
	}
	defer func(was time.Duration) { placeWait = was }(placeWait)
	placeWait = 50 * time.Millisecond
	warm := &typecheck.Warm{Cold: &typecheck.Pinned{Folder: t.TempDir(), Self: "/nonexistent", Jail: JailCommand},
		Seat: func() (func(), bool) { t.Error("Prepare started a checker without a place"); return nil, false }}
	if err := Prepare(t.Context(), t.TempDir(), warm); !errors.Is(err, errPlaces) {
		t.Fatalf("Prepare with every place held: %v", err)
	}
}
