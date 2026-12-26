package observeverbs

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"time"

	"frostline/api/wire"
	"frostline/domain/observe"
	"frostline/ports"
	"frostline/service"
)

// searched is what one search of the screen found.
type searched struct {
	// drawn says, for each match, whether it holds ink (only asked for with --drawn).
	drawn  map[observe.NodeID]bool
	hits   []int
	screen ports.Screen
	// byOCR says no match held ink at the end of the wait and the OCR of the frame showed the label: every match is then drawn "ocr".
	byOCR bool
}

// noMatch is the failure of a search that found nothing.
func noMatch(label string, screen *ports.Screen, report *observe.ScrollReport) *service.Failure {
	failed := fail("not-found", fmt.Sprintf("no visible node labelled %s%s%s", observe.PyRepr(label), report.Note(), screen.Cut.But())).With("visible", encode(observe.VisibleNames(screen.Nodes, 60)))
	if report != nil {
		failed.Set("scroll", encode(report))
	}
	if screen.Cut != nil {
		return failed.With("truncated", encode(true)).With("next", encode(screen.Cut.SearchNext(observe.ShellQuote(label))))
	}
	return failed.With("next", encode("frostline look   (the visible labels), or wait LABEL --timeout 10"))
}

// ambiguous is the failure of --unique over more than one match.
func ambiguous(screen *ports.Screen, hits []int) *service.Failure {
	return fail("ambiguous", "expected one visible match").With("count", encode(len(hits))).With("candidates", encode(candidates(screen.Nodes, hits))).With("next", encode("add --index N or a longer label"))
}

// seek looks for the label, waiting for it up to wait app seconds and scrolling to it when --scroll says so.
func (v *Verbs) seek(ctx context.Context, c *service.Request, r *run, obs ports.Observer, args *findArgs, wait float64) (searched, *observe.ScrollReport, *service.Failure) {
	deadline := r.clock.Now().Add(time.Duration(wait * float64(r.scale) * float64(time.Second)))
	found, f := v.search(ctx, r, obs, args, deadline)
	if f != nil {
		return found, nil, f
	}
	if len(found.hits) == 0 && !flag(args.Unique) && args.Scroll != nil && *args.Scroll > 0 {
		return v.scrollFind(ctx, c, r, obs, args, min(max(deref64(args.Scroll), 0), observe.ScrollMaxPages))
	}
	return found, nil, nil
}

// restTime is how long a search goes on after its deadline with the rest of a screen that a look had no time for.
const restTime = 10 * time.Second

// search reads the screen until a label matches or the deadline passes, and with --drawn until a match holds ink. Without an answer at
// the deadline it still reads the rest of a screen that one look had no time for, unless the caller counts the matches.
func (v *Verbs) search(ctx context.Context, r *run, obs ports.Observer, args *findArgs, deadline time.Time) (searched, *service.Failure) {
	label, contains := deref(args.Label), flag(args.Contains)
	tw := newTreeWait(obs, r.clock, 300*time.Millisecond)
	if !args.Indexed && !flag(args.Unique) {
		tw.reader = readerNumber(r.clock.Now())
	}
	out := searched{drawn: map[observe.NodeID]bool{}}
	late := false // a look after the deadline, for the rest of a screen
	for {
		var read ports.Screen
		var err error
		switch {
		case late:
			read, err = tw.read(ctx, true, false)
		case r.clock.Now().Before(deadline):
			read, err = tw.read(ctx, false, false)
		default:
			read, err = tw.last(ctx, false)
		}
		if err != nil {
			if late {
				return out, nil //nolint:nilerr // the screen from the top is the answer
			}
			return out, readFailure(err)
		}
		out.hits = observe.MatchWithSubstring(read.Nodes, label, contains)
		if out.screen = tw.top; len(out.hits) != 0 {
			out.screen = read // the matches are its nodes
		}
		if len(out.hits) == 0 && tw.goesOn() && (!late || read.Cut.IsRest()) && ctx.Err() == nil &&
			!r.clock.Now().Before(deadline) && r.clock.Now().Before(deadline.Add(restTime)) {
			late = true
			_ = r.clock.Wait(ctx, tw.gap())
			continue
		}
		if len(out.hits) != 0 && flag(args.Drawn) {
			// A label in the tree is not proof the app drew it: one match needs ink in its frame on the current frame, and every match
			// stays a candidate (an empty text field has no ink of its own while its caption does).
			ink, found := v.drawnHits(ctx, obs, out.screen.Nodes, out.hits, out.drawn)
			if found {
				return out, nil
			}
			if !r.clock.Now().Before(deadline) || ctx.Err() != nil {
				// No ink at the end of the wait: the frame's OCR, asked once, can still show the label (a match is then drawn "ocr").
				if out.byOCR = ctx.Err() == nil && v.ocrShows(ctx, r.call, obs, label); out.byOCR {
					return out, nil
				}
				return out, notDrawn(label, ink, out.screen.Nodes, out.hits)
			}
		} else if len(out.hits) != 0 || !r.clock.Now().Before(deadline) || ctx.Err() != nil {
			return out, nil //nolint:nilerr // a search that ends with matches or at its deadline is the answer, whatever the read said
		}
		tw.pause(ctx, deadline.Sub(r.clock.Now()))
	}
}

