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
	"frostline/domain/nextstep"
	"frostline/domain/observe"
	"frostline/ports"
	"frostline/service"
)

type member struct { //nolint:govet // read order
	key   string
	value any
}

// fields is an ordered JSON object. Setting a key again keeps its place.
type fields struct { //nolint:govet // read order
	watched *Watched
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
	out := &typeFailure{kind: "device-failed", class: service.ClassDeviceFailed, next: nextstep.OfKind("device-failed", ""),
		message: err.Error()}
	var read *ports.ReadError
	if errors.As(err, &read) {
		switch read.Kind {
		case ports.ReadNoSession:
			out.kind, out.class, out.next = "no-session", service.ClassNoSession, nextstep.OfKind("no-session", "")
			out.message = "no app is running"
		case ports.ReadStale:
			out.kind, out.class, out.next = "stale-session", service.ClassFailed, nextstep.Frostline("look")
			out.message = "the session changed while type ran"
		case ports.ReadStalled, ports.ReadTimedOut:
			out.kind, out.class, out.next = "timeout", service.ClassTimeout, nextstep.Frostline("look").Hint("see what the field holds; when the app is only late, wait until the screen stands still").
				Or(nextstep.Frostline("wait", "--still", "--timeout", "20"))
		case ports.ReadRelaunching:
			out.kind, out.class, out.message, out.next = "no-session", service.ClassNoSession, observe.RelaunchingText, observe.RelaunchingStep()
		case ports.ReadRelaunchLeft:
			out.kind, out.class, out.message, out.next = "no-session", service.ClassNoSession, observe.RelaunchLeftText, observe.RelaunchLeftStep()
		case ports.ReadFailed, ports.ReadNoSocket, ports.ReadNoTarget, ports.ReadAppEnded: // only a fold ends with its app
		}
	}
	var typed model.CommandError
	if errors.As(err, &typed) && typed.Code == model.CodeStaleSession {
		out.kind, out.class, out.next = "stale-session", service.ClassFailed, nextstep.Frostline("look")
	}
	if errors.Is(err, context.DeadlineExceeded) {
		out.kind, out.class = "timeout", service.ClassTimeout
	}
	return out
}

func (e *typeFailure) outcome(call *service.Request, start time.Time) service.Reply {
	said := e.said
	if said.IsZero() {
		said = e.next.Said(string(call.Device))
	}
	reply := e.body
	if reply == nil {
		reply = newFields()
		reply.set("ok", false)
		reply.set("cmd", string(call.Verb))
		reply.set("error", e.kind)
		reply.set("message", e.message)
		sayNext(reply.set, said)
		for _, m := range e.extra {
			reply.set(m.key, m.value)
		}
		reply.set("ms", tenth(float64(time.Since(start))/float64(time.Millisecond)))
	}
	raw, err := plainJSON(reply)
	if err != nil {
		return writeTapFailure(call, start, err)
	}
	message := e.message
	if message == "" {
		message = "type failed: " + e.kind
	}
	f := service.Fail(e.class, message)
	f.Name, f.Code, f.Started = e.kind, codeOf(e.kind), e.applied
	sayNext(func(key string, value any) {
		one, _ := json.Marshal(value)
		f.Set(key, one)
	}, said)
	if e.applied {
		f.Effect = wire.EffectApplied
	}
	return inputFailure(call, f, raw)
}
