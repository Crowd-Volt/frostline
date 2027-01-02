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
	"slices"
	"strconv"
	"sync"
	"time"
	"unicode/utf8"

	"frostline/domain/gesture"
	"frostline/domain/model"
	"frostline/domain/nextstep"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// Live serves `live`: a held session for a viewer. stdout carries every frame the display presents, as it presents it, and
// stdin carries a person's input, each line sent at once and in order. Nothing waits for a settle: a frame is the screen as it is, a touch is not checked
// against the screen before or after, and the device's other calls run beside the session.
//
// stdout is records. A record is one JSON line; a line with "bytes": N is followed by exactly N bytes:
//
//	{"live":1,"w":402,"h":874,"device":"a","inputs":["tap",...],"times":200}   first: the kinds stdin takes, a key's most times. Again, with
//	                                                                        the other size, when a phone that folds lights its other screen
//	{"frame":SEQ,"presented_unix_ms":T,"w":402,"h":874,"orientation":1,"type":"image/jpeg","bytes":N}   then N bytes of JPEG
//	{"input":K,"kind":"tap","ok":true,"sent_ms":12.3}                       one per stdin line, when it was sent (or why not)
//	{"call":C,"row":{"t":T,"argv":[...],"result":{...}}}                    each call made on the device by anyone else
//	{"screen":"home"|"locked"|"stalled"|"shown"[,"error":"..."]}            the screen stopped or started flowing
//
// SEQ is the display's presentation count (the `look --now` frame seq): a frame is sent when it moves, and a frame whose
// pixels equal the last one sent is skipped. Its picture is the panel's; orientation is how the app stands on it (UIInterfaceOrientation,
// 1 to 4; absent when not known). presented_unix_ms is when the screen last changed, on the host's clock (absent when
// it cannot be told). A screen record says why frames stop and that they flow again: "home" (`device home` sent the app to the
// background), "locked" (`device lock`) or "stalled" (the display did not draw a frame in time; its "error" is a fixed sentence
// saying which way) say the last frame sent stays the screen until a "shown" record, which comes just before the next frame.
// None of them ends the session: the display host draws no frame for an app out of sight, and the session waits for it to
// come back.
//
// stdin is one JSON object a line: {"kind":"tap","x":X,"y":Y[,"hold_ms":40]},
// {"kind":"swipe","x1":..,"y1":..,"x2":..,"y2":..[,"ms":300]} or {"kind":"touch","fingers":[[[t_ms,x,y],...],...]}, in interface
// points, or with "glass":true in the points of the frames, which show the panel whichever way the app stands on it; {"kind":"type","text":"..."} (1 to 200 characters a US keyboard has, playing at most 20 s at the device's time scale) or
// {"kind":"key","name":"return"[,"times":1]}, as keys to whatever has the focus, both with "person":true when somebody's hand
// presses them. "times" presses the key that often in one line (1 to 200): each line is a plan of its own and waits for the one
// before it, so a held backspace goes as one line with what has piled up meanwhile. A line may name "owner": the hold id it was
// sent under (`device hold --owner`). Each line is checked as it is sent, not as it is read: it goes only while its owner holds
// the device (a line with no owner: while nobody does), and only to the device session the live session began on; else its record
// says ok false and nothing was sent. A give-back or a take answers once the line being sent has landed. The session ends when
// stdin ends, the caller goes, or the device's session does: a relaunch that restarts the services ends it at once, whether or not
// stdin is still open, and "ended" says so.
//
// A person's keys are corrected as in the hand ("teh" is "the", a sentence begins with a capital). Without "person" they are a
// script's: no word is corrected; a curly quote, a dash for "--", ". " for two spaces and a text shortcut the field still makes. `frostline type`
// looks at the field afterwards and answers for the text.
//
// Typed text may be a password. It is in no record, error or log: its plan is journaled under a random key and removed from the
// guest's folder once played, as `type --secret` does. It is not read back: the viewer shows the field.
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
	// liveReason bounds how long the reply waits for the host's record to say why the screen went away, asked every
	// liveReasonPoll.
	liveReason     = 3 * time.Second
	liveReasonPoll = 50 * time.Millisecond
	liveHoldMS     = 40
	liveSwipeMS    = 300
	liveMaxText    = 200
	liveMaxTimes   = 200
	// liveRepeatGapMS is the pause between the presses of one line's key
	liveRepeatGapMS = 20
	// livePlayMax bounds how long one line plays, at the device's time scale: a take or give-back waits for the line being
	// sent (service.LandMax), so it must end well inside that wait. 200 characters play for about 8 s at
	// scale 1; a slowed device takes shorter lines.
	livePlayMax = 20 * time.Second
)

