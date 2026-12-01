package observeverbs

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"strings"
	"time"

	"frostline/api/wire"
	"frostline/domain/observe"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// hitLimit is how many matches the app's hit test is asked about.
const hitLimit = 64

// searched is what one search of the screen found.
type searched struct {
	// drawn says, for each match, whether it holds ink (only asked for with --drawn).
	drawn  map[observe.NodeID]bool
	hits   []int
	screen ports.Screen
	// byOCR says no match held ink at the end of the wait and the OCR of the frame showed the label: every match is then drawn "ocr".
	byOCR bool
}

// find lists the visible nodes that carry a label, in interface points, waiting for one when --wait says so, and scrolling to one
// when --scroll says so.
func (v *Verbs) find(ctx context.Context, c *service.Request) (service.Reply, error) {
	r := v.begin(c, "find")
	args, ok := service.TypedArguments(c.Args).(*schema.FindArgs)
	if !ok {
		return r.failed(fail("usage", "invalid find arguments")), nil
	}
	pages := min(max(deref64(args.Scroll), 0), observe.ScrollMaxPages)
	if pages > 0 && v.Pages == nil && !flag(args.Unique) {
		return r.failed(fail("usage", "find --scroll moves the screen, and this core has no swipe to move it with yet").With("next", encode("frostline swipe, then frostline find LABEL"))), nil
	}
	obs, refused, ok := v.opened(ctx, c, r, "find")
	if !ok {
		return refused, nil
	}
	label := deref(args.Label)
	unique := flag(args.Unique)
	wait, f := r.duration(args.Wait, 0, "--wait", true, true)
	if f != nil {
		return r.failed(f), nil
	}
	found, report, f := v.seek(ctx, c, r, obs, args, wait)
	if f != nil {
		return r.failed(f), nil
	}
	screen, hits, drawn, byOCR := found.screen, found.hits, found.drawn, found.byOCR
	if len(hits) == 0 {
		return r.failed(noMatch(label, &screen, report)), nil
	}
	if unique && len(hits) != 1 {
		return r.failed(ambiguous(&screen, hits)), nil
	}
	annotated := v.annotate(ctx, obs, screen.Nodes, hits)
	picked := make([]observe.Node, len(hits))
	for i, index := range hits {
		picked[i] = screen.Nodes[index]
	}
	picked = observe.ToInterface(picked, &screen.Geometry, screen.Orientation)
	matches := make([]*object, len(picked))
	for i := range picked {
		n := &picked[i]
		var name any
		if text := firstNonEmpty(n.Label, n.Text); text != "" {
			name = text
		}
		match := newObject().set("i", n.ID).set("label", name).set("c", pyList(n.Center)).set("f", pyList(n.Frame)).set("cls", n.Class).
			set("button", n.Button)
		if hit, found := annotated[n.ID]; found && hit.Hit != nil && !*hit.Hit {
			match.set("hit", false)
			if hit.By != nil {
				match.set("hit_by", *hit.By)
			}
			if hit.ByCls != "" {
				match.set("hit_by_cls", hit.ByCls)
			}
		}
		switch {
		case byOCR:
			match.set("drawn", "ocr")
		case flag(args.Drawn):
			match.set("drawn", drawn[n.ID])
		}
		matches[i] = match
	}
	if err := obs.Check(ctx); err != nil {
		return r.failed(readFailure(err)), nil
	}
	reply := newObject().set("ok", true).set("matches", matches)
	if report != nil {
		reply.set("scroll", report)
	}
	return r.finish(reply), nil
}

// noMatch is the failure of a search that found nothing.
func noMatch(label string, screen *ports.Screen, report *observe.ScrollReport) *service.Failure {
	failed := fail("not-found", fmt.Sprintf("no visible node labelled %s%s", observe.PyRepr(label), report.Note())).With("visible", encode(observe.VisibleNames(screen.Nodes, 60)))
	if report != nil {
		failed.Set("scroll", encode(report))
	}
	return failed.With("next", encode("frostline ui-tree --compact   (the visible labels), or wait-for LABEL --timeout 10"))
}

// ambiguous is the failure of --unique over more than one match.
func ambiguous(screen *ports.Screen, hits []int) *service.Failure {
	return fail("ambiguous", "expected one visible match").With("count", encode(len(hits))).With("candidates", encode(candidates(screen.Nodes, hits))).With("next", encode("add --index N or a longer label"))
}

// seek looks for the label, waiting for it up to wait app seconds and scrolling to it when --scroll says so.
func (v *Verbs) seek(ctx context.Context, c *service.Request, r *run, obs ports.Observer, args *schema.FindArgs, wait float64) (searched, *observe.ScrollReport, *service.Failure) {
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

// search reads the screen until a label matches or the deadline passes, and with --drawn until a match holds ink.
func (v *Verbs) search(ctx context.Context, r *run, obs ports.Observer, args *schema.FindArgs, deadline time.Time) (searched, *service.Failure) {
	label, contains := deref(args.Label), flag(args.Contains)
	tw := newTreeWait(obs, r.clock, 300*time.Millisecond)
	out := searched{drawn: map[observe.NodeID]bool{}}
	for {
		var err error
		if r.clock.Now().Before(deadline) {
			out.screen, err = tw.read(ctx, false, false)
		} else {
			out.screen, err = tw.last(ctx, false)
		}
		if err != nil {
			return out, readFailure(err)
		}
		out.hits = observe.MatchWithSubstring(out.screen.Nodes, label, contains)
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
		observe.PyRepr(label), plural)).With("ink", encode(shares)).With("frames", encode(frames)).With("next", encode("frostline screenshot   (is it on screen?), or tap --text LABEL (OCR)"))
}

// annotate asks the app's hit test about the matches a selector may tap (visible, centred, not a hosted node), at most 64. The hit
// test never fails a find: without an answer the matches are left as they are.
func (v *Verbs) annotate(ctx context.Context, obs ports.Observer, nodes []observe.Node, hits []int) map[observe.NodeID]ports.Hit {
	var ids []observe.NodeID
	seen := map[observe.NodeID]bool{}
	for _, index := range hits {
		n := &nodes[index]
		if n.Synthetic == "" && n.Hit == nil && !seen[n.ID] {
			seen[n.ID] = true
			ids = append(ids, n.ID)
		}
	}
	if len(ids) == 0 {
		return nil
	}
	if len(ids) > hitLimit {
		ids = ids[:hitLimit]
	}
	got, err := obs.Hits(ctx, ids)
	if err != nil {
		return nil
	}
	return got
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

// findLines is the readable answer of find: how many, and the first five with where they are.
func findLines(reply *object) string {
	if reply == nil {
		return ""
	}
	var matches []struct {
		Label *string   `json:"label"`
		C     []float64 `json:"c"`
	}
	_ = json.Unmarshal(reply.values["matches"], &matches)
	total := len(matches)
	parts := make([]string, 0, 5)
	if len(matches) > 5 {
		matches = matches[:5]
	}
	for _, m := range matches {
		name := "None"
		if m.Label != nil {
			name = *m.Label
		}
		if len(m.C) == 2 {
			parts = append(parts, fmt.Sprintf("%s at %d,%d", name, int(m.C[0]), int(m.C[1])))
		}
	}
	return fmt.Sprintf("✓ Found %d: %s", total, strings.Join(parts, ", "))
}
