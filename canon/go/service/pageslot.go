package service

import (
	"context"
	"errors"
	"sync/atomic"
)

// Pager moves the screen one page for a search that scrolls (find --scroll): a drag from one point to another, in interface points,
// taking ms of app time and ending at rest. page numbers the pages of one search from 1: each is its own input, sent once.
type Pager func(ctx context.Context, c *Request, page int, x0, y0, x1, y1 float64, ms int64) error

// ErrNoPager says the core serves no swipe to scroll with.
var ErrNoPager = errors.New("this core does not serve swipe")

// PageSlot holds the Pager of the core, set once its swipe verb is built (the verbs that scroll are built before it).
type PageSlot struct{ pager atomic.Pointer[Pager] }

// Set installs the pager.
func (s *PageSlot) Set(p Pager) { s.pager.Store(&p) }

// Page moves the screen one page, or says there is no way to.
func (s *PageSlot) Page(ctx context.Context, c *Request, page int, x0, y0, x1, y1 float64, ms int64) error {
	if s == nil {
		return ErrNoPager
	}
	p := s.pager.Load()
	if p == nil {
		return ErrNoPager
	}
	return (*p)(ctx, c, page, x0, y0, x1, y1, ms)
}
