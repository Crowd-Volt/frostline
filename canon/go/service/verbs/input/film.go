package inputverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"image"
	"math"
	"strings"
	"time"

	"frostline/api/wire"
	"frostline/domain/model"
	"frostline/domain/motion"
	"frostline/domain/nextstep"
	"frostline/internal/sampler"
	"frostline/ports"
	"frostline/service"
)

// A tap with --frames N is filmed: the app's clock is frozen right before the finger goes down, the tap is played frame by frame until
// the screen stands still, and the clock is given back. No frame is missed, however busy the machine is. The answer names one picture
// with N of the frames, in order, each with its time. All that a tap does before (find its target) and after (wait for the screen, judge
// --expect-*) is as without it.

const (
	filmHZ       = 60
	filmIdleS    = 30  // the freeze ends by itself when this core is gone
	filmBatch    = 10  // frames stepped in one go; between two it is judged whether the screen stands still
	filmStill    = 12  // this many frames alike after a change, and the change is over
	filmNothing  = 45  // this many frames without any change, and none is expected any more
	filmMost     = 120 // a screen that never stands still is filmed for two seconds
	filmHoldMS   = 3000
	filmSpare    = 8 * time.Second // what a call keeps of its time for the rest of the tap
	filmNotAFilm = "the frames are not exact"
)

// Filmed is what a filmed input's reply says of its frames.
type Filmed struct { //nolint:govet // wire key order
	// Sheet is the caller's file (--out). A script has none: its answer carries the picture (PNG).
	Sheet string `json:"sheet,omitempty"`
	PNG   []byte `json:"png_b64,omitempty"`
	// AtMS is when each frame of the sheet is, in app milliseconds after the input began.
	AtMS []int64 `json:"at_ms"`
	// StillMS is when the screen stood still; absent when it still moved at the end of the film, or never changed.
	StillMS *int64 `json:"still_after_ms,omitempty"`
	// Stepped is how many frames were played, every one of them drawn.
	Stepped int    `json:"stepped"`
	Note    string `json:"note,omitempty"`
}

// film is one input being filmed. It is the device the input is sent to: the plan is queued on a frozen clock and played in steps.
type film struct {
	ports.Device
	clock ports.ClockControl
	seal  Sealer
	now   func() time.Time
	id    string
	fault string // why the film ended early
	rows  []filmRow
	want  int // frames on the sheet
	hold  int // frames the finger is down: the screen is not judged still before it is lifted
}

type filmRow struct {
	Index   int  `json:"index"`
	Changed bool `json:"changed"`
	Saved   bool `json:"saved"`
	Exact   bool `json:"exact"`
}

// filmed reads --frames and --out.
func (c *common) filmed(call *service.Request, frames *int64, out *string, holdMS int64) error {
	if out != nil {
		c.out = *out
	}
	switch {
	case frames == nil && out != nil:
		return refusal(nextstep.Step{}, "--out is where the picture of --frames goes: --frames 8 --out FILE")
	case frames == nil:
		return nil
	case (c.out == "" || c.out == "-") && !call.RunOwnerOnly:
		return refusal(nextstep.Step{}, "--frames draws a picture: say where it goes, with --out FILE.png (nothing was sent)")
	case *frames < 2 || *frames > motion.SheetMost:
		return refusal(nextstep.Step{}, "--frames is 2..%d pictures on one sheet", motion.SheetMost)
	case holdMS > filmHoldMS:
		return refusal(nextstep.Frostline("frame", "freeze").Hint("then the tap, and frame step N"), "--frames films a press of up to %d ms", filmHoldMS)
	}
	c.frames = int(*frames)
	return nil
}

