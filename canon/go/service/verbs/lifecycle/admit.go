package lifecycleverbs

import (
	"context"
	"fmt"
	"os"
	"strconv"
	"strings"
	"sync"
	"time"

	"frostline/api/wire"
	"frostline/domain/lifecycle"
	"frostline/domain/load"
	"frostline/domain/status"
	"frostline/internal/events"
	"frostline/schema"
	"frostline/service"
)

// Admit serves `_admit` (DESIGN-density-6-admission PR 3): whether one more device of an app starts now on this box, or waits
// in line and why. The Python runtime asks it from `up` before a launch (frostline_core.capacity_check); no person types it.
// It samples the box and the account's launch units as doctor's load readout does, prices the new device from the per-app
// cost model (uncached while the shared cache builds), and judges with load.Admit. A host without a load reader admits: the
// box's own limits (memory floor, disk) still hold at launch.
//
// An up that asks with --hold and is admitted keeps its place: until its session is written, the up ends, or grantHold
// passes, it counts as a starting device with its predicted memory and CPU. So ups that ask together are paced and kept under
// the knee one by one, not all judged against the box before any of them started. The places live in this core's memory: an account's own
// core, so no other account can see, add or end them, and nothing is left on disk.
type Admit struct {
	granted map[string]grant // device -> its held place
	// Inode and Runs know the up that holds a place by its pid and pidfs inode (events.Inode, events.Runs; nil is those): a
	// place ends when its up does.
	Inode func(pid int) (uint64, bool)
	Runs  func(pid int, ino uint64) bool
	// Line is where the ups told to wait are noted, for `device list`; nil notes none.
	Line *Line
	Reads
	mu sync.Mutex
}

// grant is a place held by an admitted up: when, and what its device is predicted to take.
type grant struct {
	at   time.Time
	cost load.Prediction
	pid  int    // the up that asked (the caller's pid from the socket); 0 when not known
	ino  uint64 // its pidfs inode; 0 when not known, and then only grantHold ends the place
}

// grantHold bounds a held place whose session never appears and whose up is not known to have ended (the up failed before
// writing it, or its pid was not known). MEASURED (lab, 8 vCPUs, 16
// ups at once): admission to a written session took 2-12 s.
const grantHold = 2 * time.Minute

// startingHold bounds how long a starting device counts against its account's start pace and CPU. MEASURED
// (lab, 8 vCPUs, 16 ups at once): every device reached ready in 101-194 s.
const startingHold = 10 * time.Minute

// startedAt is when a starting device's current start began: the latest of its up (t_up), a relaunch (relaunch_t0) and a
// warm-pool claim (standby.claimed_at), each when it is a positive number. A relaunch and a claim keep the old t_up
func startedAt(doc map[string]any) float64 {
	at := max(num(doc, "t_up"), num(doc, "relaunch_t0"))
	if sb, ok := doc["standby"].(map[string]any); ok {
		at = max(at, num(sb, "claimed_at"))
	}
	return at
}

// starting says a device is before its first UI (frostline_core.BOOTING_STATES).
func starting(state string) bool {
	switch state {
	case "booting", "launching", lifecycle.StateLaunchPending, "relaunching":
		return true
	}
	return false
}

// Handle answers one `_admit` call.
func (h *Admit) Handle(ctx context.Context, c *service.Request) (service.Reply, error) {
	started := h.now()
	args, _ := typedArgs[schema.InternalAdmitArgs](c.Args)
	res := map[string]any{"ok": true, "admit": true}
	if h.Load == nil {
		res["note"] = "this host has no load reader"
		return h.reply(c, "_admit", started, res, admitLines(res))
	}
	all, err := h.load(ctx)
	if err != nil {
		return service.Reply{}, failure(wire.CodeDeviceFailure, "the device's session records could not be read; nothing was done")
	}
	self := ""
	if args != nil && args.ForDevice != nil {
		self = *args.ForDevice
	}
	var mine []*stored
	for _, s := range all {
		if s.device() != self {
			mine = append(mine, s)
		}
	}
	sample, err := h.Load(ctx, h.loadUnits(ctx, mine))
	if err != nil {
		return service.Reply{}, failure(wire.CodeDeviceFailure, "the box's load could not be read: "+err.Error())
	}
	h.mu.Lock()
	defer h.mu.Unlock()
	w, stuck := h.want(ctx, args, &sample, mine, started)
	h.pending(&w, self, mine, started)
	d := load.Admit(&sample, &w)
	hold := args != nil && args.Hold != nil && *args.Hold // an up in line; any other ask only looks
	if d.Admit && hold {
		h.Line.leave(self)
		g := grant{at: started, cost: w.Predicted, pid: int(c.Principal.PID)}
		if ino, ok := h.inode(g.pid); ok {
			g.ino = ino
		}
		h.granted[self] = g
	}
	res["admit"], res["load"], res["predicted"] = d.Admit, d.Readout, w.Predicted
	if !d.Admit {
		res["reason"], res["why"] = d.Reason, d.Why
	}
	if d.Preempt != "" { // the up pauses or stops the box's background work (load.Decision.Preempt)
		res["preempt"], res["why"] = d.Preempt, d.Why
	}
	if len(stuck) > 0 { // SEC-3049 E1: a launch that never got going holds nothing, and the wait says who it is
		res["stuck"] = stuck
		if !d.Admit {
			res["why"] = fmt.Sprintf("%s; starting for over %d min and not counted (if stuck: frostline down %s): %s", d.Why,
				int(startingHold.Minutes()), stuck[0], strings.Join(stuck, ", "))
		}
	}
	if w.Cap > 0 {
		res["max_devices"] = w.Cap
	}
	if !d.Admit && hold {
		in := inLine{asked: started, reason: d.Reason, why: str(res, "why"), pid: int(c.Principal.PID)}
		in.ino, _ = h.inode(in.pid)
		h.Line.wait(self, &in)
	}
	return h.reply(c, "_admit", started, res, admitLines(res))
}

