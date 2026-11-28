package observeverbs

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"fmt"
	"math"
	"regexp"
	"slices"
	"strings"
	"time"
	"unicode/utf8"

	"frostline/domain/locator"
	"frostline/domain/observe"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

const (
	expectTimeoutS    = 10.0
	expectNavChanges  = 2
	expectPixelPeriod = 50 * time.Millisecond
)

// expect stops a drive here unless the screen is what the next step assumes: labels visible or gone, pixels of a colour, the screen
// changed, or another screen. An unmet expectation is a failure (exit 16) with the screenshot and tree of what was there instead.
func (v *Verbs) expect(ctx context.Context, c *service.Call) service.Outcome {
	r := v.begin(c, "expect")
	args, ok := service.TypedArguments(c.Args).(*schema.ExpectArgs)
	if !ok {
		return r.failed(fail("usage", "invalid expect arguments"))
	}
	if len(args.Visible) == 0 && len(args.Gone) == 0 && !flag(args.Change) && !flag(args.Navigated) && len(args.Pixel) == 0 {
		return r.failed(fail("usage", "expect what? --visible LABEL, --gone LABEL, --pixel X,Y=RRGGBB, --change or --navigated").
			with("next", `frostline expect --visible "Done" --timeout 20 --step save`))
	}
	obs, refused, ok := v.opened(ctx, c, r, "expect")
	if !ok {
		return refused
	}
	geometry := obs.Geometry()
	e := &expectation{run: r, obs: obs, visible: args.Visible, gone: args.Gone, contains: flag(args.Contains), change: flag(args.Change),
		navigated: flag(args.Navigated), step: "step", width: int(geometry.Width), height: int(geometry.Height)}
	if args.Step != nil && *args.Step != "" {
		e.step = *args.Step
	}
	for _, text := range args.Pixel {
		spec, err := observe.ParsePixel(text, e.width, e.height)
		if err != nil {
			return r.failed(fail("usage", err.Error()).with("next", "frostline expect --pixel 200,300=ff3b30   or   --pixel 0,400,402,200=ff3b30~40@2"))
		}
		e.pixels = append(e.pixels, spec)
	}
	timeout, f := r.duration(args.Timeout, expectTimeoutS, "expect timeout", true, false)
	if f != nil {
		return r.failed(f)
	}
	e.timeout = timeout
	if f = e.arm(ctx); f != nil {
		return r.failed(f)
	}
	answer, f := e.check(ctx, c.RunOwnerOnly)
	if f != nil {
		return r.failed(f)
	}
	if err := obs.Check(ctx); err != nil {
		return r.failed(readFailure(err))
	}
	return r.finish(answer.set("ok", true), nil)
}

type expectation struct {
	run       *run
	obs       ports.Observer
	step      string
	visible   []string
	gone      []string
	pixels    []observe.PixelSpec
	base      []uint32
	baseNodes []observe.Node
	baseNav   locator.NavSnapshot
	timeout   float64
	width     int
	height    int
	contains  bool
	change    bool
	navigated bool
}

func (e *expectation) wanted() []string {
	var out []string
	for _, v := range e.visible {
		out = append(out, "visible "+observe.PyRepr(v))
	}
	for _, g := range e.gone {
		out = append(out, "gone "+observe.PyRepr(g))
	}
	for i := range e.pixels {
		out = append(out, "pixel "+e.pixels[i].Text)
	}
	if e.change {
		out = append(out, "the screen changes")
	}
	if e.navigated {
		out = append(out, "another screen (navigated)")
	}
	return out
}

// arm notes what the screen is now, before the action the expectation is about.
func (e *expectation) arm(ctx context.Context) *failure {
	if e.change {
		hashes, _, err := e.obs.Tiles(ctx, false)
		if err != nil {
			return sampleFailure(err)
		}
		e.base = hashes
	}
	if e.navigated {
		screen, err := e.obs.Read(ctx, false)
		if err != nil {
			return readFailure(err)
		}
		e.baseNodes, e.baseNav = screen.Nodes, locator.NavOf(screen.Locator)
	}
	return nil
}

