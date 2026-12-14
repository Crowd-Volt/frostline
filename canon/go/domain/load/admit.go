package load

import "fmt"

// Admission (DESIGN-density-6-admission §6, PR 3 of 3): whether one more device starts now, or waits in line and why. The
// memory floor is the only hard limit; the CPU knee and the start pace make a device wait, never fail. An administrator's
// FROSTLINE_MAX_DEVICES is a plain count on top. The box's CPU pressure alone is its own reason (pressure): any process
// on the box, any account's, raises it, so it only delays a start for a bounded time and never refuses one (root's ruling
// on SEC-3049 F5); only the account's own demand over the knee (cpu) can.

// Reason is why a device waits.
type Reason string

// The reasons a device waits: the account's devices ask more CPU than the knee, the box's CPU pressure is over its knee
// while they do not, its memory is at the floor, too many devices are starting at once, or the administrator's device
// count is reached.
const (
	ReasonCPU      Reason = "cpu"
	ReasonPressure Reason = "pressure"
	ReasonMemory   Reason = "memory"
	ReasonStarting Reason = "starting"
	ReasonCount    Reason = "devices"
)

// Want is the device asking to start and what the box already carries that the sample does not show yet.
type Want struct {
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

// Decision is the answer: start now, or wait for Reason (Why says it in words). Readout is the box as judged.
type Decision struct {
	Reason  Reason  `json:"reason,omitempty"`
	Why     string  `json:"why,omitempty"`
	Readout Readout `json:"load"`
	Admit   bool    `json:"admit"`
}

// StartPace is how many devices may start at once on a box of vcpus: a burst of starts is what makes first frame slow
// (MEASURED, lab, 8 vCPUs: `up` p50 18 s for 10 at once against 8-9 s for one). Root's ruling 2 of 2026-12-14.
func StartPace(vcpus int) int { return max(2, vcpus/4) }

// Admit judges one more device on the sampled box. The order is the order of what no wait elsewhere fixes first: the
// administrator's count, then memory, then the start pace, then CPU.
func Admit(s *Sample, w *Want) Decision {
	r := Assess(s)
	r.ReadoutOnly = false
	d := Decision{Readout: r, Admit: true}
	free := r.MemHeadroom - w.Coming - w.PendingAnon
	starting, asked := w.Starting+w.Pending, r.DemandCores+w.PendingCores
	switch {
	case w.Cap > 0 && w.Devices+w.Pending >= w.Cap:
		d.Reason, d.Why = ReasonCount, fmt.Sprintf("the administrator's FROSTLINE_MAX_DEVICES=%d devices are up", w.Cap)
	case free < w.Predicted.AnonBytes:
		d.Reason, d.Why = ReasonMemory, fmt.Sprintf("%.1f GiB is free over the reserve of %.1f GiB and a device of this app takes about %.1f GiB",
			gibs(max(0, free)), gibs(r.MemReserve+r.BgReserve), gibs(w.Predicted.AnonBytes))
	case starting >= StartPace(s.Host.VCPUs):
		d.Reason, d.Why = ReasonStarting, fmt.Sprintf("%d devices are starting (at most %d at once on %d vCPUs)", starting,
			StartPace(s.Host.VCPUs), s.Host.VCPUs)
	case asked+w.Predicted.DemandCores > r.KneeCores:
		d.Reason, d.Why = ReasonCPU, fmt.Sprintf("the running devices ask %.2f cores and this one about %.2f, over the knee of %.2f",
			asked, w.Predicted.DemandCores, r.KneeCores)
	case !r.UnderKnee: // the demand guard is the case above: what is over here is the box's pressure, not this account
		d.Reason, d.Why = ReasonPressure, "the box's CPU is under pressure from any of its processes: "+overGuards(r.Guards)
	}
	d.Admit = d.Reason == ""
	return d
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
