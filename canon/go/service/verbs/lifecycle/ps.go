package lifecycleverbs

import (
	"context"
	"errors"
	"fmt"
	"slices"
	"strconv"
	"strings"
	"time"

	"frostline/api/wire"
	"frostline/domain/lifecycle"
	"frostline/domain/nextstep"
	"frostline/domain/status"
	"frostline/service"
)

// psDeadline bounds the device-process query (frostline_commands/host_reads.ps: 5 s).
const psDeadline = 5 * time.Second

// Ps serves `frostline device list` (frostline_commands/host_reads.ps and frostline_ps.table): what is up, whose, how old, and which
// device processes belong to no live session. Processes are found through the cgroup tree (the device units and the served
// slices), never by walking /proc (root ruling 4, 11-28).
type Ps struct{ Reads }

// leftoverWords are what to do about processes of no live session. They end by themselves, and nobody can tell from here whose one that stays
// is: no command ends them.
func leftoverWords(pids []int) string {
	var words []string
	for _, p := range pids {
		words = append(words, strconv.Itoa(p))
	}
	return "these processes belong to no live session and usually end within a minute of `down`: one that stays is for the administrator of the " +
		"machine to end, by its exact PID (" + strings.Join(words, ", ") + ")"
}

// leftoverNext is the step after an answer with such processes.
func leftoverNext(pids []int) nextstep.Step {
	return nextstep.Frostline("doctor").Hint("it names them; " + leftoverWords(pids))
}

// stopByName is the way on of a list of devices that are up. Which of them nobody needs is the reader's to say, so no command stops one.
func stopByName() nextstep.Step {
	return nextstep.Words("`down` with a device's name stops it once nobody needs it, and with --wait it checks that nothing is left")
}

// scope is the cgroups ps looks in: the core's own account's.
func (h *Ps) scope() lifecycle.ProcScope {
	return lifecycle.ProcScope{UIDs: []uint32{h.ServiceUID}, AllServed: true}
}

// Handle answers one `_ps` call: the core's own process query. The Python runtime asks it, after a device stops, for the processes that
// are left over and the live devices' prefixes (frostline_sessions.scan and live); no person types it. `device list` carries the
// devices of it, and `doctor` is where a person reads the leftovers (Leftover).
func (h *Ps) Handle(ctx context.Context, c *service.Request) (service.Reply, error) {
	started := h.now()
	all, err := h.load(ctx)
	if err != nil {
		return service.Reply{}, failure(wire.CodeDeviceFailure, "the device's session records could not be read; nothing was done")
	}
	var live []*stored
	for _, s := range all {
		if !terminal(str(s.doc, "state")) && s.alive {
			live = append(live, s)
		}
	}
	qctx, cancel := context.WithTimeout(ctx, psDeadline)
	defer cancel()
	procs, err := h.Procs(qctx, h.scope())
	if errors.Is(err, lifecycle.ErrProcDeadline) || qctx.Err() != nil {
		return psFailure(c, service.ClassTimeout, "process inspection did not finish within 5 seconds", nextstep.Frostline("doctor").Hint("it inspects them again")), nil
	}
	if err != nil {
		return psFailure(c, service.ClassInternal, "cannot inspect the host process table", nextstep.Frostline("doctor")), nil
	}
	now := float64(h.now().UnixNano()) / 1e9
	devices, leftover := h.table(live, procs, now)
	if c.RunOwnerOnly {
		leftover = []map[string]any{} // no readable provenance for a path with no authorized session (Code Mode never has one)
	}
	for _, d := range devices {
		if fw := h.forwards(d); len(fw) > 0 {
			d["forwards"] = fw
		}
	}
	liveCount := 0
	for _, d := range devices {
		if d["internal"] != true {
			liveCount++
		}
	}
	res := map[string]any{"ok": true, "devices": devices, "live": liveCount, "leftover": leftover, "clean": len(leftover) == 0}
	res["status"] = "empty"
	if len(devices) > 0 || len(leftover) > 0 {
		res["status"] = "running"
	}
	if res["status"] == "empty" {
		h.launchFailed(c, all, res)
	}
	if len(leftover) > 0 {
		var pids []int
		for _, l := range leftover {
			p, _ := l["pids"].([]int)
			pids = append(pids, p[:min(len(p), 6)]...)
		}
		res["next"] = leftoverNext(pids)
	} else if len(devices) > 0 && res["next"] == nil {
		res["next"] = stopByName()
	}
	return h.reply(c, "_ps", started, res, func(m status.Marks) []string {
		return []string{fmt.Sprintf("%s ps · live %d, clean %s", m.OK, liveCount, pyBool(len(leftover) == 0))}
	})
}

func pyBool(b bool) string {
	if b {
		return "True"
	}
	return "False"
}

