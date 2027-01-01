package service

import (
	"context"
	"encoding/json"
	"strings"
	"sync"
	"time"

	"frostline/api/wire"
	"frostline/domain/model"
	"frostline/domain/nextstep"
	"frostline/service/calllog"
)

// FailureDetail is what a failure reply carries beyond its message, as the data of its wire error: the public error name, the
// next step and, for a read that timed out, where the time went.
type FailureDetail struct {
	QueuedMS *int64 `json:"queued_ms,omitempty"`
	WaitedMS *int64 `json:"waited_ms,omitempty"`
	Error    string `json:"error"`
	Next     string `json:"next"`
	// Hint and Or are the rest of the next step: words for a person, and other commands that are a way on.
	Hint      string `json:"hint,omitempty"`
	ReadState string `json:"read_state,omitempty"`
	// Why names the step a read failed at when no better class fits (evidence-unavailable), and a call that never began but may be
	// let through later (WhyHostBusy).
	Why string   `json:"why,omitempty"`
	Or  []string `json:"or,omitempty"`
}

// FailureReply is the CLI's JSON object for a failed call, and the detail it was built from.
func FailureReply(verb wire.VerbName, failed *wire.Error) (json.RawMessage, FailureDetail) {
	return failureReply(verb, failed, nextstep.Said{})
}

// failureReply is FailureReply with the next step a failure that names none gets.
func failureReply(verb wire.VerbName, failed *wire.Error, standing nextstep.Said) (json.RawMessage, FailureDetail) {
	name := string(failed.Code)
	switch failed.Code { //nolint:exhaustive // codes with different public spellings
	case wire.CodeStaleSession:
		name = "stale-session"
	case wire.CodeDeadline:
		name = "timeout"
	case wire.CodeDeviceFailure:
		name = "device-failed"
	case wire.CodeEvidenceUnavailable:
		name = "evidence-unavailable"
	case wire.CodeDenied:
		name = "permission"
	case wire.CodeOutcomeUnknown:
		name = "outcome-unknown"
	}
	var detail FailureDetail
	if len(failed.Data) != 0 && json.Unmarshal(failed.Data, &detail) == nil && detail.Error != "" {
		name = detail.Error
	}
	said := nextstep.Said{Next: detail.Next, Hint: detail.Hint, Or: detail.Or}
	if said.IsZero() {
		said = standing
	}
	reply, _ := json.Marshal(struct {
		QueuedMS  *int64        `json:"queued_ms,omitempty"`
		WaitedMS  *int64        `json:"waited_ms,omitempty"`
		Command   wire.VerbName `json:"cmd"`
		Error     string        `json:"error"`
		Message   string        `json:"message"`
		Next      string        `json:"next,omitempty"`
		Hint      string        `json:"hint,omitempty"`
		ReadState string        `json:"read_state,omitempty"`
		Why       string        `json:"why,omitempty"`
		Or        []string      `json:"or,omitempty"`
		OK        bool          `json:"ok"`
	}{Command: verb, Error: name, Message: failed.Message, Next: said.Next, Hint: said.Hint, Or: said.Or, ReadState: detail.ReadState, Why: detail.Why,
		QueuedMS: detail.QueuedMS, WaitedMS: detail.WaitedMS})
	return reply, detail
}

// logCall starts writing the call a Go handler served into the call log and returns the row being written, or nil when there is
// nothing to write; dispatch waits for it a bounded time before the caller hears the outcome, and serveCall until it lets the
// call's device go (pendingRow). At most MaxPendingRows rows are written at once: past that (a disk that stays stuck) a row is
// skipped with a counted Warn, so the writers a stuck disk holds stay bounded; the core's journal still has the call. A refused call is not
// written into a run the caller may not touch, and a call the Python CLI served has its own row. A call of a verb that neither
// names a device (its device gate is "exempt") nor reads or changes a device's screen (`device list`, `app add`, `version`; not
// `wait`, which reads the screen) is about no session and has no run to write into: before, its row went into the run of whatever
// session held the solo key, a prewarm's for days (12-11, lab 5: 17,359 `device list` rows). A log that cannot be written never
// fails the call.
func (s *Server) logCall(ctx context.Context, verb *Verb, call *Request, out *Reply, began time.Time) *pendingRow {
	if s.cfg.CallLog == nil || out.Fallback != "" || out.Err != nil && out.Err.Code == wire.CodeDenied ||
		verb.Guard.DeviceGate == "exempt" && !settlesFirst(verb) {
		return nil
	}
	row := calllog.Row{Device: model.DeviceID(call.Device), Argv: strings.Fields(string(call.Verb)), Result: out.Row,
		Began: began, Took: time.Since(began), By: calllog.ByPerson}
	if call.RunOwnerOnly {
		row.By = calllog.ByAgent // the caller the hold refuses: an agent session's
	}
	if call.Args != nil && !out.RowBare {
		row.Argv = append(row.Argv, call.Args.Argv()...)
	}
	switch {
	case len(row.Result) != 0:
	case out.Err != nil:
		row.Result, _ = FailureReply(call.Verb, out.Err)
	case len(out.Result) != 0:
		row.Result = out.Result
	default:
		row.Result, _ = json.Marshal(struct {
			Command wire.VerbName `json:"cmd"`
			OK      bool          `json:"ok"`
		}{call.Verb, out.Code == 0})
	}
	select {
	case s.rowWriters <- struct{}{}:
	default:
		s.cfg.Log.Warn("call log row skipped: every row writer is held up", "verb", call.Verb, "call", call.ID, "device", call.Device,
			"writers", MaxPendingRows, "skipped", s.rowsSkipped.Add(1))
		return nil
	}
	pending := &pendingRow{done: make(chan struct{})}
	row.Pin = pending.pin
	go func() {
		defer func() { <-s.rowWriters; close(pending.done) }()
		if err := s.cfg.CallLog.Record(context.WithoutCancel(ctx), &row); err != nil {
			s.cfg.Log.Warn("call log not written", "verb", call.Verb, "call", call.ID, "device", call.Device, "why", err)
		}
	}()
	return pending
}

// watchCalls is Request.Calls: the call log's rows of device; none when the server keeps no call log.
func (s *Server) watchCalls(device model.DeviceID) (rows <-chan []byte, stop func()) {
	if s.cfg.CallLog == nil {
		return nil, func() {}
	}
	return s.cfg.CallLog.Watch(device)
}

// pendingRow is a call-log row being written. done is closed once it is written or dropped. The writer pins the row's run (opens
// its folder) and then asks pin: a call that has let its device go (release) answers false and the row is dropped, so a row
// that comes late never lands in a run a later call on that device made.
type pendingRow struct {
	done     chan struct{}
	mu       sync.Mutex
	released bool
}

func (p *pendingRow) pin() bool {
	p.mu.Lock()
	defer p.mu.Unlock()
	return !p.released
}

func (p *pendingRow) release() {
	p.mu.Lock()
	defer p.mu.Unlock()
	p.released = true
}
