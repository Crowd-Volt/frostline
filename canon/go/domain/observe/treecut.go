package observe

import (
	"fmt"
	"strings"
)

// The observer's own limits for one tree read (runtime/app-runner/text_input.m, TREE_MAX_NODES and TREE_MAX_VISITS). Its
// reply names them when it can; an older observer's reply does not, and these stand in.
const (
	TreeCapNodes   = 5000
	TreeCapVisited = 30000
)

// TreeCut says a tree read is not the whole screen, and why: it was cut at the observer's limits, or a part of the app answered too
// slowly and was left out. The observer walks the app from the bottom of the z-order up, so a cut at the limits loses the frontmost
// layer (a sheet, an alert, the top window) unless it kept that layer on purpose.
type TreeCut struct {
	// Frontmost is how many nodes the observer kept from the frontmost layers after the cut; nil for an observer that does not say.
	Frontmost *int
	// CapNodes and CapVisited are the limits the read ran into, zero when the observer did not say.
	CapNodes, CapVisited int
	// Limits says the read ran into those limits.
	Limits bool
	// Slow says the observer left out a part of the app: its accessibility took too long (text_input.m, TREE_AX_SLOW_*), or the
	// time for all of it was spent (TREE_AX_BUDGET_S).
	Slow bool
}

// slowRetry is how long, in seconds, the observer leaves out a part that was slow (TREE_AX_SLOW_RETRY_S).
const slowRetry = 30

// Join is the cut of a screen read in two parts: what either of them misses, the screen misses.
func (c *TreeCut) Join(other *TreeCut) *TreeCut {
	switch {
	case other == nil:
		return c
	case c == nil:
		return other
	}
	both := *c
	if !both.Limits && other.Limits {
		both = *other
	}
	both.Slow = c.Slow || other.Slow
	return &both
}

// Unread says that a part of the app was not read, and why; it is empty for a whole screen.
func (c *TreeCut) Unread() string {
	switch {
	case c == nil:
		return ""
	case c.Limits:
		return "part of the app was not read: the screen has more than one read keeps"
	}
	return "part of the app was not read: it answered too slowly"
}

// But is Unread as the end of a sentence that says a label was not found: the label may be in the part that was not read.
func (c *TreeCut) But() string {
	if c == nil {
		return ""
	}
	return ", but " + c.Unread()
}

// SearchNext is the next step of a search for a label in a screen that was not read whole. quoted is the label as a shell word.
func (c *TreeCut) SearchNext(quoted string) string {
	if c.Limits {
		_, next := c.Words()
		return next
	}
	return fmt.Sprintf("frostline wait %s --timeout %d   (a slow part is left out for %d s, then read again), or frostline look --out PATH to see the screen",
		quoted, slowRetry+10, slowRetry)
}

// Words returns the plain sentence for a cut tree and the next step. For a cut at the limits the text is the Python reader's
// (frostline_human.tree_cut), word for word: a cross-language test holds them equal.
func (c TreeCut) Words() (note, next string) {
	const slow = "Part of the app answered too slowly and is missing here."
	if !c.Limits {
		return slow, fmt.Sprintf("look again in %d s (a slow part is left out for that long), or look --out PATH to see the screen", slowRetry)
	}
	nodes, visited := c.CapNodes, c.CapVisited
	if nodes <= 0 {
		nodes = TreeCapNodes
	}
	if visited <= 0 {
		visited = TreeCapVisited
	}
	limit := fmt.Sprintf("at most %d nodes listed or %d views read", nodes, visited)
	if c.Frontmost != nil && *c.Frontmost >= 0 {
		note = fmt.Sprintf("This screen is bigger than one tree read keeps (%s), so part of it is not listed. The frontmost layer "+
			"(the top window, a sheet, an alert) was read last on purpose and its %d nodes are here, but it may still be "+
			"incomplete.", limit, *c.Frontmost)
	} else {
		note = fmt.Sprintf("This screen is bigger than one tree read keeps (%s), so the list is cut. This observer reads the app first and "+
			"the frontmost layer (the top window, a sheet, an alert) last, so those controls may be missing.", limit)
	}
	note += " tap LABEL and wait LABEL search this same cut list, so a control that is not listed is not found by them either."
	if c.Slow {
		note = slow + " " + note
	}
	next = strings.Join([]string{"take a look --out PATH to see the screen, or narrow it: look lists only what is on screen (look --raw lists ",
		"off-screen views too and is cut sooner); a very long list is the usual cause, so scroll it or close it first"}, "")
	return note, next
}
