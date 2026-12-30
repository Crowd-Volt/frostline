package load

import "fmt"

// Admission (DESIGN-density-6-admission §6, PR 3 of 3): whether one more device starts now, or waits in line and why. The
// memory floor and the count that the memory carries (Most) are the hard limits; the CPU knee and the start pace make a device wait,
// never fail. An administrator's FROSTLINE_MAX_DEVICES is a plain count on top, a lower one. The box's CPU pressure alone is its own reason (pressure): any process
// on the box, any account's, raises it, so it only delays a start for a bounded time and never refuses one (root's ruling
// on SEC-3049 F5); only the account's own demand over the knee (cpu) can.

// Reason is why a device waits.
type Reason string

// The reasons a device waits: the account's devices ask more CPU than the knee, the box's CPU pressure is over its knee
// while they do not, its memory is at the floor, too many devices are starting at once, or a count of devices is reached: the
// administrator's or the one that the memory carries (Most).
const (
	ReasonCPU      Reason = "cpu"
	ReasonPressure Reason = "pressure"
	ReasonMemory   Reason = "memory"
	ReasonStarting Reason = "starting"
	ReasonCount    Reason = "devices"
	// ReasonMachine is an up that waits for the machine itself: a phone without a name holds all of it (up --queue).
	ReasonMachine Reason = "machine"
)

// Want is the device asking to start and what the box already carries that the sample does not show yet.
type Want struct {
	// Most is the count that the box's memory carries, or the administrator opened; its zero value is none.
	Most Most
	// Predicted is the new device's cost: its app's figures from the cost model, else the prior (uncached while the
	// shared cache builds).
	Predicted Prediction
	// Coming is memory that devices already starting will still take beyond what their units hold now.
	Coming int64
	// Starting is how many devices are starting now.
	Starting int
	// Pending is devices admitted whose session is not written yet (a burst of ups that asked together), and their predicted
	// memory and CPU: each counts as starting.
	Pending      int
	PendingAnon  int64
	PendingCores float64
	// Devices is how many of the box's own (non-background) devices are up.
	Devices int
	// Cap is the administrator's FROSTLINE_MAX_DEVICES; 0 is none.
	Cap int
}

// Decision is the answer: start now, or wait for Reason (Why says it in words). Readout is the box as judged. Preempt is what
// the device does to the runtime's own background work (the shared-cache build or its pass) to start: PreemptPause when it fits
// once that work stops growing (paused for the device's life, resumed after), PreemptStop for a first device that fits only
// without that work's memory too (stopped, and started again after the device's down). Root 12-16: no box refuses a first up
// because of our own background build.
type Decision struct {
	Reason  Reason  `json:"reason,omitempty"`
	Why     string  `json:"why,omitempty"`
	Preempt string  `json:"preempt,omitempty"`
	Readout Readout `json:"load"`
	Admit   bool    `json:"admit"`
}

// What a starting device does to the runtime's background work (Decision.Preempt).
const (
	PreemptPause = "pause"
	PreemptStop  = "stop"
)

// memoryFix is what frees the memory when the runtime's own background work holds part of it. bg-idle 12-18: the action's
// recording was refused "0.0 GiB is free over the reserve of 8.4 GiB" while the suite's device was still up beside the
// shared-cache build; as the account's first device it would have stopped the build (Admit's PreemptStop).
func memoryFix(r *Readout, first bool, free, need int64) string {
	switch {
	case !first && r.PausableAnon > 0 && free+r.Pausable+r.PausableAnon >= need:
		return "; your other devices keep the shared-cache build running: wait for it (frostline wait --for cache-ready), or take down the ones " +
			"you no longer need"
	case r.BgReserve > 0:
		return "; the shared-cache build holds part of it: wait for it (frostline wait --for cache-ready)"
	}
	return ""
}

// StartPace is how many devices may start at once on a box that may use cpus: a burst of starts is what makes first frame slow
// (MEASURED, lab, 8 vCPUs: `up` p50 18 s for 10 at once against 8-9 s for one). A quarter of the CPUs, at least 2, and at
// least 4 from 8 CPUs on. MEASURED 12-23, lab, 8 vCPUs, with a pace of 2, 3 and 4: 12 asked for at once are all up after 45, 35 and
// 28 s; the middle tap of 8 devices at work while 4 more start takes 776, 785 and 847 ms (root's limit: 15 % over a pace of 2).
func StartPace(cpus float64) int {
	if cpus >= 8 {
		return max(4, int(cpus/4))
	}
	return 2
}

