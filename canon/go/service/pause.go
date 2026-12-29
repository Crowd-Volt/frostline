package service

import (
	"context"
	"slices"
	"sync"
	"time"

	"frostline/api/wire"
	"frostline/domain/nextstep"
)

// PauseGate refuses a call on a paused device (`device pause`): the device's processes are stopped, so a call that reaches into
// them would only run out its deadline (or, with no deadline, wait for a resume). Every call that names a device is refused
// except pausePasses: the verbs that read what a device left, end it, or touch only the core's own records. A verb that is
// not on the list is refused, so a new verb is held to the gate until someone decides otherwise. The host's answer is kept
// pauseCacheFor per device, and pause and resume forget it (Forget), so a burst of calls asks once and the call after a resume
// is never refused from the cache. A device the host cannot judge is not refused: the call goes on as before.
type PauseGate struct {
	// Paused says whether the device ("" is the solo one) is paused now.
	Paused func(ctx context.Context, device string) (bool, error)
	// Now is the gate's clock (a test's); nil is time.Now.
	Now func() time.Time
	// Sleep puts a device that asked for it to sleep between its calls and wakes it for the next (sleep.go): such a device stands still
	// too, and Paused does not call it paused. nil: none sleeps.
	Sleep *Sleeper
	seen  map[string]pauseSeen
	// forgot counts Forget calls: an answer asked for before one is not kept, since it may be from before a pause or resume.
	forgot uint64
	mu     sync.Mutex
}

type pauseSeen struct {
	at     time.Time
	paused bool
}

// pauseCacheFor is how long the gate keeps the host's answer for one device.
const pauseCacheFor = 2 * time.Second

// pausePasses are the device calls that still run on a paused device: its end (down), what it left (autopsy, report, logs,
// status, device list), its snapshots' names (state list, state rm), pause and resume themselves, the box's own tools and the
// background devices' steps. None of them reaches the device's processes. The underscore verbs are not all the core's alone:
// serveCall refuses `_runtime` to every caller (a core step), custody refuses an agent `_supervise`, `_order-check` and
// `_read-run` of a run it does not own, and `_forward-*` are refused from restricted origins; all of them are safe on a
// stopped unit.
func pausePasses() []string {
	return []string{"down", "status", "logs", "device list", "device pause", "device resume", "autopsy", "report", "state list", "state rm",
		"doctor", "gc", "device trust", "device untrust", // the box and the next launch's files: a call naming no device is judged against the solo one
		"device hold", "device release", "device ask", // the core's book of who drives (Holds), never the device: a person gives back a stopped device too
		"_cache-build", "_cache-kick", "_ls-prep", "_warm-wait", // the background devices' (never paused: device pause refuses them)
		"_evidence", "_forward-agent", "_forward-ended", "_order-check", "_read-run", "_runtime", "_scrub", "_supervise", "_views-gc"}
}

// PauseApplies says whether a paused device refuses verb: every verb that names a device (its device_gate is not exempt) or
// reads its screen, except pausePasses.
func PauseApplies(verb *Verb) bool {
	if slices.Contains(pausePasses(), verb.Name) {
		return false
	}
	return verb.Guard.DeviceGate != "exempt" || settlesFirst(verb)
}

// Refusal is the gate's answer for one call of verb on device: nil, or the paused refusal with the resume line.
func (g *PauseGate) Refusal(ctx context.Context, verb *Verb, device string) *Failure {
	if g == nil || g.Paused == nil || !PauseApplies(verb) || !g.paused(ctx, device) {
		return nil
	}
	named := "the device"
	if device != "" {
		named = "device " + device
	}
	f := Fail(ClassSession, named+" is paused (frostline device pause): its processes are stopped, so "+verb.Name+" cannot run on it; nothing was done")
	f.Step = nextstep.Frostline("device", "resume")
	return f.For(wire.DeviceID(device)).WithText("reason", "paused")
}

func (g *PauseGate) paused(ctx context.Context, device string) bool {
	now := time.Now
	if g.Now != nil {
		now = g.Now
	}
	g.mu.Lock()
	if s, ok := g.seen[device]; ok && now().Sub(s.at) < pauseCacheFor {
		g.mu.Unlock()
		return s.paused
	}
	forgot := g.forgot
	g.mu.Unlock()
	paused, err := g.Paused(ctx, device)
	if err != nil {
		return false
	}
	g.mu.Lock()
	defer g.mu.Unlock()
	if g.forgot != forgot {
		return paused // a pause or resume answered meanwhile: this answer is the call's, not the next one's
	}
	if g.seen == nil {
		g.seen = map[string]pauseSeen{}
	}
	at := now()
	for d, s := range g.seen { // answers past their time are dropped, so the gate keeps only the devices in use
		if at.Sub(s.at) >= pauseCacheFor {
			delete(g.seen, d)
		}
	}
	g.seen[device] = pauseSeen{at: at, paused: paused}
	return paused
}

// Forget drops what the gate knows of device: pause and resume call it once systemd has answered.
func (g *PauseGate) Forget(device string) {
	if g == nil {
		return
	}
	g.mu.Lock()
	defer g.mu.Unlock()
	g.forgot++
	delete(g.seen, device)
}

// pausedRefusal is the pause gate's answer for one well-formed call the caller may make (serveCall, after custody and usage).
func (s *Server) pausedRefusal(verb *Verb, w *wire.Call) *Failure {
	return s.cfg.Pause.Refusal(context.Background(), verb, string(w.Device))
}
