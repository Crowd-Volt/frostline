package inputverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"strings"

	"frostline/api/wire"
	"frostline/domain/gesture"
	"frostline/domain/model"
	"frostline/domain/nextstep"
	"frostline/schema"
	"frostline/service"
)

// Multitouch serves `gesture multitouch FILE | - | --plan-json JSON`: the fingers a file, stdin or the argument names, played as one plan. A finger is its samples in time order
// (t_ms, x, y in interface points). The plan has a touch frame at every sample's own time and one every sixtieth of a second where
// samples are further apart (gesture.FitSamples), or one every frame_ms when the gesture names it; every finger in contact is in each, and a
// stationary stretch merges into one keep-alive frame every 250 ms, so a hold of any length fits. semantics "xctest" plays the
// paths as XCTest's pointer paths are played instead.
type Multitouch struct{ verbs *Verbs }

// Multitouch returns the multitouch handler.
func (v *Verbs) Multitouch() *Multitouch { return &Multitouch{verbs: v} }

const multitouchUsage = "gesture multitouch takes PATHS.json, - (stdin) or --plan-json JSON"

// maxGestureBytes bounds a gesture from a file or stdin (an inline one is gesture.MaxInline).
const maxGestureBytes = 16 << 20

// readGesture is the bytes of the gesture the call carries, at most gesture.MaxInline inline else maxGestureBytes, and checked to
// be a gesture before anything parses it: --plan-json's text, stdin for "-", else the file the caller handed over. Only the last
// reads a file.
func (v *Verbs) readGesture(ctx context.Context, call *service.Request, args *schema.GestureArgs) ([]byte, error) {
	inline := args.PlanJson != nil
	if err := onePlan(args); err != nil {
		return nil, err
	}
	var raw []byte
	var err error
	switch {
	case inline:
		if len(*args.PlanJson) > gesture.MaxInline {
			return nil, refusal(nextstep.Frostline("help", "gesture"), "gesture multitouch: %s", gesture.InlineTooLarge)
		}
		raw = []byte(*args.PlanJson)
	case args.Values[0] == "-":
		raw, err = readStdinGesture(call.Stdin)
	default:
		raw, err = v.readGestureFile(ctx, call)
	}
	if errors.Is(err, wire.ErrInputTooLarge) {
		return nil, refusal(nextstep.Frostline("help", "gesture"), "gesture multitouch: input exceeds its size limit (%d MiB)", maxGestureBytes>>20)
	}
	if err != nil {
		return nil, err
	}
	if err := validateGesture(raw); err != nil {
		return nil, refusal(nextstep.Frostline("help", "gesture"), "gesture multitouch: %s. %s", strings.TrimPrefix(err.Error(), "invalid gesture: "), gesture.Shape)
	}
	return raw, nil
}

// onePlan is that the call names exactly one place the plan comes from.
func onePlan(args *schema.GestureArgs) error {
	if (args.PlanJson != nil && len(args.Values) != 0) || (args.PlanJson == nil && len(args.Values) != 1) {
		return refusal(nextstep.Help("gesture"), multitouchUsage)
	}
	return nil
}

// readStdinGesture is the caller's stdin, read only as far as one byte past the cap.
func readStdinGesture(stdin io.Reader) ([]byte, error) {
	if stdin == nil {
		return nil, refusal(nextstep.Help("gesture"), multitouchUsage)
	}
	raw, err := io.ReadAll(io.LimitReader(stdin, maxGestureBytes+1))
	if err != nil {
		return nil, fmt.Errorf("read the gesture from stdin: %w", err)
	}
	if len(raw) > maxGestureBytes {
		return nil, wire.ErrInputTooLarge
	}
	return raw, nil
}

// readGestureFile is the bytes of the gesture file: a regular file copied out of the descriptor under the per-caller copy limit.
func (v *Verbs) readGestureFile(ctx context.Context, call *service.Request) ([]byte, error) {
	if call.InputFile == nil {
		return nil, refusal(nextstep.Help("gesture"), "gesture multitouch needs a gesture file")
	}
	var body bytes.Buffer
	err := v.copies.run(ctx, call.Principal.UID, call.InputFile, func(ctx context.Context, input *os.File) error {
		if err := ctx.Err(); err != nil {
			_ = input.Close()
			return fmt.Errorf("read gesture: %w", err)
		}
		if err := wire.CheckFD(wire.FDInFile, input); err != nil {
			return fmt.Errorf("check gesture: %w", err)
		}
		stop := context.AfterFunc(ctx, func() { _ = input.Close() })
		defer stop()
		_, err := wire.Quarantine(&cancelled{ctx: ctx, dst: &body}, input, maxGestureBytes)
		return err
	})
	if err != nil {
		return nil, err
	}
	return body.Bytes(), nil
}