// Admit judges one more device on the sampled box. The order is the order of what no wait elsewhere fixes first: the
// administrator's count, then memory, then the start pace, then CPU.
func Admit(s *Sample, w *Want) Decision {
	r := Assess(s)
	r.ReadoutOnly = false
	d := Decision{Readout: r, Admit: true}
	free := r.MemHeadroom - w.Coming - w.PendingAnon
	// Background work holds a reserve for what it will still take. The runtime's own background device pauses while a
	// foreground device runs and a paused unit takes nothing more, so a device that fits without its reserve starts and pauses
	// it. Its pages stay in memory while it is paused (MEASURED onboarding-3, 2 vCPU / 7.7 GiB: the builder left 1.9 GiB
	// available), so a first device (none of the account's up or starting) that fits only without them stops it instead
	// (MEASURED onboarding-2 and -3, .42 and .43: "the box is full: 0.0 GiB is free over the reserve of 6.7 GiB" for a named
	// device beside a build holding 1.5 GiB).
	first := r.ActiveN+r.IdleN+r.PausedN+w.Devices+w.Starting+w.Pending == 0
	preempt := ""
	switch need := w.Predicted.AnonBytes; {
	case free >= need:
	case r.Pausable > 0 && free+r.Pausable >= need:
		preempt, free = PreemptPause, free+r.Pausable
	case first && r.PausableAnon > 0 && free+r.Pausable+r.PausableAnon >= need:
		preempt, free = PreemptStop, free+r.Pausable+r.PausableAnon
	}
	starting, asked := w.Starting+w.Pending, r.DemandCores+w.PendingCores
	switch {
	case w.Cap > 0 && w.Devices+w.Pending >= w.Cap:
		d.Reason, d.Why = ReasonCount, fmt.Sprintf("the administrator's FROSTLINE_MAX_DEVICES=%d devices are up", w.Cap)
	case w.Most.N > 0 && w.Devices+w.Pending >= w.Most.N:
		d.Reason, d.Why = ReasonCount, w.Most.why(w.Devices+w.Pending, w.Starting+w.Pending)
	case free < w.Predicted.AnonBytes:
		d.Reason, d.Why = ReasonMemory, fmt.Sprintf("%.1f GiB is free over the reserve of %.1f GiB and a device of this app takes about %.1f GiB",
			gibs(max(0, free)), gibs(r.MemReserve+r.BgReserve), gibs(w.Predicted.AnonBytes))+memoryFix(&r, first, free, w.Predicted.AnonBytes)
	case starting >= StartPace(s.Host.Usable()):
		d.Reason, d.Why = ReasonStarting, fmt.Sprintf("%d devices are starting (at most %d at once on %.4g CPUs%s)", starting,
			StartPace(s.Host.Usable()), s.Host.Usable(), fewerCPUs(&s.Host))
	case asked > 0 && asked+w.Predicted.DemandCores > r.KneeCores: // with nobody to wait for, a wait frees no CPU: the first one starts
		d.Reason, d.Why = ReasonCPU, fmt.Sprintf("the running devices ask %.2f cores and this one about %.2f, over the knee of %.2f",
			asked, w.Predicted.DemandCores, r.KneeCores)+fewerCPUs(&s.Host)
	case !r.UnderKnee: // the demand guard is the case above: what is over here is the box's pressure, not this account
		d.Reason, d.Why = ReasonPressure, pressed(&s.Host)+fewerCPUs(&s.Host)+": "+overGuards(r.Guards)
	}
	d.Admit = d.Reason == ""
	if d.Admit && preempt != "" {
		d.Preempt = preempt
		d.Why = fmt.Sprintf("the shared-cache build %s: without it %.1f GiB is free over the reserve of %.1f GiB and a device "+
			"of this app takes about %.1f GiB", map[string]string{PreemptPause: "pauses while this device runs and resumes after",
			PreemptStop: "stops and starts again after this device's down"}[preempt], gibs(free), gibs(r.MemReserve+r.BgReserve-r.Pausable),
			gibs(w.Predicted.AnonBytes))
	}
	return d
}

// fewerCPUs names the limit behind a number that is smaller than the box looks.
func fewerCPUs(h *Host) string {
	if h.CPUsWhy == "" {
		return ""
	}
	return "; " + h.CPUsWhy
}

// pressed says whose CPU pressure holds the device and how busy the box's CPUs were, when a window measured it.
func pressed(h *Host) string {
	switch {
	case h.WindowS > 0 && h.Busy < BusyFull:
		return fmt.Sprintf("your devices wait for CPU, though only %.0f%% of the box's is in use (a CPU limit on them?)", 100*h.Busy)
	case h.WindowS > 0:
		return fmt.Sprintf("the box's CPU is under pressure from any of its processes, %.0f%% of it in use", 100*h.Busy)
	}
	return "the box's CPU is under pressure from any of its processes"
}

func overGuards(gs []Guard) string {
	out := ""
	for _, g := range gs {
		if !g.Over {
			continue
		}
		if out != "" {
			out += ", "
		}
		out += fmt.Sprintf("%s %.2f (knee %.2f)", g.Name, g.Value, g.Limit)
	}
	return out
}

func gibs(b int64) float64 { return float64(b) / gib }
