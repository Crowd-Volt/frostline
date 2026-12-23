package lifecycleverbs

import (
	"context"
	"fmt"
	"time"

	"frostline/api/wire"
	"frostline/domain/load"
	"frostline/domain/status"
	"frostline/ports"
	"frostline/service"
)

// What the handlers do with a private device (up --private). Who may reach one is decided in service/custody.go alone; here a launch
// asks for the word, a list leaves out what its call does not reach, and `state clear --all --private` ends the word.

// aPrivateDevice stands where an answer would name a private device to a call without its key.
const aPrivateDevice = "a private device"

// privateLines are what `up --private` tells a person.
func privateLines(device string) []string {
	return []string{
		"  Private     only commands with its key reach it: FROSTLINE_DEVICE_KEY=FILE before the command",
		"              its saved data stays private after down, until frostline --device " + device + " state clear --all --private",
		"              this keeps out other pages, scripts and mistakes, not a program that runs as your account",
	}
}

// makePrivate gives the launch's device its word before anything of the launch starts: undo takes it back from a launch that made no
// run. A device that runs already is refused: what it has shown was open.
func (h *Up) makePrivate(ctx context.Context, c *service.Request, device string) (undo func(), f *service.Failure) {
	if r := h.read(ctx, device); device != "" && !c.Private(device) && r != nil && !terminal(str(r.doc, "state")) && !unclaimedStandby(r.doc, true) && h.Judge().Judge(&r.rec) == service.Alive {
		return nil, cliFail("busy", "device "+device+" is running and not private: a device becomes private as it starts",
			map[string]any{"next": "frostline --device " + device + " down, then the same up again"})
	}
	undo, f = c.MakePrivate(device, h.now())
	if undo == nil {
		undo = func() {}
	}
	return undo, f
}

// hideDown takes the private devices the call does not reach out of what `down --all` says it stopped: it did stop them.
func hideDown(c *service.Request, stopped []map[string]any, names ...[]string) {
	for _, row := range stopped {
		if device, _ := row["device"].(string); !c.Reaches(device) {
			row["device"], row["session"], row["app"] = aPrivateDevice, nil, nil
			delete(row, "current")
			delete(row, "superseded_by")
			delete(row, "remaining_resources")
			if row["message"] != nil {
				row["message"] = aPrivateDevice + " was not stopped"
			}
		}
	}
	for _, list := range names {
		hideNames(c, list)
	}
}

// hideStop is hideDown for `down` of one device: that it stopped, and how, but not which programs ran on it.
func hideStop(c *service.Request, res map[string]any) {
	if !c.Reaches(string(c.Device)) {
		delete(res, "execs_stopped")
		delete(res, "audio")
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
			names[i] = aPrivateDevice
		}
	}
}

// hideLoad is hideDown for the devices of a load readout.
func hideLoad(c *service.Request, r *load.Readout) {
	for i := range r.Devices {
		if d := &r.Devices[i]; !c.Reaches(d.Device) {
			d.Device, d.Name, d.Key = aPrivateDevice, "", nil
		}
	}
}

// privateCount is what `device list` says of the private devices its call does not reach: how many are up, and with --private their
// names, states and ages, the asker's own word for it.
func (h *Devices) privateCount(c *service.Request, hidden []*stored, named bool, res map[string]any) error {
	up := map[string]*stored{}
	for _, s := range hidden {
		if s.alive && !terminal(str(s.doc, "state")) {
			up[s.device()] = s
		}
	}
	if len(up) > 0 {
		res["private"] = len(up)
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
		return h.refuseUsage(c, cmd, started, "--private clears a private device, and "+dataKey(device)+" is none", "frostline state clear --all"), nil
	}
	if keepKeychain {
		return h.refuseUsage(c, cmd, started, "--keep-keychain would leave a private device's logins where no key guards them", "frostline --device "+device+" state clear --all --private"), nil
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
	for _, s := range all {
		if s.device() == device && s.alive && !terminal(str(s.doc, "state")) {
			return h.refuseLaunch(c, cmd, started, cliFail("busy", "device "+device+" is running; end it first",
				map[string]any{"next": "frostline --device " + device + " down"})), nil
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