// cancelled stops a copy when its call ends.
type cancelled struct {
	ctx context.Context //nolint:containedctx // one copy's own
	dst io.Writer
}

func (w *cancelled) Write(p []byte) (int, error) {
	if err := w.ctx.Err(); err != nil {
		return 0, fmt.Errorf("transfer cancelled: %w", err)
	}
	return w.dst.Write(p)
}

// multitouchReply keeps the Python reply's key order.
type multitouchReply struct { //nolint:govet // wire key order
	OK       bool         `json:"ok"`
	Fingers  int          `json:"fingers"`
	Duration json.Number  `json:"duration_ms"`
	Frames   int          `json:"frames"`
	Plan     model.PlanID `json:"plan"`
	Injector string       `json:"injector"`
	// Stretched: the gesture took so many ms longer than asked, for the app read it late.
	Stretched int64  `json:"stretched_ms,omitempty"`
	Semantics string `json:"semantics"`
	FrameUsed *int64 `json:"frame_ms_used,omitempty"`
	*Watched
	footer
}

// handle plans the gesture and sends it once.
func (h *Multitouch) handle(ctx context.Context, request Request, args *schema.GestureArgs) (Reply, error) {
	if err := supported("gesture multitouch", request.Call.Args.Flags(), "--plan-json"); err != nil {
		return Reply{}, err
	}
	if err := onePlan(args); err != nil {
		return Reply{}, err
	}
	options := common{hard: args.Deadline, settle: set(args.Settle),
		expect: conditionsOf(args.ExpectVisible, nil, nil, nil, args.ExpectTimeout, nil)}
	ctx, cancel := deadline(ctx, options)
	defer cancel()
	device, early, err := h.verbs.open(ctx, request, options)
	if err != nil || early != nil {
		return Reply{Early: early}, err
	}
	o := &device
	raw, err := h.verbs.readGesture(ctx, request.Call, args)
	if err != nil {
		return Reply{}, err
	}
	parsed, err := gesture.ParseGesture(raw)
	if err != nil {
		return Reply{}, asRefusal(err)
	}
	semantics := parsed.Semantics
	if semantics == "" {
		semantics = "frames"
	}
	if semantics != "frames" && semantics != "xctest" {
		return Reply{}, refusal(nextstep.Step{}, "multitouch: semantics is frames (default) or xctest")
	}
	display := o.device.Call.Geometry
	paths := onDisplay(display, parsed.Paths)
	first, last := parsed.Paths[0][0].TMS, parsed.Paths[0][len(parsed.Paths[0])-1].TMS
	for _, f := range parsed.Paths {
		first, last = min(first, f[0].TMS), max(last, f[len(f)-1].TMS)
	}
	width, height := float64(display.Width), float64(display.Height)
	want := parsed.FrameMS
	var steps []gesture.Step
	used := want
	switch {
	case semantics == "xctest":
		steps, err = gesture.PlanXCTest(paths, width, height)
	case want == 0:
		steps, used, err = gesture.FitSamples(paths, width, height)
	default:
		steps, used, err = gesture.FitFingers(paths, want, width, height)
	}
	if err != nil {
		return Reply{}, asRefusal(err)
	}
	if semantics == "frames" { // xctest plays a path as XCTest does
		steps = gesture.Rested(steps)
	}
	out, err := h.verbs.send(ctx, o, steps)
	if err != nil {
		return Reply{}, err
	}
	if o.device.Held == nil {
		keepAction(ctx, &o.device.Call, "gesture", nil, o.before)
	}
	body := &multitouchReply{OK: true, Fingers: len(paths), Duration: number(last - first), Frames: gesture.Frames(steps), Plan: out.plan,
		Injector: out.injector(), Stretched: out.stretched, Semantics: semantics, Watched: out.watched}
	if semantics == "frames" && used != want {
		body.FrameUsed = &used
	}
	reply := Reply{Body: body, Watched: out.watched, DeviceNS: out.deviceNS,
		Text: fmt.Sprintf("✓ multitouch · fingers %d, duration_ms %s, frames %d, plan %d", body.Fingers, body.Duration, body.Frames, body.Plan)}
	if err := o.strictly(&out, map[string]any{"fingers": body.Fingers, "duration_ms": body.Duration}); err != nil {
		return reply, err
	}
	body.end(o.footer(&out))
	return reply, nil
}

// onDisplay turns paths in interface points into the display points the injector takes.
func onDisplay(display model.Geometry, paths [][]gesture.Sample) [][]gesture.Sample {
	out := make([][]gesture.Sample, len(paths))
	for i, f := range paths {
		out[i] = make([]gesture.Sample, len(f))
		for k, s := range f {
			x, y := display.DisplayPoint(display.Orientation, s.X, s.Y)
			out[i][k] = gesture.Sample{TMS: s.TMS, X: x, Y: y}
		}
	}
	return out
}
