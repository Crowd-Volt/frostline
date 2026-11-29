package inputverbs

// The type reply's keys depend on the path the text took, so it is an ordered object, written in the Python reply's order:
// the path's own keys, then what every input reply adds (effect, settle, expect, cmd, ms, time).

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"time"

	"frostline/api/wire"
	"frostline/domain/model"
	"frostline/ports"
	"frostline/service"
)

type member struct { //nolint:govet // read order
	key   string
	value any
}

// fields is an ordered JSON object. Setting a key again keeps its place.
type fields struct { //nolint:govet // read order
	watched *service.Watched
	list    []member
	closing footer
}

func newFields() *fields { return &fields{} }

func (f *fields) set(key string, value any) {
	for i := range f.list {
		if f.list[i].key == key {
			f.list[i].value = value
			return
		}
	}
	f.list = append(f.list, member{key, value})
}

func (f *fields) lookup(key string) (any, bool) {
	for i := range f.list {
		if f.list[i].key == key {
			return f.list[i].value, true
		}
	}
	return nil, false
}

func (f *fields) get(key string) any {
	value, _ := f.lookup(key)
	return value
}

// ok is the reply's ok; a path that did not set it did not fail.
func (f *fields) ok() bool {
	value, set := f.get("ok").(bool)
	return !set || value
}

// unknownSecure reports whether the path could not say whether the field is secure.
func (f *fields) unknownSecure() bool {
	value, set := f.lookup("field_secure")
	return !set || value == nil || value == "unknown"
}

func (f *fields) end(closing *footer) { f.closing = *closing }

func (f *fields) foot() *footer { return &f.closing }

// MarshalJSON writes the members in order, then the settle's and the footer's.
func (f *fields) MarshalJSON() ([]byte, error) {
	var out bytes.Buffer
	out.WriteByte('{')
	splice := func(raw []byte) {
		inner := bytes.TrimSpace(raw)
		if len(inner) <= 2 {
			return
		}
		if out.Len() > 1 {
			out.WriteByte(',')
		}
		out.Write(inner[1 : len(inner)-1])
	}
	for _, m := range f.list {
		raw, err := plainJSON(map[string]any{m.key: m.value})
		if err != nil {
			return nil, err
		}
		splice(raw)
	}
	if f.watched != nil {
		raw, err := plainJSON(f.watched)
		if err != nil {
			return nil, err
		}
		splice(raw)
	}
	if f.closing.Command != "" {
		raw, err := plainJSON(f.closing)
		if err != nil {
			return nil, err
		}
		splice(raw)
	}
	out.WriteByte('}')
	return out.Bytes(), nil
}

// plainJSON keeps <, > and & as they are, as Python writes them ("<secure: 4 chars>").
func plainJSON(value any) ([]byte, error) {
	var out bytes.Buffer
	encoder := json.NewEncoder(&out)
	encoder.SetEscapeHTML(false)
	if err := encoder.Encode(value); err != nil {
		return nil, fmt.Errorf("encode the reply: %w", err)
	}
	return bytes.TrimRight(out.Bytes(), "\n"), nil
}

const effectApplied = wire.EffectApplied

// unreadType is a read that did not answer while typing, in the CLI's words.
func unreadType(err error) *typeFailure {
	out := &typeFailure{kind: "device-failed", exit: 20, next: "frostline status   (is the app still up?), then repeat",
		message: err.Error()}
	var read *ports.ReadError
	if errors.As(err, &read) {
		switch read.Kind {
		case ports.ReadNoSession:
			out.kind, out.exit, out.next = "no-session", 3, "frostline up APP"
			out.message = "no app is running"
		case ports.ReadStale:
			out.kind, out.exit, out.next = "stale-session", exitFailed, nextLook
			out.message = "the session changed while type ran"
		case ports.ReadStalled, ports.ReadTimedOut:
			out.kind, out.exit, out.next = "timeout", exitTimedOut, "frostline screenshot, then frostline wait-stable --timeout 20"
		case ports.ReadFailed, ports.ReadNoSocket, ports.ReadRelaunching:
		}
	}
	var typed model.CommandError
	if errors.As(err, &typed) && typed.Code == model.CodeStaleSession {
		out.kind, out.exit, out.next = "stale-session", exitFailed, nextLook
	}
	if errors.Is(err, context.DeadlineExceeded) {
		out.kind, out.exit = "timeout", exitTimedOut
	}
	return out
}

func (e *typeFailure) outcome(call *service.Call, start time.Time) service.Outcome {
	reply := e.body
	if reply == nil {
		reply = newFields()
		reply.set("ok", false)
		reply.set("cmd", string(call.Verb))
		reply.set("error", e.kind)
		reply.set("message", e.message)
		if e.next != "" {
			reply.set("next", e.next)
		}
		for _, m := range e.extra {
			reply.set(m.key, m.value)
		}
		reply.set("ms", tenth(float64(time.Since(start))/float64(time.Millisecond)))
	}
	raw, err := plainJSON(reply)
	if err != nil {
		return service.InputFailure(call, start, err)
	}
	call.LogResult = raw
	if call.Reply == wire.ReplyText {
		_, _ = fmt.Fprintln(call.Stdout, string(raw))
	}
	data, err := json.Marshal(struct {
		ID    model.RequestID `json:"id"`
		Error string          `json:"error"`
		Next  string          `json:"next"`
	}{call.RequestID, e.kind, e.next})
	if err != nil {
		return service.InputFailure(call, start, err)
	}
	code := wire.CodeDeviceFailure
	switch e.kind {
	case "timeout":
		code = wire.CodeDeadline
	case "no-session":
		code = wire.CodeNoSession
	case "stale-session":
		code = wire.CodeStaleSession
	case "usage":
		code = wire.CodeUsage
	}
	effect := wire.EffectNone
	if e.applied {
		effect = wire.EffectApplied
	}
	message := e.message
	if message == "" {
		message = "type failed: " + e.kind
	}
	return service.Outcome{Code: e.exit, Started: e.applied, Err: &wire.Error{Code: code, Message: message, Effect: effect, Data: data}}
}
