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
	"frostline/domain/status"
	"frostline/service"
	"frostline/service/authz"
)

// psDeadline bounds the device-process query (frostline_commands/host_reads.ps: 5 s).
const psDeadline = 5 * time.Second

// Ps serves `frostline ps` (frostline_commands/host_reads.ps and frostline_ps.table): what is up, whose, how old, and which
// device processes belong to no live session. Processes are found through the cgroup tree (the device units and the served
// slices), never by walking /proc (root ruling 4, 11-28).
type Ps struct{ Reads }

// leftoverNext is frostline_ps.leftover_next.
func leftoverNext(pids []int) string {
	var words []string
	for _, p := range pids {
		words = append(words, strconv.Itoa(p))
	}
	return "these processes belong to no live session. Usually they end within a minute of `down`; if they stay: " +
		"frostline doctor   (it names them), and kill by exact PID as the service user: kill " + strings.Join(words, " ")
}

// scope is the cgroups a caller's ps looks in.
func (h *Ps) scope(w who) lifecycle.ProcScope {
	sc := lifecycle.ProcScope{UIDs: []uint32{h.ServiceUID}}
	if w.Account == "" {
		sc.AllServed = true
		return sc
	}
	if uid, ok, err := h.Facts.UID(w.Account); err == nil && ok {
		sc.ServedUIDs = []uint32{uid}
		if w.Admin || !w.Team {
			sc.UIDs = append(sc.UIDs, uid)
		}
	}
	return sc
}

// Handle answers one ps call.
func (h *Ps) Handle(ctx context.Context, c *service.Request) (service.Reply, error) {
	started := h.now()
	w := h.who(c)
	all, err := h.load(ctx)
	var owners ownerBook
	if err == nil {
		owners, err = h.owners(ctx, w)
	}
	if err != nil {
		return service.Reply{}, failure(wire.CodeDeviceFailure, "the device's session records could not be read; nothing was done")
	}
	var live []*stored
	for _, s := range all {
		if !terminal(str(s.doc, "state")) && s.alive && h.readDenial(c, w, s, owners) == nil {
			live = append(live, s)
		}
	}
	qctx, cancel := context.WithTimeout(ctx, psDeadline)
	defer cancel()
	procs, err := h.Procs(qctx, h.scope(w))
	if errors.Is(err, lifecycle.ErrProcDeadline) || qctx.Err() != nil {
		return fail(c, "ps", wire.CodeDeadline, "timeout", "process inspection did not finish within 5 seconds", "process-inspection", "retry frostline ps", 5), nil
	}
	if err != nil {
		return fail(c, "ps", wire.CodeDeviceFailure, "internal", "cannot inspect the host process table", "process-inspection", "frostline doctor", 22), nil
	}
	now := float64(h.now().UnixNano()) / 1e9
	devices, leftover := h.table(live, procs, owners, w, now)
	if w.Team && w.Account != "" || c.RunOwnerOnly {
		leftover = []map[string]any{} // no readable provenance for a path with no authorized session (Code Mode never has one)
	}
	for _, d := range devices {
		if fw := h.forwards(d, w, owners); len(fw) > 0 {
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
		h.launchFailed(c, w, all, owners, res)
	}
	if len(leftover) > 0 {
		var pids []int
		for _, l := range leftover {
			p, _ := l["pids"].([]int)
			pids = append(pids, p[:min(len(p), 6)]...)
		}
		res["next"] = leftoverNext(pids)
	} else if len(devices) > 0 && res["next"] == nil {
		res["next"] = "frostline down --all --wait   (stops your devices and checks nothing is left)"
	}
	return h.reply(c, "ps", started, res, func(m status.Marks) []string {
		return []string{fmt.Sprintf("%s ps · live %d, clean %s", m.OK, liveCount, pyBool(len(leftover) == 0))}
	})
}

func pyBool(b bool) string {
	if b {
		return "True"
	}
	return "False"
}

// launchFailed is `ps`'s answer for an empty box whose selected device's last launch failed (not orphaned, readable).
func (h *Ps) launchFailed(c *service.Request, w who, all []*stored, owners ownerBook, res map[string]any) {
	key := string(c.Device)
	if key == "" {
		key = soloKey
		if w.Team && w.Account != "" {
			key = authz.DefaultDevice(w.Account, h.Facts)
		}
	}
	for _, s := range all {
		if s.key != key {
			continue
		}
		state := str(s.doc, "state")
		exited, _ := s.doc["app_exited_before_ui"].(bool)
		failed := state == "failed" || ((state == "launching" || state == "ready") && exited)
		judge := h.Judge()
		orphaned := !terminal(state) && judge.Judge(&s.rec) != service.Alive
		if failed && !orphaned && h.readDenial(c, w, s, owners) == nil {
			res["status"] = "launch-failed"
			res["launch_failure"] = map[string]any{"session": nilIfEmpty(str(s.doc, "id")), "device": nilIfEmpty(s.device())}
			res["next"] = "frostline doctor --last"
		}
		return
	}
}

// table is frostline_ps.table: each live device with its age, time left and process count; the processes whose prefix
// belongs to no live session, grouped by prefix.
func (h *Ps) table(live []*stored, procs []lifecycle.DeviceProc, owners ownerBook, w who, now float64) ([]map[string]any, []map[string]any) {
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
		var owner any
		if w.Team && dname != "" {
			if o, ok := owners.device[dname]; ok {
				owner = o
			}
		}
		var app any
		if a, ok := s.doc["app"].(map[string]any); ok && str(a, "app_name") != "" {
			app = str(a, "app_name")
		}
		row := map[string]any{"device": nilIfEmpty(dname), "owner": owner, "session": nilIfEmpty(str(s.doc, "id")), "app": app,
			"state": nilIfEmpty(str(s.doc, "state")), "age_s": nil, "remaining_s": nil, "processes": count, "pids": pids, "prefix": nilIfEmpty(prefix),
			"supervisor_pid": s.doc["supervisor_pid"]}
		if t, ok := s.doc["t_up"].(float64); ok && t != 0 {
			row["age_s"] = round1(now - t)
		}
		if t, ok := s.doc["bound_end"].(float64); ok && t != 0 {
			row["remaining_s"] = round1(t - now)
		}
		if dname == bgDevice {
			row["internal"] = true
		}
		if w.Team {
			row["mine"] = owner != nil && owner == w.Account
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

// forwards is the forwards of a device as ps shows them: the host names a member maps go to the device's owner and to
// admins only (review 9 I1).
func (h *Ps) forwards(row map[string]any, w who, owners ownerBook) []map[string]any {
	device, _ := row["device"].(string)
	list := h.Forwards(device)
	mine := !w.Team || w.Admin || w.Account == "" || (device != "" && owners.device[device] == w.Account)
	var out []map[string]any
	for _, f := range list {
		r := map[string]any{"id": f.ID, "reach": f.Reach}
		if mine {
			r["name"], r["name_mapped"] = f.Name, f.NameMapped
		}
		out = append(out, r)
	}
	return out
}
