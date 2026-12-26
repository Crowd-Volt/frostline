package observe

import (
	"fmt"
	"slices"
	"strconv"
	"strings"

	"frostline/domain/nextstep"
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
	// Parts are the classes of the views that were slow, when the observer named them.
	Parts []string
	// CapNodes and CapVisited are the limits the read ran into, zero when the observer did not say.
	CapNodes, CapVisited int
	// RetryS is in how many seconds the observer reads every slow part again, zero when it did not say.
	RetryS int
	// Limits says the read ran into those limits.
	Limits bool
	// Slow says a part of the app was left out: its accessibility took too long (text_input.m, ax_too_slow), or a view service gave no
	// answer.
	Slow bool
	// Unfinished says that there was no time for all of it (ax_budget).
	Unfinished bool
	// Rest says that this is no screen but the rest of one: the read went on where the reader's last one stopped (ports.Observer.Search).
	Rest bool
}

// IsRest says that the read holds only what the reader's last one had no time for.
func (c *TreeCut) IsRest() bool { return c != nil && c.Rest }

// SameParts says that two reads left out the same slow parts and no others (nil: none), and lack nothing else but what came after their
// end when there was no more time.
func (c *TreeCut) SameParts(other *TreeCut) bool {
	left := func(c *TreeCut) (parts []string, known bool) {
		if c == nil {
			return nil, true
		}
		return slices.Sorted(slices.Values(c.Parts)), !c.Limits && !c.Rest && c.Slow == (len(c.Parts) != 0)
	}
	mine, known := left(c)
	theirs, both := left(other)
	return known && both && slices.Equal(mine, theirs)
}

// With is the cut of a screen that was read in several looks: c of the looks so far (nil: they gave no answer), rest of the one that went
// on after them. nil: all of it was read.
func (c *TreeCut) With(rest *TreeCut) *TreeCut {
	if c == nil {
		return rest
	}
	before := *c
	before.Unfinished = false
	both := *before.Join(rest)
	both.Rest = c.Rest
	both.Parts = slices.Compact(slices.Sorted(slices.Values(both.Parts)))
	if !both.Limits && !both.Slow && !both.Unfinished && !both.Rest {
		return nil
	}
	return &both
}

// slowRetry is the longest the observer leaves out a part that was slow, in seconds (AX_OUT_MOST_S). An observer that does not
// say when it reads the part again always waits so long.
const slowRetry = 30

// retry is in how many seconds the part that is missing is read again.
func (c *TreeCut) retry() int {
	if c.RetryS > 0 {
		return c.RetryS
	}
	return slowRetry
}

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
	switch {
	case c.Slow && other.Slow:
		both.RetryS = max(c.retry(), other.retry())
	case other.Slow:
		both.RetryS = other.RetryS
	default:
		both.RetryS = c.RetryS
	}
	both.Slow, both.Unfinished, both.Rest = c.Slow || other.Slow, c.Unfinished || other.Unfinished, c.Rest || other.Rest
	both.Parts = slices.Concat(c.Parts, other.Parts)
	return &both
}

// maxPartNames is how many slow parts a sentence names, and maxPartName how long one name may be in it.
const (
	maxPartNames = 3
	maxPartName  = 80
)

// slowParts is who answered too slowly, as the subject of a sentence.
func (c *TreeCut) slowParts() string {
	if len(c.Parts) == 0 {
		return "it"
	}
	names := make([]string, 0, maxPartNames)
	for _, part := range c.Parts[:min(len(c.Parts), maxPartNames)] {
		names = append(names, truncateRunes(part, maxPartName))
	}
	out := strings.Join(names, ", ")
	if more := len(c.Parts) - len(names); more > 0 {
		out += fmt.Sprintf(" and %d more", more)
	}
	return out
}

// Unread says that a part of the app was not read, and why; it is empty for a whole screen.
func (c *TreeCut) Unread() string {
	switch {
	case c == nil:
		return ""
	case c.Limits:
		return "part of the app was not read: the screen has more than one read keeps"
	}
	const unread = "part of the app was not read: "
	switch {
	case c.Rest && !c.Unfinished && !c.Slow:
		return unread + "this look has only what the last one had no time for"
	case !c.Unfinished:
		return unread + c.slowParts() + " answered too slowly"
	case !c.Slow:
		return unread + "there was no time for all of it in one look"
	}
	return unread + c.slowParts() + " answered too slowly, and there was no time for all of the rest"
}

