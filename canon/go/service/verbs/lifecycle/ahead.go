package lifecycleverbs

import (
	"sync"

	"frostline/ports"
)

// ahead has the process of a device's next launch step stand ready (ports.StepsAhead), so that a launch does not wait for one to
// load: while a warm phone waits for its next `up`, and from the moment an `up` is asked for. A step stands ready for a launch as
// the last one was asked for (its caller's environment); any other starts its own. A nil ahead has none.
type ahead struct {
	steps ports.StepsAhead
	last  map[string]ports.RunAs // by device: whom its last launch ran as, since this core started
	mu    sync.Mutex
}

func newAhead(rt ports.Booter) *ahead {
	steps, ok := rt.(ports.StepsAhead)
	if !ok {
		return nil
	}
	return &ahead{steps: steps, last: map[string]ports.RunAs{}}
}

// launch has n steps ready for a launch that was asked for; the answer ends those that it did not use.
func (a *ahead) launch(as ports.RunAs, n int) (done func()) {
	if a == nil {
		return func() {}
	}
	a.mu.Lock()
	a.last[as.Device] = as
	a.mu.Unlock()
	a.steps.Prepare(as, n)
	return func() { a.steps.Dismiss(as) }
}

// next has one step ready that this launch will ask for later.
func (a *ahead) next(as ports.RunAs) {
	if a != nil {
		a.steps.Prepare(as, 1)
	}
}

// standby follows the warm phone of device: a step stands ready as long as it is free.
func (a *ahead) standby(device string, was, is bool) {
	if a == nil || !was && !is {
		return
	}
	a.mu.Lock()
	as, known := a.last[device]
	a.mu.Unlock()
	switch {
	case !known:
	case is:
		a.steps.Prepare(as, 1)
	default:
		a.steps.Dismiss(as)
	}
}
