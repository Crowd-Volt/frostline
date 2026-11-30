package lifecycleverbs

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"strings"

	"frostline/api/wire"
	"frostline/domain/limits"
	"frostline/domain/observe"
	"frostline/domain/principal"
	"frostline/domain/status"
	"frostline/ports"
	"frostline/service"
	"frostline/service/authz"
)

// Status serves `frostline status` from host-owned facts: the selected session and its run owner, the supervisor's /proc entry,
// the kit's device profiles and release. What only the device runtime knows (the guest's frames, the forwards, the shared cache
// and the background job, the processes and mounts of the launch) is asked of it (`_host-step status`) and merged over the
// answer. It applies status's late read gate itself (authz.StatusRead).
type Status struct{ Reads }

// statusReply is the answer before the result envelope frostline_core.emit adds (the clock, and what the runtime reports).
type statusReply struct {
	Command string `json:"cmd"`
	status.Result
}

// statusPermissionNext is frostline_core.default_next('permission', 'status'): the hint status.py's refusal carries.
const statusPermissionNext = "write under /tmp, e.g. frostline status /tmp/out"

// Native is status, ready to register: it changes nothing, and its read gate depends on the session's own records.
func (h *Status) Native() service.Native {
	return service.Native{Name: "status", Handle: h.Handle, Repeat: service.ReadOnly, Gate: service.LateRead, OnLiveDevice: true}
}

// Handle answers one status call.
func (h *Status) Handle(ctx context.Context, c *service.Request) (service.Reply, error) {
	started := h.now()
	if !statusArgv(c.Args.Argv()) {
		return statusFailure(wire.CodeUsage, "status takes no arguments in the native route", 2), nil
	}
	caller := authz.Caller{Team: c.Team}
	if c.Principal.Role == principal.RoleAdmin || c.Principal.Role == principal.RoleMember {
		caller.Account = c.Principal.Account
	}
	gated := caller.Team && caller.Account != ""
	device := string(c.Device)
	if device == "" {
		device = "solo"
		if gated {
			device = authz.DefaultDevice(caller.Account, h.Facts)
		}
	}
	readAccount := ""
	if gated {
		readAccount = caller.Account
	}
	now := float64(h.now().UnixNano()) / 1e9
	sess, err := h.StatusHost.Session(ctx, device, readAccount)
	subject := authz.StatusSubject{Device: device}
	switch {
	case err == nil:
		subject.HasSession, subject.RunOwner = true, sess.Owner
	case errors.Is(err, ports.ErrStatusOwner):
		subject.HasSession = true // another member's run: the gate refuses it with status's own words
	case errors.Is(err, os.ErrNotExist):
	default:
		return statusFailure(wire.CodeDeviceFailure, "the device's session record could not be read; nothing was done", 20), nil
	}
	answer, denial := authz.StatusRead(caller, subject, c.RunOwnerOnly, h.Facts)
	var result status.Result
	timeScale := 1
	full := false
	switch answer {
	case authz.StatusDenied:
		ms := status.Round(float64(h.now().Sub(started).Microseconds())/1000, 1)
		return h.denied(c, denial, ms), nil
	case authz.StatusUnclaimed:
		result = status.Unclaimed(h.StatusHost.Kit(), now)
	case authz.StatusFull:
		full = true
		if !subject.HasSession {
			result = status.NoSession(h.StatusHost.Kit(), now)
			break
		}
		parsed, perr := status.ParseSession(sess.Raw)
		if perr != nil {
			return statusFailure(wire.CodeDeviceFailure, "the device's session record is malformed; nothing was done", 20), nil //nolint:nilerr // the failure is the reply
		}
		profiles, perr := h.Profiles()
		if perr != nil {
			return statusFailure(wire.CodeDeviceFailure, "the kit's device profiles could not be read", 20), nil //nolint:nilerr // the failure is the reply
		}
		timeScale = status.TimeScaleN(parsed, parsed.State) // emit's session_time_scale reads the record as written
		result = status.Build(&status.Inputs{Session: parsed, Kit: h.StatusHost.Kit(), Device: device, Profiles: profiles, Now: now,
			Liveness: h.StatusHost.Liveness(parsed.PID, parsed.ID), Limits: h.runLimits(ctx, parsed)})
	}
	reply := statusReply{Result: result, Command: "status"}
	body, err := json.Marshal(reply)
	if err != nil {
		return statusFailure(wire.CodeDeviceFailure, "could not encode status", 20), nil //nolint:nilerr // the failure is the reply
	}
	if full {
		body = h.withHostRecords(ctx, c, body)
	}
	ms := status.Round(float64(h.now().Sub(started).Microseconds())/1000, 1)
	body = withClock(body, ms, timeScale)
	if c.Reply == wire.ReplyTyped {
		if len(body) > wire.MaxFrame-4096 {
			return statusFailure(wire.CodeEvidenceUnavailable, "the status result exceeds the typed reply limit", 21), nil
		}
		return service.Reply{Started: true, Result: body}, nil
	}
	if c.Output != wire.OutputJSON {
		// frostline_human.render as the caller's CLI printed it: no colour, the marks of the caller's locale
		if lines := status.HumanLines(h.statusMarks(c), body); len(lines) > 0 {
			if _, err := fmt.Fprintln(c.Stdout, strings.Join(lines, "\n")); err != nil {
				return statusFailure(wire.CodeDeviceFailure, "could not write status", 20), nil //nolint:nilerr // the failure is the reply
			}
		}
		return service.Reply{Started: true}, nil
	}
	if _, err := fmt.Fprintln(c.Stdout, string(body)); err != nil {
		return statusFailure(wire.CodeDeviceFailure, "could not write status", 20), nil //nolint:nilerr // the failure is the reply
	}
	return service.Reply{Started: true}, nil
}

