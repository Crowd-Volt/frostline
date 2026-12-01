package lifecycleverbs

import (
	"context"
	"errors"
	"fmt"
	"time"

	"frostline/api/wire"
	"frostline/domain/appdata"
	"frostline/domain/status"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
	"frostline/service/authz"
)

// snapshotWindow is how long the thread snapshot of a running session waits for the snapshotter, as the CLI's --timeout default.
const snapshotWindow = 20.0

// Snapshot serves `frostline snapshot` (frostline_core.cmd_snapshot and cmd_app_data_snapshot): save, restore, list and remove the
// caller's named app-data snapshots, or, with no action, write a thread snapshot of the running session (the runtime's). A snapshot
// is a folder of the caller's own: list and rm only ever see theirs.
type Snapshot struct {
	Saved ports.SavedData
	Reads
}

// Native is snapshot, ready to register. It is a device read for authz (the thread snapshot reads the session). The actions on
// saved data act on the caller's own device and never follow the one device they have up: only the thread snapshot does.
func (h *Snapshot) Native() service.Native {
	return service.Native{Name: "snapshot", Handle: h.Handle, Repeat: service.ReadOnly, Gate: service.LateRead, Read: service.ReadHanded, OwnDevice: true,
		LiveWhen: func(a service.Args) bool { return snapshotAction(a) == "" }}
}

// snapshotAction is the action a snapshot call names, "" for the thread snapshot.
func snapshotAction(a service.Args) string {
	switch args := service.TypedArguments(a).(type) {
	case *schema.SnapshotArgs:
		if args != nil {
			return deref0(args.Action)
		}
	case *schema.SnapshotListArgs:
		if args != nil {
			return deref0(args.Action)
		}
	case *schema.SnapshotSaveArgs:
		if args != nil {
			return deref0(args.Action)
		}
	case *schema.SnapshotRestoreArgs:
		if args != nil {
			return deref0(args.Action)
		}
	case *schema.SnapshotRmArgs:
		if args != nil {
			return deref0(args.Action)
		}
	}
	return ""
}

type snapshotCall struct {
	action, name, app string
	timeout           float64
	limit             int64
	force             bool
}

func snapshotCallOf(c *service.Request) snapshotCall {
	call := snapshotCall{timeout: snapshotWindow}
	switch args := service.TypedArguments(c.Args).(type) {
	case *schema.SnapshotArgs:
		if args != nil {
			call.action, call.force = deref0(args.Action), isSet(args.Force)
			if args.Timeout != nil {
				call.timeout = *args.Timeout
			}
		}
	case *schema.SnapshotListArgs:
		if args != nil {
			call.action, call.force = deref0(args.Action), isSet(args.Force)
		}
	case *schema.SnapshotSaveArgs:
		if args != nil {
			call.action, call.name, call.app, call.force = deref0(args.Action), deref0(args.SnapshotName), deref0(args.SnapshotApp), isSet(args.Force)
			if args.LimitMib != nil {
				call.limit = *args.LimitMib
			}
		}
	case *schema.SnapshotRestoreArgs:
		if args != nil {
			call.action, call.name, call.force = deref0(args.Action), deref0(args.SnapshotName), isSet(args.Force)
			if args.LimitMib != nil {
				call.limit = *args.LimitMib
			}
		}
	case *schema.SnapshotRmArgs:
		if args != nil {
			call.action, call.name, call.force = deref0(args.Action), deref0(args.SnapshotName), isSet(args.Force)
		}
	}
	return call
}