// film opens the device's clock for a filmed input sent to backend, or says why it cannot be filmed: nothing was sent.
func (v *Verbs) film(ctx context.Context, o *opened, backend ports.Device, press int64) (*film, error) {
	device := string(o.request.Call.Device)
	if o.device.Held != nil {
		return nil, refusal(nextstep.Frostline("frame", "resume"), "the app's clock is already held by a freeze or a take, and --frames holds it itself (nothing was sent)")
	}
	if v.clocks == nil {
		return nil, refusal(nextstep.Step{}, "this core cannot step frames")
	}
	clock, err := v.clocks(ctx, model.DeviceID(device), ports.Waiter{Now: time.Now, Wait: sampler.Pause})
	if err != nil {
		return nil, fmt.Errorf("open the device's clock: %w", err)
	}
	if off := clock.Unavailable(ctx); off != nil {
		clock.Close()
		return nil, refusal(off.Step, "--frames steps the app frame by frame, which is not available here: %s (nothing was sent)", off.Why)
	}
	return &film{Device: backend, clock: clock, seal: v.seal, now: v.now, want: o.options.frames, hold: int(math.Ceil(float64(press) * filmHZ / 1000))}, nil
}

// Inject freezes, queues the plan, plays it and gives the clock back. A freeze that did not come about sent nothing. After the input is
// queued nothing of the film fails it: it is played in any case, stepped or by the clock that runs again.
func (f *film) Inject(ctx context.Context, plan *model.InputPlan, id model.RequestID, budget model.Budget) (model.ActionReceipt, error) {
	rid, _, fault := f.clock.Freeze(ctx, filmHZ, filmIdleS)
	if fault != nil {
		return nil, model.Fail(model.CodeBusy, model.StageInject, model.EffectNone, "the app could not be frozen for --frames: "+fault.Message)
	}
	f.id = rid
	receipt, err := f.Device.Inject(ctx, plan, id, budget)
	if err == nil {
		f.play(ctx)
	}
	f.resume(ctx)
	if queued, ok := receipt.(model.QueuedReceipt); ok && err == nil {
		return model.DeliveredReceipt(queued), nil
	}
	return receipt, err //nolint:wrapcheck // the device's own answer
}

// play steps until the screen stands still.
func (f *film) play(ctx context.Context) {
	for len(f.rows) < filmMost+f.hold && !f.over() {
		if end, ok := ctx.Deadline(); ok && f.now().Add(filmSpare).After(end) {
			f.fault = "the call's time was up"
			return
		}
		held, ok := f.clock.Hold()
		if !ok {
			f.fault = "the freeze ended"
			return
		}
		got, final, fault := f.clock.Step(ctx, held, filmBatch, 1)
		switch {
		case fault != nil:
			f.fault = fault.Message
			return
		case final != nil || got == nil:
			f.fault = "the freeze ended"
			return
		}
		var rows []filmRow
		if json.Unmarshal(got.Get("frames"), &rows) != nil || len(rows) == 0 {
			f.fault = "a step was not answered"
			return
		}
		f.rows = append(f.rows, rows...)
	}
}

// changes is the first and the last frame that differ from the one before, -1 without one.
func (f *film) changes() (first, last int) {
	first, last = -1, -1
	for i, row := range f.rows {
		if row.Changed {
			if first < 0 {
				first = i
			}
			last = i
		}
	}
	return first, last
}

// over says that what the input set off has ended.
func (f *film) over() bool {
	first, last := f.changes()
	if first < 0 {
		return len(f.rows) >= filmNothing+f.hold
	}
	return len(f.rows) > f.hold && len(f.rows)-1-last >= filmStill
}

func (f *film) resume(ctx context.Context) {
	ctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), filmSpare) // a caller that is gone leaves no frozen app
	defer cancel()
	held, ok := f.clock.Hold()
	if !ok {
		return
	}
	if _, fault := f.clock.Resume(ctx, held); fault != nil && f.fault == "" {
		f.fault = fmt.Sprintf("the app's clock was not given back (%s); it goes on by itself within %d s", fault.Message, filmIdleS)
	}
}

