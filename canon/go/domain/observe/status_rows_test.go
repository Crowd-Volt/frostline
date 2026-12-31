package observe

import "testing"

// A page's title on the outer screen of a phone that folds lies in the first rows of the glass, where every other phone has its clock:
// what changes there changed the screen. MEASURED before: a tap on a button in them answered "nothing changed" after 2.2 s.
func TestAChangeBesideTheClockInItsColumnIsAChange(t *testing.T) {
	t.Parallel()
	title := Box{150, 10, 80, 30}
	for _, c := range []struct {
		width, height int64
		rows          int
		changed       bool
	}{{402, 874, StatusRows, false}, {820, 1180, StatusRows, false}, {669, 951, StatusRows, false}, {466, 678, 0, true}} {
		if rows := StatusRowsOf(c.width, c.height); rows != c.rows {
			t.Errorf("%d x %d: %d status rows, want %d", c.width, c.height, rows, c.rows)
		}
		w := NewActivityWatch(c.width, c.height)
		w.Feed(1, &ActivityRead{Count: 4, Box: title})
		w.Feed(1.1, &ActivityRead{Count: 5, Box: title})
		if w.Changed() != c.changed {
			t.Errorf("%d x %d: a change of the first rows: changed %v", c.width, c.height, w.Changed())
		}
	}
}