// leftover is what `ps` told of the device processes that belong to no live session, by prefix, with the words that say what to do
// about them (`fix`, empty when nothing is left). `frostline device list` no longer lists them: they are a host check, and
// `frostline doctor` is where they belong (SURFACE-V2 section 2d). It reads the live sessions and the cgroup tree, as `ps` did,
// and answers ErrProcDeadline when the process table could not be read in time.
func (h *Ps) leftover(ctx context.Context) (leftover []map[string]any, fix string, err error) {
	all, err := h.load(ctx)
	if err != nil {
		return nil, "", err
	}
	var live []*stored
	for _, s := range all {
		if !terminal(str(s.doc, "state")) && s.alive {
			live = append(live, s)
		}
	}
	qctx, cancel := context.WithTimeout(ctx, psDeadline)
	defer cancel()
	procs, err := h.Procs(qctx, h.scope())
	if errors.Is(err, lifecycle.ErrProcDeadline) || qctx.Err() != nil {
		return nil, "", lifecycle.ErrProcDeadline
	}
	if err != nil {
		return nil, "", err
	}
	_, leftover = h.table(live, procs, float64(h.now().UnixNano())/1e9)
	if len(leftover) == 0 {
		return leftover, "", nil
	}
	var pids []int
	for _, l := range leftover {
		p, _ := l["pids"].([]int)
		pids = append(pids, p[:min(len(p), 6)]...)
	}
	return leftover, leftoverWords(pids), nil
}

// launchFailed is `ps`'s answer for an empty box whose selected device's last launch failed (not orphaned, readable).
func (h *Ps) launchFailed(c *service.Request, all []*stored, res map[string]any) {
	key := string(c.Device)
	if key == "" {
		key = soloKey
	}
	for _, s := range all {
		if s.key != key {
			continue
		}
		state := str(s.doc, "state")
		exited := truthy(s.doc["app_exited_before_ui"]) // the time it was noticed
		failed := state == "failed" || ((state == "launching" || state == "ready") && exited)
		judge := h.Judge()
		orphaned := !terminal(state) && judge.Judge(&s.rec) != service.Alive
		if failed && !orphaned {
			res["status"] = "launch-failed"
			res["launch_failure"] = map[string]any{"session": nilIfEmpty(str(s.doc, "id")), "device": nilIfEmpty(s.device())}
			res["next"] = nextstep.Frostline("autopsy")
		}
		return
	}
}

// table is frostline_ps.table: each live device with its age, time left and process count; the processes whose prefix
// belongs to no live session, grouped by prefix.
func (h *Ps) table(live []*stored, procs []lifecycle.DeviceProc, now float64) ([]map[string]any, []map[string]any) {
	byPrefix := map[string][]lifecycle.DeviceProc{}
	for _, p := range procs {
		byPrefix[p.Folder] = append(byPrefix[p.Folder], p)
	}
	livePrefix := map[string]bool{}
	devices := []map[string]any{}
	for _, s := range live {
		prefix := str(s.doc, "prefix")
		if prefix != "" {
			livePrefix[prefix] = true
		}
		count, pids := 0, []int{}
		if prefix != "" {
			count = len(byPrefix[prefix])
			for _, p := range byPrefix[prefix] {
				pids = append(pids, p.PID)
			}
			slices.Sort(pids)
		}
		dname := s.device()
		var app any
		if a, ok := s.doc["app"].(map[string]any); ok && str(a, "app_name") != "" {
			app = str(a, "app_name")
		}
		row := map[string]any{"device": nilIfEmpty(dname), "owner": nil, "session": nilIfEmpty(str(s.doc, "id")), "app": app,
			"state": nilIfEmpty(str(s.doc, "state")), "age_s": nil, "remaining_s": nil, "processes": count, "pids": pids, "prefix": nilIfEmpty(prefix),
			"supervisor_pid": s.doc["supervisor_pid"]}
		if t, ok := s.doc["t_up"].(float64); ok && t != 0 {
			row["age_s"] = round1(now - t)
		}
		if t, ok := s.doc["bound_end"].(float64); ok && t != 0 {
			row["remaining_s"] = round1(t - now)
		}
		if dname == bgDevice || dname == lsDevice {
			row["internal"] = true
		}
		if unclaimedStandby(s.doc, s.alive) { // the device list's mark (devices.go): the background read counts it apart from devices up
			row["standby"] = true
		}
		devices = append(devices, row)
	}
	prefixes := make([]string, 0, len(byPrefix))
	for p := range byPrefix {
		prefixes = append(prefixes, p)
	}
	// Python sorts by str(prefix), a missing prefix being "None"
	slices.SortFunc(prefixes, func(a, b string) int { return strings.Compare(sortKey(a), sortKey(b)) })
	leftover := []map[string]any{}
	for _, prefix := range prefixes {
		if livePrefix[prefix] {
			continue
		}
		ps := byPrefix[prefix]
		pids, names := []int{}, map[string]int{}
		var oldest *float64
		for _, p := range ps {
			pids = append(pids, p.PID)
			names[p.Comm]++
			if p.AgeS != nil && (oldest == nil || *p.AgeS > *oldest) {
				oldest = p.AgeS
			}
		}
		slices.Sort(pids)
		row := map[string]any{"prefix": nilIfEmpty(prefix), "pids": pids, "count": len(ps), "names": names, "oldest_s": nil}
		if oldest != nil {
			row["oldest_s"] = *oldest
		}
		leftover = append(leftover, row)
	}
	return devices, leftover
}

func sortKey(prefix string) string {
	if prefix == "" {
		return "None"
	}
	return prefix
}

// forwards is the forwards of a device as ps shows them.
func (h *Ps) forwards(row map[string]any) []map[string]any {
	device, _ := row["device"].(string)
	var out []map[string]any
	for _, f := range h.Forwards(device) {
		out = append(out, map[string]any{"id": f.ID, "reach": f.Reach, "name": f.Name, "name_mapped": f.NameMapped})
	}
	return out
}
