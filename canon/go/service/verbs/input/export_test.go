package inputverbs

import (
	"context"
	"time"
)

// Pace runs `back`'s own waits at pace of host time per app millisecond.
func (v *Verbs) Pace(pace time.Duration) { v.millisecond = pace }

// Virtual runs `type`'s waits in virtual time: a pause advances the clock at once.
func (v *Verbs) Virtual() {
	at := time.Unix(1_000_000, 0)
	v.now = func() time.Time {
		at = at.Add(time.Millisecond)
		return at
	}
	v.pause = func(_ context.Context, d time.Duration) { at = at.Add(d) }
}

// Now is that clock.
func (v *Verbs) Now() time.Time { return v.now() }

// Advance lets d pass on the clock.
func (v *Verbs) Advance(d time.Duration) { v.pause(context.Background(), d) }

// NoDisplay makes a poll end by the clock alone: the virtual clock does not move while a display that is not there is waited on.
func (v *Verbs) NoDisplay() { v.presents = false }
