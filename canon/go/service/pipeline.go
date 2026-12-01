package service

import (
	"context"
	"errors"
	"fmt"
	"io"
	"maps"
	"slices"
	"strings"
	"sync/atomic"
	"time"

	"frostline/api/wire"
)

// The pipeline is what every call goes through after admission, in this order, and nothing else is a stage:
//
//	usage       the verb's check of its own arguments that needs no device (Native.Usage), right after they are decoded (serveCall)
//	permission  authz.Hidden, authz.Decide and the positive-grant rule (serveCall, before the queue; commitCheck decides again)
//	scope       the member's device default, the Code Mode grant and the route (scope.go, in permit)
//	read        the late read gate of every verb that declares a read policy (readgate.go): the device it means, who owns the run there
//	repeat      the verb's declared repeat semantics (native.go: registered, and named on the line)
//	handler     Native.Handle, under the panic guard; Reply and error become one outcome
//	settle      the drain and deadline mapping, so the row and the line show what the caller gets
//	answer      a failure the caller has not heard (nothing was written to stdout) is printed as the CLI's one JSON object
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
	var said *spoken
	switch verb.Impl {
	case ImplGo:
		said = req.listen()
		out = s.serve(ctx, native, registered, req)
	case ImplLegacy:
		out = s.cfg.Legacy.Run(ctx, req)
	}
	handled := time.Now()
	out = s.settle(ctx, out, mut)
	var stages map[string]int64
	if verb.Impl == ImplGo {
		s.answer(req, &out, said)
		req.Stages.Add("handler", handled.Sub(began))
		recording := time.Now()
		s.logCall(ctx, req, &out, began)
		req.Stages.Add("record", time.Since(recording))
		stages = req.Stages.Snapshot()
	}
	s.logServed(verb, native, req, &out, stages, time.Since(started))
	return out, stages
}

// counted is a stream that counts the bytes written to it.
type counted struct {
	w io.Writer
	n atomic.Int64
}

func (c *counted) Write(p []byte) (int, error) {
	n, err := c.w.Write(p)
	c.n.Add(int64(n))
	return n, err //nolint:wrapcheck // the stream's own error, counted
}

// spoken is what a call wrote to its stdout and stderr, so the pipeline knows whether the caller has heard an answer.
type spoken struct {
	out, err *counted
}

// listen makes the call's streams counted ones, for a call whose caller reads its answer from them (the CLI's text reply). It
// returns nil for a call with no stdout to read (a typed reply carries its error in the exit frame, a request built by hand has none).
func (r *Request) listen() *spoken {
	if r.Stdout == nil || r.Reply != wire.ReplyText {
		return nil
	}
	said := &spoken{out: &counted{w: r.Stdout}}
	r.Stdout = said.out
	if r.Stderr != nil {
		said.err = &counted{w: r.Stderr}
		r.Stderr = said.err
	}
	return said
}

// answer is the pipeline's guarantee that no call exits with an empty answer: a Go call that failed (a nonzero exit or an error
// in its reply) and wrote nothing to stdout (in human mode: nothing to stdout or stderr), whatever the handler did or did not render (an input verb whose session ended under
// it, an error it returned, a panic, a deadline), is answered here with the CLI's one JSON object, in the words of its error. A handler
// that wrote its own answer is the answer: nothing is added beside it. The failure is the caller's to read from stdout; the wire
// error in the exit frame is for the callers that read it (the typed reply, the call log).
func (s *Server) answer(req *Request, out *Reply, said *spoken) {
	if said == nil || said.out.n.Load() > 0 || out.Code == 0 && out.Err == nil || req.Output != wire.OutputJSON && said.err != nil && said.err.n.Load() > 0 {
		return
	}
	failed := out.Err
	if failed == nil {
		silent := Fail(ClassDeviceFailed, fmt.Sprintf("%s ended with exit %d and no answer", req.Verb, out.Code))
		silent.Effect = wire.EffectUnknown
		failed = silent.Wire()
	}
	if out.Code == 0 {
		out.Code = ExitFor(ClassOf(failed.Code))
	}
	to, text := io.Writer(said.out.w), []byte(nil)
	if req.Output == wire.OutputJSON {
		text, _ = failureReply(req.Verb, failed, nextFor(failed.Code))
		text = append(text, '\n')
	} else if said.err != nil {
		to, text = said.err.w, []byte("frostline: "+failed.Message+"\n")
	}
	if _, err := to.Write(text); err != nil {
		s.cfg.Log.Warn("answer not written", "verb", req.Verb, "call", req.ID, "why", err)
	}
}

