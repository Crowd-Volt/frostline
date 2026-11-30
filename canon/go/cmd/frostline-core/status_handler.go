package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"strings"
	"time"

	"frostline/adapters/hostfacts"
	"frostline/api/local"
	"frostline/api/wire"
	"frostline/domain/limits"
	"frostline/domain/model"
	"frostline/domain/observe"
	"frostline/domain/status"
	"frostline/service"
	"frostline/service/authz"
)

// statusDeps are the host facts the status handler reads. Tests replace them.
type statusDeps struct {
	session  func(ctx context.Context, device, account string) (hostfacts.StatusSession, error)
	liveness func(pid int, id string) status.Liveness
	limits   func(ctx context.Context, run string, appRun, frames model.GuestPath) (hostfacts.RunLimitsResult, error)
	profiles func() ([]status.Profile, error)
	kit      func() *string
	locale   func(name string) bool // whether a caller's locale is installed on the host (the marks it gets)
	facts    authz.Facts
	now      func() time.Time
}

func newStatusDeps(home, state string, facts hostfacts.Host, sessions hostfacts.SessionBook) statusDeps {
	cache := hostfacts.NewLimitCache() // per run, how far its logs were read (REVIEW-1595 B2)
	uid := uint32(os.Getuid())         //nolint:gosec // the service's own id
	host := facts                      // with its ownership store: ReadStatusSession reads the run owner there
	host.State = state
	return statusDeps{
		session:  (&hostfacts.StatusReads{State: state, Owners: facts.Owners, Sessions: sessions}).ReadStatusSession,
		liveness: hostfacts.SupervisorLiveness,
		limits: func(ctx context.Context, run string, appRun, frames model.GuestPath) (hostfacts.RunLimitsResult, error) {
			return host.RunLimits(ctx, run, appRun, frames, uid, cache)
		},
		profiles: func() ([]status.Profile, error) { return hostfacts.ReadProfiles(home) },
		kit:      func() *string { return hostfacts.KitRelease(home) },
		locale:   hostfacts.NewLocales().Installed,
		facts:    facts,
		now:      time.Now,
	}
}

// statusReply is the native status answer with the result envelope frostline_core.emit adds.
type statusReply struct {
	AppMS   *float64 `json:"app_ms,omitempty"`
	Command string   `json:"cmd"`
	status.Result
	MS        float64 `json:"ms"`
	TimeScale int     `json:"time_scale,omitempty"`
}

