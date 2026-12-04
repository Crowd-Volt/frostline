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

// Lent holds what one verb borrows from another once that one is built: the Pager of the core, set once its swipe verb is built
// (the verbs that scroll are built before it), and the core's own `up` and `down` (open-url's stop and start of Safari run them as
// part of its own work). Each is one typed field, set by the family that builds the verb: nothing is looked up by a verb's name.
type Lent struct {
	pager   atomic.Pointer[Pager]
	up      atomic.Pointer[Handler]
	down    atomic.Pointer[Handler]
	openURL atomic.Pointer[Handler]
}

// LendLaunch makes the core's own `up` and `down` handlers available to the verbs that run them.
func (s *Lent) LendLaunch(up, down Handler) {
	s.up.Store(&up)
	s.down.Store(&down)
}

// Up is the core's `up` handler, nil until it is built.
func (s *Lent) Up() Handler { return s.load(&s.up) }

// Down is the core's `down` handler, nil until it is built.
func (s *Lent) Down() Handler { return s.load(&s.down) }

// LendOpenURL makes the core's own `device open-url` handler available to the verbs that run it (a fork's --url).
func (s *Lent) LendOpenURL(openURL Handler) {
	if s != nil {
		s.openURL.Store(&openURL)
	}
}

// OpenURL is the core's `device open-url` handler, nil until it is built.
func (s *Lent) OpenURL() Handler { return s.load(&s.openURL) }

func (s *Lent) load(slot *atomic.Pointer[Handler]) Handler {
	if s == nil {
		return nil
	}
	if h := slot.Load(); h != nil {
		return *h
	}
	return nil
}

// Set installs the pager.
func (s *Lent) Set(p Pager) { s.pager.Store(&p) }

// Page moves the screen one page, or says there is no way to.
func (s *Lent) Page(ctx context.Context, c *Request, page int, x0, y0, x1, y1 float64, ms int64) error {
	if s == nil {
		return ErrNoPager
	}
	p := s.pager.Load()
	if p == nil {
		return ErrNoPager
	}
	return (*p)(ctx, c, page, x0, y0, x1, y1, ms)
}
