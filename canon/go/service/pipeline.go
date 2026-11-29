package service

import (
	"context"
	"errors"
	"fmt"
	"maps"
	"slices"
	"strings"
	"time"

	"frostline/api/wire"
)

// The pipeline is what every call goes through after admission, in this order, and nothing else is a stage:
//
//	permission  authz.Hidden, authz.Decide and the positive-grant rule (serveCall, before the queue; commitCheck decides again)
//	scope       the member's device default, the Code Mode grant and the route (scope.go, in permit)
//	repeat      the verb's declared repeat semantics (native.go: registered, and named on the line)
//	handler     Native.Handle, under the panic guard; Reply and error become one outcome
//	settle      the drain and deadline mapping, so the row and the line show what the caller gets
//	record      the call-log row (call_log.go), before the exit frame
//	line        one "served" line per call, and stages_ns in the exit frame
//
// A handler does none of them: it never writes a call-log row, a log line about who served the call or its own timings of
// the stages above.

// dispatch runs the handler through the end of the pipeline for one admitted call. It returns the outcome the caller
// hears and, for a call a Go handler served, the stages of the call in nanoseconds.
func (s *Server) dispatch(ctx context.Context, verb *Verb, req *Request, mut bool, started time.Time) (Reply, map[string]int64) {
	began := time.Now()
	req.Stages.Add("admit", began.Sub(started))
	req.Stages.Mark()
	var out Reply
	native, registered := s.cfg.Natives.Lookup(verb.Name)
	switch verb.Impl {
	case ImplGo:
		out = s.serve(ctx, native, registered, req)
	case ImplLegacy:
		out = s.cfg.Legacy.Run(ctx, req)
	}
	handled := time.Now()
	out = s.settle(ctx, out, mut)
	var stages map[string]int64
	if verb.Impl == ImplGo {
		req.Stages.Add("handler", handled.Sub(began))
		recording := time.Now()
		s.logCall(ctx, req, &out, began)
		req.Stages.Add("record", time.Since(recording))
		stages = req.Stages.Snapshot()
	}
	s.logServed(verb, native, req, &out, stages, time.Since(started))
	return out, stages
}

// serve runs a Go verb's handler under the panic guard and makes one outcome of what it returned.
func (s *Server) serve(ctx context.Context, native Native, registered bool, req *Request) (out Reply) {
	if !registered {
		return Reply{Code: exitFor(wire.CodeDeviceFailure), Err: &wire.Error{Code: wire.CodeDeviceFailure,
			Message: string(req.Verb) + " has no Go handler", Effect: wire.EffectNone}}
	}
	defer func() {
		if r := recover(); r != nil {
			s.cfg.Log.Error("handler panic", "verb", req.Verb, "call", req.ID, "panic", r)
			out = failedReply(req, nil)
		}
	}()
	reply, err := native.Handle(ctx, req)
	if err != nil {
		var refusal *wire.Error
		if !errors.As(err, &refusal) { // a *wire.Error is a refusal the handler worded for the caller; any other is the core's to explain
			s.cfg.Log.Error("handler failed", "verb", req.Verb, "call", req.ID, "why", err)
		}
		return failedReply(req, err)
	}
	return reply
}

// failedReply is the answer to a handler that panicked or returned an error it did not render: a *wire.Error is answered as
// it is, with the standard exit for its code; anything else is a device failure with a fixed message, whose cause is only
// in the core's log.
func failedReply(req *Request, err error) Reply {
	var failed *wire.Error
	if errors.As(err, &failed) && failed != nil {
		return Reply{Code: exitFor(failed.Code), Err: failed}
	}
	return Reply{Code: exitFor(wire.CodeDeviceFailure), Err: &wire.Error{Code: wire.CodeDeviceFailure,
		Message: "the service failed while it served " + string(req.Verb), Effect: wire.EffectUnknown}}
}

// logServed writes the one line that says who served a call: the Go handler or the Python CLI (and why a call a Go handler took
// went there), what it was allowed to do, how it ended and where the time went. It holds no argument, reply or environment:
// those carry secrets (an invitation code, a typed secret, a token).
func (s *Server) logServed(verb *Verb, native Native, req *Request, out *Reply, stages map[string]int64, took time.Duration) {
	by, gate, repeat := "python", "-", "-"
	if verb.Impl == ImplGo && out.Fallback == "" {
		by = "go"
	}
	if verb.Impl == ImplGo {
		gate, repeat = native.Gate.String(), native.Repeat.String()
	}
	errorCode := ""
	if out.Err != nil {
		errorCode = string(out.Err.Code)
	}
	var phases []string
	for _, name := range slices.Sorted(maps.Keys(stages)) {
		phases = append(phases, fmt.Sprintf("%s=%d", name, stages[name]/int64(time.Millisecond)))
	}
	s.cfg.Log.Info("served", "verb", req.Verb, "by", by, "fallback", out.Fallback, "call", req.ID, "device", string(req.Device),
		"uid", req.Principal.UID, "gate", gate, "repeat", repeat, "exit", out.Code, "error", errorCode, "ms", took.Milliseconds(),
		"stages_ms", strings.Join(phases, " "))
}
