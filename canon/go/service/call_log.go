package service

import (
	"cmp"
	"context"
	"encoding/json"
	"strings"
	"time"

	"frostline/api/wire"
	"frostline/domain/model"
	"frostline/service/calllog"
)

// FailureDetail is what a failure reply carries beyond its message, as the data of its wire error: the public error name, the
// next step and, for a read that timed out, where the time went.
type FailureDetail struct {
	QueuedMS  *int64 `json:"queued_ms,omitempty"`
	WaitedMS  *int64 `json:"waited_ms,omitempty"`
	Error     string `json:"error"`
	Next      string `json:"next"`
	ReadState string `json:"read_state,omitempty"`
	// Why names the step a read failed at when no better class fits (evidence-unavailable).
	Why string `json:"why,omitempty"`
}

// FailureReply is the CLI's JSON object for a failed call, and the detail it was built from.
func FailureReply(verb wire.VerbName, failed *wire.Error) (json.RawMessage, FailureDetail) {
	return failureReply(verb, failed, "")
}

// failureReply is FailureReply with the next step a failure that names none gets.
func failureReply(verb wire.VerbName, failed *wire.Error, defaultNext string) (json.RawMessage, FailureDetail) {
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
	reply, _ := json.Marshal(struct {
		QueuedMS  *int64        `json:"queued_ms,omitempty"`
		WaitedMS  *int64        `json:"waited_ms,omitempty"`
		Command   wire.VerbName `json:"cmd"`
		Error     string        `json:"error"`
		Message   string        `json:"message"`
		Next      string        `json:"next,omitempty"`
		ReadState string        `json:"read_state,omitempty"`
		Why       string        `json:"why,omitempty"`
		OK        bool          `json:"ok"`
	}{Command: verb, Error: name, Message: failed.Message, Next: cmp.Or(detail.Next, defaultNext), ReadState: detail.ReadState, Why: detail.Why,
		QueuedMS: detail.QueuedMS, WaitedMS: detail.WaitedMS})
	return reply, detail
}

// logCall adds the call a Go handler served to the call log, before the caller hears the outcome. A refused call is not
// written into a run the caller may not touch, and a call the Python CLI served has its own row. A log that cannot be written never fails the call.
func (s *Server) logCall(ctx context.Context, call *Request, out *Reply, began time.Time) {
	if s.cfg.CallLog == nil || out.Fallback != "" || out.Err != nil && out.Err.Code == wire.CodeDenied {
		return
	}
	row := calllog.Row{Device: model.DeviceID(call.Device), Argv: strings.Fields(string(call.Verb)), Result: out.Row,
		Began: began, Took: time.Since(began)}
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
	if err := s.cfg.CallLog.Record(context.WithoutCancel(ctx), &row); err != nil {
		s.cfg.Log.Warn("call log not written", "verb", call.Verb, "call", call.ID, "why", err)
	}
}