// Handle answers one snapshot call.
func (h *Snapshot) Handle(ctx context.Context, c *service.Request) (service.Reply, error) {
	started := h.now()
	call := snapshotCallOf(c)
	switch call.action {
	case "", "list":
		if deref0(snapshotOut(c)) != "" {
			return h.refuseUsage(c, "snapshot", started, "the thread snapshot is kept in the run folder: --out is not taken here", "frostline artifacts list"), nil
		}
	case "save", "restore", "rm":
		if !appdata.ValidSnapshotName(call.name) {
			return h.refuseUsage(c, "snapshot", started, appdata.NameProblem, "frostline snapshot list"), nil
		}
		if call.action == "save" && (call.app == "" || pathish(call.app)) {
			return h.refuseUsage(c, "snapshot", started, "give an added app name or a valid bundle ID", "frostline apps"), nil
		}
	default:
		return h.refuseUsage(c, "snapshot", started, "snapshot takes save, restore, list or rm", "frostline snapshot --help"), nil
	}
	if err := h.gate(ctx, c, call.action, call.force); err != nil {
		var denial *authz.Denial
		if errors.As(err, &denial) {
			return h.refuseRead(c, "snapshot", started, denial), nil
		}
		return service.Reply{}, failure(wire.CodeDeviceFailure, "the device's session record could not be read; nothing was done")
	}
	if call.action == "" {
		return h.threads(ctx, c, started, call.timeout)
	}
	if h.Saved == nil {
		return service.Reply{}, failure(wire.CodeDeviceFailure, "this box keeps no saved app data")
	}
	w := h.who(c)
	member := h.snapshotMember(w)
	res, err := map[string]any{}, error(nil)
	switch call.action {
	case "list":
		rows, lerr := h.Saved.Snapshots(ctx, member)
		if lerr != nil {
			return h.saved(c, "snapshot", started, lerr)
		}
		res = objectOf(appdata.List(rows, h.Saved.Quota()))
	case "rm":
		res, err = h.remove(ctx, c, started, member, call.name)
	case "save":
		res, err = h.save(ctx, c, w, member, &call)
	case "restore":
		res, err = h.restore(ctx, c, w, member, &call)
	}
	if err != nil {
		if f := refusalOf(err); f != nil {
			return h.refuseLaunch(c, "snapshot", started, f), nil
		}
		return h.saved(c, "snapshot", started, err)
	}
	return h.reply(c, "snapshot", started, res, func(m status.Marks) []string { return snapshotLines(m, res) })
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

func refuse(class, message, next string) *refused {
	fields := map[string]any{}
	if next != "" {
		fields["next"] = next
	}
	return &refused{f: cliFail(class, message, fields)}
}

func (h *Snapshot) remove(ctx context.Context, _ *service.Request, _ time.Time, member, name string) (map[string]any, error) {
	if _, found, err := h.Saved.SnapshotBundle(ctx, member, name); err != nil {
		return nil, err
	} else if !found {
		return nil, refuse("not-found", "no snapshot called "+name, "frostline snapshot list")
	}
	if err := h.Saved.Remove(ctx, member, name); err != nil {
		if _, ok := err.(*ports.SavedError); !ok { //nolint:errorlint // the adapter's own value
			return nil, refuse("internal", fmt.Sprintf("could not remove snapshot %s: %v", name, err), "")
		}
		return nil, err
	}
	rows, err := h.Saved.Snapshots(ctx, member)
	if err != nil {
		return nil, err
	}
	listing := appdata.List(rows, h.Saved.Quota())
	listing.Action, listing.Removed = "rm", name
	return objectOf(listing), nil
}

func (h *Snapshot) save(ctx context.Context, c *service.Request, w who, member string, call *snapshotCall) (map[string]any, error) {
	bundle, refusal, err := h.bundleOf(w, call.app)
	switch {
	case err != nil:
		return nil, failure(wire.CodeDeviceFailure, "the app registry could not be read")
	case refusal != nil:
		return nil, refuse(refusal.Class, refusal.What, refusal.Next)
	}
	key := h.dataKey(ctx, w, string(c.Device), call.force)
	store := h.Saved.Store(ports.StoreRef{Key: key, Bundle: bundle})
	if store == "" {
		return nil, refuse("usage", "give an added app name or a valid bundle ID", "")
	}
	if busy, berr := h.inUse(ctx, store); berr != nil {
		return nil, failure(wire.CodeDeviceFailure, "the session records could not be read")
	} else if busy {
		return nil, refuse("busy", "stop the app before saving its data snapshot", "frostline down")
	}
	report, err := h.Saved.Save(ctx, &ports.SnapshotSave{Member: member, Name: call.name, App: call.app, From: ports.StoreRef{Key: key, Bundle: bundle},
		LimitMiB: call.limit, Replace: call.force})
	if err != nil {
		return nil, err
	}
	res := objectOf(report)
	res["ok"], res["action"], res["snapshot"], res["bundle_id"], res["device"] = true, "save", call.name, bundle, key
	return res, nil
}

func (h *Snapshot) restore(ctx context.Context, c *service.Request, w who, member string, call *snapshotCall) (map[string]any, error) {
	bundle, found, err := h.Saved.SnapshotBundle(ctx, member, call.name)
	if err != nil {
		return nil, err
	}
	if !found {
		return nil, refuse("not-found", "no snapshot called "+call.name, "frostline snapshot list")
	}
	device := string(c.Device)
	key := h.dataKey(ctx, w, device, call.force)
	into := ports.StoreRef{Key: key, Bundle: bundle}
	report, err := h.Saved.Restore(ctx, &ports.SnapshotRestore{Member: member, Name: call.name, Device: device, Into: into, LimitMiB: call.limit,
		InUse: func(ctx context.Context) (bool, error) { return h.inUse(ctx, h.Saved.Store(into)) }})
	if err != nil {
		return nil, err
	}
	res := objectOf(report)
	res["ok"], res["action"], res["snapshot"], res["bundle_id"], res["device"] = true, "restore", call.name, bundle, key
	return res, nil
}

// threads is the thread snapshot of the running session: the runtime asks its snapshotter and waits for it.
func (h *Snapshot) threads(ctx context.Context, c *service.Request, started time.Time, seconds float64) (service.Reply, error) {
	if h.State == nil {
		return service.Reply{}, failure(wire.CodeDeviceFailure, "no runtime state")
	}
	doc, err := h.State.Threads(ctx, h.asker(c), seconds)
	if err != nil {
		return h.stepFailure(c, "snapshot", started, err)
	}
	res, err := stepAnswerOf(doc)
	if err != nil {
		return h.stepFailure(c, "snapshot", started, err)
	}
	return h.reply(c, "snapshot", started, res, func(m status.Marks) []string { return snapshotLines(m, res) })
}
