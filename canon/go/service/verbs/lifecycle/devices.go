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
	"frostline/domain/model"
	"frostline/domain/nextstep"
	"frostline/domain/status"
	"frostline/internal/events"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// Devices serves `frostline device list` and `frostline device types` (frostline_commands/host_reads.devices). `device list` is
// what `devices` answered, with what `ps` told of each live device added to its row (age_s, remaining_s, processes, pids,
// supervisor_pid, forwards) and its status: nothing moved, so what polls the reply keeps working. The leftover processes of ended
// sessions are no part of it: `doctor` names them.
type Devices struct {
	// Line is the ups that wait in line, which have no session record yet; nil is none.
	Line *Line
	Reads
}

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
	// every row asks who owns its device: one read of the agent session book for them all (#3410)
	c.OwnersOnce()
	accountLive := accountDevicesUp(all)
	var hidden []*stored // private devices whose key the call does not hold: counted, never shown
	all = slices.DeleteFunc(all, func(s *stored) bool {
		reached := openSession(c, s.device(), s.doc)
		if !reached {
			hidden = append(hidden, s)
		}
		_, _, mine := c.Holds(s.device()) // an agent lists its own
		return !reached || !mine
	})
	profiles, _ := h.Profiles()
	extras := h.processFields(ctx, all)
	var rows, kills []map[string]any
	for _, s := range all {
		row := h.deviceRow(s, profiles)
		if folded := h.folded(ctx, s); folded != "" { // a page that shows phones offers to fold it (review/live/live.py)
			row["posture"] = folded
		}
		if role, ends, _ := c.Holds(s.device()); role != "" {
			row["role"], row["ends"] = role, nilIfEmpty(ends)
		}
		if c.Private(s.device()) {
			row["private"] = true
		}
		peopleFields(c, s.device(), str(s.doc, "id"), row)
		for k, v := range extras[s.key] {
			row[k] = v
		}
		live := !terminal(str(s.doc, "state")) && s.alive && s.device() != bgDevice && s.device() != lsDevice
		if live {
			h.starterField(c, s, row)
		}
		var sleep ports.SleepState
		if live {
			var err error
			if sleep, _, err = h.sleeping(ctx, s.device()); err != nil {
				row[sleepUnreadField] = sleepUnread(err)
			} else if sleep.Idle > 0 {
				row[sleepIdleField] = sleep.Idle.Seconds()
			}
		}
		switch {
		case live && h.Paused != nil && h.Paused(ctx, s.device()):
			row["paused"] = pausedMark(s.device())
		case sleep.Asleep:
			row["asleep"] = asleepMark(sleep)
		case live && h.Locked != nil && h.Locked(ctx, s.device()): // the frames of a device that stands still are not read
			row["locked"] = true
		}
		if live && row["state"] == "ready" && row["paused"] == nil && h.DisplayHeld != nil && h.DisplayHeld(ctx, s.device()) {
			row["state"] = stalled // as status says it
		}
		if k := memoryKill(s, row, h.now()); k != nil {
			kills = append(kills, k)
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
	if c.RunOwnerOnly { // an agent sees its own rows only, and the account's run limit counts every device up: a number, no name
		res["account_live"] = accountLive
	}
	if len(background) > 0 {
		res["background"] = background
	}
	if waiting := h.Line.rows(c, h.now(), events.Runs); len(waiting) > 0 { // no rows of `devices`: they are no devices yet
		res["waiting"] = waiting
	}
	if len(kills) > 0 { // the plain list has no row for these, so it names them
		res["memory_kills"] = kills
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
	if err := h.privateCount(c, hidden, args != nil && isSet(args.Private), res); err != nil {
		return service.Reply{}, failure(wire.CodeDeviceFailure, "the private devices could not be read: "+err.Error())
	}
	if calls, ok := c.CallShare(); ok { // the core's own limits; the administrator's lower count is Python's (status config.resources)
		limits := []listedLimit{{Limit: calls, Used: calls.Used}}
		if h.Most != nil {
			most := h.Most()
			limits = append(limits, listedLimit{Limit: service.Limit{Name: "devices", Scope: "account", Value: most.N},
				Used: accountDevicesUp(all), Opened: &most.Opened, Ignored: most.Ignored})
		}
		res["limits"] = limits
	}
	h.statusFields(c, all, res)
	return h.reply(c, "device list", started, res, func(status.Marks) []string { return deviceLines(res) })
}

// listedLimit is a limit as `device list` shows it: `used` stands there at 0 too. The list takes no place of the calls it counts.
// Opened is the count of devices alone: whether the administrator opened it (load.Most); Ignored says why their setting does not count.
type listedLimit struct {
	Opened  *bool  `json:"opened,omitempty"`
	Ignored string `json:"ignored,omitempty"`
	service.Limit
	Used int `json:"used"`
}

// accountDevicesUp is how many devices the account has up, whoever started them: `live` by the same rule, over every record.
func accountDevicesUp(all []*stored) int {
	up := 0
	for _, s := range all {
		if s.alive && !terminal(str(s.doc, "state")) && str(s.doc, "state") != "orphaned" && s.device() != bgDevice && s.device() != lsDevice {
			up++
		}
	}
	return up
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
		res["status"] = "running" // no next step: these may be another agent's phones, and nothing has to be done about them
		return
	}
	(&Ps{Reads: h.Reads}).launchFailed(c, all, res)
}

// starterField adds who started a live device, and for an agent's call whether it is that agent's own.
func (h *Devices) starterField(c *service.Request, s *stored, row map[string]any) {
	if by := startedBy(c, s.device(), s.doc); by != nil {
		row["started_by"] = by
	}
	if own, known := c.Owns(s.device()); known {
		row["mine"] = own
	}
}

// peopleFields adds who drives device to its row: held (a person has its controls: until when), needs (an agent's open ask: why
// and since when, on the device's session) and client (the MCP client of the agent session that owns it).
func peopleFields(c *service.Request, device, session string, row map[string]any) {
	if c.People != nil {
		if until, held := c.People.Held(device); held {
			row["held"] = map[string]any{"until": unixSeconds(until)}
		}
		if ask := c.People.Needs(device, session); ask != nil {
			row["needs"] = map[string]any{"why": ask.Why, "since": unixSeconds(ask.Since)}
		}
	}
	if c.AgentClient != nil && device != "" {
		if client := c.AgentClient(device); client != nil {
			row["client"] = client
		}
	}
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
	switch {
	case !s.alive && !terminal(state):
		shown = "orphaned"
	case h.answersSoon(s):
		shown = lifecycle.StateFirstUI // as status and wait say it
	case s.alive && appExited(s.doc):
		shown = "app-exited" // as status says it: the device is up and shows nothing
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
	if runs := lifecycle.RuntimeWords(str(s.doc, "variant")); len(runs) == 2 { // another iOS than the default one
		row["runtime"] = runs[1]
	}
	if terminal(state) && strings.HasPrefix(str(s.doc, "reason"), oomReason) {
		row["out_of_memory"] = true
	}
	// an unclaimed warm-pool standby is marked in every live state: booting and launching say nothing else of it, and a caller
	// that leaves standbys out of its count of devices up (an idle wait) must know it before its state reads standby
	if unclaimedStandby(s.doc, s.alive) { // status marks the same session by the same rule (reads.go)
		row["standby"] = true
	}
	// the phone of a test: a page that shows phones leaves it alone (review/live/live.py)
	if str(s.doc, "xct") != "" && s.alive && !terminal(state) {
		row["test"] = true
	}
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

// appExited says whether the app of a session that is ready has ended, by its record: a device that stays up for its logs, or for the
// minute the runner waits for a relaunch. An end that a relaunch followed is not this app's.
func appExited(doc map[string]any) bool {
	if str(doc, "state") != "ready" {
		return false
	}
	relaunches, _ := doc["relaunches"].([]any)
	exit, ended := doc["app_exit"].(map[string]any)
	if !ended {
		return truthy(doc["app_exited_before_ui"]) && len(relaunches) == 0
	}
	if len(relaunches) == 0 {
		return true
	}
	last, _ := relaunches[len(relaunches)-1].(map[string]any)
	if last["pid"] == exit["pid"] {
		return true
	}
	for _, r := range relaunches {
		if again, _ := r.(map[string]any); again["from_pid"] == exit["pid"] {
			return false
		}
	}
	// a relaunch of an app that had ended by itself names no process it came from (from_pid is null): the times say that it came after
	seen, err := time.Parse("2006-01-02T15:04:05Z", str(exit, "observed_at"))
	began, _ := last["t0"].(float64)
	return err != nil || began <= float64(seen.Unix())
}

// oomReason begins the reason a session takes when the kernel ended its whole device at a memory ceiling (frostline_runs.OOM_REASON).
const oomReason = "out of memory:"

// memoryKillFor is how long the plain list names a device the kernel ended at a memory ceiling: a session record stays until the
// device's next up, and an old kill is not news (--all still marks its row).
const memoryKillFor = 24 * time.Hour

// memoryKill is what the list says of a device the kernel ended at a memory ceiling in the last memoryKillFor: which, its app, when,
// and the line to run next; nil for any other row. A session with no end time is named with ended null.
func memoryKill(s *stored, row map[string]any, now time.Time) map[string]any {
	if row["out_of_memory"] != true || row["internal"] == true {
		return nil
	}
	ended, _ := s.doc["ended"].(float64)
	if ended > 0 && now.Sub(time.Unix(int64(ended), 0)) > memoryKillFor {
		return nil
	}
	device, _ := row["device"].(string)
	app := ""
	if a, ok := s.doc["app"].(map[string]any); ok {
		app = strings.TrimSuffix(str(a, "app_name"), ".app") // the added app's name (its .app folder's or --name's)
	}
	kill := map[string]any{"device": nilIfEmpty(device), "app": nilIfEmpty(app), "session": row["session"], "ended": positive(ended)}
	sayNext(kill, service.AfterMemoryKill(app, str(s.doc, "variant")).Said(device)) // the row's own phone, not the call's
	return kill
}

func positive(v float64) any {
	if v > 0 {
		return v
	}
	return nil
}

func nilIfEmpty(s string) any {
	if s == "" {
		return nil
	}
	return s
}

// folded is how a phone with two screens is folded while it runs, "" for every other device. The type is the host's own record; only then
// is the phone's folder read.
func (h *Devices) folded(ctx context.Context, s *stored) string {
	kind := status.NamedDeviceType(str(s.doc, "variant"))
	if h.Posture == nil || h.Types == nil || kind == "" || !s.alive || terminal(str(s.doc, "state")) {
		return ""
	}
	types, err := h.Types()
	if err != nil {
		return ""
	}
	if t := typeNamed(types, kind); t == nil || !folds(t) {
		return ""
	}
	return h.Posture(ctx, model.NewGuestPath(str(s.doc, "frames")))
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
	if n, _ := res["private"].(int); len(devs) == 0 && n == 0 {
		lines = append(append(lines, "No devices running."), nextstep.Frostline("app", "list").Hint("up starts one of these names").Said("").Lines()...)
	}
	rows := [][]string{{"DEVICE", "STATE", "APP", "SCREEN"}}
	starts := slices.ContainsFunc(devs, func(d map[string]any) bool { return d["started_by"] != nil })
	if starts {
		rows[0] = append(rows[0], "STARTED")
	}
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
		if d["out_of_memory"] == true {
			state += " (out of memory)"
		}
		if p, ok := d["paused"].(map[string]any); ok && p["next"] != nil {
			state += " (paused)"
		}
		if d["asleep"] != nil {
			state += " (asleep)"
		}
		if d[sleepUnreadField] != nil {
			state += " (stays awake: its sleep setting cannot be read)"
		}
		if d["locked"] == true {
			state += " (locked)"
		}
		if d["private"] == true {
			state += " (private)"
		}
		screen := screenWords(d["device_type"])
		if runs, ok := d["runtime"].(string); ok {
			screen += ", iOS " + runs
		}
		row := []string{name, state, strings.TrimSuffix(app, ".app"), screen}
		if starts {
			by, _ := d["started_by"].(map[string]any)
			row = append(row, sayStarter(by))
		}
		rows = append(rows, row)
	}
	if len(rows) > 1 {
		lines = append(lines, columns(rows)...)
	}
	lines = append(lines, privateListLines(res)...)
	lines = append(lines, waitingLines(res)...)
	if nl, ok := res["not_listed"].(string); ok {
		lines = append(lines, "  "+nl)
	}
	kills, _ := res["memory_kills"].([]map[string]any)
	for _, k := range kills {
		name, _ := k["device"].(string)
		if name == "" {
			name = "solo"
		}
		if app, _ := k["app"].(string); app != "" {
			q := strconv.QuoteToGraphic(app) // a control character is shown escaped, never sent to the terminal
			name += " (" + q[1:len(q)-1] + ")"
		}
		when := ""
		if ended, ok := k["ended"].(float64); ok {
			when = " on " + time.Unix(int64(ended), 0).UTC().Format("2006-01-02 15:04") + " UTC"
		}
		lines = append(lines, fmt.Sprintf("  Out of memory: %s was ended by the kernel%s, at its memory ceiling.", name, when))
		for _, line := range saidNext(k).Lines() {
			lines = append(lines, "  "+line)
		}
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
