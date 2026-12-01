package service

// A tail is what an input call leaves running after its reply: the watch of the screen settling. A verb that returns right after
// delivery (the default for the input verbs; --settle keeps the wait inside the call) hands the rest of its settle to the server
// with Request.Track. The server answers the call at once, runs the tail while the call still holds its device's turn (so the
// next input queues behind it), and keeps what the tail found. The next call on that device that looks at the screen first waits
// for the tail, bounded by the same deadline the settle had, and carries the result as `previous_input`: nobody reads or taps a
// moving screen, and the settle overlaps with the caller's own time between calls.

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"sync"
	"time"

	"frostline/api/wire"
	"frostline/domain/principal"
)

// Tail is what a settle left for the next call on the device.
type Tail struct {
	// Line is the line a human reads in its place.
	Line string
	// JSON is the `previous_input` object a JSON reply carries.
	JSON json.RawMessage
}

// tailKeep is how long an unclaimed tail waits for a call that can carry it.
const tailKeep = 2 * time.Minute

// sender is who an input was sent for: the kernel's uid and the account the call acts for. A call the service account makes for
// a member (api/local Policy.Delegate) keeps the service's uid and carries the member's account, so the uid alone would hand one
// member's input result to another's next call on the same device.
type sender struct {
	account string
	uid     uint32
}

func senderOf(p principal.Principal) sender { return sender{uid: p.UID, account: p.Account} }

type tail struct {
	done   chan struct{}
	cancel context.CancelFunc
	result *Tail
	by     sender
}

type keptTail struct {
	result *Tail
	at     time.Time
	by     sender
}

// tails is the server's table of the settles still running and the results nobody has taken yet, by device.
type tails struct {
	live map[wire.DeviceID]*tail
	kept map[wire.DeviceID]*keptTail
	mu   sync.Mutex
}

func newTails() *tails {
	return &tails{live: map[wire.DeviceID]*tail{}, kept: map[wire.DeviceID]*keptTail{}}
}

// begin registers the tail of a call on device. An older one still running is cancelled: the new input made it moot.
func (t *tails) begin(device wire.DeviceID, by sender, cancel context.CancelFunc) *tail {
	t.mu.Lock()
	defer t.mu.Unlock()
	if old := t.live[device]; old != nil {
		old.cancel()
	}
	delete(t.kept, device)
	fresh := &tail{done: make(chan struct{}), cancel: cancel, by: by}
	t.live[device] = fresh
	return fresh
}

// finish ends a tail and keeps its result for the next call.
func (t *tails) finish(device wire.DeviceID, own *tail, result *Tail) {
	t.mu.Lock()
	defer t.mu.Unlock()
	own.result = result
	close(own.done)
	if t.live[device] != own {
		return
	}
	delete(t.live, device)
	if result != nil {
		t.kept[device] = &keptTail{result: result, at: time.Now(), by: own.by}
	}
}

// await waits for the settle still running on device, until ctx ends. It reports whether the call ran out of time while it waited.
func (t *tails) await(ctx context.Context, device wire.DeviceID) (timedOut bool) {
	t.mu.Lock()
	running := t.live[device]
	t.mu.Unlock()
	if running == nil {
		return false
	}
	select {
	case <-running.done:
		return false
	case <-ctx.Done():
		return true
	}
}

// cancel ends the settle on device, for a call that stops or restarts it: there is no screen to wait for.
func (t *tails) cancel(device wire.DeviceID) {
	t.mu.Lock()
	running := t.live[device]
	delete(t.kept, device)
	t.mu.Unlock()
	if running != nil {
		running.cancel()
	}
}

// take is the result of the last settle on device, once: only to who sent the input (the same uid and the same account it acts
// for), and only while it is fresh.
func (t *tails) take(device wire.DeviceID, by sender) *Tail {
	t.mu.Lock()
	defer t.mu.Unlock()
	held := t.kept[device]
	if held == nil {
		return nil
	}
	if time.Since(held.at) > tailKeep {
		delete(t.kept, device)
		return nil
	}
	if held.by != by {
		return nil
	}
	delete(t.kept, device)
	return held.result
}

// putBack returns a result a call could not carry.
func (t *tails) putBack(device wire.DeviceID, by sender, result *Tail) {
	t.mu.Lock()
	defer t.mu.Unlock()
	if t.live[device] == nil && t.kept[device] == nil {
		t.kept[device] = &keptTail{result: result, at: time.Now(), by: by}
	}
}

// settlesFirst says whether a call of verb waits for a settle still running on its device. Every verb that reads or changes the
// screen or its app does (ocr, motion, frame, appearance, posture, stats, snapshot, data, push-file, flow, record, ... as well as
// the Go verbs), and so does a verb the manifest does not classify. Only a verb whose guard says `"screen": false` (the host's own
// reads, the app and trust stores, the core's internal steps) runs beside a settle. The manifest is the one list: the Python CLI
// reads the same `screen` key to wait for the same settle (the lock a tail holds, adapters/hostfacts settle_hold_linux.go), and a test refuses a verb
// without it.
func settlesFirst(verb *Verb) bool { return verb.Guard.Screen == nil || *verb.Guard.Screen }

// carriesPrevious are the Go verbs whose reply can say what the last input did.
func carriesPrevious(verb string) bool {
	switch verb {
	case "tap", "tap-label", "swipe", "key", "back", "type", "multitouch", "look", "ui-tree", "screenshot", "find", "expect",
		"wait-for", "wait-stable":
		return true
	}
	return false
}