func (e *expectation) unmet(nodes []observe.Node) []string {
	var out []string
	for _, v := range e.visible {
		hits := observe.MatchNodes(nodes, v, e.contains)
		if len(hits) == 0 && !e.contains && utf8.RuneCountInString(observe.FoldLabel(v)) >= observe.SubstringMin {
			hits = observe.MatchNodes(nodes, v, true)
		}
		if len(hits) == 0 {
			out = append(out, "visible "+observe.PyRepr(v))
		}
	}
	for _, g := range e.gone {
		if len(observe.MatchNodes(nodes, g, e.contains)) != 0 {
			out = append(out, "gone "+observe.PyRepr(g))
		}
	}
	return out
}

// check waits, in app time, until everything expected holds; it is the failure with the evidence when it does not.
func (e *expectation) check(ctx context.Context, ownerOnly bool) (*object, *failure) {
	r, clock := e.run, e.run.clock
	n := float64(r.scale)
	t0 := clock.Now()
	deadline := t0.Add(time.Duration(e.timeout * n * float64(time.Second)))
	needTree := len(e.visible) != 0 || len(e.gone) != 0 || e.navigated
	tw := newTreeWait(e.obs, clock, 300*time.Millisecond)
	tw.deadline = deadline
	changed := !e.change
	var nodes []observe.Node
	var baseline []observe.Node
	var unmet []string
	var screen ports.Screen
	haveScreen := false
	seen := newObject()
	for {
		unmet = unmet[:0]
		if needTree {
			read, err := tw.read(ctx, false, false)
			if err != nil {
				return nil, readFailure(err)
			}
			screen, nodes, haveScreen = read, read.Nodes, true
			if baseline == nil {
				baseline = nodes
			}
			unmet = append(unmet, e.unmet(nodes)...)
		}
		if len(e.pixels) != 0 {
			frame, err := e.obs.Frame(ctx)
			for i := range e.pixels {
				holds, saw := false, "no frame"
				if err == nil {
					holds, saw = e.pixels[i].Look(frame.RGBA, frame.Width)
				}
				seen.set(e.pixels[i].Text, saw)
				if !holds {
					unmet = append(unmet, fmt.Sprintf("pixel %s (%s)", e.pixels[i].Text, saw))
				}
			}
		}
		if !changed {
			hashes, _, err := e.obs.Tiles(ctx, false)
			changed = err == nil && !slices.Equal(hashes, e.base)
		}
		if !changed {
			unmet = append(unmet, "the screen changes")
		}
		if e.navigated && haveScreen && locator.NavChanged(&e.baseNav, navOf(&screen), expectNavChanges) == "" {
			unmet = append(unmet, "another screen (navigated)")
		}
		if len(unmet) == 0 {
			waited := clock.Now().Sub(t0)
			out := newObject().set("met", e.wanted()).set("step", e.step).
				set("waited_app_ms", int64(math.RoundToEven(float64(waited.Milliseconds())/n))).set("waited_wall_ms", waited.Milliseconds())
			if len(seen.keys) != 0 {
				out.set("pixels", seen)
			}
			return out, nil
		}
		if !clock.Now().Before(deadline) || ctx.Err() != nil {
			break
		}
		remaining := deadline.Sub(clock.Now())
		switch {
		case needTree:
			tw.pause(ctx, remaining)
		default:
			if count, known := e.obs.Activity(ctx); known {
				_ = e.obs.AwaitPresent(ctx, count, min(remaining, expectPixelPeriod))
			} else {
				_ = clock.Wait(ctx, min(remaining, expectPixelPeriod))
			}
		}
	}
	return nil, e.failure(ctx, t0, nodes, baseline, unmet, ownerOnly, needTree)
}

func navOf(screen *ports.Screen) *locator.NavSnapshot {
	snapshot := locator.NavOf(screen.Locator)
	return &snapshot
}

var evidenceStep = regexp.MustCompile(`[^A-Za-z0-9_.-]+`)

