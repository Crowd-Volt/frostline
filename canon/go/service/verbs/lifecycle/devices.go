package lifecycleverbs

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"slices"
	"strconv"
	"strings"
	"time"
	"unicode/utf8"

	"frostline/api/wire"
	"frostline/domain/lifecycle"
	"frostline/domain/status"
	"frostline/schema"
	"frostline/service"
)

// Devices serves `frostline device list` and `frostline device types` (frostline_commands/host_reads.devices). `device list` is
// what `devices` answered, with what `ps` told of each live device added to its row (age_s, remaining_s, processes, pids,
// supervisor_pid, forwards) and its status: nothing moved, so what polls the reply keeps working. The leftover processes of ended
// sessions are no part of it: `doctor` names them.
type Devices struct{ Reads }

// ListTypes is `device types`: the supported device types and their screen sizes.
func (h *Devices) ListTypes(_ context.Context, c *service.Request) (service.Reply, error) {
	started := h.now()
	types, err := h.Types()
	if err != nil {
		return service.Reply{}, failure(wire.CodeDeviceFailure, "the kit's device profiles could not be read")
	}
	if types == nil {
		types = []lifecycle.DeviceType{}
	}
	res := map[string]any{"ok": true, "default": lifecycle.DefaultDeviceType, "types": types}
	return h.reply(c, "device types", started, res, func(status.Marks) []string { return typeLines(types) })
}

// Handle answers one device list call.
func (h *Devices) Handle(ctx context.Context, c *service.Request) (service.Reply, error) {
	started := h.now()
	args, _ := service.TypedArguments(c.Args).(*schema.DeviceListArgs)
	all, err := h.load(ctx)
	if err != nil {
		return service.Reply{}, failure(wire.CodeDeviceFailure, "the device's session records could not be read; nothing was done")
	}
	// the account's runtime, also for an agent that lists only its own devices
	background := h.background(ctx, all)
	all = slices.DeleteFunc(all, func(s *stored) bool { _, _, mine := c.Holds(s.device()); return !mine }) // an agent lists its own
	profiles, _ := h.Profiles()
	extras := h.processFields(ctx, all)
	var rows []map[string]any
	for _, s := range all {
		row := h.deviceRow(s, profiles)
		if role, ends, _ := c.Holds(s.device()); role != "" {
			row["role"], row["ends"] = role, nilIfEmpty(ends)
		}
		for k, v := range extras[s.key] {
			row[k] = v
		}
		rows = append(rows, row)
	}
	h.pause(rows)
	live := 0 // the caller's devices up: the count `limits` sets against the core's device cap
	for _, r := range rows {
		if st := r["state"]; st != "ended" && st != "failed" && st != "orphaned" && r["internal"] != true {
			live++
		}
	}
	res := map[string]any{"ok": true, "devices": nonNil(rows), "host_cpus": cpuText(h.HostCPUs()), "live": live}
	if len(background) > 0 {
		res["background"] = background
	}
	if args == nil || args.All == nil || !*args.All {
		var shown []map[string]any
		for _, r := range rows {
			if r["state"] != "ended" && r["state"] != "failed" && r["internal"] != true {
				shown = append(shown, r)
			}
		}
		if len(shown) < len(rows) {
			res["not_listed"] = fmt.Sprintf("%d ended or internal (--all lists them)", len(rows)-len(shown))
		}
		res["devices"] = nonNil(shown)
	}
	if calls, ok := c.CallShare(); ok { // the core's own limits; the box's device cap is Python's (status config.resources)
		res["limits"] = []service.Limit{calls}
	}
	h.statusFields(c, all, res)
	return h.reply(c, "device list", started, res, func(status.Marks) []string { return deviceLines(res) })
}

