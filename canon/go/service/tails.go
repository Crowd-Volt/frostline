package service

// A tail is what an input call leaves running after its reply: the watch of the screen settling. An input verb answers at the
// input's first effect (--settle keeps the whole wait inside the call) and hands the rest of its settle to the server with
// Request.Track. The server answers the call at once and runs the tail while the call still holds its device's turn
// (so the next input queues behind it); the device's actor (actor.go, domain/device) keeps what the tail found. The next call
// on that device that looks at the screen first waits for the tail, bounded by the same deadline the settle had, and carries
// the result as `previous_input`: nobody reads or taps a moving screen, and the settle overlaps with the caller's own time
// between calls.

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"time"

	"frostline/api/wire"
	"frostline/domain/device"
	"frostline/domain/locator"
	"frostline/domain/principal"
	"frostline/schema"
)

// sender is who an input was sent for: the kernel's uid and the account the call acts for. A call the service account makes for
// a member (api/local Policy.Delegate) keeps the service's uid and carries the member's account, so the uid alone would hand one
// member's input result to another's next call on the same device.
func senderOf(p principal.Principal) device.Sender {
	return device.Sender{UID: p.UID, Account: p.Account}
}

// settlesFirst says whether a call of verb waits for a settle still running on its device. Every verb that reads or changes the
// screen or its app does (_ocr, motion, frame, appearance, posture, snapshot, data, push-file, flow, record, ... as well as
// the Go verbs), and so does a verb the manifest does not classify. Only a verb whose guard says `"screen": false` (the host's own
// reads, the app and trust stores, the core's internal steps) runs beside a settle. The manifest is the one list: the Python CLI
// reads the same `screen` key to wait for the same settle (the lock a tail holds, adapters/hostfacts settle_hold_linux.go), and a test refuses a verb
// without it.
func settlesFirst(verb *Verb) bool { return verb.Guard.Screen == nil || *verb.Guard.Screen }

// readsNow says the call reads the screen as it is now (`look --now`): it waits for no settle and no earlier input, and leaves
// what the last settle found for the device's next call. A frame read while the screen moves is what a live view wants.
func readsNow(args Args) bool {
	look, ok := TypedArguments(args).(*schema.LookArgs)
	return ok && look != nil && look.Now != nil && *look.Now
}

// overtakes says the call is a tap by label judged by --expect-visible or --expect-gone: it waits for its own target to be still
// (the label tap's still wait) and answers when its conditions hold, so it ends its sender's running settle rather than wait
// for the rest of the screen (device.Call.Overtakes). --expect-change judges the pixels, which the settle it would end still moves.
func overtakes(args Args) bool {
	tap, ok := TypedArguments(args).(*schema.TapArgs)
	if !ok || tap == nil || tap.X == nil || tap.X.Text == nil || locator.IsReference(*tap.X.Text) || tap.Y != nil {
		return false
	}
	return len(tap.ExpectVisible)+len(tap.ExpectGone) != 0 && (tap.ExpectChange == nil || !*tap.ExpectChange)
}

// carriesPrevious are the Go verbs whose reply can say what the last input did.
func carriesPrevious(verb string) bool { return schema.Declared(verb).CarriesPrevious }

// stopsSettle are the calls after which a settle watch means nothing: the device or its app goes away, starts over or loses its
// data. They are the device's lifecycle calls: the inputs and screen reads that arrive after one wait for it (domain/device).
// `state restore` and `state clear` are verbs of their own (the path is the verb).
func stopsSettle(verb, _ string) bool { return schema.Declared(verb).StopsSettle }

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
// stops the device makes the device's actor end it.
func (s *Server) track(place *turn, call *Request, run func(ctx context.Context) *Tail, deadline time.Time) func() {
	if deadline.IsZero() {
		deadline = time.Now().Add(time.Minute)
	}
	ctx, cancel := context.WithDeadline(context.Background(), deadline)
	place.tailBegan(cancel)
	unhold := func() {}
	if s.cfg.SettleHold != nil {
		unhold = s.cfg.SettleHold(string(call.Device), deadline) // the device named (none: the solo folder Python reads), not the actor's key (-UID)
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
					s.cfg.Log.Error("settle tail panicked", "device", call.Device, "panic", r)
					result = nil
				}
			}()
			result = run(ctx)
		}()
		if ctx.Err() != nil {
			result = nil // cancelled or out of time: what it found is not the end state
		}
		place.tailEnded(result)
	}
}

// carry prepares the call's reply to carry what the device's last input left (prev, taken for it by the actor), and returns the
// carrier, nil when there is nothing to carry.
func carry(call *Request, prev *Tail) *carrier {
	if prev == nil {
		return nil
	}
	call.Previous = prev
	if call.Reply == wire.ReplyText && call.Output == wire.OutputHuman {
		if prev.Line != "" {
			_, _ = io.WriteString(call.Stdout, prev.Line+"\n")
		}
		return &carrier{attached: true}
	}
	if call.Reply == wire.ReplyText {
		held := &carrier{out: call.Stdout, previous: prev.JSON}
		call.Stdout = held
		return held
	}
	return &carrier{previous: prev.JSON}
}

// carryPrevious finishes what carry began: a typed reply gets the key, and a result no reply could carry goes back to the device
// for the next call.
func (s *Server) carryPrevious(held *carrier, call *Request, out *Reply, place *turn) {
	if held == nil || place == nil {
		return
	}
	if !held.attached && call.Reply == wire.ReplyTyped && len(out.Result) > 2 && out.Result[0] == '{' && json.Valid(out.Result) {
		out.Result = withPrevious(out.Result, held.previous, []byte{})
		held.attached = true
	}
	if !held.attached {
		place.putBack(senderOf(call.Principal), call.Previous)
	}
}
