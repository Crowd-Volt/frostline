package hostfacts

import (
	"context"
	"errors"
	"fmt"
	"io"
	"os"
	"strconv"
	"strings"

	"frostline/adapters/guest"
	"frostline/domain/model"
)

const maxOrientationBytes = 64

var errOrientation = errors.New("untrusted display orientation location")

// WithDisplayPoints returns a session that reads the display in its own
// portrait points, as the legacy FROSTLINE_INTERFACE_COORDS=0 switch does.
// A handler applies it when the caller's environment sets that variable to 0.
func (s *ObservationSession) WithDisplayPoints() *ObservationSession {
	clone := *s
	clone.displayPoints = true
	return &clone
}

// Orientation returns the display's interface orientation. The guest may
// report its orientation, but cannot use it to select a path or change custody.
// Like the legacy reader, it treats a missing record, or content that is not a
// number from 1 to 4 in its first field, as portrait: a guest that can write a
// garbage record can already write any valid orientation, so the fallback gives
// it nothing more. A record that is not a lone regular file owned by the host
// user is refused.
func (s *ObservationSession) Orientation(ctx context.Context) (model.Orientation, error) {
	if s.displayPoints {
		return model.Portrait, nil
	}
	dir, err := OpenFrames(ctx, s.state, s.uid, &s.session)
	if err != nil {
		return 0, err
	}
	defer func() { _ = dir.Close() }()
	return ReadOrientation(ctx, dir)
}

// OpenFrames pins the host-assigned frames directory of a running session before the guest adapter reads any of its contents.
// The assignment can live on a separate mount, so the guest adapter pins that exact folder beneath the pinned state folder,
// without following links.
func OpenFrames(ctx context.Context, state string, uid uint32, session *ControlSession) (*guest.Directory, error) {
	if session.Frames.IsZero() {
		return nil, errOrientation
	}
	stateDir := model.NewHostPath(state) // cleaned: a configured state folder may end in a slash (REVIEW-1605 N6)
	fd, err := openControlDirectory(ctx, stateDir)
	if err != nil {
		return nil, fmt.Errorf("pin host state: %w", err)
	}
	anchor := os.NewFile(uintptr(fd), "state")
	defer func() { _ = anchor.Close() }()
	dir, err := guest.OpenPath(ctx, anchor, stateDir, session.Frames, uid)
	if err != nil {
		return nil, fmt.Errorf("pin host-assigned display root: %w", err)
	}
	return dir, nil
}

// ReadOrientation reads the display's interface orientation from a pinned frames directory, with the legacy reader's rules (see
// Orientation).
func ReadOrientation(ctx context.Context, dir *guest.Directory) (model.Orientation, error) {
	snapshot, err := dir.ReadFile(ctx, "scene-orientation", maxOrientationBytes)
	if errors.Is(err, os.ErrNotExist) || errors.Is(err, guest.ErrTooLarge) {
		return model.Portrait, nil
	}
	if err != nil {
		return 0, fmt.Errorf("read display orientation: %w", err)
	}
	data, err := io.ReadAll(snapshot.Reader())
	if err != nil {
		return 0, fmt.Errorf("copy display orientation: %w", err)
	}
	for first := range strings.FieldsSeq(string(data)) {
		if value, parseErr := strconv.Atoi(first); parseErr == nil && value >= 1 && value <= 4 {
			return model.Orientation(value), nil //nolint:gosec // checked to 1..4
		}
		break
	}
	return model.Portrait, nil
}
