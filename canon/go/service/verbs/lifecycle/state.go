package lifecycleverbs

import (
	"context"
	"fmt"
	"strings"
	"time"

	"frostline/api/wire"
	"frostline/domain/appdata"
	"frostline/domain/lifecycle"
	"frostline/domain/nextstep"
	"frostline/domain/observe"
	"frostline/domain/status"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// State serves the verbs of `frostline state`: an app's kept data (STATE/appdata/KEY/BUNDLE) and the caller's named snapshots of it.
// `state list` is the one reply of what was `data list` and `snapshot list`; `state clear` erases an app's data as `xcrun simctl
// erase` or deleting the app does on the simulator; `state save`, `restore` and `rm` are the snapshots. A snapshot is a folder of the
// caller's own: list and rm only ever see theirs, and a list that names a device shows that device's data only. The files are the
// saved data's own (ports.SavedData).
type State struct {
	Saved ports.SavedData
	// Forget takes the record of a private device's last session away as its word ends (nil in a handler's test: none is kept).
	Forget func(ctx context.Context, key string) error
	// Stop is the core's `down`, and DecodeDown makes its words: it ends what the last session of a private device left before its data goes.
	Stop       service.Handler
	DecodeDown service.ArgsDecoder
	Reads
}

// Natives are the state verbs, ready to register. A change of the saved data acts on the device the caller owns and never follows
// the one device they have up. save, restore, list and rm keep the classes `snapshot` had (device reads for authz: they read the
// caller's own folders and a stopped device's store); clear keeps data's (it changes a device's data, so it takes the late write
// gate).
func (h *State) Natives() []service.Native {
	own := func(name string, handle service.Handler) service.Native {
		return service.Native{Name: name, Handle: handle, Repeat: service.ReadOnly}
	}
	return []service.Native{
		own("state list", h.list), own("state save", h.save), own("state restore", h.restore), own("state rm", h.rm),
		{Name: "state clear", Handle: h.clear, Repeat: service.Converges},
	}
}

// list is `state list`: what the caller's apps keep, and the caller's snapshots, in one reply. It shows the stores of the call's
// own device when the call names one (a token pinned to a device names it), else every store of the core's user, and the
// snapshots of the caller only.
func (h *State) list(ctx context.Context, c *service.Request) (service.Reply, error) {
	started := h.now()
	if h.Saved == nil {
		return service.Reply{}, failure(wire.CodeDeviceFailure, "this box keeps no saved app data")
	}
	stores, err := h.Saved.Stores(ctx)
	if err != nil {
		return h.saved(c, "state list", started, err)
	}
	mine := appdata.VisibleTo(stores, "", true)
	rows := make([]any, 0, len(mine))
	for i := range mine {
		device, _ := lifecycle.StoreDevice(mine[i].Key)
		if c.Device != "" && device != dataKey(string(c.Device)) || !c.Reaches(device) {
			continue
		}
		rows = append(rows, storeRow(&mine[i]))
	}
	snaps, err := h.Saved.Snapshots(ctx, snapshotMember)
	if err != nil {
		return h.saved(c, "state list", started, err)
	}
	res := objectOf(h.visible(c, snaps))
	delete(res, "action")
	res["dir"], res["data"] = h.Saved.Root(), rows
	return h.reply(c, "state list", started, res, func(m status.Marks) []string { return stateLines(m, res) })
}

// visible is the snapshot listing a call may see: not another agent session's (service.Caller.Foreign), and for a device-pinned
// token only its device's (offPin), as its store rows are. state list and state rm answer with it (REVIEW-2008 J4). The quota is
// the account's, whoever's snapshots this call may see.
func (h *State) visible(c *service.Request, snaps []appdata.Snapshot) appdata.Listing {
	listing := appdata.List(snaps, h.Saved.Quota())
	visible := make([]appdata.Snapshot, 0, len(listing.Snapshots))
	listing.Bytes = 0
	for i := range listing.Snapshots {
		if !c.Foreign(listing.Snapshots[i].Session) && !offPin(c, &listing.Snapshots[i]) {
			visible = append(visible, listing.Snapshots[i])
			listing.Bytes += listing.Snapshots[i].Bytes
		}
	}
	listing.Snapshots, listing.Count = visible, len(visible)
	return listing
}

func storeRow(s *appdata.Store) map[string]any {
	row := map[string]any{"store": s.Path, "saved": s.Saved, "saved_at": anyOf(s.SavedAt), "files": anyOf(s.Files), "bytes": anyOf(s.Bytes),
		"bundle_id": s.Bundle}
	putDevice(row, s.Key)
	return row
}

// clear is `state clear`: erase what an app keeps on the call's device (every app's with --all), under every iOS it ran on there.
func (h *State) clear(ctx context.Context, c *service.Request) (service.Reply, error) {
	started := h.now()
	args, ok := typedArgs[schema.StateClearArgs](c.Args)
	if !ok {
		return h.refuseUsage(c, "state clear", started, "state clear takes an app", nextstep.Help("state clear")), nil
	}
	app := deref0(args.App)
	switch {
	case isSet(args.All) && app != "":
		return h.refuseUsage(c, "state clear", started, "name the app or give --all, not both", nextstep.Help("state clear")), nil
	case !isSet(args.All) && app == "":
		return h.refuseUsage(c, "state clear", started, "name the app (its name or bundle id), or --all", nextstep.Frostline("state", "list").Hint("it lists the apps that keep data")), nil
	case pathish(app):
		return h.refuseUsage(c, "state clear", started, "name the app (its name or bundle id): a path is not taken here", nextstep.Frostline("app", "list")), nil
	}
	if h.Saved == nil {
		return service.Reply{}, failure(wire.CodeDeviceFailure, "this box keeps no saved app data")
	}
	if isSet(args.Private) {
		if !isSet(args.All) {
			return h.refuseUsage(c, "state clear", started, "--private goes with --all: it ends a private device and all it saved", nextstep.Help("state clear")), nil
		}
		return h.endPrivate(ctx, c, started, isSet(args.KeepKeychain))
	}
	key := dataKey(string(c.Device))
	stores, err := h.Saved.Stores(ctx)
	if err != nil {
		return h.saved(c, "state clear", started, err)
	}
	var targets []appdata.Store
	if isSet(args.All) {
		for i := range stores {
			if ofDevice(stores[i].Key, string(c.Device)) {
				targets = append(targets, stores[i])
			}
		}
	} else {
		bundle, refusal, err := h.bundleOf(app)
		switch {
		case err != nil:
			return service.Reply{}, failure(wire.CodeDeviceFailure, "the app registry could not be read")
		case refusal != nil:
			return h.refuseApp(c, "state clear", started, refusal, nil)
		}
		for i := range stores {
			if ofDevice(stores[i].Key, string(c.Device)) && stores[i].Bundle == bundle {
				targets = append(targets, stores[i])
			}
		}
		if len(targets) == 0 {
			// a word that is no app of the registry's and no bundle id is a mistake: "ok, nothing saved" would hide it
			if bundle == app && !strings.Contains(strings.TrimSuffix(app, ".app"), ".") {
				return h.refuseApp(c, "state clear", started, refusedApp("not-found",
					fmt.Sprintf("no added app and no saved data called %s on device %s", observe.PyRepr(app), key), nextstep.Frostline("state", "list")), nil)
			}
			res := map[string]any{"ok": true, "cleared": []any{}, "note": fmt.Sprintf("no saved data for %s on device %s", bundle, key)}
			return h.reply(c, "state clear", started, res, func(m status.Marks) []string { return stateLines(m, res) })
		}
	}
	for i := range targets { // before the first is erased: a refusal leaves all of them
		t := &targets[i]
		if running, err := h.inUse(ctx, t.Path); err != nil {
			return service.Reply{}, failure(wire.CodeDeviceFailure, "the session records could not be read")
		} else if running {
			return h.refuseLaunch(c, "state clear", started, cliFail("busy", fmt.Sprintf("%s is running on device %s: its data can be erased once it is down", t.Bundle, key),
				map[string]any{"next": nextstep.Frostline("status").Hint("end it first if you started it, then run this again")})), nil
		}
	}
	out := make([]any, 0, len(targets))
	for i := range targets {
		t := &targets[i]
		cleared, err := h.Saved.Clear(ctx, ports.StoreRef{Key: t.Key, Bundle: t.Bundle}, isSet(args.KeepKeychain), false)
		if err != nil {
			return h.saved(c, "state clear", started, err)
		}
		row := objectOf(cleared)
		row["bundle_id"] = t.Bundle
		putDevice(row, t.Key)
		out = append(out, row)
	}
	personWrote(c, string(c.Device))
	res := map[string]any{"ok": true, "cleared": out}
	return h.reply(c, "state clear", started, res, func(m status.Marks) []string { return stateLines(m, res) })
}

// personWrote ends an agent session's ended claim of device once a person's call has written the device's saved data: the
// session's end then leaves that data alone (service.Caller.PersonWrote, REVIEW-2008d N5).
func personWrote(c *service.Request, device string) {
	if err := c.PersonWrote(device); err != nil && c.Stderr != nil {
		_, _ = fmt.Fprintf(c.Stderr, "frostline: device %s: an agent session's claim of its data was not ended (%v); the session's end may clear it\n", device, err)
	}
}

// refused is a refusal the handler made itself, carried out of a step of the call.
type refused struct{ f *service.Failure }

func (r *refused) Error() string { return r.f.Error() }

// refusalOf is the refusal an error carries, nil when it is not one.
func refusalOf(err error) *service.Failure {
	if r, ok := err.(*refused); ok && r != nil { //nolint:errorlint // a value this file made and returned unwrapped
		return r.f
	}
	return nil
}

func refuse(class, message string, next nextstep.Step) *refused {
	return &refused{f: cliFail(class, message, map[string]any{"next": next})}
}

// snapshotName checks the name a snapshot verb names: nil when it may name a snapshot, else the usage refusal.
func (h *State) snapshotName(c *service.Request, cmd string, started time.Time, name string) *service.Reply {
	if appdata.ValidSnapshotName(name) {
		return nil
	}
	reply := h.refuseUsage(c, cmd, started, appdata.NameProblem, nextstep.Frostline("state", "list"))
	return &reply
}

// done answers a snapshot verb with its result, or its refusal.
func (h *State) done(c *service.Request, cmd string, started time.Time, res map[string]any, err error) (service.Reply, error) {
	if err != nil {
		if f := refusalOf(err); f != nil {
			return h.refuseLaunch(c, cmd, started, f), nil
		}
		return h.saved(c, cmd, started, err)
	}
	if res == nil {
		res = map[string]any{}
	}
	return h.reply(c, cmd, started, res, func(m status.Marks) []string { return stateLines(m, res) })
}

// rm is `state rm`: delete one of the caller's snapshots.
func (h *State) rm(ctx context.Context, c *service.Request) (service.Reply, error) {
	started := h.now()
	args, ok := typedArgs[schema.StateRmArgs](c.Args)
	if !ok || deref0(args.Name) == "" {
		return h.refuseUsage(c, "state rm", started, "state rm takes a snapshot name", nextstep.Frostline("state", "list")), nil
	}
	name := *args.Name
	if bad := h.snapshotName(c, "state rm", started, name); bad != nil {
		return *bad, nil
	}
	if h.Saved == nil {
		return service.Reply{}, failure(wire.CodeDeviceFailure, "this box keeps no saved app data")
	}
	if err := foreignSnapshot(ctx, h.Saved, c, name); err != nil {
		return h.done(c, "state rm", started, nil, err)
	}
	res, err := h.remove(ctx, c, snapshotMember, name)
	return h.done(c, "state rm", started, res, err)
}

// foreignSnapshot refuses a call that names a snapshot it may not touch: an agent's that another agent session saved
// (service.Caller.Foreign), and one through a device-pinned token that was saved from another device or from none its receipt
// records (offPin); nil for every other call and for a name no snapshot has. state restore, rm and save --replace ask it, and
// up --from, whose value may be a snapshot's name (a pinned call's up --from also asks pinnedSource).
func foreignSnapshot(ctx context.Context, saved ports.SavedData, c *service.Request, name string) error {
	if !c.RunOwnerOnly && !c.Pinned || saved == nil {
		return nil
	}
	snaps, err := saved.Snapshots(ctx, snapshotMember)
	if err != nil {
		return err //nolint:wrapcheck // done words the saved-data errors
	}
	for i := range snaps {
		switch {
		case snaps[i].Name != name:
		case c.Foreign(snaps[i].Session):
			return &refused{f: service.CustodyFailure(&c.Caller, "snapshot "+name)}
		case offPin(c, &snaps[i]):
			return &refused{f: service.PinFailure(string(c.Device), "snapshot "+name)}
		}
	}
	return nil
}

// pinnedSource refuses the up --from of a device-pinned token's call (service.Caller.Pinned) whose value is not one of its device's
// snapshots: --from takes only a snapshot, so another device's name, a name no snapshot has and a snapshot saved from another
// device are all refused here, before the runtime reads the name (refused_by pin). nil for every unpinned call.
func pinnedSource(ctx context.Context, saved ports.SavedData, c *service.Request, name string) error {
	if !c.Pinned {
		return nil
	}
	if saved != nil {
		snaps, err := saved.Snapshots(ctx, snapshotMember)
		if err != nil {
			return err //nolint:wrapcheck // done words the saved-data errors
		}
		for i := range snaps {
			if snaps[i].Name == name && !offPin(c, &snaps[i]) {
				return nil
			}
		}
	}
	return &refused{f: service.PinFailure(string(c.Device), "snapshot "+name)}
}

// offPin says whether a call through a device-pinned token (service.Caller.Pinned) may not reach snapshot s: one its receipt does
// not record as saved from the call's device, which the token forced. A pinned call whose device has the data key of none (no
// device, auto or default: the device started without --device) reaches none; serve pins no new token to auto or default.
func offPin(c *service.Request, s *appdata.Snapshot) bool {
	return c.Pinned && (dataKey(string(c.Device)) == dataKey("") || !ofDevice(s.Device, string(c.Device)))
}

func (h *State) remove(ctx context.Context, c *service.Request, member, name string) (map[string]any, error) {
	if _, found, err := h.Saved.SnapshotBundle(ctx, member, name); err != nil {
		return nil, err
	} else if !found {
		return nil, refuse("not-found", "no snapshot called "+name, nextstep.Frostline("state", "list"))
	}
	if err := h.Saved.Remove(ctx, member, name); err != nil {
		if _, ok := err.(*ports.SavedError); !ok { //nolint:errorlint // the adapter's own value
			return nil, refuse("internal", fmt.Sprintf("could not remove snapshot %s: %v", name, err), nextstep.Step{})
		}
		return nil, err
	}
	rows, err := h.Saved.Snapshots(ctx, member)
	if err != nil {
		return nil, err
	}
	listing := h.visible(c, rows)
	listing.Action, listing.Removed = "rm", name
	return objectOf(listing), nil
}

// save is `state save`: the data of a stopped app, kept under a name.
func (h *State) save(ctx context.Context, c *service.Request) (service.Reply, error) {
	started := h.now()
	args, ok := typedArgs[schema.StateSaveArgs](c.Args)
	if !ok || deref0(args.Name) == "" {
		return h.refuseUsage(c, "state save", started, "state save takes a snapshot name and --app APP", nextstep.Help("state save")), nil
	}
	name, app := *args.Name, deref0(args.App)
	if bad := h.snapshotName(c, "state save", started, name); bad != nil {
		return *bad, nil
	}
	if app == "" || pathish(app) {
		return h.refuseUsage(c, "state save", started, "give an added app name or a valid bundle ID", nextstep.Frostline("app", "list")), nil
	}
	if h.Saved == nil {
		return service.Reply{}, failure(wire.CodeDeviceFailure, "this box keeps no saved app data")
	}
	bundle, refusal, err := h.bundleOf(app)
	switch {
	case err != nil:
		return service.Reply{}, failure(wire.CodeDeviceFailure, "the app registry could not be read")
	case refusal != nil:
		return h.done(c, "state save", started, nil, refuse(refusal.Class, refusal.What, refusal.Step))
	}
	stores, err := h.Saved.Stores(ctx)
	if err != nil {
		return h.done(c, "state save", started, nil, err)
	}
	key, err := h.savedKey(ctx, string(c.Device), bundle, stores)
	if err != nil {
		return service.Reply{}, failure(wire.CodeDeviceFailure, "the session records could not be read")
	}
	store := h.Saved.Store(ports.StoreRef{Key: key, Bundle: bundle})
	if store == "" {
		return h.done(c, "state save", started, nil, refuse("usage", "give an added app name or a valid bundle ID", nextstep.Step{}))
	}
	if busy, berr := h.inUse(ctx, store); berr != nil {
		return service.Reply{}, failure(wire.CodeDeviceFailure, "the session records could not be read")
	} else if busy {
		return h.done(c, "state save", started, nil, refuse("busy", "stop the app before saving its data snapshot",
			nextstep.Frostline("status").Hint("end it first if you started it, then run this again")))
	}
	if foreign := foreignSnapshot(ctx, h.Saved, c, name); foreign != nil { // --replace never overwrites another session's
		return h.done(c, "state save", started, nil, foreign)
	}
	report, err := h.Saved.Save(ctx, &ports.SnapshotSave{Member: snapshotMember, Name: name, App: app, From: ports.StoreRef{Key: key, Bundle: bundle},
		Replace: isSet(args.Replace), Session: c.Session})
	if err != nil {
		return h.done(c, "state save", started, nil, err)
	}
	res := objectOf(report)
	res["ok"], res["action"], res["snapshot"], res["bundle_id"] = true, "save", name, bundle
	putDevice(res, key)
	return h.done(c, "state save", started, res, nil)
}

// restore is `state restore`: a snapshot cloned into the call's device's empty store of its app, under the iOS that saved it.
func (h *State) restore(ctx context.Context, c *service.Request) (service.Reply, error) {
	started := h.now()
	args, ok := typedArgs[schema.StateRestoreArgs](c.Args)
	if !ok || deref0(args.Name) == "" {
		return h.refuseUsage(c, "state restore", started, "state restore takes a snapshot name", nextstep.Frostline("state", "list")), nil
	}
	name := *args.Name
	if bad := h.snapshotName(c, "state restore", started, name); bad != nil {
		return *bad, nil
	}
	if h.Saved == nil {
		return service.Reply{}, failure(wire.CodeDeviceFailure, "this box keeps no saved app data")
	}
	if err := foreignSnapshot(ctx, h.Saved, c, name); err != nil {
		return h.done(c, "state restore", started, nil, err)
	}
	bundle, found, err := h.Saved.SnapshotBundle(ctx, snapshotMember, name)
	if err != nil {
		return h.done(c, "state restore", started, nil, err)
	}
	if !found {
		return h.done(c, "state restore", started, nil, refuse("not-found", "no snapshot called "+name, nextstep.Frostline("state", "list")))
	}
	device := string(c.Device)
	snaps, err := h.Saved.Snapshots(ctx, snapshotMember)
	if err != nil {
		return h.done(c, "state restore", started, nil, err)
	}
	key := dataKey(device)
	for i := range snaps {
		if snaps[i].Name == name {
			_, version := lifecycle.StoreDevice(snaps[i].Device)
			key = lifecycle.StoreKeyOn(device, version)
		}
	}
	into := ports.StoreRef{Key: key, Bundle: bundle}
	report, err := h.Saved.Restore(ctx, &ports.SnapshotRestore{Member: snapshotMember, Name: name, Device: device, Into: into,
		InUse: func(ctx context.Context) (bool, error) { return h.inUse(ctx, h.Saved.Store(into)) }})
	if err != nil {
		return h.done(c, "state restore", started, nil, err)
	}
	personWrote(c, device)
	res := objectOf(report)
	res["ok"], res["action"], res["snapshot"], res["bundle_id"] = true, "restore", name, bundle
	putDevice(res, key)
	return h.done(c, "state restore", started, res, nil)
}