// slowAgain is when the slow parts are read again. Several of them take turns, so it is no promise.
func (c *TreeCut) slowAgain() string {
	return fmt.Sprintf("the slow part is read again in %d s at the earliest", c.retry())
}

// again is what a wait for a label reads of a screen that was not read whole, and timeout how many seconds of looks reach it.
func (c *TreeCut) again() string {
	const goesOn = "it reads on where a look had no more time"
	switch {
	case !c.Unfinished:
		return c.slowAgain()
	case !c.Slow:
		return goesOn
	}
	return goesOn + ", and " + c.slowAgain()
}

func (c *TreeCut) timeout() int {
	const some = 10 // one look takes up to a few seconds
	if c.Slow || !c.Unfinished {
		return c.retry() + some
	}
	return 2 * some
}

// But is Unread as the end of a sentence that says a label was not found: the label may be in the part that was not read.
func (c *TreeCut) But() string {
	if c == nil {
		return ""
	}
	return ", but " + c.Unread()
}

// SearchStep is the next step of a search for a label in a screen that was not read whole.
func (c *TreeCut) SearchStep(label string) nextstep.Step {
	if c.Limits {
		_, step := c.Words()
		return step
	}
	return Asking("wait", label, "--timeout", strconv.Itoa(c.timeout())).Or(SeeScreen()).Hint(c.again())
}

// notProven stands in the unmet entry of a label that was not seen in a screen that was not read whole.
const notProven = " (not proven: "

// NotProven is the unmet entry of a label that should be gone: it was not seen, but it may be in the part that was not read.
func (c *TreeCut) NotProven(label string) string {
	return "gone " + PyRepr(label) + notProven + c.Unread() + ")"
}

// AllowUnread is the option that takes "not seen" for "gone" although a part of the app was not read.
const AllowUnread = "--allow-unread"

// GoneStep is the next step after NotProven. check is the command that asks again whether the label is gone, with the options it takes.
func (c *TreeCut) GoneStep(check func(options ...string) nextstep.Step) nextstep.Step {
	if c.Limits {
		_, step := c.Words()
		return step.Or(check(AllowUnread)).Hint(AllowUnread + " accepts that part unread")
	}
	// a check that a label is gone needs the whole screen in one look
	why := c.slowAgain()
	if !c.Slow && c.Unfinished {
		why = "a look may have time for all of it when the machine is less busy"
	}
	return check("--timeout", strconv.Itoa(c.timeout())).Or(check(AllowUnread)).
		Hint(why).Hint("if this part is always missing, " + AllowUnread + " accepts it unread")
}

// Words returns the plain sentence for a cut tree and the next step. For a cut at the limits the sentence is the Python reader's
// (frostline_human.tree_cut), word for word: a cross-language test holds them equal.
func (c TreeCut) Words() (note string, step nextstep.Step) {
	var missing string
	switch {
	case c.Unfinished && c.Slow:
		missing = "Part of the app answered too slowly and is missing here, and there was no time for all of the rest."
	case c.Unfinished:
		missing = "There was no time to read all of the app in one look, so a part of it is missing here."
	case c.Slow || !c.Limits:
		missing = "Part of the app answered too slowly and is missing here."
	}
	switch {
	case c.Limits:
	case c.Unfinished:
		return missing, SeeScreen().Hint("a wait for a label searches all of it: " + c.again())
	default:
		return missing, nextstep.Frostline("look").Hint("look again later: " + c.slowAgain()).Or(SeeScreen())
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
	if missing != "" {
		note = missing + " " + note
	}
	return note, SeeScreen().Hint("or narrow it: look lists only what is on screen (with --raw it lists off-screen views too and is cut sooner); a very " +
		"long list is the usual cause, so scroll it or close it first")
}

// RawTreeKeys are the observer's own counts and limits, which the raw tree repeats when they are there.
func RawTreeKeys() []string {
	return []string{
		"ax_ms", "ax_skipped", "ax_budget_hit", "ax_slow", "ax_retry_ms", "ax_held_ms", "ax_banded", "ax_band_skipped", "ax_band_fallback",
		"system_alert", "hosted", "hosted_placed", "hosted_occlusion", "hit_ms", "unhittable", "cap_nodes", "cap_visited",
		"frontmost_nodes", "pruned",
	}
}
