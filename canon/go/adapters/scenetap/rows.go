package scenetap

import (
	"context"
	"strconv"
)

// RowsAhead asks the app's lists to make their rows that many points above and below the screen, until it is called again or the
// reader is closed; 0 leaves them as they are. A viewer that moves a list with the finger is a round trip ahead of the device, and
// without this the rows that come into view are not in the scene yet. The app (runtime/linux-ui-observer/rows_ahead.m) hears of the page's name,
// takes the demand page's beat for its lease, and is told of a row only when it is on the screen. An older kit does not look at the page.
//
// Two readers that want different numbers get the number of the one that asked last. When it ends, the other's comes with its next beat.
// A reader that was killed leaves its page: one that asks puts its own in its place, and one that does not, alone on the demand page,
// takes it away (sayRows), or an app that starts later would make rows that nobody asked for.
func (s *Stream) RowsAhead(ctx context.Context, points int) {
	s.page.Lock()
	defer s.page.Unlock()
	select {
	case <-s.stop: // closed: nobody would take the page away
		points = 0
	default:
	}
	was := s.rows
	s.rows = max(points, 0)
	switch s.rows {
	case was:
	case 0:
		_ = s.frames.Remove(ctx, RowsPage)
		return
	default: // in one step, whatever is there: the app hears of a page as its name comes, and another reader's rows stay meanwhile
		_, _ = s.frames.Swap(ctx, RowsPage, s.rowsPage())
	}
	s.sayRows(ctx, false)
}

func (s *Stream) rowsPage() []byte { return []byte(strconv.Itoa(s.rows)) }

// sayRows puts the page there when this reader wants it and it is not, and takes away one that nobody can want: alone says that no
// other reader is on the demand page. It is not written each time: a new name wakes the app. Under s.page.
func (s *Stream) sayRows(ctx context.Context, alone bool) {
	if s.rows == 0 && !alone {
		return
	}
	there, err := s.frames.Exists(ctx, RowsPage)
	switch {
	case err != nil || there == (s.rows > 0):
	case there:
		_ = s.frames.Remove(ctx, RowsPage)
	default:
		_ = s.frames.Publish(ctx, RowsPage, s.rowsPage())
	}
}
