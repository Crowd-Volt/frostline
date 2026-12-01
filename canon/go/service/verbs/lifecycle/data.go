package lifecycleverbs

import (
	"context"
	"fmt"
	"time"

	"frostline/api/wire"
	"frostline/domain/appdata"
	"frostline/domain/status"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// Data serves `frostline data` (canon4.25 goal 1): the apps' saved data (STATE/appdata/KEY/BUNDLE), listed or erased for the caller's
// own device, as `xcrun simctl erase` or deleting the app does on the simulator. A member lists their own; an erase of an app that is
// running on that device is refused. The files are the saved data's own (ports.SavedData).
type Data struct {
	Saved ports.SavedData
	Reads
}

// Native is data, ready to register: erasing what is erased again says so and leaves it so. It changes a device's data, so it needs
// a device the caller owns; what that means for a device nobody has started, or one a session from before accounts runs, depends on
// the device's live state, which the handler asks (frostline_users.device_check), so it takes the late write gate.
func (h *Data) Native() service.Native {
	return service.Native{Name: "data", Handle: h.Handle, Repeat: service.Converges, Gate: service.LateWrite, OwnDevice: true}
}

// Handle answers one data call.
func (h *Data) Handle(ctx context.Context, c *service.Request) (service.Reply, error) {
	started := h.now()
	args, ok := typedArgs[schema.DataArgs](c.Args)
	if !ok {
		return h.refuseUsage(c, "data", started, "data takes list or clear", "frostline data --help"), nil
	}
	switch deref0(args.Action) {
	case "list":
		return h.list(ctx, c, started)
	case "clear":
		switch {
		case isSet(args.All) && deref0(args.Target) != "":
			return h.refuseUsage(c, "data", started, "name the app or give --all, not both", "frostline data clear --help"), nil
		case !isSet(args.All) && deref0(args.Target) == "":
			return h.refuseUsage(c, "data", started, "name the app (its name or bundle id), or --all", "frostline data list"), nil
		case pathish(deref0(args.Target)):
			return h.refuseUsage(c, "data", started, "name the app (its name or bundle id): a path is not taken here", "frostline apps"), nil
		}
		return h.clear(ctx, c, started, args)
	}
	return h.refuseUsage(c, "data", started, "data takes list or clear", "frostline data --help"), nil
}

func (h *Data) list(ctx context.Context, c *service.Request, started time.Time) (service.Reply, error) {
	if h.Saved == nil {
		return service.Reply{}, failure(wire.CodeDeviceFailure, "this box keeps no saved app data")
	}
	w := h.who(c)
	stores, err := h.Saved.Stores(ctx)
	if err != nil {
		return h.saved(c, "data", started, err)
	}
	mine := appdata.VisibleTo(stores, w.Account, !w.Team || w.Admin) // L4-0228: a member sees their own saved data only
	rows := make([]any, 0, len(mine))
	for i := range mine {
		rows = append(rows, storeRow(&mine[i]))
	}
	res := map[string]any{"ok": true, "dir": h.Saved.Root(), "data": rows}
	return h.reply(c, "data", started, res, func(m status.Marks) []string { return dataLines(m, res) })
}

func storeRow(s *appdata.Store) map[string]any {
	return map[string]any{"store": s.Path, "saved": s.Saved, "saved_at": anyOf(s.SavedAt), "files": anyOf(s.Files), "bytes": anyOf(s.Bytes),
		"device": s.Key, "bundle_id": s.Bundle}
}

func (h *Data) clear(ctx context.Context, c *service.Request, started time.Time, args *schema.DataArgs) (service.Reply, error) {
	if h.Saved == nil {
		return service.Reply{}, failure(wire.CodeDeviceFailure, "this box keeps no saved app data")
	}
	w, device, force := h.who(c), string(c.Device), isSet(args.Force)
	if what, next, denied, err := h.deviceDenial(ctx, "data", w, device, force, c.RunOwnerOnly); err != nil {
		return service.Reply{}, failure(wire.CodeDeviceFailure, "the device's records could not be read")
	} else if denied {
		return h.refuseLaunch(c, "data", started, cliFail("permission", what, map[string]any{"next": next})), nil
	}
	key := h.dataKey(ctx, w, device, force)
	stores, err := h.Saved.Stores(ctx)
	if err != nil {
		return h.saved(c, "data", started, err)
	}
	var targets []appdata.Store
	if isSet(args.All) {
		for i := range stores {
			if stores[i].Key == key {
				targets = append(targets, stores[i])
			}
		}
	} else {
		bundle, refusal, err := h.bundleOf(w, deref0(args.Target))
		switch {
		case err != nil:
			return service.Reply{}, failure(wire.CodeDeviceFailure, "the app registry could not be read")
		case refusal != nil:
			return h.refuseApp(c, "data", started, refusal, nil)
		}
		for i := range stores {
			if stores[i].Key == key && stores[i].Bundle == bundle {
				targets = append(targets, stores[i])
			}
		}
		if len(targets) == 0 {
			res := map[string]any{"ok": true, "cleared": []any{}, "note": fmt.Sprintf("no saved data for %s on device %s", bundle, key)}
			return h.reply(c, "data", started, res, func(m status.Marks) []string { return dataLines(m, res) })
		}
	}
	out := make([]any, 0, len(targets))
	for i := range targets {
		t := &targets[i]
		if t.Key == key && (device != "" || key == "default") {
			if running, err := h.inUse(ctx, t.Path); err != nil {
				return service.Reply{}, failure(wire.CodeDeviceFailure, "the session records could not be read")
			} else if running {
				return h.refuseLaunch(c, "data", started, cliFail("busy", fmt.Sprintf("%s is running on device %s; end it first (frostline down)", t.Bundle, key), nil)), nil
			}
		}
		cleared, err := h.Saved.Clear(ctx, ports.StoreRef{Key: t.Key, Bundle: t.Bundle}, isSet(args.KeepKeychain), force)
		if err != nil {
			return h.saved(c, "data", started, err)
		}
		row := objectOf(cleared)
		row["bundle_id"], row["device"] = t.Bundle, key
		out = append(out, row)
	}
	res := map[string]any{"ok": true, "cleared": out}
	return h.reply(c, "data", started, res, func(m status.Marks) []string { return dataLines(m, res) })
}
