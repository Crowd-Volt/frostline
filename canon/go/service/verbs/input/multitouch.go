package inputverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"strings"

	"frostline/api/wire"
	"frostline/domain/gesture"
	"frostline/domain/model"
	"frostline/schema"
	"frostline/service"
)

// Multitouch serves `multitouch FILE`: the fingers a file names, played as one plan. A finger is its samples in time order
// (t_ms, x, y in interface points); the plan has a touch frame every frame_ms with every finger in contact in it, and a
// stationary stretch merges into one keep-alive frame every 250 ms, so a hold of any length fits. semantics "xctest" plays the
// paths as XCTest's pointer paths are played instead.
type Multitouch struct{ verbs *Verbs }

// Multitouch returns the multitouch handler.
func (v *Verbs) Multitouch() *Multitouch { return &Multitouch{verbs: v} }

// maxGestureBytes bounds a gesture file.
const maxGestureBytes = 16 << 20

// readGesture is the bytes of the gesture file a caller handed over: a regular file of at most maxGestureBytes, copied out of the
// descriptor under the per-caller copy limit, and checked to be a gesture before anything parses it.
func (v *Verbs) readGesture(ctx context.Context, call *service.Request) ([]byte, error) {
	if call.InputFile == nil {
		return nil, refusal("frostline multitouch FILE", "multitouch needs a gesture file")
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
	if err := validateGesture(body.Bytes()); err != nil {
		return nil, refusal("frostline help multitouch", "multitouch: %s. %s", strings.TrimPrefix(err.Error(), "invalid gesture: "), gesture.Shape)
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
	OK        bool         `json:"ok"`
	Fingers   int          `json:"fingers"`
	Duration  json.Number  `json:"duration_ms"`
	Frames    int          `json:"frames"`
	Plan      model.PlanID `json:"plan"`
	Injector  string       `json:"injector"`
	Semantics string       `json:"semantics"`
	FrameUsed *int64       `json:"frame_ms_used,omitempty"`
	*Watched
	footer
}

// Handle plans the gesture and sends it once.
func (h *Multitouch) Handle(ctx context.Context, request Request) (Reply, error) {
	args, ok := typedArgs[schema.MultitouchArgs](request.Call.Args)
	if !ok {
		return Reply{}, &model.InvalidValue{Field: "multitouch arguments"}
	}
	if err := supported("multitouch", request.Call.Args.Flags(), "--semantics"); err != nil {
		return Reply{}, err
	}
	// A gesture does not wait for the screen: the Python verb did only with --only, which is refused here.
	options := common{settle: args.SettleTimeout, hard: args.HardTimeout, noWait: true, strict: set(args.Strict)}
	if err := options.check(); err != nil {
		return Reply{}, err
	}
	ctx, cancel := deadline(ctx, options)
	defer cancel()
	device, early, err := h.verbs.open(ctx, request, options)
	if err != nil || early != nil {
		return Reply{Early: early}, err
	}
	o := &device
	raw, err := h.verbs.readGesture(ctx, request.Call)
	if err != nil {
		return Reply{}, err
	}
	parsed, err := gesture.ParseGesture(raw)
	if err != nil {
		return Reply{}, asRefusal(err)
	}
	semantics := parsed.Semantics
	if semantics == "" && args.Semantics != nil {
		semantics = *args.Semantics
	}
	if semantics == "" {
		semantics = "frames"
	}
	if semantics != "frames" && semantics != "xctest" {
		return Reply{}, refusal("", "multitouch: semantics is frames (default) or xctest")
	}
	display := o.device.Call.Geometry
	paths := make([][]gesture.Sample, len(parsed.Paths))
	first, last := parsed.Paths[0][0].TMS, parsed.Paths[0][len(parsed.Paths[0])-1].TMS
	for i, f := range parsed.Paths {
		for _, s := range f {
			x, y := display.DisplayPoint(display.Orientation, s.X, s.Y)
			paths[i] = append(paths[i], gesture.Sample{TMS: s.TMS, X: x, Y: y})
		}
		first, last = min(first, f[0].TMS), max(last, f[len(f)-1].TMS)
	}
	width, height := float64(display.Width), float64(display.Height)
	want := parsed.FrameMS
	if want == 0 {
		want = gesture.DefaultFrameMS
	}
	var steps []gesture.Step
	used := want
	if semantics == "xctest" {
		steps, err = gesture.PlanXCTest(paths, width, height)
	} else {
		steps, used, err = gesture.FitFingers(paths, want, width, height)
	}
	if err != nil {
		return Reply{}, asRefusal(err)
	}
	out, err := h.verbs.send(ctx, o, steps)
	if err != nil {
		return Reply{}, err
	}
	if o.device.Held == nil {
		keepAction(ctx, &o.device.Call, "multitouch", nil, o.before)
	}
	body := &multitouchReply{OK: true, Fingers: len(paths), Duration: number(last - first), Frames: gesture.Frames(steps), Plan: out.plan,
		Injector: out.injector(), Semantics: semantics, Watched: out.watched}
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