// pick is which frames go on a sheet of want: the last one before the change, the last one of it, and as many between, evenly.
func (f *film) pick() []int {
	first, last := f.changes()
	if first < 0 {
		return []int{0}
	}
	first = max(0, first-1)
	n := min(f.want, last-first+1)
	out := make([]int, 0, n)
	for i := range n {
		at := last
		if n > 1 {
			at = first + int(math.Round(float64(i*(last-first))/float64(n-1)))
		}
		out = append(out, at)
	}
	return out
}

func filmMS(row int) int64 { return int64(math.Round(float64(row) * 1000 / filmHZ)) }

// publish sends the sheet to the caller, who writes it to --out.
func (f *film) publish(call *service.Request, body []byte) error {
	if call.Artifact == nil || f.seal == nil {
		return errors.New("this caller takes no file")
	}
	file, err := f.seal("frostline-frames", bytes.NewReader(body), int64(len(body)))
	if err != nil {
		return err
	}
	defer func() { _ = file.Close() }()
	return call.Artifact(wire.Artifact{Name: "out", Kind: wire.ArtifactFile, Size: int64(len(body))}, file)
}

// text is the end of the line a human reads.
func (f *Filmed) text() string {
	switch {
	case f == nil:
		return ""
	case f.Sheet == "":
		return "\n  Frames:      " + f.Note
	case f.Note != "":
		return fmt.Sprintf("\n  Frames:      %s (%d; %s)", f.Sheet, len(f.AtMS), f.Note)
	}
	return fmt.Sprintf("\n  Frames:      %s (%d)", f.Sheet, len(f.AtMS))
}

// sheet draws the film's picture for the caller's file, or for a script's answer.
func (f *film) sheet(call *service.Request, path string, display model.Geometry) *Filmed {
	out := &Filmed{AtMS: []int64{}, Stepped: len(f.rows)}
	var notes []string
	say := func(format string, args ...any) { notes = append(notes, fmt.Sprintf(format, args...)) }
	defer func() { out.Note = strings.Join(notes, "; ") }()
	if f.fault != "" {
		say("the film ended early: %s", f.fault)
	}
	if len(f.rows) == 0 {
		return out
	}
	switch first, last := f.changes(); {
	case first < 0:
		say("nothing on the screen changed in %d ms", filmMS(len(f.rows)))
	case f.over():
		still := filmMS(last)
		out.StillMS = &still
	default:
		say("the screen still moved after %d ms", filmMS(len(f.rows)))
	}
	inexact := 0
	for _, row := range f.rows {
		if !row.Exact {
			inexact++
		}
	}
	if inexact != 0 {
		say("%s: %d of %d were not drawn in their own step", filmNotAFilm, inexact, len(f.rows))
	}
	// The files come from the device and up to SheetMost are held at once: one that takes more than its pixels uncompressed is not kept.
	most := int(display.Width*display.Height*4) + 64<<10
	var pictures []motion.SheetFrame
	for _, at := range f.pick() {
		row := f.rows[at]
		body := f.clock.PNG(f.id, row.Index)
		if !row.Saved || body == nil {
			say("no picture of the frame at %d ms", filmMS(at))
			continue
		}
		if len(body) > most {
			say("the picture of the frame at %d ms has %d bytes, more than a screen of %d by %d can take", filmMS(at), len(body), display.Width, display.Height)
			continue
		}
		pictures = append(pictures, motion.SheetFrame{Label: fmt.Sprintf("%d ms", filmMS(at)), PNG: body})
		out.AtMS = append(out.AtMS, filmMS(at))
	}
	if len(pictures) == 0 {
		return out
	}
	body, err := motion.Sheet(pictures, image.Pt(int(display.Width), int(display.Height))) // the steps are drawn at one pixel a point
	switch {
	case err == nil && call.RunOwnerOnly:
		out.PNG = body
	case err == nil:
		if err = f.publish(call, body); err == nil {
			out.Sheet = path
		}
	}
	if err != nil {
		out.AtMS = []int64{}
		say("the sheet was not saved: %v", err)
	}
	return out
}
