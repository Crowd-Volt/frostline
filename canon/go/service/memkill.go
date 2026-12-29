package service

import (
	"context"
	"encoding/json"
	"fmt"
	"slices"
	"strconv"
	"strings"
	"time"

	"frostline/api/wire"
	"frostline/domain/lifecycle"
	"frostline/domain/model"
	"frostline/domain/nextstep"
	"frostline/domain/status"
	"frostline/ports"
)

// MemoryKillGate answers a call on a device the kernel ended at its memory ceiling with that: when, how much memory it reached
// of which limit, and the up that brings it back. Without it the call met an ended device and said only that (no session, an
// app that is gone), and the caller had to find the kill in device list or limits. Every call that names a device is answered
// so except memoryKillPasses: the calls that read what the device left, start it again, or touch only the core's records. A
// device whose record cannot be read is not refused: the call goes on as before.
type MemoryKillGate struct {
	// Killed is the kill of the device's current session ("" is the solo one), nil when it was not ended at a memory ceiling.
	Killed func(ctx context.Context, device model.DeviceID) (kill ports.MemoryKill, killed bool, err error)
	// Now is the gate's clock (a test's); nil is time.Now.
	Now func() time.Time
}

// memoryKillPasses are the device calls that still run on a device the kernel ended: those that pass a paused device
// (pausePasses: its end, its records, the box's tools) and those that start a device again or need none running: up, relaunch,
// fork, test, device spawn, the snapshot verbs and net (the box's forwards). The core's own steps (a leading underscore) pass too:
// an up on the device runs them before its new session replaces the killed one.
func memoryKillPasses() []string {
	return []string{"up", "relaunch", "fork", "test", "device spawn", "state clear", "state save", "state restore", "state push", "net"}
}

// MemoryKillApplies says whether a device ended at its memory ceiling answers verb with its kill.
func MemoryKillApplies(verb *Verb) bool {
	return PauseApplies(verb) && !strings.HasPrefix(verb.Name, "_") && !slices.Contains(memoryKillPasses(), verb.Name)
}

// Refusal is the gate's answer for one call of verb on device: nil, or the memory-kill refusal with the line that starts the
// device again.
func (g *MemoryKillGate) Refusal(ctx context.Context, verb *Verb, device string) *Failure {
	if g == nil || g.Killed == nil || !MemoryKillApplies(verb) {
		return nil
	}
	kill, killed := g.killed(ctx, device)
	if !killed {
		return nil
	}
	now := time.Now
	if g.Now != nil {
		now = g.Now
	}
	named := "the device"
	if device != "" {
		named = "device " + device
	}
	when := ""
	if !kill.Ended.IsZero() {
		when = " " + agoText(now().Sub(kill.Ended)) + " (" + kill.Ended.UTC().Format(time.RFC3339) + ")"
	}
	size := ""
	switch {
	case kill.Peak > 0 && kill.Limit > 0:
		size = ": it reached " + status.HumanBytes(float64(kill.Peak)) + " of its " + status.HumanBytes(float64(kill.Limit)) + " memory limit"
	case kill.Limit > 0:
		size = ": its memory limit is " + status.HumanBytes(float64(kill.Limit))
	}
	f := Fail(ClassSession, fmt.Sprintf("the kernel ended %s at its memory ceiling%s%s. Every process of the device stopped with it, so %s cannot run on it; nothing was done",
		named, when, size, verb.Name))
	f.Step = AfterMemoryKill(kill.App, kill.Variant)
	f = f.For(wire.DeviceID(device)).WithText("reason", "out-of-memory")
	detail := map[string]any{"ended": nil, "peak_bytes": nil, "limit_bytes": nil, "app": nil, "session": nil}
	if !kill.Ended.IsZero() {
		detail["ended"] = float64(kill.Ended.UnixMilli()) / 1000
	}
	if kill.Peak > 0 {
		detail["peak_bytes"] = kill.Peak
	}
	if kill.Limit > 0 {
		detail["limit_bytes"] = kill.Limit
	}
	if kill.App != "" {
		detail["app"] = kill.App
	}
	if kill.Session != "" {
		detail["session"] = kill.Session
	}
	raw, err := json.Marshal(detail)
	if err != nil {
		return f
	}
	return f.With("memory_kill", raw)
}

// killed asks the host; a record it cannot read is no kill (the call goes on as before the gate).
func (g *MemoryKillGate) killed(ctx context.Context, device string) (ports.MemoryKill, bool) {
	kill, killed, err := g.Killed(ctx, model.DeviceID(device))
	return kill, killed && err == nil
}

// agoText is how long ago a time was, in the largest whole unit: "just now", "40 s ago", "12 min ago", "3 h ago", "2 days ago".
func agoText(d time.Duration) string {
	switch {
	case d < time.Second:
		return "just now"
	case d < time.Minute:
		return strconv.Itoa(int(d/time.Second)) + " s ago"
	case d < time.Hour:
		return strconv.Itoa(int(d/time.Minute)) + " min ago"
	case d < 48*time.Hour:
		return strconv.Itoa(int(d/time.Hour)) + " h ago"
	}
	return strconv.Itoa(int(d/(24*time.Hour))) + " days ago"
}

// AfterMemoryKill is the way on after the kernel ended a device at its memory ceiling: the account's memory, and the up that starts app again on
// the iOS that the device's launch, variant, ran.
func AfterMemoryKill(app, variant string) nextstep.Step {
	step := nextstep.Frostline("limits").Hint("limits shows your memory; then start the app again")
	if nextstep.IsName(app) {
		return step.Or(nextstep.Frostline(append([]string{"up", app}, lifecycle.RuntimeWords(variant)...)...))
	}
	return step.Or(nextstep.Frostline("app", "list"))
}

// memoryKillRefusal is the memory-kill gate's answer for one well-formed call (serveCall, beside the pause gate).
func (s *Server) memoryKillRefusal(verb *Verb, w *wire.Call) *Failure {
	return s.cfg.MemoryKill.Refusal(context.Background(), verb, string(w.Device))
}