// stopsSettle are the calls after which a settle watch means nothing: the device or its app goes away, starts over or loses its
// data. sub is the verb's action ("restore" of snapshot, "clear" of data); the manifest names a verb by its first word.
func stopsSettle(verb, sub string) bool {
	switch verb {
	case "down", "up", "relaunch":
		return true
	case "snapshot":
		return sub == "restore"
	case "data":
		return sub == "clear"
	}
	return false
}

// carrier writes a call's output with the previous input added to the reply object it prints first.
type carrier struct {
	out      io.Writer
	previous json.RawMessage
	seen     bool
	attached bool
}

func (c *carrier) Write(p []byte) (int, error) {
	if !c.seen {
		c.seen = true
		if spliced, ok := splicePrevious(p, c.previous); ok {
			c.attached = true
			if _, err := c.out.Write(spliced); err != nil {
				return 0, err
			}
			return len(p), nil
		}
	}
	return c.out.Write(p)
}

// splicePrevious adds "previous_input" as the last key of the one JSON object line p holds.
func splicePrevious(p, previous []byte) ([]byte, bool) {
	body := bytes.TrimRight(p, "\n")
	if len(body) < 2 || body[0] != '{' || body[len(body)-1] != '}' || bytes.IndexByte(body, '\n') >= 0 || !json.Valid(body) {
		return nil, false
	}
	return withPrevious(body, previous, p[len(body):]), true
}

// withPrevious is the object with "previous_input" added, then trailer.
func withPrevious(object, previous, trailer []byte) []byte {
	inner := bytes.TrimSpace(object[1 : len(object)-1])
	out := make([]byte, 0, len(object)+len(previous)+len(trailer)+20)
	out = append(out, object[:len(object)-1]...)
	if len(inner) > 0 {
		out = append(out, ',')
	}
	out = append(out, `"previous_input":`...)
	out = append(out, previous...)
	out = append(out, '}')
	return append(out, trailer...)
}

// track registers what a call's handler left to run after its reply and returns what runs it, to be called once the reply has
// been sent. The tail ends by the call's own deadline (a minute when it has none), when the server stops, or when a call that
// stops the device cancels it.
func (s *Server) track(call *Request, run func(ctx context.Context) *Tail, device wire.DeviceID, deadline time.Time) func() {
	if deadline.IsZero() {
		deadline = time.Now().Add(time.Minute)
	}
	ctx, cancel := context.WithDeadline(context.Background(), deadline)
	own := s.tails.begin(device, senderOf(call.Principal), cancel)
	unhold := func() {}
	if s.cfg.SettleHold != nil {
		unhold = s.cfg.SettleHold(string(call.Device), deadline) // the device named (none: the solo folder Python reads), not the tails key (-UID)
	}
	return func() {
		defer cancel()
		defer unhold()
		// The sender may be gone when the tail runs and its credentials cannot be read again; the input it sent was authorized
		// before it went, and what the tail does is read the screen. The session is still checked on every sample.
		call.Commit = func() error { return nil }
		go func() {
			select {
			case <-s.stopped:
				cancel()
			case <-ctx.Done():
			}
		}()
		var result *Tail
		func() {
			defer func() {
				if r := recover(); r != nil {
					s.cfg.Log.Error("settle tail panicked", "device", device, "panic", r)
					result = nil
				}
			}()
			result = run(ctx)
		}()
		if ctx.Err() != nil {
			result = nil // cancelled or out of time: what it found is not the end state
		}
		s.tails.finish(device, own, result)
	}
}

// previousFor makes the call wait for the settle still running on its device, and takes the last result for a reply that can
// carry it. The returned carrier is nil when there is nothing to carry. ranOut is true when the call's own time ended while it
// waited: nothing was sent, and the caller says so.
func (s *Server) previousFor(ctx context.Context, call *Request, verb *Verb, device wire.DeviceID, class Share) (held *carrier, ranOut bool) {
	if class == Reset || class == Store || !settlesFirst(verb) {
		return nil, false
	}
	if s.tails.await(ctx, device) {
		return nil, true
	}
	if verb.Impl != ImplGo || !carriesPrevious(verb.Name) {
		return nil, false
	}
	prev := s.tails.take(device, senderOf(call.Principal))
	if prev == nil {
		return nil, false
	}
	call.Previous = prev
	if call.Reply == wire.ReplyText && call.Output == wire.OutputHuman {
		if prev.Line != "" {
			_, _ = io.WriteString(call.Stdout, prev.Line+"\n")
		}
		return &carrier{attached: true}, false
	}
	if call.Reply == wire.ReplyText {
		held = &carrier{out: call.Stdout, previous: prev.JSON}
		call.Stdout = held
		return held, false
	}
	return &carrier{previous: prev.JSON}, false
}

// carryPrevious finishes what previousFor began: a typed reply gets the key, and a result no reply could carry is kept for the
// next call.
func (s *Server) carryPrevious(held *carrier, call *Request, out *Reply, device wire.DeviceID) {
	if held == nil {
		return
	}
	if !held.attached && call.Reply == wire.ReplyTyped && len(out.Result) > 2 && out.Result[0] == '{' && json.Valid(out.Result) {
		out.Result = withPrevious(out.Result, held.previous, []byte{})
		held.attached = true
	}
	if !held.attached {
		s.tails.putBack(device, senderOf(call.Principal), call.Previous)
	}
}