// processFields is what `ps` showed of each live device, by session key: how old it is, how long it has left, the processes of its
// prefix and its forwards. A host whose process table cannot be read in time leaves those out (a list is not refused for it).
func (h *Devices) processFields(ctx context.Context, all []*stored) map[string]map[string]any {
	ps := &Ps{Reads: h.Reads}
	var live []*stored
	for _, s := range all {
		if !terminal(str(s.doc, "state")) && s.alive {
			live = append(live, s)
		}
	}
	out := map[string]map[string]any{}
	if len(live) == 0 {
		return out
	}
	qctx, cancel := context.WithTimeout(ctx, psDeadline)
	defer cancel()
	var procs []lifecycle.DeviceProc
	var err error
	if h.Procs != nil {
		procs, err = h.Procs(qctx, ps.scope())
	} else {
		err = errors.New("no process table")
	}
	if err != nil {
		procs = nil // the rows keep their other fields
	}
	rows, _ := ps.table(live, procs, float64(h.now().UnixNano())/1e9)
	for i, s := range live {
		row := map[string]any{"age_s": rows[i]["age_s"], "remaining_s": rows[i]["remaining_s"], "supervisor_pid": rows[i]["supervisor_pid"]}
		if err == nil {
			row["processes"], row["pids"] = rows[i]["processes"], rows[i]["pids"]
		}
		if h.Forwards != nil {
			if fw := ps.forwards(rows[i]); len(fw) > 0 {
				row["forwards"] = fw
			}
		}
		out[s.key] = row
	}
	return out
}

// statusFields adds ps's status of the box: running, empty, or empty because the selected device's last launch failed.
func (h *Devices) statusFields(c *service.Request, all []*stored, res map[string]any) {
	live := 0
	rows, _ := res["devices"].([]map[string]any)
	for _, r := range rows {
		if st := r["state"]; st != "ended" && st != "failed" && st != "orphaned" && r["internal"] != true {
			live++
		}
	}
	res["status"] = "empty"
	if live > 0 {
		res["status"] = "running"
		if res["next"] == nil {
			res["next"] = "frostline down --all --wait   (stops your devices and checks nothing is left)"
		}
		return
	}
	(&Ps{Reads: h.Reads}).launchFailed(c, all, res)
}

func nonNil(r []map[string]any) []map[string]any {
	if r == nil {
		return []map[string]any{}
	}
	return r
}

// deviceRow is one row of `devices` for a stored session.
func (h *Devices) deviceRow(s *stored, profiles []status.Profile) map[string]any {
	state := str(s.doc, "state")
	shown := state
	if !s.alive && !terminal(state) {
		shown = "orphaned"
	}
	dname := s.device()
	var device any
	if dname != "" {
		device = dname
	}
	label := any(nil)
	if s.alive && !terminal(state) && state != "orphaned" {
		if l, ok := s.doc["label"].(string); ok {
			label = l
		}
	}
	app := any(nil)
	if a, ok := s.doc["app"].(map[string]any); ok && str(a, "app_name") != "" {
		app = str(a, "app_name")
	} else if str(s.doc, "id") != "" {
		app = "demoapp"
	}
	profile := "warm"
	for _, v := range strings.Split(str(s.doc, "variant"), "+") {
		if v == "lean" {
			profile = "lean"
		}
	}
	var budget any
	if b, ok := s.doc["cpu_budget"].(map[string]any); ok && len(b) > 0 && !terminal(state) {
		budget = map[string]any{"mode": b["mode"], "cpus": b["cpus"], "pool_cpus": b["pool_cpus"]}
	}
	row := map[string]any{"device": device, "session": nilIfEmpty(str(s.doc, "id")), "label": label, "owner": nil,
		"internal": dname == bgDevice || dname == lsDevice, "state": shown, "orphaned": !s.alive && !terminal(state), "app": app,
		"device_type": h.deviceType(s, profiles), "prefix": nilIfEmpty(str(s.doc, "prefix")), "run": nilIfEmpty(str(s.doc, "run")),
		"profile": profile, "cpu_budget": budget}
	if h.Usage != nil {
		up, _ := s.doc["t_up"].(float64)
		ended, _ := s.doc["ended"].(float64)
		of := lifecycle.UsageOf{Unit: str(s.doc, "unit"), Run: str(s.doc, "run"), Up: up, Ended: ended, Live: s.alive && !terminal(state)}
		if use := h.Usage(of, h.now()); use != nil {
			row["usage"] = use
		}
	}
	return row
}