// failure is the failed expectation: what was wanted, what was not met with the labels nearest to it, the screen, and its picture.
func (e *expectation) failure(ctx context.Context, t0 time.Time, nodes, baseline []observe.Node, unmet []string,
	ownerOnly, needTree bool) *failure {
	r, clock := e.run, e.run.clock
	if !needTree {
		nodes = nil
		if read, err := e.obs.Read(ctx, false); err == nil {
			nodes = read.Nodes
		}
	}
	limit := 40
	label := func(list []observe.Node) []observe.Node {
		summary := observe.SummarizeLabels(list, observe.LabelOptions{Limit: &limit, Width: e.width, Height: e.height})
		rows := make([]observe.Node, len(summary.Labels))
		visible := true
		for i := range summary.Labels {
			frame := make([]float64, len(summary.Labels[i].Frame))
			for j, f := range summary.Labels[i].Frame {
				frame[j] = float64(f)
			}
			rows[i] = observe.Node{Visible: &visible, Label: summary.Labels[i].Label, Frame: frame}
		}
		return rows
	}
	public := label(nodes)
	labels := make([]string, len(public))
	for i := range public {
		labels[i] = public[i].Label
	}
	var diff any
	if baseline != nil {
		d := observe.Diff(label(baseline), public)
		names := func(rows []observe.DiffRow) []string {
			out := []string{}
			for _, row := range rows[:min(len(rows), 40)] {
				out = append(out, row.Label)
			}
			return out
		}
		diff = newObject().set("added", names(d.Added)).set("removed", names(d.Removed)).set("changed", names(d.Changed))
	}
	screenObject := newObject().set("labels", labels).set("diff", diff)
	f := fail("expectation", observe.ExpectationMessage(e.step, e.wanted(), fmt.Sprintf("%g", e.timeout), unmet, e.visible, labels)).
		with("step", e.step).with("expected", e.wanted()).with("unmet", unmet).with("first_unmet", truncateText(unmet[0], 120)).
		with("screen", screenObject).with("waited_app_ms", int64(math.RoundToEven(e.timeout*1000))).
		with("waited_wall_ms", clock.Now().Sub(t0).Milliseconds()).with("time_scale", r.scale)
	e.evidence(ctx, f, nodes, labels, ownerOnly)
	return f
}

// evidence adds what was on screen: its labels, the screenshot (inline, and as files in the run's expect folder unless the run is the
// owner's alone) and the tree. It never hides the failure itself.
func (e *expectation) evidence(ctx context.Context, f *failure, nodes []observe.Node, labels []string, ownerOnly bool) {
	f.with("visible", labels)
	png, err := e.obs.PNG(ctx)
	if err != nil {
		f.with("evidence_error", "evidence not saved: "+truncateText(err.Error(), 280))
		return
	}
	f.with("image_reason", "failed-expectation")
	if ownerOnly {
		f.with("png_b64", base64.StdEncoding.EncodeToString(png))
		return
	}
	f.with("image_b64", base64.StdEncoding.EncodeToString(png))
	stem := e.run.clock.Now().UTC().Format("150405") + "-" + truncateText(evidenceStep.ReplaceAllString(e.step, "_"), 40)
	path, err := e.obs.KeepEvidence(stem+".png", png)
	if err != nil {
		f.with("evidence_error", "evidence not saved: "+truncateText(err.Error(), 280))
		return
	}
	f.with("screenshot", path)
	tree, err := e.obs.KeepEvidence(stem+".tree.json", treeJSON(nodes))
	if err != nil {
		f.with("evidence_error", "evidence not saved: "+truncateText(err.Error(), 280))
		return
	}
	f.with("tree", tree)
}

// treeJSON is the nodes as the observer wrote them, as one JSON list.
func treeJSON(nodes []observe.Node) []byte {
	var out strings.Builder
	out.WriteByte('[')
	for i := range nodes {
		if i != 0 {
			out.WriteString(", ")
		}
		raw := nodes[i].Raw
		if len(raw) == 0 {
			raw, _ = json.Marshal(&nodes[i])
		}
		out.Write(raw)
	}
	out.WriteByte(']')
	return []byte(out.String())
}
