package observeverbs

import (
	"context"
	"encoding/json"
	"fmt"
	"strings"
	"time"

	"frostline/domain/observe"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// hitLimit is how many matches the app's hit test is asked about.
const hitLimit = 64

// find lists the visible nodes that carry a label, in interface points, waiting for one when --wait says so.
func (v *Verbs) find(ctx context.Context, c *service.Call) service.Outcome {
	r := v.begin(c, "find")
	args, ok := service.TypedArguments(c.Args).(*schema.FindArgs)
	if !ok {
		return r.failed(fail("usage", "invalid find arguments"))
	}
	if flag(args.Drawn) {
		return r.failed(fail("usage", "find --drawn needs the screen's pixels and OCR; the Go core does not read them for find").
			with("next", "frostline look --image, or tap-label LABEL --drawn"))
	}
	if args.Scroll != nil && *args.Scroll > 0 {
		return r.failed(fail("usage", "find --scroll moves the screen; the Go core's find only reads it").
			with("next", "frostline swipe, then frostline find LABEL"))
	}
	obs, refused, ok := v.opened(ctx, c, r, "find")
	if !ok {
		return refused
	}
	label := deref(args.Label)
	contains, unique := flag(args.Contains), flag(args.Unique)
	wait, f := r.duration(args.Wait, 0, "--wait", true, true)
	if f != nil {
		return r.failed(f)
	}
	deadline := r.clock.Now().Add(time.Duration(wait * float64(r.scale) * float64(time.Second)))
	tw := newTreeWait(obs, r.clock, 300*time.Millisecond)
	var hits []int
	var screen ports.Screen
	for {
		var err error
		if r.clock.Now().Before(deadline) {
			screen, err = tw.read(ctx, false, false)
		} else {
			screen, err = tw.last(ctx, false)
		}
		if err != nil {
			return r.failed(readFailure(err))
		}
		hits = observe.MatchWithSubstring(screen.Nodes, label, contains)
		if len(hits) != 0 || !r.clock.Now().Before(deadline) || ctx.Err() != nil {
			break
		}
		tw.pause(ctx, deadline.Sub(r.clock.Now()))
	}
	if len(hits) == 0 {
		return r.failed(fail("not-found", fmt.Sprintf("no visible node labelled %s", observe.PyRepr(label))).
			with("visible", observe.VisibleNames(screen.Nodes, 60)).
			with("next", "frostline ui-tree --compact   (the visible labels), or wait-for LABEL --timeout 10"))
	}
	if unique && len(hits) != 1 {
		return r.failed(fail("ambiguous", "expected one visible match").with("count", len(hits)).
			with("candidates", candidates(screen.Nodes, hits)).with("next", "add --index N or a longer label"))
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
		matches[i] = match
	}
	if err := obs.Check(ctx); err != nil {
		return r.failed(readFailure(err))
	}
	return r.finish(newObject().set("ok", true).set("matches", matches), nil)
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