// want is the new device and what the box carries that the sample does not show yet: devices starting, the memory they
// will still take beyond what their units hold, and the CPU of those the readout does not count as active yet. A device
// whose current start (startedAt) began longer than startingHold ago is not counted (SEC-3049 E1: a hung launch held the
// account's start slots and cores for good); one in launch-pending is returned by name so a wait can say so.
func (h *Admit) want(ctx context.Context, args *schema.InternalAdmitArgs, s *load.Sample, mine []*stored, now time.Time) (load.Want, []string) {
	key := load.Key{}
	if args != nil && args.Bundle != nil && args.Build != nil {
		key.Bundle, key.Build = *args.Bundle, *args.Build
	}
	if args != nil && args.Uncached != nil && *args.Uncached {
		key.Uncached = true // up says so: an opt-in runtime (up --runtime) has no shared cache
	}
	byUnit := map[string]*load.UnitSample{}
	for i := range s.Units {
		u := &s.Units[i]
		byUnit[u.Name] = u
		key.Uncached = key.Uncached || u.Role == load.RoleBuild
	}
	w, stuck := load.Want{Cap: operatorCap()}, []string(nil)
	if h.Price != nil {
		w.Predicted = h.Price(ctx, key)
	} else {
		w.Predicted = load.Predict(key, load.Figures{}, load.Basis{})
	}
	for _, st := range mine {
		state := str(st.doc, "state")
		if !st.alive || terminal(state) || load.RoleOf(st.device(), str(st.doc, "id")) != load.RoleDevice {
			continue
		}
		w.Devices++
		if !starting(state) {
			continue
		}
		if at := startedAt(st.doc); at > 0 && now.Sub(time.Unix(0, int64(at*1e9))) > startingHold {
			if state == lifecycle.StateLaunchPending { // SEC-3049 G1: only the state whose own next step is `frostline down`
				stuck = append(stuck, st.device())
			}
			continue
		}
		w.Starting++
		expect, cores := w.Predicted.AnonBytes, w.Predicted.DemandCores
		u := byUnit[str(st.doc, "unit")]
		if u != nil && u.Predicted != nil {
			expect, cores = u.Predicted.AnonBytes, u.Predicted.DemandCores
		}
		// Its CPU, until the readout counts it: lab 5 12-14, a wave of cached starts each saw the box before the others'
		// CPU showed (16 active, 12.7 cores asked of a 10.96 knee).
		if u == nil || !u.CountsCPU() {
			w.PendingCores += cores
		}
		held := int64(0)
		if u != nil {
			held = u.AnonBytes
		}
		w.Coming += max(0, expect-held)
	}
	return w, stuck
}

// pending adds the places other ups hold to w, and lets go of those whose session is written (it counts as a device now)
// or that are older than grantHold. The asking device's own place is never counted: it asks again for itself.
func (h *Admit) pending(w *load.Want, self string, mine []*stored, now time.Time) {
	if h.granted == nil {
		h.granted = map[string]grant{}
	}
	written := map[string]bool{}
	for _, st := range mine {
		if st.alive && !terminal(str(st.doc, "state")) {
			written[st.device()] = true
		}
	}
	for dev, g := range h.granted {
		switch {
		case written[dev] || now.Sub(g.at) > grantHold || g.ino != 0 && !h.runs(g.pid, g.ino):
			delete(h.granted, dev)
		case dev != self:
			w.Pending++
			w.PendingAnon += g.cost.AnonBytes
			w.PendingCores += g.cost.DemandCores
		}
	}
}

func (h *Admit) inode(pid int) (uint64, bool) {
	if h.Inode != nil {
		return h.Inode(pid)
	}
	return events.Inode(pid)
}

func (h *Admit) runs(pid int, ino uint64) bool {
	if h.Runs != nil {
		return h.Runs(pid, ino)
	}
	return events.Runs(pid, ino)
}

// operatorCap is the administrator's FROSTLINE_MAX_DEVICES=N on the core's unit: a plain count of devices; 0 is none.
func operatorCap() int {
	n, err := strconv.Atoi(os.Getenv("FROSTLINE_MAX_DEVICES"))
	if err != nil || n < 0 {
		return 0
	}
	return n
}

func admitLines(res map[string]any) func(status.Marks) []string {
	return func(m status.Marks) []string {
		if res["admit"] == true {
			return []string{m.OK + " admit"}
		}
		return []string{fmt.Sprintf("%s wait (%v): %v", m.Warn, res["reason"], res["why"])}
	}
}
