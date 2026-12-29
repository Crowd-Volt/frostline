package lifecycleverbs

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"path"
	"time"

	"frostline/api/wire"
	"frostline/domain/appdata"
	"frostline/domain/lifecycle"
	"frostline/domain/nextstep"
	"frostline/ports"
	"frostline/service"
)

// dataKey is frostline_core.app_data_device: the key of the saved app data of the device a call acts on.
func dataKey(device string) string { return lifecycle.PushDataKey(device) }

// ofDevice says whether the store under key is one of device's, whichever iOS wrote it.
func ofDevice(key, device string) bool {
	name, _ := lifecycle.StoreDevice(key)
	return name == dataKey(device)
}

// savedKey is the key of the data of bundle that a call on device means when it names no iOS: that of the iOS the app last ran on there, or
// else the one the device last ran. Where that iOS saved nothing of the app and one other did, it is the other's, unless the app runs
// at this moment: then the home it runs with is meant.
func (r *Reads) savedKey(ctx context.Context, device, bundle string, stores []appdata.Store) (string, error) {
	sessions, err := r.load(ctx)
	if err != nil {
		return "", err
	}
	key, own, runs, newest := dataKey(device), false, false, -1.0
	for _, s := range sessions {
		data, _ := s.doc["app_data"].(map[string]any)
		store := str(data, "store")
		k := path.Base(path.Dir(store))
		if store == "" || !ofDevice(k, device) {
			continue
		}
		mine, began := path.Base(store) == bundle, num(s.doc, "t_up")
		if mine && !own || mine == own && began > newest {
			key, own, newest = k, mine, began
			runs = mine && s.alive && !terminal(str(s.doc, "state"))
		}
	}
	var saved []string
	for i := range stores {
		if stores[i].Saved && stores[i].Bundle == bundle && ofDevice(stores[i].Key, device) {
			saved = append(saved, stores[i].Key)
		}
	}
	if len(saved) == 1 && !runs {
		return saved[0], nil
	}
	return key, nil
}

// putDevice puts the device of a data key into an answer, and the iOS that wrote the data when it is not the default one.
func putDevice(res map[string]any, key string) {
	device, version := lifecycle.StoreDevice(key)
	res["device"] = device
	if version != "" {
		res["runtime"] = version
	}
}

// snapshotMember is whose snapshots a call sees: the local user's.
const snapshotMember = "local"

// bundleOf is the bundle id of the app a caller names: the registry's own answer for a name of theirs or a shared app (the
// Info.plist's id), else the word itself, taken as a bundle id. A registry app whose id cannot be read is a refusal. A part of
// a name picks no app: `state clear` erases what this answers.
func (r *Reads) bundleOf(name string) (bundle string, refusal *ports.AppError, err error) {
	if own, ok := lifecycle.SystemBundle(name); ok { // `settings` as up takes it: the runtime's own app is in no registry
		return own, nil, nil
	}
	listed, err := r.Apps()
	if err != nil {
		return "", nil, fmt.Errorf("list the apps: %w", err)
	}
	hit, found := lifecycle.ResolveApp(listed, name, "", false)
	if !found {
		return name, nil, nil
	}
	if hit.BundleID == nil || *hit.BundleID == "" {
		return "", refusedApp("usage", "cannot read the bundle id of "+hit.Path, nextstep.Frostline("app", "list")), nil
	}
	return *hit.BundleID, nil, nil
}

// inUse is whether a live session runs the saved data in store: a stopped device, an ended session and a session whose
// supervisor is gone are not running it.
func (r *Reads) inUse(ctx context.Context, store string) (bool, error) {
	sessions, err := r.load(ctx)
	if err != nil {
		return false, err
	}
	for _, s := range sessions {
		if terminal(str(s.doc, "state")) || !s.alive {
			continue
		}
		if data, _ := s.doc["app_data"].(map[string]any); str(data, "store") == store {
			return true, nil
		}
	}
	return false, nil
}

// savedFailure answers a refusal of the saved data's own as the CLI's error: its class, its words, the next step, and for a clone
// that was too big what it found.
func savedFailure(err error) (*service.Failure, bool) {
	var saved *ports.SavedError
	if !errors.As(err, &saved) {
		return nil, false
	}
	fields := map[string]any{}
	if !saved.Step.IsZero() {
		fields["next"] = saved.Step
	}
	if saved.Bytes > 0 || saved.Limit > 0 {
		fields["bytes"], fields["limit"] = saved.Bytes, saved.Limit
	}
	return cliFail(saved.Kind, saved.Message, fields), true
}

// saved is the verb's refusal for an error of the saved data (its own, else a failure of the box).
func (r *Reads) saved(c *service.Request, cmd string, started time.Time, err error) (service.Reply, error) {
	if f, ok := savedFailure(err); ok {
		return r.refuseLaunch(c, cmd, started, f), nil
	}
	return service.Reply{}, failure(wire.CodeDeviceFailure, "the saved app data could not be read or changed")
}

func anyOf(raw json.RawMessage) any {
	if len(raw) == 0 {
		return nil
	}
	var v any
	if json.Unmarshal(raw, &v) != nil {
		return nil
	}
	return v
}

// asMap is the JSON object a typed value writes, to add the answer's own keys to.
func objectOf(v any) map[string]any {
	raw, err := json.Marshal(v)
	if err != nil {
		return map[string]any{}
	}
	out := map[string]any{}
	_ = json.Unmarshal(raw, &out)
	return out
}
