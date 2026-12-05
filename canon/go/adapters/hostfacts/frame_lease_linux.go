package hostfacts

import (
	"context"
	"encoding/binary"
	"io"
	"time"

	"frostline/adapters/guest"
	"frostline/domain/model"
)

// A lease holder of a device's frames (a recording, a frame-step take, a UI test) beats on the page FRAMES/display.demand
// at least every half second (frostline_demand.py): magic and version, want, beat, check, each a little-endian word.
const (
	demandPage  = "display.demand"
	demandHead  = 32
	demandBeat  = 16
	demandMagic = 0x4D444C46
	demandWatch = 1200 * time.Millisecond
)

// FramesLeased says whether the beat of a device's demand page moves. The frames folder is guest-writable: a forged beat
// does no more than keep `relaunch` from starting the app's own device again, and a page that cannot be read says nothing.
func FramesLeased(state string, uid uint32, owners StateBook) func(context.Context, model.DeviceID) bool {
	return func(ctx context.Context, device model.DeviceID) bool {
		session, err := ReadControlSession(ctx, state, uid, device, owners)
		if err != nil {
			return false
		}
		dir, err := OpenFrames(ctx, state, uid, &session)
		if err != nil {
			return false
		}
		defer func() { _ = dir.Close() }()
		return beatMoves(ctx, dir, demandWatch)
	}
}

// beatMoves reads the demand page's beat twice, watch apart.
func beatMoves(ctx context.Context, dir *guest.Directory, watch time.Duration) bool {
	beat := func() (uint64, bool) {
		for range 5 { // a page being rewritten reads as changed: read it again
			snapshot, err := dir.ReadFile(ctx, demandPage, 4096)
			if err != nil {
				continue
			}
			head, err := io.ReadAll(io.LimitReader(snapshot.Reader(), demandHead))
			if err != nil || len(head) < demandHead || binary.LittleEndian.Uint32(head) != demandMagic {
				return 0, false
			}
			return binary.LittleEndian.Uint64(head[demandBeat:]), true
		}
		return 0, false
	}
	before, ok := beat()
	if !ok {
		return false
	}
	select {
	case <-ctx.Done():
		return false
	case <-time.After(watch):
	}
	after, ok := beat()
	return ok && after != before
}