// drawnHits reads the frame and says, for each match, whether it holds ink; it returns the ink of every match (nil for one that is off
// the screen) and whether any is drawn.
func (v *Verbs) drawnHits(ctx context.Context, obs ports.Observer, nodes []observe.Node, hits []int, drawn map[observe.NodeID]bool) ([]*observe.Ink, bool) {
	pixels, err := obs.Frame(ctx)
	inks := make([]*observe.Ink, len(hits))
	found := false
	for i, index := range hits {
		n := &nodes[index]
		drawn[n.ID] = false
		if err != nil {
			continue
		}
		if ink, ok := observe.NodeInk(pixels.RGBA, pixels.Width, pixels.Height, n.Frame); ok {
			inks[i] = &ink
			drawn[n.ID] = ink.Share >= observe.InkMinShare && ink.Pixels >= observe.InkMinPixels
		}
		found = found || drawn[n.ID]
	}
	return inks, found
}

// ocrShows says the OCR of a fresh frame shows label (Python's ocr_shows: find's rule with contains). A frame or an OCR that does
// not answer shows nothing. FROSTLINE_OCR_FETCH=0 in the caller's environment keeps a host with no engine from fetching one.
func (v *Verbs) ocrShows(ctx context.Context, c *service.Request, obs ports.Observer, label string) bool {
	if v.Text == nil {
		return false
	}
	frame, err := obs.Frame(ctx)
	if err != nil {
		return false
	}
	var note io.Writer
	if c.Reply == wire.ReplyText {
		note = c.Stderr
	}
	lines, err := v.Text.ReadText(ctx, frame, c.Env["FROSTLINE_OCR_FETCH"] != "0", note)
	return err == nil && len(observe.OCRFind(lines, label, true)) != 0
}

// notDrawn is the failure of matches that are in the tree with no ink in their frames, and that the frame's OCR does not show.
func notDrawn(label string, inks []*observe.Ink, nodes []observe.Node, hits []int) *service.Failure {
	plural := "s"
	if len(hits) == 1 {
		plural = ""
	}
	shares := make([]any, 0, 8)
	frames := make([]json.RawMessage, 0, 8)
	for i, index := range hits[:min(len(hits), 8)] {
		if i < len(inks) && inks[i] != nil {
			shares = append(shares, observe.PyFloat(inks[i].Share))
		} else {
			shares = append(shares, nil)
		}
		frames = append(frames, pyList(nodes[index].Frame))
	}
	return fail("not-drawn", fmt.Sprintf("%s is in the ui-tree but not drawn: no ink in its frame%s and OCR does not show it",
		observe.PyRepr(label), plural)).With("ink", encode(shares)).With("frames", encode(frames)).With("next", encode("frostline look --out PATH   (is it on screen?), or tap --text LABEL (OCR)"))
}

// candidates are the first eight matches, as a failed selection names them: no secure field's label.
func candidates(nodes []observe.Node, hits []int) []*object {
	out := []*object{}
	for _, index := range hits[:min(len(hits), 8)] {
		n := &nodes[index]
		item := newObject().set("i", n.ID)
		if !n.Secure && !n.IsSecure {
			item.set("label", truncateText(n.Label, 240))
		}
		out = append(out, item.set("cls", truncateText(n.Class, 240)).set("f", pyList(n.Frame)).set("c", pyList(n.Center)))
	}
	return out
}

func truncateText(s string, n int) string {
	runes := []rune(s)
	if len(runes) <= n {
		return s
	}
	return string(runes[:n])
}
