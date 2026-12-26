package lifecycleverbs

import (
	"context"
	"encoding/json"
	"fmt"
	"time"

	"frostline/api/wire"
	"frostline/domain/load"
	"frostline/domain/nextstep"
	"frostline/domain/status"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// What the handlers do with a private device (up --private). Who may reach one is decided in service/custody.go alone; here a launch
// asks for the word, a list leaves out what its call does not reach, and `state clear --all --private` ends the word.

// aPrivateDevice stands where an answer would name a private device to a call without its key, and maybePrivate where it would name one
// whose word could not be read.
const (
	aPrivateDevice = "a private device"
	maybePrivate   = "a device that may be private"
)

// unnamed is what an answer calls a device the call does not reach.
func unnamed(c *service.Request, device string) string {
	if c.MaybePrivate(device) {
		return maybePrivate
	}
	return aPrivateDevice
}

// privateLines are what `up --private` tells a person.
func privateLines(device string) []string {
	return []string{
		"  Private     only commands with its key reach it: FROSTLINE_DEVICE_KEY=FILE before the command",
		"              its saved data stays private after down, until frostline --device " + device + " state clear --all --private",
		"              this keeps out other pages, scripts and mistakes, not a program that runs as your account",
	}
}

// holdStart holds what the launch's device is, private or not, until the launch has answered (service.Caller.StartsPrivate). With
// --private the device is private from here on, before anything of the launch starts. One that runs already in an open run is refused:
// what it has shown was open.
func (h *Up) holdStart(ctx context.Context, c *service.Request, device string, asked bool) (done func(), f *service.Failure) {
	if !asked {
		return c.StartsPrivate(device)
	}
	open := func() *service.Failure {
		r := h.read(ctx, device)
		if r == nil || terminal(str(r.doc, "state")) || unclaimedStandby(r.doc, true) || h.Judge().Judge(&r.rec) != service.Alive || c.KeepsPrivate(device, str(r.doc, "id")) {
			return nil
		}
		return cliFail("busy", "device "+device+" is running and not private: a device becomes private as it starts",
			map[string]any{"next": nextstep.Frostline("--device", device, "status").
				Hint("give this up a device of another name, or take that one down if you started it and give the same up again")})
	}
	if !c.Private(device) && device != "" { // before it has a word: what a run that is open writes while it has one would count as a private run
		if running := open(); running != nil {
			return nil, running
		}
	}
	if done, f = c.MakesPrivate(device, h.now()); f != nil {
		return nil, f
	}
	if running := open(); running != nil { // it came up since the look before; no other start is under way now, so this look is the last one
		done()
		return nil, running
	}
	return done, nil
}

// openAfterAll is the last look of an `up --private` that is about to say ok, whatever happened before it: a device that is not private
// under the call's key now, or whose run does not carry that word's mark, is ended and the launch has failed. nil: it is private.
func (h *Up) openAfterAll(ctx context.Context, c *service.Request, res map[string]any) *service.Failure {
	args, _ := typedArgs[schema.UpArgs](c.Args)
	device, run := string(c.Device), str(res, "session")
	if args == nil || args.Private == nil || res["ok"] != true || run != "" && c.KeepsPrivate(device, run) {
		return nil
	}
	did, next := "it runs on, and any command reaches it", nextstep.Frostline("--device", device, "down").Hint("then give the same up again")
	if run != "" && endsSession(context.WithoutCancel(ctx), c, h.Stop, h.DecodeDown, device, run, "up --private: the device was not private") {
		did, next = "it was ended", nextstep.Words("give the same up again")
	}
	return cliFail("launch-failed", "device "+device+" started, but it is not private: "+did, map[string]any{"next": next, "session": run})
}

// endsSession lends the core's `down` to end the session run of device, and says whether nothing of it is left. Without a `down` to lend it
// is false.
func endsSession(ctx context.Context, c *service.Request, stop service.Handler, decode service.ArgsDecoder, device, run, why string) bool {
	if stop == nil || decode == nil {
		return false
	}
	words, _ := json.Marshal(map[string]any{"session": run, "why": why, "wait": true}) //nolint:errchkjson // plain values
	down, err := decode(words)
	if err != nil {
		return false
	}
	sub := lentCall(c, device, "down", down)
	sub.Reply = wire.ReplyTyped
	reply, err := stop(ctx, sub)
	if err != nil {
		return false
	}
	said, answer := reply.Result, map[string]any{}
	if reply.Err != nil {
		said = reply.Err.Data
	}
	return json.Unmarshal(said, &answer) == nil && nothingLeft(answer)
}

// nothingLeft says whether a stop's answer shows that no process, tool or mount of the session is left. One that is not ok may: a run from
// before the machine started again, or whose folder `gc` took, has no receipt that says which shared cache it used, so its stop can never be
// verified in full (hostfacts.receiptIdentity). A stop that could not look says so with other values, or with none.
func nothingLeft(answer map[string]any) bool {
	resources, _ := answer["shutdown_resources"].(map[string]any)
	left, told := answer["remaining_resources"].([]any)
	return answer["ok"] == true || told && len(left) == 0 && resources["runtime_stopped"] == true && resources["private_mounts"] == "clean"
}

// openSession says whether the call may read a stored session record: its device and the run it is of are both open to it. A record
// outlives its device's word when it could not be taken away with it, and the run's mark still says whose it was.
func openSession(c *service.Request, device string, doc map[string]any) bool {
	return c.Reaches(device) && c.ReachesRun(str(doc, "id")) && c.ReachesRun(str(doc, "run"))
}

// hideDown takes the private devices the call does not reach out of what `down --all` says it stopped: it did stop them.
func hideDown(c *service.Request, stopped []map[string]any, names ...[]string) {
	for _, row := range stopped {
		if device, _ := row["device"].(string); !c.Reaches(device) {
			name := unnamed(c, device)
			row["device"], row["session"], row["app"] = name, nil, nil
			delete(row, "current")
			delete(row, "superseded_by")
			delete(row, "remaining_resources")
			if row["message"] != nil {
				row["message"] = name + " was not stopped"
			}
		}
	}
	for _, list := range names {
		hideNames(c, list)
	}
}

// hideStop is hideDown for `down` of one device: that it stopped, and how, but not which programs ran on it, nor which run it is or was
// in beyond the session the caller asked for.
func hideStop(c *service.Request, res map[string]any, asked string) {
	if c.Reaches(string(c.Device)) && c.ReachesRun(str(res, "session")) && c.ReachesRun(str(res, "current")) {
		return
	}
	for _, field := range []string{"execs_stopped", "audio", "current", "superseded_by"} {
		delete(res, field)
	}
	if str(res, "session") != asked {
		res["session"] = nil
	}
	if res["not_current"] == true {
		res["message"] = "session " + asked + " is not on this device now: nothing was stopped"
	}
}

// hideProcs is hideDown for the processes the check after `down --all` found: a pid to end one by, and no program's name.
func hideProcs(c *service.Request, all []*stored, now *allEndNow) {
	hidden := map[string]bool{}
	for _, s := range all {
		if prefix := str(s.doc, "prefix"); prefix != "" && !c.Reaches(s.device()) {
			hidden[prefix] = true
		}
	}
	for i := range now.left {
		if hidden[now.left[i].Folder] {
			now.left[i].Comm = aPrivateDevice
		}
	}
	for _, row := range now.others {
		if prefix, _ := row["prefix"].(string); hidden[prefix] {
			row["names"] = map[string]any{aPrivateDevice: row["count"]}
		}
	}
}

// hideNames takes the names of the private devices the call does not reach out of a list of devices; each still counts.
func hideNames(c *service.Request, names []string) {
	for i := range names {
		if !c.Reaches(names[i]) {
			names[i] = unnamed(c, names[i])
		}
	}
}

// hideLoad is hideDown for the devices of a load readout.
func hideLoad(c *service.Request, r *load.Readout) {
	for i := range r.Devices {
		if d := &r.Devices[i]; !c.Reaches(d.Device) {
			d.Device, d.Name, d.Key = unnamed(c, d.Device), "", nil
		}
	}
}

// privateCount is what `device list` says of the private devices its call does not reach: how many are up, and with --private their
// names, states and ages, the asker's own word for it.
func (h *Devices) privateCount(c *service.Request, hidden []*stored, named bool, res map[string]any) error {
	up, unread := map[string]*stored{}, 0
	for _, s := range hidden {
		switch {
		case !s.alive || terminal(str(s.doc, "state")):
		case c.MaybePrivate(s.device()):
			unread++
		default:
			up[s.device()] = s
		}
	}
	if len(up) > 0 {
		res["private"] = len(up)
	}
	if unread > 0 {
		res["maybe_private"] = unread
	}
	if !named {
		return nil
	}
	devices, err := c.PrivateDevices()
	if err != nil {
		return err //nolint:wrapcheck // the book's own words
	}
	rows := []map[string]any{}
	for _, device := range devices {
		row := map[string]any{"device": device, "state": "down", "age_s": nil}
		if s := up[device]; s != nil {
			row["state"] = str(s.doc, "state")
			if t, ok := s.doc["t_up"].(float64); ok {
				row["age_s"] = max(0, unixSeconds(h.now())-t)
			}
		}
		rows = append(rows, row)
	}
	res["private_devices"] = rows
	return nil
}

// privateListLines is privateCount as a person reads it.
func privateListLines(res map[string]any) []string {
	var lines []string
	if n, _ := res["private"].(int); n > 0 {
		lines = append(lines, fmt.Sprintf("  %s   (frostline device list --private: names, states and ages)", plural(n, "private device", "private devices")))
	}
	if n, _ := res["maybe_private"].(int); n > 0 {
		lines = append(lines, "  "+plural(n, "device is", "devices are")+" not shown: whether they are private could not be read (the private folder of Frostline's state)")
	}
	rows, _ := res["private_devices"].([]map[string]any)
	for _, r := range rows {
		line := fmt.Sprintf("  %s  %s", str(r, "device"), str(r, "state"))
		if age, ok := r["age_s"].(float64); ok {
			line += ", up " + status.HumanTime(age)
		}
		lines = append(lines, line+"  (private)")
	}
	return lines
}

// endPrivate is `state clear --all --private`: every app's data of a private device is erased and its word ends, with its key or
// without. A device that is up is not touched. The answer says that it was a private device, and to a call without the key not what
// was on it.
func (h *State) endPrivate(ctx context.Context, c *service.Request, started time.Time, keepKeychain bool) (service.Reply, error) {
	const cmd = "state clear"
	device := string(c.Device)
	if !c.Private(device) {
		return h.refuseUsage(c, cmd, started, "--private clears a private device, and "+dataKey(device)+" is none", nextstep.Words("without --private the call clears what this one saved")), nil
	}
	if keepKeychain {
		return h.refuseUsage(c, cmd, started, "--keep-keychain would leave a private device's logins where no key guards them", nextstep.Words("without --keep-keychain the call clears the logins too")), nil
	}
	ended, f := c.EndsPrivate(device)
	if f != nil {
		return h.refuseLaunch(c, cmd, started, f), nil
	}
	defer ended()
	all, err := h.load(ctx)
	if err != nil {
		return service.Reply{}, failure(wire.CodeDeviceFailure, "the session records could not be read")
	}
	last := "" // the store's key of the device's last session, whose record names the app and the run
	for _, s := range all {
		if s.device() != device {
			continue
		}
		last = s.key
		if s.alive && !terminal(str(s.doc, "state")) {
			return h.refuseLaunch(c, cmd, started, cliFail("busy", "device "+device+" is running; end it first",
				map[string]any{"next": nextstep.Frostline("--device", device, "status").Hint("take it down once nobody works on it, then give the same command again")})), nil
		}
		// A session whose supervisor was killed may have left its app running, over or not, and its record is what a `down` and the next `up`
		// find the processes and mounts by: they end before the data goes, and before the record does.
		if !endsSession(ctx, c, h.Stop, h.DecodeDown, device, str(s.doc, "id"), "state clear --all --private") {
			return h.refuseLaunch(c, cmd, started, cliFail("cleanup-failed", "what the last session of device "+device+" left running could not be ended, so nothing is erased and the device stays private",
				map[string]any{"next": nextstep.Frostline("--device", device, "down").Hint("it says what is left; then give the same command again")})), nil
		}
	}
	stores, err := h.Saved.Stores(ctx)
	if err != nil {
		return h.saved(c, cmd, started, err)
	}
	out := []any{}
	for i := range stores {
		if stores[i].Key != dataKey(device) {
			continue
		}
		cleared, err := h.Saved.Clear(ctx, ports.StoreRef{Key: stores[i].Key, Bundle: stores[i].Bundle}, false, true)
		if err != nil { // the word stays: some of its data does too
			return h.saved(c, cmd, started, err)
		}
		row := map[string]any{"cleared": cleared.Cleared, "device": device}
		if c.Reaches(device) {
			row = objectOf(cleared)
			row["bundle_id"], row["device"] = stores[i].Bundle, device
		}
		out = append(out, row)
	}
	if last != "" && h.Forget != nil { // before the word ends: from then on every call reads this device
		if err := h.Forget(ctx, last); err != nil {
			return service.Reply{}, failure(wire.CodeDeviceFailure, "the saved data is erased, but the record of its last session is not, so the device stays private: the same command again")
		}
	}
	if err := c.EndPrivate(device); err != nil {
		return service.Reply{}, failure(wire.CodeDeviceFailure, "the saved data is erased, but the device could not be made an ordinary one: "+err.Error())
	}
	personWrote(c, device)
	res := map[string]any{"ok": true, "cleared": out, "was_private": true,
		"note": "device " + device + " was private: all it saved is erased, and it is an ordinary device now. No key opens the records of its runs any more"}
	return h.reply(c, cmd, started, res, func(m status.Marks) []string {
		return []string{m.OK + " Device " + device + " was private: all it saved is erased, and it is an ordinary device now.",
			"  No key opens the records of its runs any more."}
	})
}