func nilIfEmpty(s string) any {
	if s == "" {
		return nil
	}
	return s
}

// deviceType is session_device_type on the host-owned record.
func (h *Devices) deviceType(s *stored, profiles []status.Profile) any {
	raw, err := json.Marshal(s.doc)
	var rec status.Session
	if err != nil || json.Unmarshal(raw, &rec) != nil {
		return nil
	}
	return status.SessionDeviceType(&rec, profiles)
}

// background is the runtime's own devices that are up: bgcache (the shared-cache build after an install or a kit update, and
// its order passes) and bgls (a LaunchServices prep). They are nobody's device and live does not count them, but each takes CPU
// beside the caller's devices until it ends: minutes after a kit swap, which no command showed (BUG-kit-swap-bgcache-core).
func (h *Devices) background(ctx context.Context, all []*stored) []map[string]any {
	var up []*stored
	for _, s := range all {
		if d := s.device(); (d == bgDevice || d == lsDevice) && s.alive && !terminal(str(s.doc, "state")) {
			up = append(up, s)
		}
	}
	if len(up) == 0 {
		return nil
	}
	extras := h.processFields(ctx, up)
	var rows []map[string]any
	for _, s := range up {
		full := h.deviceRow(s, nil)
		row := map[string]any{"device": s.device(), "what": backgroundWhat(s.device()), "session": full["session"],
			"state": full["state"], "age_s": extras[s.key]["age_s"]}
		if use, ok := full["usage"]; ok {
			row["usage"] = use
		}
		rows = append(rows, row)
	}
	h.pause(rows)
	return rows
}

func backgroundWhat(device string) string {
	if device == lsDevice {
		return "LaunchServices prep"
	}
	return "shared-cache work"
}

// backgroundLine is one background job as the human answers say it.
func backgroundLine(b map[string]any) string {
	return fmt.Sprintf("%s (%v)%s: it uses CPU beside your devices until it ends by itself", b["what"], b["device"], backgroundTime(b))
}

// backgroundTime is how long a background job has run, and whether it waits while you work.
func backgroundTime(b map[string]any) string {
	up := ""
	if age, ok := b["age_s"].(float64); ok {
		up = ", up " + status.HumanTime(age)
	}
	if _, ok := b["paused"]; ok {
		up += ", paused while you use frostline"
	}
	return up
}

// pause adds the background build's pause note (canon4.16: the build waits while the user works).
func (h *Devices) pause(rows []map[string]any) {
	rec := h.BgFrozen()
	if rec == nil {
		return
	}
	for _, r := range rows {
		if r["device"] != bgDevice || r["state"] == "ended" || r["state"] == "failed" {
			continue
		}
		p := map[string]any{"why": "waiting while you use frostline", "until": nil}
		if rec.Launching {
			p["why"] = "an app is starting"
		} else {
			p["until"] = time.Unix(int64(rec.HoldUntil), 0).Format("15:04:05")
		}
		r["paused"] = p
	}
}

// cpuText is frostline_core.cpu_text: [0 1 2 5] -> "0-2,5".
func cpuText(cpus []int) string {
	var out []string
	for i := 0; i < len(cpus); {
		j := i
		for j+1 < len(cpus) && cpus[j+1] == cpus[j]+1 {
			j++
		}
		if i == j {
			out = append(out, strconv.Itoa(cpus[i]))
		} else {
			out = append(out, fmt.Sprintf("%d-%d", cpus[i], cpus[j]))
		}
		i = j + 1
	}
	return strings.Join(out, ",")
}

