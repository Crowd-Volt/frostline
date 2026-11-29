package lifecycleverbs

import (
	"context"
	"encoding/json"
	"fmt"
	"strconv"
	"strings"
	"time"

	"frostline/api/wire"
	"frostline/domain/lifecycle"
	"frostline/domain/status"
	"frostline/schema"
	"frostline/service"
)

// Devices serves `frostline devices` and `frostline devices types` (frostline_commands/host_reads.devices).
type Devices struct{ Reads }

// Handle answers one devices call.
func (h *Devices) Handle(ctx context.Context, c *service.Request) (service.Reply, error) {
	started := h.now()
	args, _ := service.TypedArguments(c.Args).(*schema.DevicesArgs)
	if args != nil && args.Action != nil && *args.Action == "types" {
		types, err := h.Types()
		if err != nil {
			return service.Reply{}, failure(wire.CodeDeviceFailure, "the kit's device profiles could not be read")
		}
		if types == nil {
			types = []lifecycle.DeviceType{}
		}
		res := map[string]any{"ok": true, "default": lifecycle.DefaultDeviceType, "types": types}
		return h.reply(c, "devices", started, res, func(status.Marks) []string { return typeLines(types) })
	}
	w := h.who(c)
	all, err := h.load(ctx)
	var owners ownerBook
	if err == nil {
		owners, err = h.owners(ctx, w)
	}
	if err != nil {
		return service.Reply{}, failure(wire.CodeDeviceFailure, "the device's session records could not be read; nothing was done")
	}
	profiles, _ := h.Profiles()
	var rows []map[string]any
	for _, s := range all {
		if h.readDenial(c, w, s, owners) != nil {
			continue
		}
		rows = append(rows, h.deviceRow(s, owners, profiles, w))
	}
	if c.RunOwnerOnly && w.Team {
		kept := rows[:0]
		for _, r := range rows {
			if w.Account != "" && r["owner"] == w.Account && r["internal"] != true {
				kept = append(kept, r)
			}
		}
		rows = kept
	}
	h.pause(rows)
	live := 0
	for _, r := range rows {
		if st := r["state"]; st != "ended" && st != "failed" && st != "orphaned" {
			live++
		}
	}
	res := map[string]any{"ok": true, "devices": nonNil(rows), "host_cpus": cpuText(h.HostCPUs()), "live": live}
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
	return h.reply(c, "devices", started, res, func(status.Marks) []string { return deviceLines(res) })
}

func nonNil(r []map[string]any) []map[string]any {
	if r == nil {
		return []map[string]any{}
	}
	return r
}

// deviceRow is one row of `devices` for a stored session.
func (h *Devices) deviceRow(s *stored, owners ownerBook, profiles []status.Profile, w who) map[string]any {
	state := str(s.doc, "state")
	shown := state
	if !s.alive && !terminal(state) {
		shown = "orphaned"
	}
	dname := s.device()
	var device, owner any
	if dname != "" {
		device = dname
		if o, ok := owners.device[dname]; ok && w.Team {
			owner = o
		}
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
	row := map[string]any{"device": device, "session": nilIfEmpty(str(s.doc, "id")), "label": label, "owner": owner,
		"internal": dname == bgDevice, "state": shown, "orphaned": !s.alive && !terminal(state), "app": app,
		"device_type": h.deviceType(s, profiles), "prefix": nilIfEmpty(str(s.doc, "prefix")), "run": nilIfEmpty(str(s.doc, "run")),
		"profile": profile, "cpu_budget": budget}
	if o, ok := owner.(string); ok && dname != "" {
		if name := h.shownDevice(o, dname); name != dname {
			row["name"] = name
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

// shownDevice is frostline_users.shown_device: u<uid>-NAME is NAME to its owner.
func (h *Devices) shownDevice(owner, device string) string {
	uid, ok, err := h.Facts.UID(owner)
	if err != nil || !ok {
		return device
	}
	if name, found := strings.CutPrefix(device, "u"+strconv.FormatUint(uint64(uid), 10)+"-"); found {
		return name
	}
	return device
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

// typeLines is the `devices types` half of frostline_human.r_devices.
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
	if len(devs) == 0 {
		return []string{"No live devices.  Start one: frostline up NAME   (types: frostline devices types)"}
	}
	var lines []string
	for _, d := range devs {
		name := "solo"
		if s, ok := d["device"].(string); ok {
			name = s
		}
		if l, ok := d["label"].(string); ok && l != "" {
			name += " (" + l + ")"
		}
		size := ""
		if dt, ok := d["device_type"].(status.DeviceType); ok && len(dt.Points) == 2 {
			size = fmt.Sprintf(" %dx%d", dt.Points[0], dt.Points[1])
		}
		app, _ := d["app"].(string)
		state, _ := d["state"].(string)
		lines = append(lines, fmt.Sprintf("  %-12s %-10s %s%s", name, state, app, size))
	}
	if nl, ok := res["not_listed"].(string); ok {
		lines = append(lines, "  "+nl)
	}
	return lines
}