// CallerIOFailure is the reply to a caller I/O step that failed (staging an input, publishing an output): the cause on stderr, exit
// 125 and a typed error whose class is stage before the call's work began and publication after it, with the cause in the message.
func CallerIOFailure(stderr io.Writer, started bool, cause error) Reply {
	f := Fail(ClassCallerIO, fmt.Sprintf("caller I/O failed: %v", cause))
	f.Name, f.Started, f.Next = "stage", started, "frostline status   (is the device up?), then repeat"
	if started {
		f.Name, f.Effect = "publication", wire.EffectUnknown
	}
	_, _ = fmt.Fprintf(stderr, "frostline: caller I/O failed: %v\n", cause)
	return f.Outcome()
}

// nextFor is the next step a failure that names none is given, for the codes whose answer is the same for every verb.
func nextFor(code wire.Code) string {
	switch code { //nolint:exhaustive // the codes with one answer for every verb
	case wire.CodeNoSession:
		return "frostline up NAME   (frostline apps lists the names; frostline status says what is running)"
	case wire.CodeStaleSession:
		return "frostline status   (the session changed), then repeat"
	case wire.CodeDeadline:
		return "frostline status   (is the app still up?), then repeat"
	case wire.CodeBusy:
		return "frostline status, then repeat"
	}
	return ""
}

// serve runs a Go verb's handler under the panic guard and makes one outcome of what it returned.
func (s *Server) serve(ctx context.Context, native Native, registered bool, req *Request) (out Reply) {
	if !registered {
		return Fail(ClassDeviceFailed, string(req.Verb)+" has no Go handler").Outcome()
	}
	defer func() {
		if r := recover(); r != nil {
			s.cfg.Log.Error("handler panic", "verb", req.Verb, "call", req.ID, "panic", r)
			out = failedReply(req, nil)
		}
	}()
	req.Reads = s.reads
	if native.Read != ReadUndeclared {
		if refusal := s.reads.Admit(ctx, native.Read, req); refusal != nil {
			return *refusal
		}
	}
	reply, err := native.Handle(ctx, req)
	if err != nil {
		var refusal *Failure
		var wired *wire.Error
		if !errors.As(err, &refusal) && !errors.As(err, &wired) { // a *Failure is a refusal the handler worded for the caller; any other is the core's to explain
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
	var failure *Failure
	if errors.As(err, &failure) && failure != nil {
		return failure.Outcome()
	}
	var failed *wire.Error
	if errors.As(err, &failed) && failed != nil {
		return Reply{Code: ExitFor(ClassOf(failed.Code)), Err: failed}
	}
	f := Fail(ClassDeviceFailed, "the service failed while it served "+string(req.Verb))
	f.Effect = wire.EffectUnknown
	return f.Outcome()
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
	acting := ""
	if req.Principal.Delegated {
		acting = req.Principal.Account // the service account made this call for them
	}
	s.cfg.Log.Info("served", "verb", req.Verb, "by", by, "fallback", out.Fallback, "call", req.ID, "device", string(req.Device),
		"uid", req.Principal.UID, "for", acting, "gate", gate, "repeat", repeat, "exit", out.Code, "error", errorCode, "ms", took.Milliseconds(),
		"stages_ms", strings.Join(phases, " "))
}
