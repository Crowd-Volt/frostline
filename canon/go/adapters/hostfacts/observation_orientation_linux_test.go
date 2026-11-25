package hostfacts

import (
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/domain/model"
)

func TestOrientationReadsOnlyThePinnedAssignedFrames(t *testing.T) {
	state := t.TempDir()
	frames := filepath.Join(state, "frames")
	if err := os.Mkdir(frames, 0o700); err != nil {
		t.Fatal(err)
	}
	session := ObservationSession{state: state, session: ControlSession{Frames: model.NewGuestPath(frames)}, uid: uint32(os.Getuid())} //nolint:gosec // uid
	ctx := t.Context()
	if got, err := session.Orientation(ctx); err != nil || got != model.Portrait {
		t.Fatalf("missing record: got %v, %v", got, err)
	}
	record := filepath.Join(frames, "scene-orientation")
	if err := os.WriteFile(record, []byte("4\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	if got, err := session.Orientation(ctx); err != nil || got != model.LandscapeLeft {
		t.Fatalf("checked record: got %v, %v", got, err)
	}
	for content, want := range map[string]model.Orientation{
		"02\n": model.UpsideDown, "+3": model.LandscapeRight, "4 extra words": model.LandscapeLeft,
		"garbage": model.Portrait, "": model.Portrait, "\n": model.Portrait, "0": model.Portrait, "5": model.Portrait,
		"-1": model.Portrait, "1.5": model.Portrait, "9999999999999999999999": model.Portrait,
		strings.Repeat("3", maxOrientationBytes+1): model.Portrait, // oversize content falls back like the legacy reader
	} {
		if err := os.WriteFile(record, []byte(content), 0o600); err != nil {
			t.Fatal(err)
		}
		if got, err := session.Orientation(ctx); err != nil || got != want {
			t.Fatalf("record %.20q: got %v, %v; want %v", content, got, err, want)
		}
	}
	if err := os.WriteFile(record, []byte("3"), 0o600); err != nil {
		t.Fatal(err)
	}
	if got, err := session.WithDisplayPoints().Orientation(ctx); err != nil || got != model.Portrait {
		t.Fatalf("display points: got %v, %v", got, err)
	}
	if got, err := session.Orientation(ctx); err != nil || got != model.LandscapeRight {
		t.Fatalf("the original session changed: got %v, %v", got, err)
	}
	if err := os.Remove(record); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(filepath.Join(frames, "elsewhere"), record); err != nil {
		t.Fatal(err)
	}
	if _, err := session.Orientation(ctx); err == nil {
		t.Fatal("a symlinked record was read")
	}
	if err := os.Remove(record); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(record, []byte("garbage"), 0o600); err != nil {
		t.Fatal(err)
	}
	alias := filepath.Join(state, "alias")
	if err := os.Symlink(frames, alias); err != nil {
		t.Fatal(err)
	}
	session.session.Frames = model.NewGuestPath(alias)
	if _, err := session.Orientation(ctx); err == nil || errors.Is(err, errOrientation) {
		t.Fatalf("symlink assignment reached the record: %v", err)
	}
}

// A configured state folder that ends in a slash reads the same record (REVIEW-1605 N6).
func TestOrientationWithATrailingSlashState(t *testing.T) {
	state := t.TempDir()
	frames := filepath.Join(state, "frames")
	if err := os.Mkdir(frames, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(frames, "scene-orientation"), []byte("4\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	session := ObservationSession{state: state + "/", session: ControlSession{Frames: model.NewGuestPath(frames)}, uid: uint32(os.Getuid())} //nolint:gosec // uid
	if got, err := session.Orientation(t.Context()); err != nil || got != model.LandscapeLeft {
		t.Fatalf("got %v, %v", got, err)
	}
}
