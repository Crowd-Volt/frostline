package tap

import (
	"fmt"

	"frostline/domain/budget"
	"frostline/domain/model"
)

// recentMotionWindow is Python's ScreenWatch.moving window.
const recentMotionWindow model.AppMilliseconds = 1000

// recentMotion keeps where the screen changed during a settle, so a wait that runs out can say what was still moving.
type recentMotion struct {
	moved  []movedAt
	window model.HostDurationNS
	last   model.MonotonicNS
	count  int64
	known  bool
}

type movedAt struct {
	rect model.Rect
	at   model.MonotonicNS
}

func newRecentMotion(c *Call) (*recentMotion, error) {
	window, err := budget.WallDuration(recentMotionWindow, c.Snapshot.TimeScale)
	if err != nil {
		return nil, fmt.Errorf("tap motion window: %w", err)
	}
	m := &recentMotion{window: window}
	if c.Baseline != nil {
		m.damage(c.Baseline)
	}
	return m, nil
}

// damage is where this observation says the screen changed, or nil. An activity record keeps its last damage box while nothing
// new is drawn, so its box counts only when its count advanced.
func (m *recentMotion) damage(observation *model.Presented) *model.Rect {
	var found *model.Rect
	for _, item := range observation.Evidence {
		switch item := item.(type) {
		case model.PixelDiff:
			if item.Changed != nil {
				found = item.Changed
			}
		case model.Activity:
			if m.known && item.Count > m.count && item.Damage != nil && found == nil {
				found = item.Damage
			}
			m.count, m.known = item.Count, true
		case model.LayerHash, model.LayerHashUnavailable, model.AX:
		}
	}
	return found
}

// add takes the newest sample the settle has accepted after seeing observation (settle.LastAccepted), which is where the
// window ends. observation counts as movement only when it is that sample: one the settle refused (another session, out of
// order) is not evidence.
func (m *recentMotion) add(observation model.Observation, accepted *model.Presented) {
	if accepted == nil {
		return
	}
	m.last = accepted.Sample.At
	presented, ok := observation.(model.Presented)
	if !ok || accepted.Sample != presented.Sample {
		return
	}
	if rect := m.damage(&presented); rect != nil && rect.Space == model.SpaceDisplay {
		m.moved = append(m.moved, movedAt{rect: *rect, at: presented.Sample.At})
	}
}

// region is the rectangle around everything that moved within the window before the last accepted sample, or nil.
func (m *recentMotion) region() *model.Rect {
	var union *model.Rect
	for i := range m.moved {
		if model.HostDurationNS(m.last-m.moved[i].at) >= m.window {
			continue
		}
		r := m.moved[i].rect
		if union == nil {
			union = &r
			continue
		}
		x, y := min(union.X, r.X), min(union.Y, r.Y)
		union.Width = max(union.X+union.Width, r.X+r.Width) - x
		union.Height = max(union.Y+union.Height, r.Y+r.Height) - y
		union.X, union.Y = x, y
	}
	return union
}
