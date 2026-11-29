package observe

import "testing"

// feedSpinner feeds a screen where tile 7 changes at every sample (a spinner) and, when other is not 0, `others` other tiles change at
// otherAt. It returns the app time of the first verdict, or -1.
func feedSpinner(quiet, until, otherAt float64, others int) float64 {
	grid := Grid{Width: 402, Height: 874, StartRow: StatusRows}
	w := NewStillWatch(grid, quiet, true, nil, LoopShare, true)
	tiles := make([]uint32, TileColumns*TileRows)
	for step := uint32(0); float64(step)*0.1 <= until; step++ {
		t := float64(step) * 0.1
		tiles = append([]uint32(nil), tiles...)
		tiles[7] = step % 4 // the loop: four frames over and over
		if others != 0 && t >= otherAt && t < otherAt+0.1 {
			for i := 20; i < 20+others; i++ { // a page that loads: many tiles change at once
				tiles[i]++
			}
		}
		if verdict := w.Feed(t, tiles); verdict != nil {
			return t
		}
	}
	return -1
}

// A spinner (a loop in one tile) lets the wait return after the loop hold, as before, unless the caller asked for a longer stillness:
// then the rest of the screen must have been still that long (d.wait({still: true, ms: 2500}) returned after about a second).
func TestRegionalVerdictHonoursALongerHold(t *testing.T) {
	t.Parallel()
	if got := feedSpinner(1.0, 6, 0, 0); got < 1 || got > 2 {
		t.Fatalf("a 1 s hold with a spinner: verdict at %.1f s, want about 1 s", got)
	}
	if got := feedSpinner(2.5, 6, 0, 0); got < 2.5 {
		t.Fatalf("a 2.5 s hold with a spinner: verdict at %.1f s, before the rest was still for 2.5 s", got)
	}
	if got := feedSpinner(2.5, 6, 0, 0); got < 0 {
		t.Fatalf("a 2.5 s hold with a spinner never ended")
	}
	// the rest of the screen changing at 1.5 s moves the end to 1.5 + 2.5 s
	if got := feedSpinner(2.5, 8, 1.5, 20); got < 4.0 {
		t.Fatalf("a change outside the spinner at 1.5 s: verdict at %.1f s, want >= 4.0", got)
	}
}
