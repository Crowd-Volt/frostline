package lifecycleverbs

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"strings"

	"frostline/api/wire"
	"frostline/domain/lifecycle"
	"frostline/domain/limits"
	"frostline/domain/status"
	"frostline/ports"
	"frostline/service"
)

// Status serves `frostline status` from host-owned facts: the selected session and its run owner, the supervisor's /proc entry,
// the kit's device profiles and release. What only the device runtime knows (the guest's frames, the forwards, the shared cache
// and the background job, the processes and mounts of the launch) is asked of it (`_runtime state`) and merged over the
// answer.
type Status struct{ Reads }

// statusReply is the answer before the result envelope frostline_core.emit adds (the clock, and what the runtime reports).
type statusReply struct {
	Command string `json:"cmd"`
	status.Result
}

// Native is status, ready to register: it changes nothing, and the pipeline reads the device's session record for it.
func (h *Status) Native() service.Native {
	return service.Native{Name: "status", Handle: h.Handle, Repeat: service.ReadOnly, ReadsSession: true}
}

// Handle answers one status call.
func (h *Status) Handle(ctx context.Context, c *service.Request) (service.Reply, error) {
	started := h.now()
	if !statusArgv(c.Args.Argv()) {
		return statusFailure(wire.CodeUsage, "status takes no arguments in the native route"), nil
	}
	read := c.Read // the read stage's (readgate.go): the device and its record
	if read == nil || read.Err != nil {
		return statusFailure(wire.CodeDeviceFailure, "the device's session record could not be read; nothing was done"), nil //nolint:nilerr // the failure is the reply
	}
	device, sess := read.Device, read.Session
	now := float64(h.now().UnixNano()) / 1e9
	var result status.Result
	timeScale := 1
	if !read.Found {
		result = status.NoSession(h.StatusHost.Kit(), now)
	} else {
		parsed, perr := status.ParseSession(sess.Raw)
		if perr != nil {
			return statusFailure(wire.CodeDeviceFailure, "the device's session record is malformed; nothing was done"), nil //nolint:nilerr // the failure is the reply
		}
		profiles, perr := h.Profiles()
		if perr != nil {
			return statusFailure(wire.CodeDeviceFailure, "the kit's device profiles could not be read"), nil //nolint:nilerr // the failure is the reply
		}
		timeScale = status.TimeScaleN(parsed, parsed.State) // emit's session_time_scale reads the record as written
		result = status.Build(&status.Inputs{Session: parsed, Kit: h.StatusHost.Kit(), Device: device, Profiles: profiles, Now: now,
			Liveness: h.StatusHost.Liveness(parsed.PID, parsed.ID), Limits: h.runLimits(ctx, parsed)})
	}
	reply := statusReply{Result: result, Command: "status"}
	body, err := json.Marshal(reply)
	if err != nil {
		return statusFailure(wire.CodeDeviceFailure, "could not encode status"), nil //nolint:nilerr // the failure is the reply
	}
	body = h.withHostRecords(ctx, c, body)
	body = h.withTrustedRoots(body, device)
	var webgl *lifecycle.WebGLSetting
	if read.Found {
		body, webgl = h.withWebGL(body, sess.Raw)
	}
	body = h.withCapture(ctx, c, body)
	ms := status.Round(float64(h.now().Sub(started).Microseconds())/1000, 1)
	body = withClock(body, ms, timeScale)
	if c.Reply == wire.ReplyTyped {
		if len(body) > wire.MaxFrame-4096 {
			return statusFailure(wire.CodeEvidenceUnavailable, "the status result exceeds the typed reply limit"), nil
		}
		return service.Reply{Started: true, Result: body}, nil
	}
	if c.Output != wire.OutputJSON {
		// frostline_human.render as the caller's CLI printed it: no colour, the marks of the caller's locale
		lines := status.HumanLines(h.statusMarks(c), body)
		if webgl != nil && len(lines) > 0 {
			lines = append(lines, "  WebGL   "+webgl.Sentence())
		}
		if len(lines) > 0 {
			if _, err := fmt.Fprintln(c.Stdout, strings.Join(lines, "\n")); err != nil {
				return statusFailure(wire.CodeDeviceFailure, "could not write status"), nil //nolint:nilerr // the failure is the reply
			}
		}
		return service.Reply{Started: true}, nil
	}
	if _, err := fmt.Fprintln(c.Stdout, string(body)); err != nil {
		return statusFailure(wire.CodeDeviceFailure, "could not write status"), nil //nolint:nilerr // the failure is the reply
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
	var extras ports.Report
	var err error
	if h.State == nil {
		err = errors.New("no runtime state")
	} else {
		extras, err = h.State.Status(ctx, h.asker(c))
	}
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

// withTrustedRoots adds the development roots the device trusts on its later launches (`frostline device trust` adds one,
// `device untrust` removes it): where `trust list` listed them.
func (h *Status) withTrustedRoots(body []byte, device string) []byte {
	if h.TrustedRoots == nil {
		return body
	}
	var answer map[string]json.RawMessage
	if json.Unmarshal(body, &answer) != nil || answer == nil {
		return body
	}
	roots, err := json.Marshal(h.TrustedRoots(device))
	if err != nil {
		return body
	}
	answer["trusted_roots"] = roots
	merged, err := json.Marshal(answer)
	if err != nil {
		return body
	}
	return merged
}

// withWebGL adds `webgl`, the saved WebGL setting of the session's app (up --variant webgl or nowebgl set it, or the app
// asked): what its next up takes. An app with none has no field.
func (h *Status) withWebGL(body, session []byte) ([]byte, *lifecycle.WebGLSetting) {
	var doc struct {
		App struct {
			BundleID string `json:"bundle_id"`
		} `json:"app"`
	}
	var answer map[string]json.RawMessage
	if h.WebGL == nil || json.Unmarshal(session, &doc) != nil || doc.App.BundleID == "" || json.Unmarshal(body, &answer) != nil || answer == nil {
		return body, nil
	}
	setting, found := h.WebGL.WebGLSetting(doc.App.BundleID)
	if !found {
		return body, nil
	}
	value, err := json.Marshal(setting)
	if err != nil {
		return body, nil
	}
	answer["webgl"] = value
	merged, err := json.Marshal(answer)
	if err != nil {
		return body, nil
	}
	return merged, &setting
}

// withCapture adds `capture`, the motion capture state of a live device (`motion status` was its verb): whether a capture runs and what
// it holds. A device that is not up, or whose observer cannot answer, has none.
func (h *Status) withCapture(ctx context.Context, c *service.Request, body []byte) []byte {
	if h.Capture == nil {
		return body
	}
	var answer map[string]json.RawMessage
	if json.Unmarshal(body, &answer) != nil || answer == nil {
		return body
	}
	state := h.Capture(ctx, c)
	if state == nil {
		return body
	}
	answer["capture"] = state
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

func statusFailure(code wire.Code, message string) service.Reply {
	return service.FailCode(code, message).Outcome()
}

func (h *Status) statusMarks(c *service.Request) status.Marks {
	if h.Marks == nil {
		return status.UnicodeMarks
	}
	return h.Marks(c)
}
