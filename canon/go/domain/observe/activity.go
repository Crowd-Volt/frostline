package observe

import "frostline/domain/model"

// The screen-changed signal of the display's activity record, as Python's ActivityWatch (frostline_demand.py) reads it: an advance of
// the record's count whose damage box reaches below the status rows, that is neither a text caret's blink nor a proven loop. The
// record holds only the last update's box, so one advance between two reads is judged by that box.

// The rules of what is not a change, Python's LOOP_AREA, LOOP_SLACK, LOOP_PROOF, LOOP_SPAN_S and BLINK_*.
const (
	// loopArea is the share of the screen a box may take and still be a spinner.
	loopArea = 0.02
	// loopSlack is how far outside the first box a later one may reach and still be the same spinner.
	loopSlack = 4
	// loopProof is how many updates in the same box prove a spinner.
	loopProof = 3
	// loopSpanS is how long those updates must be spread over: a short one-shot in a small layer is not a loop.
	loopSpanS = 1.0
	// blinkThin and blinkLong are the sides of the largest box a caret blinks in; blinkSlack is how far a later blink may reach out
	// of the first.
	blinkThin, blinkLong, blinkSlack = 4, 64, 2
	// statusRows is how many display rows the status bar and the top inset take: damage wholly inside them is never "the screen changed".
	statusRows = 100
	// seenLimit bounds the boxes remembered while a spinner is looked for.
	seenLimit = 512
	// changeBoxLimit bounds the boxes a loop proven later takes back.
	changeBoxLimit = 256
)

// Box is a place on the display: x, y, width and height in display points.
type Box [4]int64

// ActivityRead is one read of the display's activity record.
type ActivityRead struct {
	// Box is the last update's damage; the zero box is an update that marked no region.
	Box Box
	// Count is how many updates have damaged the screen.
	Count uint64
}

// ActivityOf is a read of the display's activity record as the watch takes it: the count, and the last damage box (zero: no region).
func ActivityOf(activity model.Activity) ActivityRead {
	read := ActivityRead{Count: uint64(max(activity.Count, 0))} //nolint:gosec // non-negative
	if box := activity.Damage; box != nil {
		read.Box = Box{box.X, box.Y, box.Width, box.Height}
	}
	return read
}

func (b Box) inside(outer Box, slack int64) bool {
	return b[0] >= outer[0]-slack && b[1] >= outer[1]-slack && b[0]+b[2] <= outer[0]+outer[2]+slack && b[1]+b[3] <= outer[1]+outer[3]+slack
}

type seenBox struct {
	first float64
	hits  int
}

// ActivityWatch tells from the activity record whether the screen changed since the watch began. A change is an advance of the count
// whose damage reaches below the status rows and is neither a caret blink (a thin box, at most blinkThin by blinkLong, and later boxes
// inside it, masked from its first change) nor a proven loop (the same exact small box in loopProof updates over loopSpanS: a
// spinner, whose layer bounds stay put; a moving layer's box moves). The rounds before the proof count as changes while they happen and
// are taken back once the loop is proven. A missing record never counts as quiet: the watch starts again at the next record, and a count
// that went back (the display restarted) starts it again too.
type ActivityWatch struct {
	seen         map[Box]seenBox
	changeBoxes  []Box
	last         uint64
	loop         Box
	width        int64
	height       int64
	changes      int
	loops        int
	statusRows   int64
	started      bool
	hasLoop      bool
	blink        bool
	changed      bool
	loopsAllowed bool
}

// NewActivityWatch watches a display of width by height points.
func NewActivityWatch(width, height int64) *ActivityWatch {
	return &ActivityWatch{width: width, height: height, statusRows: statusRows, seen: map[Box]seenBox{}, loopsAllowed: true}
}

// Changed says the screen changed since the watch began, loops and blinks not counted.
func (w *ActivityWatch) Changed() bool { return w.changed }

// Changes is how many advances counted as a change.
func (w *ActivityWatch) Changes() int { return w.changes }

// Loops is how many advances were taken for a blink or a loop.
func (w *ActivityWatch) Loops() int { return w.loops }

// Count is the record's count at the last read.
func (w *ActivityWatch) Count() uint64 { return w.last }

// Feed takes the record read at now (seconds on a monotonic clock); nil is no record.
func (w *ActivityWatch) Feed(now float64, record *ActivityRead) {
	if record == nil {
		w.started = false
		return
	}
	count := record.Count
	if !w.started { // the first record is the baseline
		w.started, w.last = true, count
		return
	}
	if count == w.last {
		return
	}
	if count-w.last >= 1<<63 { // the count went back: a new display
		w.last = count
		return
	}
	w.last = count
	box := record.Box
	if box[1]+box[3] <= w.statusRows || box[2] <= 0 || box[3] <= 0 {
		return
	}
	if w.boxIsLoop(box, now) {
		w.loops++
		return
	}
	w.changes++
	w.changed = true
	if len(w.changeBoxes) < changeBoxLimit {
		w.changeBoxes = append(w.changeBoxes, box)
	}
}

func (w *ActivityWatch) boxIsLoop(box Box, now float64) bool {
	if !w.loopsAllowed {
		return false
	}
	x, y, bw, bh := box[0], box[1], box[2], box[3]
	switch {
	case w.hasLoop:
		slack := int64(loopSlack)
		if w.blink {
			slack = blinkSlack
		}
		if box.inside(w.loop, slack) {
			if w.blink { // the caret's mask grows to the union while it stays thin
				lx, ly, lw, lh := w.loop[0], w.loop[1], w.loop[2], w.loop[3]
				x0, y0 := min(lx, x), min(ly, y)
				x1, y1 := max(lx+lw, x+bw), max(ly+lh, y+bh)
				if min(x1-x0, y1-y0) > blinkThin || max(x1-x0, y1-y0) > blinkLong {
					return false
				}
				w.loop = Box{x0, y0, x1 - x0, y1 - y0}
			}
			return true
		}
		if w.blink {
			return false
		}
	case min(bw, bh) <= blinkThin && max(bw, bh) <= blinkLong:
		w.loop, w.blink, w.hasLoop = box, true, true
		return true
	}
	if float64(bw*bh) > loopArea*float64(w.width)*float64(w.height) {
		return false
	}
	entry, known := w.seen[box]
	if !known {
		entry = seenBox{first: now}
	}
	entry.hits++
	w.seen[box] = entry
	if len(w.seen) > seenLimit {
		clear(w.seen)
	}
	if entry.hits >= loopProof && now-entry.first >= loopSpanS && !w.hasLoop {
		w.loop, w.blink, w.hasLoop = box, false, true
		kept := w.changeBoxes[:0:0]
		for _, earlier := range w.changeBoxes {
			if !earlier.inside(box, loopSlack) {
				kept = append(kept, earlier)
			}
		}
		w.loops += len(w.changeBoxes) - len(kept)
		w.changeBoxes, w.changes = kept, len(kept)
		w.changed = len(kept) != 0
		return true
	}
	return false
}
