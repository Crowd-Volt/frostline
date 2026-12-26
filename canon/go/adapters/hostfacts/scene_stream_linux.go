package hostfacts

import (
	"context"
	"errors"

	"frostline/adapters/guest"
	"frostline/adapters/scenetap"
	"frostline/ports"
)

// SceneStream opens a reader of the device's scene ring in its frames folder (the folder stays pinned while the reader is open).
func (o observer) SceneStream(ctx context.Context, form int) (ports.SceneSource, error) {
	dir, err := OpenFrames(ctx, o.session.state, o.session.uid, &o.session.session)
	if err != nil {
		return nil, ClassifyRead(err)
	}
	stream, err := scenetap.Open(ctx, dir, form, func(ctx context.Context, r *guest.Ranges) bool {
		return r.Same(ctx, dir, scenetap.RingFile)
	}, hostMonotonicNS)
	if err != nil {
		_ = dir.Close()
		return nil, err //nolint:wrapcheck // the reader names its own failure
	}
	return &sceneStream{Stream: stream, dir: dir}, nil
}

// hostMonotonicNS is the host's CLOCK_MONOTONIC in ns (0 when it cannot be read): the tap's CLOCK stamps are checked against it.
func hostMonotonicNS() uint64 {
	m, err := NewMonotonic()
	if err != nil {
		return 0
	}
	return uint64(m.Now()) //nolint:gosec // a monotonic instant is never negative
}

// sceneStream is the ring reader and the frames folder it reads, closed together.
type sceneStream struct {
	*scenetap.Stream
	dir *guest.Directory
}

func (s *sceneStream) Close() error {
	return errors.Join(s.Stream.Close(), s.dir.Close())
}
