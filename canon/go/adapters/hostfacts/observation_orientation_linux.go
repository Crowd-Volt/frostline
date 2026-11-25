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
	if s.session.Frames.IsZero() {
		return 0, errOrientation
	}
	// The host-issued frames assignment can live on a separate mount. The guest
	// adapter pins that exact folder beneath the pinned state folder, without
	// following links, before it reads any of its contents.
	stateDir := model.NewHostPath(s.state) // cleaned: a configured state folder may end in a slash (REVIEW-1605 N6)
	fd, err := openControlDirectory(ctx, stateDir)
	if err != nil {
		return 0, fmt.Errorf("pin host state: %w", err)
	}
	state := os.NewFile(uintptr(fd), "state")
	defer func() { _ = state.Close() }()
	dir, err := guest.OpenPath(ctx, state, stateDir, s.session.Frames, s.uid)
	if err != nil {
		return 0, fmt.Errorf("pin host-assigned display root: %w", err)
	}
	defer func() { _ = dir.Close() }()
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
