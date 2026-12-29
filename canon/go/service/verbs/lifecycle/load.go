package lifecycleverbs

import (
	"context"
	"fmt"

	"frostline/domain/load"
	"frostline/service"
)

// addLoad adds the box's load readout (DESIGN-density-6-admission PR 1): the account's live launch units sampled over a
// second, counted active / idle / paused / background, the demand against the knee, the live guards and the memory floor.
// It decides nothing and never warns: a busy box is no fault. A core without a load reader, or a reading that fails, adds a
// row that says so and no `load`.
func (h *Doctor) addLoad(ctx context.Context, c *service.Request, res map[string]any) {
	if h.Load == nil || h.Sessions == nil || h.Judge == nil {
		return
	}
	row := map[string]any{"name": "load", "status": "ok", "fix": nil}
	all, err := h.load(ctx)
	var s load.Sample
	if err == nil {
		s, err = h.Load(ctx, h.loadUnits(ctx, all))
	}
	if err != nil {
		row["saw"] = "not read (" + err.Error() + ")"
	} else {
		r := load.Assess(&s)
		hideLoad(c, &r)
		row["saw"] = loadLine(&r)
		res["load"] = r
	}
	checks, _ := res["checks"].([]any)
	res["checks"] = append(checks, row)
}

// loadUnits are the live sessions' launch units with their role: the runtime's own background device is the shared-cache
// build (session bgcache-*) or one of its passes; LaunchServices prep is a pass; every other device is the account's.
func (r *Reads) loadUnits(ctx context.Context, all []*stored) []load.Unit {
	var out []load.Unit
	for _, s := range all {
		unit := str(s.doc, "unit")
		if !s.alive || terminal(str(s.doc, "state")) || unit == "" {
			continue
		}
		u := load.Unit{Device: s.device(), Name: unit, Role: load.RoleOf(s.device(), str(s.doc, "id"))}
		u.Paused = u.Role == load.RoleDevice && r.Paused != nil && r.Paused(ctx, u.Device)
		// one that is starting is priced as any other: it does not sleep before it is ready
		u.Sleeps = u.Role == load.RoleDevice && num(s.doc, sleepIdleField) > 0 && !starting(str(s.doc, "state"))
		u.Slept = u.Sleeps && !u.Paused && r.Slept != nil && r.Slept(ctx, u.Device)
		out = append(out, u)
	}
	return out
}

// loadLine is the readout as doctor's row says it.
func loadLine(r *load.Readout) string {
	line := fmt.Sprintf("%d active, %d idle, %d paused, %d background; demand %.2f of %.2f cores at the knee of %.4g CPUs; psi cpu some %.0f (knee %.0f); busy %.2f; %.1f GiB available, %.1f GiB headroom over the reserve",
		r.ActiveN, r.IdleN, r.PausedN, r.BackgroundN, r.DemandCores, r.KneeCores, r.Host.Usable(), r.Host.CPUSome, load.KneePSISome, r.Host.Busy,
		gibOf(r.Host.MemAvailable), gibOf(r.MemHeadroom))
	if r.Host.CPUsWhy != "" {
		line += "; " + r.Host.CPUsWhy
	}
	if r.ActiveN > 0 {
		line += fmt.Sprintf("; %d of %d active devices priced from their app's own figures, the rest from the prior", r.ModelledN, r.ActiveN)
	}
	if !r.UnderKnee {
		line += "; over the knee"
	}
	if r.Host.CPUSome >= load.KneePSISome && r.CPUPressure < load.KneePSISome {
		line += fmt.Sprintf("; that pressure holds no device: the CPUs are not taken, so a CPU limit holds what waits (your devices' own: %.0f)",
			r.Host.DevicesCPUSome)
	}
	if r.CacheBuilding {
		line += "; the shared cache is building, so a new device starts without it (about 3x the memory)"
	}
	if r.PressureUnread {
		line += "; /proc/pressure not readable"
	}
	return line
}

func gibOf(b int64) float64 { return float64(b) / (1 << 30) }