// withHostRecords merges what the device runtime reports over the answer built from host-owned facts. A runtime that cannot be
// asked leaves the answer as it is and says so.
func (h *Status) withHostRecords(ctx context.Context, c *service.Request, body []byte) []byte {
	var answer map[string]json.RawMessage
	if json.Unmarshal(body, &answer) != nil || answer == nil {
		return body
	}
	extras, err := h.step(ctx, c, "status")
	if err != nil {
		answer["host_records_error"] = rawString("the device runtime's records could not be read")
	}
	for k, v := range extras {
		if k != "ok" && k != "cmd" && k != "ms" {
			answer[k] = v
		}
	}
	merged, err := json.Marshal(answer)
	if err != nil {
		return body
	}
	return merged
}

// withClock puts the wall time on the answer, and the app time it was under a time scale (frostline_core.emit).
func withClock(body []byte, ms float64, timeScale int) []byte {
	var answer map[string]json.RawMessage
	if json.Unmarshal(body, &answer) != nil || answer == nil {
		return body
	}
	put := func(k string, v any) {
		if b, err := json.Marshal(v); err == nil {
			answer[k] = b
		}
	}
	put("ms", ms)
	if timeScale > 1 {
		put("app_ms", status.Round(ms/float64(timeScale), 1))
		put("time_scale", timeScale)
	}
	out, err := json.Marshal(answer)
	if err != nil {
		return body
	}
	return out
}

// runLimits reads the bounds the session's run hit: each log from where the last call stopped, within a byte budget per
// call (a hit stays reported however much log follows it); limits_partial when a read stopped short. nil when they cannot be
// read; status then reports neither key, as status.py does.
func (h *Status) runLimits(ctx context.Context, s *status.Session) *status.RunLimits {
	if s.Run == "" {
		return nil
	}
	res, err := h.StatusHost.Limits(ctx, s.Run, s.AppRun, s.Frames)
	if err != nil {
		return nil
	}
	hits, note, present := limits.Status(limits.Aggregate(res.Rows))
	return &status.RunLimits{Hits: hits, Note: note, Present: present, Partial: res.Partial, GuestPartial: res.GuestPartial}
}

// statusArgv accepts the canonical argv of status's own arguments: nothing, or its --deadline (the core already holds the call to
// it). --solo is a global the schema does not carry, so it never reaches a handler.
func statusArgv(argv []string) bool {
	switch len(argv) {
	case 0:
		return true
	case 1:
		return strings.HasPrefix(argv[0], "--deadline=")
	default:
		return false
	}
}

func statusFailure(code wire.Code, message string, exit int) service.Reply {
	return service.Reply{Code: exit, Err: &wire.Error{Code: code, Message: message, Effect: wire.EffectNone}}
}

func (h *Status) statusMarks(c *service.Request) status.Marks {
	if h.Marks == nil {
		return status.UnicodeMarks
	}
	return h.Marks(c)
}

// denied answers as frostline_core's Fail('permission', ...) does for status, on the error stream as the server's own refusals are,
// with the call's ms as emit adds it. A host fact that could not be read keeps its own next step (frostline doctor): writing under
// /tmp does not help with an unreadable account database (REVIEW-1596 N1).
func (h *Status) denied(c *service.Request, d *authz.Denial, ms float64) service.Reply {
	next := statusPermissionNext
	if d.Message == authz.FactErrorMessage && d.Next != "" {
		next = d.Next
	}
	obj := map[string]any{"ok": false, "cmd": "status", "error": d.Class(), "message": d.Message, "next": next, "ms": ms}
	data, err := json.Marshal(obj)
	if err != nil {
		data = nil
	}
	// emit: a JSON refusal on stdout; frostline_human.failure on stderr
	out, text := c.Stdout, string(data)+"\n"
	if c.Output != wire.OutputJSON {
		out, text = c.Stderr, h.statusMarks(c).Fail+" "+status.Sentence(d.Message)+"\n  Next:  "+observe.TerminalText(next)+"\n"
	}
	if out != nil {
		_, _ = fmt.Fprint(out, text)
	}
	return service.Reply{Code: d.ExitCode(), Err: &wire.Error{Code: service.DeniedCode(d), Message: d.Message, Effect: wire.EffectNone, Data: data}}
}
