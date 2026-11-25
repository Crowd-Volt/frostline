package frames

import (
	"context"
	"encoding/binary"
	"math"

	"frostline/adapters/guest"
	"frostline/domain/model"
)

const (
	activityOffset = 192
	activitySize   = 64
)

// Activity is one validated display activity record. Served identifies a
// render request observed by the display, in its unsigned counter domain.
type Activity struct {
	Evidence model.Activity
	Source   guest.Source
	At       model.MonotonicNS
	Served   uint64
}

// ReadActivity reads the display activity record without requesting pixels.
// width and height are the host-selected display dimensions.
func ReadActivity(ctx context.Context, dir *guest.Directory, width, height int64) (Activity, error) {
	raw, source, err := readStableRecord(ctx, dir, activityOffset, activitySize)
	if err != nil {
		return Activity{}, err
	}
	activity, err := decodeActivity(raw, width, height)
	if err != nil {
		return Activity{}, err
	}
	activity.Source = source
	return activity, nil
}

func decodeActivity(raw []byte, width, height int64) (Activity, error) {
	if len(raw) != activitySize || string(raw[:4]) != "FLAC" || binary.LittleEndian.Uint32(raw[4:8]) != 1 {
		return Activity{}, ErrInvalidPresent
	}
	if seq := binary.LittleEndian.Uint64(raw[8:16]); seq&1 != 0 {
		return Activity{}, ErrInvalidPresent
	}
	count := binary.LittleEndian.Uint64(raw[16:24])
	at := binary.LittleEndian.Uint64(raw[24:32])
	if count > math.MaxInt64 || at > math.MaxInt64 || width <= 0 || height <= 0 {
		return Activity{}, ErrInvalidPresent
	}
	x, y := signedPosition(raw[32:36]), signedPosition(raw[36:40])
	w, h := signedPosition(raw[40:44]), signedPosition(raw[44:48])
	var damage *model.Rect
	switch {
	case w == 0 && h == 0:
		// No marked region. An activity count can still indicate a change.
	case x < 0 || y < 0 || w <= 0 || h <= 0 || x+w > width || y+h > height:
		return Activity{}, ErrInvalidPresent
	default:
		damage = &model.Rect{X: x, Y: y, Width: w, Height: h, Space: model.SpaceDisplay}
	}
	return Activity{
		At: model.MonotonicNS(at), Served: binary.LittleEndian.Uint64(raw[48:56]),
		Evidence: model.Activity{Count: int64(count), Damage: damage},
	}, nil
}

func signedPosition(raw []byte) int64 {
	return int64(int32(binary.LittleEndian.Uint32(raw))) //nolint:gosec // the field is encoded as signed i32
}