// statusHandler serves `frostline status` from host-owned facts only: the selected session record and its run owner,
// the supervisor's /proc entry, the kit's device profiles and release. It applies status's late read gate itself
// (authz.StatusRead), so it is registered as a late read handler.
func statusHandler(d statusDeps) service.Handler {
	return func(ctx context.Context, c *service.Request) (service.Reply, error) {
		started := d.now()
		if !statusArgv(c.Args.Argv()) {
			return statusFailure(wire.CodeUsage, "status takes no arguments in the native route", 2), nil
		}
		caller := authz.Caller{Team: c.Team}
		if c.Principal.Role == local.RoleAdmin || c.Principal.Role == local.RoleMember {
			caller.Account = c.Principal.Account
		}
		gated := caller.Team && caller.Account != ""
		device := string(c.Device)
		if device == "" {
			device = "solo"
			if gated {
				device = authz.DefaultDevice(caller.Account, d.facts)
			}
		}
		readAccount := ""
		if gated {
			readAccount = caller.Account
		}
		now := float64(d.now().UnixNano()) / 1e9
		sess, err := d.session(ctx, device, readAccount)
		subject := authz.StatusSubject{Device: device}
		switch {
		case err == nil:
			subject.HasSession, subject.RunOwner = true, sess.Owner
		case errors.Is(err, hostfacts.ErrStatusOwner):
			subject.HasSession = true // another member's run: the gate refuses it with status's own words
		case errors.Is(err, os.ErrNotExist):
		default:
			return statusFailure(wire.CodeDeviceFailure, "the device's session record could not be read; nothing was done", 20), nil
		}
		answer, denial := authz.StatusRead(caller, subject, c.RunOwnerOnly, d.facts)
		var result status.Result
		timeScale := 1
		switch answer {
		case authz.StatusDenied:
			ms := status.Round(float64(d.now().Sub(started).Microseconds())/1000, 1)
			return statusDenied(c, denial, d.marks(c), ms), nil
		case authz.StatusUnclaimed:
			result = status.Unclaimed(d.kit(), now)
		case authz.StatusFull:
			if !subject.HasSession {
				result = status.NoSession(d.kit(), now)
				break
			}
			parsed, perr := status.ParseSession(sess.Raw)
			if perr != nil {
				return statusFailure(wire.CodeDeviceFailure, "the device's session record is malformed; nothing was done", 20), nil //nolint:nilerr // the failure is the reply
			}
			profiles, perr := d.profiles()
			if perr != nil {
				return statusFailure(wire.CodeDeviceFailure, "the kit's device profiles could not be read", 20), nil //nolint:nilerr // the failure is the reply
			}
			timeScale = status.TimeScaleN(parsed, parsed.State) // emit's session_time_scale reads the record as written
			result = status.Build(&status.Inputs{Session: parsed, Kit: d.kit(), Device: device, Profiles: profiles, Now: now,
				Liveness: d.liveness(parsed.PID, parsed.ID), Limits: runLimits(ctx, d, parsed)})
		}
		ms := status.Round(float64(d.now().Sub(started).Microseconds())/1000, 1)
		reply := statusReply{Result: result, Command: "status", MS: ms}
		if timeScale > 1 { // emit: the wall time, and the app time it was
			appMS := status.Round(ms/float64(timeScale), 1)
			reply.AppMS, reply.TimeScale = &appMS, timeScale
		}
		body, err := json.Marshal(reply)
		if err != nil {
			return statusFailure(wire.CodeDeviceFailure, "could not encode status", 20), nil //nolint:nilerr // the failure is the reply
		}
		if c.Reply == wire.ReplyTyped {
			if len(body) > wire.MaxFrame-4096 {
				return statusFailure(wire.CodeEvidenceUnavailable, "the status result exceeds the typed reply limit", 21), nil
			}
			return service.Reply{Started: true, Result: body}, nil
		}
		if c.Output != wire.OutputJSON {
			// frostline_human.render as the caller's CLI printed it: no colour, the marks of the caller's locale
			if lines := status.HumanLines(d.marks(c), body); len(lines) > 0 {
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
}

// runLimits reads the bounds the session's run hit: each log from where the last call stopped, within a byte budget per
// call (a hit stays reported however much log follows it); limits_partial when a read stopped short. An ended run's
// offsets stay (its answer stays whole and cheap) until the cache's byte bound evicts them. nil when they cannot be read
// (or another call holds the run past this one's deadline); status then reports neither key, as status.py does.
func runLimits(ctx context.Context, d statusDeps, s *status.Session) *status.RunLimits {
	if d.limits == nil || s.Run == "" {
		return nil
	}
	res, err := d.limits(ctx, s.Run, s.AppRun, s.Frames)
	if err != nil {
		return nil
	}
	hits, note, present := limits.Status(limits.Aggregate(res.Rows))
	return &status.RunLimits{Hits: hits, Note: note, Present: present, Partial: res.Partial, GuestPartial: res.GuestPartial}
}

// statusArgv accepts the canonical argv of status's own arguments: nothing, or its --deadline (the core already holds
// the call to it). --solo is a global the schema does not carry, so it never reaches a handler.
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

// statusPermissionNext is frostline_core.default_next('permission', 'status'): the hint status.py's refusal carries.
const statusPermissionNext = "write under /tmp, e.g. frostline status /tmp/out"

// marks are the human marks of the caller's locale (the first of LC_ALL, LC_CTYPE and LANG it set), as Python's CLI
// printed with them under sudo.
func (d statusDeps) marks(c *service.Request) status.Marks {
	locale := ""
	for _, k := range []string{"LC_ALL", "LC_CTYPE", "LANG"} {
		if v := c.Env[k]; v != "" {
			locale = v
			break
		}
	}
	return status.MarksFor(locale, d.locale)
}

// statusDenied answers as frostline_core's Fail('permission', ...) does for status, on the error stream as the server's
// own refusals are, with the call's ms as emit adds it. A host fact that could not be read keeps its own next step
// (frostline doctor): writing under /tmp does not help with an unreadable account database (REVIEW-1596 N1).
func statusDenied(c *service.Request, d *authz.Denial, marks status.Marks, ms float64) service.Reply {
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
		out, text = c.Stderr, marks.Fail+" "+status.Sentence(d.Message)+"\n  Next:  "+observe.TerminalText(next)+"\n"
	}
	if out != nil {
		_, _ = fmt.Fprint(out, text)
	}
	return service.Reply{Code: d.ExitCode(), Err: &wire.Error{Code: service.DeniedCode(d), Message: d.Message, Effect: wire.EffectNone, Data: data}}
}
