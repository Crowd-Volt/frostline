package inputverbs

import (
	"context"
	"time"
)

// Hurry shortens `back`'s own waits fifty times.
func (v *Verbs) Hurry() { v.millisecond = 20 * time.Microsecond }

// Virtual runs `type`'s waits in virtual time: a pause advances the clock at once.
func (v *Verbs) Virtual() {
	at := time.Unix(1_000_000, 0)
	v.now = func() time.Time {
		at = at.Add(time.Millisecond)
		return at
	}
	v.pause = func(_ context.Context, d time.Duration) { at = at.Add(d) }
}
