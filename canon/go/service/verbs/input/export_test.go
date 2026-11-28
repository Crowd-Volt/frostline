package inputverbs

import "time"

// Hurry shortens `back`'s own waits fifty times.
func (v *Verbs) Hurry() { v.millisecond = 20 * time.Microsecond }