var errLiveClosed = errors.New("the live session ended")

// errNotDriving answers a line whose owner does not hold the device now: it was sent before a give-back, a revoke or the next
// person's take, and lands nowhere.
var errNotDriving = errors.New("the controls were given back or taken: not sent")

// errSessionMoved answers a line sent after the device's session changed: a reused name is another device.
var errSessionMoved = errors.New("the device's session changed since the live session began: not sent")

// liveForgetWait bounds the removal of a typed plan's files, which runs even when the line's call was cancelled.
const liveForgetWait = 5 * time.Second

// liveRecord is one record header.
type liveRecord struct { //nolint:govet // wire key order
	Live      *int            `json:"live,omitempty"`
	Frame     *uint64         `json:"frame,omitempty"`
	Presented *float64        `json:"presented_unix_ms,omitempty"`
	Media     *float64        `json:"media,omitempty"` // when the frame was rendered, on FLS1's media clock
	Input     *int            `json:"input,omitempty"`
	Call      *int            `json:"call,omitempty"`
	Screen    string          `json:"screen,omitempty"`
	Row       json.RawMessage `json:"row,omitempty"`
	Kind      string          `json:"kind,omitempty"`
	OK        *bool           `json:"ok,omitempty"`
	SentMS    *float64        `json:"sent_ms,omitempty"`
	Error     string          `json:"error,omitempty"`
	Device    string          `json:"device,omitempty"`
	Inputs    []string        `json:"inputs,omitempty"`
	Times     int             `json:"times,omitempty"` // a core without it presses a key once a line, whatever the line says
	Type      string          `json:"type,omitempty"`
	W         int             `json:"w,omitempty"`
	H         int             `json:"h,omitempty"`
	// Orientation is how the app stands on the panel a frame shows
	Orientation model.Orientation `json:"orientation,omitempty"`
	Bytes       int               `json:"bytes,omitempty"`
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

// liveLines counts the lines taken from stdin; its lock is held while one is sent.
type liveLines struct {
	mu sync.Mutex
	n  int
}

// landed gives the count once no line is being sent. The read of stdin cannot be cut short: it may stay until the call has
// answered, and a line it still gets is not sent.
func (l *liveLines) landed() <-chan int {
	done := make(chan int, 1)
	go func() {
		l.mu.Lock()
		defer l.mu.Unlock()
		done <- l.n
	}()
	return done
}

// deviceWent is what the reply says when err is the device's own end, a relaunch or a `down`; "" for any other failed read.
func deviceWent(err error) string {
	var read *ports.ReadError
	if !errors.As(err, &read) || read == nil {
		return ""
	}
	switch read.Kind { //nolint:exhaustive // the ends a viewer can act on
	case ports.ReadRelaunching:
		return "the device is relaunching: run live again once it is ready"
	case ports.ReadRelaunchLeft:
		return "the device relaunch was abandoned and nothing finishes it: relaunch the device, then run live again"
	case ports.ReadNoSession:
		return "the device has ended: start it with frostline up"
	default:
		return ""
	}
}

// endWhy is what the reply says about a screen that went away. A failed read has only the resident's words ("unavailable"), so
// the host's record is asked. It can be a moment behind: a device that ends closes its control server first and says so after
// (MEASURED on a `down`). So it is asked again while nothing answers there and the record still calls the device ready, for
// liveReason at most. A device that answers, or another session under the same name, leaves the read's own error.
func endWhy(ctx context.Context, obs ports.Observer, err error) string {
	for limit := time.Now().Add(liveReason); ; hold(ctx, liveReasonPoll) {
		if why := deviceWent(err); why != "" {
			return why
		}
		said := obs.Check(ctx)
		if why := deviceWent(said); why != "" {
			return why
		}
		var read *ports.ReadError
		if said == nil || errors.As(said, &read) && read != nil && read.Kind == ports.ReadStale || ctx.Err() != nil || time.Now().After(limit) {
			return err.Error()
		}
	}
}

// Handle runs the session until stdin ends, the caller goes or the device's session changes.
func (h *Live) Handle(ctx context.Context, request Request) (Reply, error) {
	if _, ok := service.TypedArguments(request.Call.Args).(*schema.LiveArgs); !ok {
		return Reply{}, refusal(nextstep.Help("live"), "live takes no arguments")
	}
	if request.Call.Stdin == nil || request.Call.Stdout == nil {
		return Reply{}, refusal(nextstep.Help("live"), "live needs the caller's stdin and stdout")
	}
	device := model.DeviceID(request.Call.Device)
	obs, err := h.verbs.screens(ctx, device)
	if err != nil {
		return Reply{}, fmt.Errorf("open the screen: %w", err)
	}
	geometry := obs.Geometry()
	out := &liveOut{w: request.Call.Stdout}
	if err := out.write(liveScreenOf(device, geometry), nil); err != nil {
		return Reply{}, err
	}
	session, stop := context.WithCancel(ctx)
	defer stop()
	type result struct {
		obs ports.Observer
		err error
		n   int
	}
	pumped, read := make(chan result, 1), make(chan result, 1)
	go func() {
		last, n, err := h.pumpScreens(session, device, obs, out)
		pumped <- result{n: n, err: err, obs: last}
	}()
	lines := &liveLines{}
	go func() {
		n, err := h.inputs(session, request, out, lines)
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
	case frames = <-pumped: // the screen is gone: only a line that is being sent is waited for, never the viewer's next one
		stop()
		out.close()
		select {
		case inputs = <-read:
		case inputs.n = <-lines.landed():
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
		ended = endWhy(ctx, frames.obs, frames.err)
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

// liveScreenOf is the record that says how large the screen is, in points: what the viewer's touches are in.
func liveScreenOf(device model.DeviceID, geometry model.Geometry) *liveRecord {
	one := 1
	return &liveRecord{Live: &one, Device: string(device), W: int(geometry.Width), H: int(geometry.Height), Inputs: liveKinds(), Times: liveMaxTimes}
}

// pumpScreens pumps obs, and after it, when a phone that folds lit its other screen, that one: a screen is read by an observer of its own
// size, and folding ends it. The viewer hears of the size before the first frame of it. Any other end is the session's; the observer it
// ended with is returned with it.
func (h *Live) pumpScreens(ctx context.Context, device model.DeviceID, obs ports.Observer, out *liveOut) (ports.Observer, int, error) {
	sent := 0
	for {
		n, err := pump(ctx, obs, out)
		sent += n
		if err == nil || ctx.Err() != nil {
			return obs, sent, err
		}
		next, openErr := h.verbs.screens(ctx, device)
		if openErr != nil || next.Geometry() == obs.Geometry() {
			return obs, sent, err
		}
		obs = next
		if err := out.write(liveScreenOf(device, obs.Geometry()), nil); err != nil {
			return obs, sent, err
		}
	}
}

// pump sends each presented frame until ctx ends: wait for the display to present past the last frame sent, capture, and send
// when the pixels moved. A capture is one render on demand; nothing holds the display's frames between presents. An app that
// `device home` or `device lock` holds out of sight has no frame to capture (the display host serves no request for it), and a
// capture the display did not answer in time has none either: the pump says so once with a screen record, holds the last frame,
// and captures again when the display presents (or within livePresent). It ends when ctx does, the device's session changes, or
// a read fails any other way.
func pump(ctx context.Context, obs ports.Observer, out *liveOut) (int, error) {
	var sent int
	var last uint64
	var digest [32]byte
	var stood model.Orientation
	checked := time.Now()
	owed := true // a capture is due whatever the count says: the first frame, and the next one after a hold or a stall
	told := ports.SceneShown
	tell := func(screen ports.SceneHold, why string) error {
		if screen == told {
			return nil
		}
		told = screen
		return out.write(&liveRecord{Screen: screenWord(screen), Error: why}, nil)
	}
	for ctx.Err() == nil {
		if time.Since(checked) > liveCheck {
			if err := obs.Check(ctx); err != nil {
				return sent, fmt.Errorf("the device's session changed: %w", err)
			}
			checked = time.Now()
		}
		count, known := obs.Activity(ctx)
		if !owed && known && count == last {
			if err := obs.AwaitPresent(ctx, last, livePresent); err != nil && ctx.Err() == nil {
				return sent, fmt.Errorf("wait for the display: %w", err)
			}
			continue
		}
		pixels, hold, why, err := look(ctx, obs)
		if err != nil || ctx.Err() != nil {
			return sent, err
		}
		if hold != ports.SceneShown {
			if werr := tell(hold, why); werr != nil {
				return sent, werr
			}
			last, owed = count, true
			if werr := obs.AwaitPresent(ctx, count, livePresent); werr != nil && ctx.Err() == nil {
				return sent, fmt.Errorf("wait for the display: %w", werr)
			}
			continue
		}
		last, owed = count, false
		sum := sha256.Sum256(pixels.RGBA)
		if sum == digest && pixels.Orientation == stood && told == ports.SceneShown {
			continue
		}
		digest, stood = sum, pixels.Orientation
		body, err := encodeJPEG(&pixels)
		if err != nil {
			return sent, err
		}
		if werr := tell(ports.SceneShown, ""); werr != nil {
			return sent, werr
		}
		head := &liveRecord{Frame: &count, Type: "image/jpeg", W: pixels.Width, H: pixels.Height, Orientation: pixels.Orientation, Bytes: len(body)}
		if pixels.Media > 0 { // the page draws its scene at this picture's moment wherever the picture shows through
			media := pixels.Media
			head.Media = &media
		}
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

// look is the screen now: its pixels, or what keeps them from the pump: a hold (`device home`, `device lock`), or liveStalled
// with why when the display did not answer the capture while the app was shown. err is a failed read that ends the session (nil
// when the session's own end cut the capture off).
func look(ctx context.Context, obs ports.Observer) (ports.Pixels, ports.SceneHold, string, error) {
	if hold := obs.Scene(ctx); hold != ports.SceneShown {
		return ports.Pixels{}, hold, "", nil
	}
	pixels, err := obs.Frame(ctx)
	if err == nil {
		return pixels, ports.SceneShown, "", nil
	}
	if ctx.Err() != nil || !captureUnanswered(err) {
		return ports.Pixels{}, ports.SceneShown, "", unlessEnded(ctx, fmt.Errorf("capture a frame: %w", err))
	}
	if hold := obs.Scene(ctx); hold != ports.SceneShown { // sent out of sight while the request was out: why it went unanswered
		return ports.Pixels{}, hold, "", nil
	}
	return ports.Pixels{}, liveStalled, stallWhy(err), nil
}

// stallWhy is a stall record's error: a fixed sentence from the read's kind and state, never the read's own text, which
// carries the resident's message (guest-side, up to the control reply's size) or a socket's path.
func stallWhy(err error) string {
	var read *ports.ReadError
	if errors.As(err, &read) && read != nil && read.Kind == ports.ReadStalled {
		switch read.State {
		case "no-pickup", "queued", "blocked", "walking":
			return "the display did not answer the frame request (" + read.State + ")"
		}
		return "the display did not answer the frame request"
	}
	return "the display did not draw a frame in time"
}

// liveStalled is the pump's own hold: the display did not answer a capture in time while the app was shown.
const liveStalled ports.SceneHold = -1

// screenWord is a hold's word in a screen record.
func screenWord(hold ports.SceneHold) string {
	switch hold {
	case ports.SceneHome:
		return "home"
	case ports.SceneLocked:
		return "locked"
	case liveStalled:
		return "stalled"
	case ports.SceneShown:
	}
	return "shown"
}

// captureUnanswered says a capture failed only because the display did not answer it in time: the device is still up.
func captureUnanswered(err error) bool {
	var read *ports.ReadError
	if !errors.As(err, &read) || read == nil {
		return false
	}
	return read.Kind == ports.ReadTimedOut || read.Kind == ports.ReadStalled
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
	Times   *int           `json:"times"`
	Person  *bool          `json:"person"`
	Glass   *bool          `json:"glass"`
	Kind    string         `json:"kind"`
	Text    string         `json:"text"`
	Name    string         `json:"name"`
	Owner   string         `json:"owner"`
	Fingers [][][3]float64 `json:"fingers"`
}

// liveKinds are the input kinds stdin takes.
func liveKinds() []string { return []string{"tap", "swipe", "touch", "type", "key"} }

// keys is the line's key steps; ok is false for a touch. An error never repeats the text.
func (in *liveInput) keys() (steps []gesture.Step, ok bool, err error) {
	times, whose := 1, slices.Clone[[]gesture.Step]
	if in.Person != nil && *in.Person {
		whose = gesture.ByPerson
	}
	if in.Times != nil {
		if times = *in.Times; in.Kind != "key" || times < 1 || times > liveMaxTimes {
			return nil, true, fmt.Errorf("times is for a key, 1 to %d", liveMaxTimes)
		}
	}
	switch in.Kind {
	case "type":
		if n := utf8.RuneCountInString(in.Text); n < 1 || n > liveMaxText {
			return nil, true, fmt.Errorf("type needs 1 to %d characters", liveMaxText)
		}
		keys, _, typable := gesture.TextKeys(in.Text)
		if !typable {
			return nil, true, errors.New("the text has a character with no key on a US keyboard")
		}
		return whose(gesture.PlanText(keys, gesture.DefaultGapMS)), true, nil
	case "key":
		key, err := gesture.KeyNamed(in.Name)
		if err != nil {
			return nil, true, asRefusal(err)
		}
		gap := int64(gesture.DefaultGapMS)
		if times > 1 {
			gap = liveRepeatGapMS
		}
		return whose(gesture.Taps(slices.Repeat([]uint32{key.Usage}, times), 0, gap)), true, nil
	}
	return nil, false, nil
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
				if !(s[0] >= 0 && s[0] <= float64(livePlayMax.Milliseconds())) { // planned in frames before it is fitted (N1)
					return nil, fmt.Errorf("a touch's times are 0 to %d ms", livePlayMax.Milliseconds())
				}
				out[i] = append(out[i], gesture.Sample{TMS: s[0], X: s[1], Y: s[2]})
			}
		}
		return out, nil
	}
	return nil, errors.New(`kind is tap, swipe, touch, type or key`)
}

// onPanel is the line's fingers in the panel's points, which the injector takes.
func (in *liveInput) onPanel(display model.Geometry, paths [][]gesture.Sample) [][]gesture.Sample {
	if in.Glass != nil && *in.Glass {
		return paths
	}
	return onDisplay(display, paths)
}

// inputs reads stdin a line at a time and sends each input before the next line is read; it returns at the end of stdin.
func (h *Live) inputs(ctx context.Context, request Request, out *liveOut, taken *liveLines) (int, error) {
	lines := bufio.NewScanner(request.Call.Stdin)
	lines.Buffer(make([]byte, 4096), liveMaxLine)
	var pin model.SessionKey // the device session the live session began on: every line goes to it or nowhere
	if h.verbs.target != nil {
		if device, err := h.verbs.target(ctx, request.Call); err == nil {
			pin = device.Call.Snapshot.Session
		}
	}
	for ctx.Err() == nil && lines.Scan() {
		raw := bytes.TrimSpace(lines.Bytes())
		if len(raw) == 0 {
			continue
		}
		if err := h.line(ctx, request, raw, out, taken, &pin); err != nil {
			return taken.n, err
		}
	}
	if err := lines.Err(); err != nil && ctx.Err() == nil {
		return taken.n, fmt.Errorf("read stdin: %w", err)
	}
	return taken.n, nil
}

// line sends one line and answers it with its record; it holds taken's lock until the line has landed.
func (h *Live) line(ctx context.Context, request Request, raw []byte, out *liveOut, taken *liveLines, pin *model.SessionKey) error {
	taken.mu.Lock()
	defer taken.mu.Unlock()
	if ctx.Err() != nil {
		return errLiveClosed // read after the screen went away
	}
	taken.n++
	n := taken.n
	head := &liveRecord{Input: &n}
	var in liveInput
	began := time.Now()
	err := json.Unmarshal(raw, &in)
	if err == nil {
		head.Kind = in.Kind
		err = h.send(ctx, request, &in, n, pin)
	}
	ok := err == nil
	head.OK = &ok
	if err != nil {
		head.Error = err.Error()
	} else {
		ms := tenth(float64(time.Since(began)) / float64(time.Millisecond))
		head.SentMS = &ms
	}
	return out.write(head, nil)
}

// send injects one line's fingers or keys as one plan, journaled under its own request id, and returns when the injector has
// played it. It reads nothing of the screen before or after. It sends only while the line's owner holds the device, and only to
// the session pin names (the first line's when the start could not read it).
func (h *Live) send(ctx context.Context, request Request, in *liveInput, n int, pin *model.SessionKey) error {
	steps, typed, err := in.keys()
	if err != nil {
		return err
	}
	var paths [][]gesture.Sample
	if !typed {
		if paths, err = in.paths(); err != nil {
			return err
		}
	}
	end, ok := drives(request.Call.People, string(request.Call.Device), in.Owner)
	if !ok {
		return errNotDriving
	}
	defer end()
	opened, cancel := context.WithTimeout(ctx, liveInputWait)
	defer cancel()
	device, err := h.verbs.target(opened, request.Call)
	if err != nil {
		return fmt.Errorf("the device takes no input now: %w", err)
	}
	if session := device.Call.Snapshot.Session; *pin == (model.SessionKey{}) {
		*pin = session
	} else if session != *pin {
		return errSessionMoved
	}
	if device.Held != nil || device.Outdated {
		return errors.New("the device's clock is held or its supervisor is too old for a live session")
	}
	geometry := device.Call.Geometry
	if !typed {
		steps, _, err = gesture.FitSamples(in.onPanel(geometry, paths), float64(geometry.Width), float64(geometry.Height))
		if err != nil {
			return asRefusal(err)
		}
		steps = gesture.Rested(steps)
	}
	id := model.RequestID(string(request.Call.RequestID) + "/live-" + strconv.Itoa(n))
	scale := max(1, int64(device.Call.Snapshot.TimeScale))
	ms := gesture.Duration(steps)
	if ms > livePlayMax.Milliseconds()/scale { // compared before multiplying: no line's length can overflow it
		return fmt.Errorf("the %s would take longer than %s at this device's time scale (%d): send less of it at once",
			in.Kind, livePlayMax, scale)
	}
	await := injectorMargin + time.Duration(ms*scale)*time.Millisecond
	salt := []byte(id)
	if typed {
		salt = newSalt() // the request id is in the journal beside the digest: text salted by it could be guessed
	}
	backend, digest := device.Send(gesture.Encode(steps), await, salt)
	call := &device.Call
	call.Device, call.RequestID = backend, id
	call.Args = model.TapArgs{Wait: model.WaitImmediate}
	call.Planned = &model.InputPlan{Session: call.Snapshot.Session, AppEpoch: call.Snapshot.AppEpoch,
		Point: model.Point{Space: model.SpaceDisplay}, Gesture: digest, Route: model.RouteControl, Wait: model.WaitImmediate}
	played, cancelPlay := context.WithTimeout(ctx, liveInputWait+await) // a long line on a slow device still has its time (F3)
	defer cancelPlay()
	result, err := h.verbs.runner.Run(played, call)
	var plan model.PlanID
	if typed && err == nil && result.Receipt != nil {
		info, _ := model.ReceiptOf(result.Receipt)
		plan = info.InjectorPlan
	}
	if !typed || plan != 0 {
		end() // played: a take or give-back waits no longer, and the plan's own files go after
	}
	if typed {
		// a sweep of every plan (its number not known) stays in flight: it never takes the next person's
		h.forget(ctx, model.DeviceID(request.Call.Device), plan)
	}
	if err != nil {
		return fmt.Errorf("send the %s: %w", in.Kind, err)
	}
	return nil
}

// forget removes a typed plan's files from the guest's folder, whatever became of it. A plan whose number is not known (0: its
// send failed) takes every plan's files with it, as `type --secret` does: text left behind is worse than another input lost then.
// It runs when the line's call was cancelled or timed out too: the typist is opened apart from the call's end.
func (h *Live) forget(ctx context.Context, device model.DeviceID, plan model.PlanID) {
	if h.verbs.typing.Open == nil {
		return
	}
	ctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), liveForgetWait)
	defer cancel()
	typist, err := h.verbs.typing.Open(ctx, device)
	if err != nil {
		return
	}
	defer typist.Close()
	typist.ForgetPlan(ctx, plan)
}

// drives marks a line of owner's in flight while owner holds device (Holds.Drive). A call the server did not make has no book:
// only a line with no owner goes then.
func drives(people *service.Holds, device, owner string) (end func(), ok bool) {
	if people == nil {
		return func() {}, owner == ""
	}
	return people.Drive(device, owner)
}