// typeLines is the `device types` half of frostline_human.r_devices.
func typeLines(types []lifecycle.DeviceType) []string {
	if len(types) == 0 {
		return []string{"No device types found."}
	}
	width := 0
	for i := range types {
		width = max(width, len(types[i].ID))
	}
	lines := []string{"Device types (frostline up APP --device-type ID):"}
	for i := range types {
		t := &types[i]
		tag := ""
		if t.Default {
			tag = " (default)"
		}
		if v := strings.Trim(string(t.RequiresRuntime), `"`); v != "" && v != "null" && v != "0" {
			tag += " [iOS " + v + "+]"
		}
		var unmeasured []any
		if json.Unmarshal(t.Unmeasured, &unmeasured) == nil && len(unmeasured) > 0 {
			tag += fmt.Sprintf(" [provisional: %d values unmeasured]", len(unmeasured))
		}
		line := fmt.Sprintf("  %-*s  %dx%d pt (%dx%d @%dx)%s", width, t.ID, t.Points[0], t.Points[1], t.Pixels[0], t.Pixels[1], t.Scale, tag)
		if cov := strings.Join(t.Covers, ", "); cov != "" {
			line += "  " + cov
		}
		lines = append(lines, line)
	}
	return lines
}

// deviceLines is the session half of frostline_human.r_devices.
func deviceLines(res map[string]any) []string {
	devs, _ := res["devices"].([]map[string]any)
	lines := make([]string, 0, len(devs)+3)
	if len(devs) == 0 {
		lines = append(lines, "No devices running. Start one: frostline up APP   (frostline app list shows your apps)")
	}
	rows := [][]string{{"DEVICE", "STATE", "APP", "SCREEN"}}
	for _, d := range devs {
		name := "solo"
		if s, ok := d["device"].(string); ok {
			name = s
		}
		if l, ok := d["label"].(string); ok && l != "" {
			name += " (" + l + ")"
		}
		app, _ := d["app"].(string)
		state, _ := d["state"].(string)
		rows = append(rows, []string{name, state, strings.TrimSuffix(app, ".app"), screenWords(d["device_type"])})
	}
	if len(rows) > 1 {
		lines = append(lines, columns(rows)...)
	}
	if nl, ok := res["not_listed"].(string); ok && len(devs) > 0 {
		lines = append(lines, "  "+nl)
	}
	bg, _ := res["background"].([]map[string]any)
	for _, b := range bg {
		lines = append(lines, fmt.Sprintf("  Background: %s%s (it uses CPU beside your devices until it ends by itself)", b["what"], backgroundTime(b)))
	}
	return lines
}

// screenWords is a device type as people say it: its name and size in points, or the size alone.
func screenWords(v any) string {
	dt, ok := v.(status.DeviceType)
	if !ok || dt.Points[0] == 0 {
		return ""
	}
	size := fmt.Sprintf("%dx%d pt", dt.Points[0], dt.Points[1])
	if dt.Name == "" {
		return size
	}
	return dt.Name + " (" + size + ")"
}

// columns lays rows out in left-aligned columns two spaces apart, indented two, the first row being the header (every row
// has its cells; extra ones are dropped). It stays
// this small so it can give way to a shared table helper.
func columns(rows [][]string) []string {
	width := make([]int, len(rows[0]))
	for _, row := range rows {
		for i, cell := range row[:len(width)] {
			width[i] = max(width[i], utf8.RuneCountInString(cell))
		}
	}
	lines := make([]string, 0, len(rows))
	for _, row := range rows {
		var line strings.Builder
		for i, cell := range row[:len(width)] {
			line.WriteString("  " + cell + strings.Repeat(" ", width[i]-utf8.RuneCountInString(cell)))
		}
		lines = append(lines, strings.TrimRight(line.String(), " "))
	}
	return lines
}
