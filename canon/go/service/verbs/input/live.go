package inputverbs

import (
	"bufio"
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"image"
	"image/jpeg"
	"io"
	"strconv"
	"sync"
	"time"

	"frostline/domain/gesture"
	"frostline/domain/model"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// Live serves `live`: a held session for a viewer. stdout carries every frame the display presents, as it presents it, and
// stdin carries touches, each sent at once. Nothing waits for a settle: a frame is the screen as it is, a touch is not checked
// against the screen before or after, and the device's other calls run beside the session.
//
// stdout is records. A record is one JSON line; a line with "bytes": N is followed by exactly N bytes:
//
//	{"live":1,"w":402,"h":874,"device":"a"}                                  first, once
//	{"frame":SEQ,"presented_unix_ms":T,"w":402,"h":874,"type":"image/jpeg","bytes":N}   then N bytes of JPEG
//	{"input":K,"kind":"tap","ok":true,"sent_ms":12.3}                       one per stdin line, when it was sent (or why not)
//	{"call":C,"row":{"t":T,"argv":[...],"result":{...}}}                    each call made on the device by anyone else
//
// SEQ is the display's presentation count (the `look --now` frame seq): a frame is sent when it moves, and a frame whose
// pixels equal the last one sent is skipped. presented_unix_ms is when the screen last changed, on the host's clock (absent when
// it cannot be told). stdin is one JSON object a line: {"kind":"tap","x":X,"y":Y[,"hold_ms":40]},
// {"kind":"swipe","x1":..,"y1":..,"x2":..,"y2":..[,"ms":300]} or {"kind":"touch","fingers":[[[t_ms,x,y],...],...]}, in interface
// points. The session ends when stdin ends, the caller goes, or the device's session does.
//
// A call record is a row of the device's call log as it is written (an agent's tap, look or type, a person's `frostline key`),
// with the words and pictures the log leaves out left out; a row too long to send whole says the call's verb, outcome and time
// with "cut": true. A viewer that reads slowly misses call rows, never frames.
type Live struct{ verbs *Verbs }

// Live returns the live session handler.
func (v *Verbs) Live() *Live { return &Live{verbs: v} }

const (
	liveQuality   = 70
	liveMaxLine   = 64 << 10
	liveInputWait = 15 * time.Second
	livePresent   = time.Second
	liveCheck     = 2 * time.Second
	liveHoldMS    = 40
	liveSwipeMS   = 300
)

var errLiveClosed = errors.New("the live session ended")

// liveRecord is one record header.
type liveRecord struct { //nolint:govet // wire key order
	Live      *int            `json:"live,omitempty"`
	Frame     *uint64         `json:"frame,omitempty"`
	Presented *float64        `json:"presented_unix_ms,omitempty"`
	Input     *int            `json:"input,omitempty"`
	Call      *int            `json:"call,omitempty"`
	Row       json.RawMessage `json:"row,omitempty"`
	Kind      string          `json:"kind,omitempty"`
	OK        *bool           `json:"ok,omitempty"`
	SentMS    *float64        `json:"sent_ms,omitempty"`
	Error     string          `json:"error,omitempty"`
	Device    string          `json:"device,omitempty"`
	Type      string          `json:"type,omitempty"`
	W         int             `json:"w,omitempty"`
	H         int             `json:"h,omitempty"`
	Bytes     int             `json:"bytes,omitempty"`
}

// liveOut writes whole records: the frame pump and the input loop share it.
type liveOut struct {
	w      io.Writer
	mu     sync.Mutex
	closed bool
}

// close ends the records: the reply follows them.
func (o *liveOut) close() {
	o.mu.Lock()
	o.closed = true
	o.mu.Unlock()
}

func (o *liveOut) write(head *liveRecord, body []byte) error {
	line, err := json.Marshal(head)
	if err != nil {
		return fmt.Errorf("encode a live record: %w", err)
	}
	o.mu.Lock()
	defer o.mu.Unlock()
	if o.closed {
		return errLiveClosed
	}
	if _, err := o.w.Write(append(line, '\n')); err != nil {
		return fmt.Errorf("write a live record: %w", err)
	}
	if len(body) > 0 {
		if _, err := o.w.Write(body); err != nil {
			return fmt.Errorf("write a live frame: %w", err)
		}
	}
	return nil
}

// liveReply is the session's last word.
type liveReply struct { //nolint:govet // wire key order
	OK     bool   `json:"ok"`
	Frames int    `json:"frames"`
	Inputs int    `json:"inputs"`
	Ended  string `json:"ended"`
	footer
}

// Handle runs the session until stdin ends, the caller goes or the device's session changes.
func (h *Live) Handle(ctx context.Context, request Request) (Reply, error) {
	if _, ok := service.TypedArguments(request.Call.Args).(*schema.LiveArgs); !ok {
		return Reply{}, refusal("frostline live --help", "live takes no arguments")
	}
	if request.Call.Stdin == nil || request.Call.Stdout == nil {
		return Reply{}, refusal("frostline live --help", "live needs the caller's stdin and stdout")
	}
	device := model.DeviceID(request.Call.Device)
	obs, err := h.verbs.screens(ctx, device)
	if err != nil {
		return Reply{}, fmt.Errorf("open the screen: %w", err)
	}
	geometry := obs.Geometry()
	out := &liveOut{w: request.Call.Stdout}
	one := 1
	if err := out.write(&liveRecord{Live: &one, Device: string(device), W: int(geometry.Width), H: int(geometry.Height)}, nil); err != nil {
		return Reply{}, err
	}
	session, stop := context.WithCancel(ctx)
	defer stop()
	type result struct {
		err error
		n   int
	}
	pumped, read := make(chan result, 1), make(chan result, 1)
	go func() {
		n, err := pump(session, obs, out)
		pumped <- result{n: n, err: err}
	}()
	go func() {
		n, err := h.inputs(session, request, out)
		read <- result{n: n, err: err}
	}()
	if request.Call.Calls != nil {
		rows, unwatch := request.Call.Calls(device)
		defer unwatch()
		if rows != nil {
			go relayCalls(session, rows, out)
		}
	}
	var frames, inputs result
	select {
	case frames = <-pumped: // the screen is gone: the input loop's read of stdin ends when the call does
		stop()
		out.close()
		select {
		case inputs = <-read:
		case <-time.After(liveInputWait):
		}
	case inputs = <-read:
		stop()
		frames = <-pumped
	}
	out.close()
	ended := "stdin ended"
	switch {
	case frames.err != nil:
		ended = frames.err.Error()
	case inputs.err != nil && !errors.Is(inputs.err, errLiveClosed):
		ended = inputs.err.Error()
	case ctx.Err() != nil:
		ended = "the caller went"
	}
	ok := frames.err == nil && (inputs.err == nil || errors.Is(inputs.err, errLiveClosed))
	body := &liveReply{OK: ok, Frames: frames.n, Inputs: inputs.n, Ended: ended}
	body.end(&footer{Command: "live", Millis: tenth(float64(time.Since(request.Start)) / float64(time.Millisecond))})
	return Reply{Body: body, Text: fmt.Sprintf("✓ live · frames %d, inputs %d (%s)", frames.n, inputs.n, ended)}, nil
}

// pump sends each presented frame until ctx ends: wait for the display to present past the last frame sent, capture, and send
// when the pixels moved. A capture is one render on demand; nothing holds the display's frames between presents.
func pump(ctx context.Context, obs ports.Observer, out *liveOut) (int, error) {
	var sent int
	var last uint64
	var digest [32]byte
	checked := time.Now()
	first := true
	for ctx.Err() == nil {
		if time.Since(checked) > liveCheck {
			if err := obs.Check(ctx); err != nil {
				return sent, fmt.Errorf("the device's session changed: %w", err)
			}
			checked = time.Now()
		}
		count, known := obs.Activity(ctx)
		if !first && known && count == last {
			if err := obs.AwaitPresent(ctx, last, livePresent); err != nil && ctx.Err() == nil {
				return sent, fmt.Errorf("wait for the display: %w", err)
			}
			continue
		}
		pixels, err := obs.Frame(ctx)
		if err != nil {
			return sent, unlessEnded(ctx, fmt.Errorf("capture a frame: %w", err))
		}
		last, first = count, false
		sum := sha256.Sum256(pixels.RGBA)
		if sum == digest {
			continue
		}
		digest = sum
		body, err := encodeJPEG(&pixels)
		if err != nil {
			return sent, err
		}
		head := &liveRecord{Frame: &count, Type: "image/jpeg", W: pixels.Width, H: pixels.Height, Bytes: len(body)}
		if age, aged := obs.LastChangeAge(ctx); aged {
			at := float64(time.Now().Add(-age).UnixMicro()) / 1000
			head.Presented = &at
		}
		if err := out.write(head, body); err != nil {
			return sent, err
		}
		sent++
	}
	return sent, nil
}

// relayCalls sends each call row as a record until ctx ends or the output fails.
func relayCalls(ctx context.Context, rows <-chan []byte, out *liveOut) {
	n := 0
	for {
		select {
		case <-ctx.Done():
			return
		case row := <-rows:
			n++
			k := n
			if out.write(&liveRecord{Call: &k, Row: row}, nil) != nil {
				return
			}
		}
	}
}

// unlessEnded is err, or nil when the session ended under it: a read cut by the end is not a failure.
func unlessEnded(ctx context.Context, err error) error {
	select {
	case <-ctx.Done():
		return nil
	default:
		return err
	}
}

// encodeJPEG is the frame as a JPEG.
func encodeJPEG(p *ports.Pixels) ([]byte, error) {
	if p.Width <= 0 || p.Height <= 0 || len(p.RGBA) < p.Width*p.Height*4 {
		return nil, errors.New("the frame has no pixels")
	}
	img := &image.RGBA{Pix: p.RGBA, Stride: p.Width * 4, Rect: image.Rect(0, 0, p.Width, p.Height)}
	var buf bytes.Buffer
	if err := jpeg.Encode(&buf, img, &jpeg.Options{Quality: liveQuality}); err != nil {
		return nil, fmt.Errorf("encode a frame: %w", err)
	}
	return buf.Bytes(), nil
}

// liveInput is one stdin line.
type liveInput struct {
	X       *float64       `json:"x"`
	Y       *float64       `json:"y"`
	X1      *float64       `json:"x1"`
	Y1      *float64       `json:"y1"`
	X2      *float64       `json:"x2"`
	Y2      *float64       `json:"y2"`
	HoldMS  *float64       `json:"hold_ms"`
	MS      *float64       `json:"ms"`
	Kind    string         `json:"kind"`
	Fingers [][][3]float64 `json:"fingers"`
}

// paths is the line's fingers, in interface points.
func (in *liveInput) paths() ([][]gesture.Sample, error) {
	need := func(vs ...*float64) bool {
		for _, v := range vs {
			if v == nil {
				return false
			}
		}
		return true
	}
	length := func(v *float64, def, low, high float64) float64 {
		if v == nil {
			return def
		}
		return min(max(*v, low), high)
	}
	switch in.Kind {
	case "tap":
		if !need(in.X, in.Y) {
			return nil, errors.New("tap needs x and y")
		}
		hold := length(in.HoldMS, liveHoldMS, 16, 10000)
		return [][]gesture.Sample{{{TMS: 0, X: *in.X, Y: *in.Y}, {TMS: hold, X: *in.X, Y: *in.Y}}}, nil
	case "swipe":
		if !need(in.X1, in.Y1, in.X2, in.Y2) {
			return nil, errors.New("swipe needs x1, y1, x2 and y2")
		}
		ms := length(in.MS, liveSwipeMS, 16, 10000)
		return [][]gesture.Sample{{{TMS: 0, X: *in.X1, Y: *in.Y1}, {TMS: ms, X: *in.X2, Y: *in.Y2}}}, nil
	case "touch":
		if len(in.Fingers) == 0 || len(in.Fingers) > 5 {
			return nil, errors.New("touch needs 1 to 5 fingers")
		}
		out := make([][]gesture.Sample, len(in.Fingers))
		for i, f := range in.Fingers {
			for _, s := range f {
				out[i] = append(out[i], gesture.Sample{TMS: s[0], X: s[1], Y: s[2]})
			}
		}
		return out, nil
	}
	return nil, errors.New(`kind is tap, swipe or touch`)
}

// inputs reads stdin a line at a time and sends each touch before the next line is read; it returns at the end of stdin.
func (h *Live) inputs(ctx context.Context, request Request, out *liveOut) (int, error) {
	lines := bufio.NewScanner(request.Call.Stdin)
	lines.Buffer(make([]byte, 4096), liveMaxLine)
	n := 0
	for ctx.Err() == nil && lines.Scan() {
		raw := bytes.TrimSpace(lines.Bytes())
		if len(raw) == 0 {
			continue
		}
		n++
		head := &liveRecord{Input: &n}
		var in liveInput
		began := time.Now()
		err := json.Unmarshal(raw, &in)
		if err == nil {
			head.Kind = in.Kind
			err = h.send(ctx, request, &in, n)
		}
		ok := err == nil
		head.OK = &ok
		if err != nil {
			head.Error = err.Error()
		} else {
			ms := tenth(float64(time.Since(began)) / float64(time.Millisecond))
			head.SentMS = &ms
		}
		if werr := out.write(head, nil); werr != nil {
			return n, werr
		}
	}
	if err := lines.Err(); err != nil && ctx.Err() == nil {
		return n, fmt.Errorf("read stdin: %w", err)
	}
	return n, nil
}

// send injects one line's fingers as one plan, journaled under its own request id, and returns when the injector has played it.
// It reads nothing of the screen before or after.
func (h *Live) send(ctx context.Context, request Request, in *liveInput, n int) error {
	paths, err := in.paths()
	if err != nil {
		return err
	}
	ctx, cancel := context.WithTimeout(ctx, liveInputWait)
	defer cancel()
	device, err := h.verbs.target(ctx, request.Call)
	if err != nil {
		return fmt.Errorf("the device takes no input now: %w", err)
	}
	if device.Held != nil || device.Outdated {
		return errors.New("the device's clock is held or its supervisor is too old for a live session")
	}
	geometry := device.Call.Geometry
	steps, _, err := gesture.FitFingers(onDisplay(geometry, paths), gesture.DefaultFrameMS, float64(geometry.Width), float64(geometry.Height))
	if err != nil {
		return asRefusal(err)
	}
	id := model.RequestID(string(request.Call.RequestID) + "/live-" + strconv.Itoa(n))
	scale := max(1, int64(device.Call.Snapshot.TimeScale))
	await := injectorMargin + time.Duration(gesture.Duration(steps)*scale)*time.Millisecond
	backend, digest := device.Send(gesture.Encode(steps), await, []byte(id))
	call := &device.Call
	call.Device, call.RequestID = backend, id
	call.Args = model.TapArgs{Wait: model.WaitImmediate}
	call.Planned = &model.InputPlan{Session: call.Snapshot.Session, AppEpoch: call.Snapshot.AppEpoch,
		Point: model.Point{Space: model.SpaceDisplay}, Gesture: digest, Route: model.RouteControl, Wait: model.WaitImmediate}
	if _, err := h.verbs.runner.Run(ctx, call); err != nil {
		return fmt.Errorf("send the %s: %w", in.Kind, err)
	}
	return nil
}
