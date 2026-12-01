package lifecycleverbs

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"time"

	"frostline/api/wire"
	"frostline/domain/lifecycle"
	"frostline/ports"
	"frostline/service"
	"frostline/service/authz"
)

// dataKey is frostline_core.app_data_device: the key of the saved app data of the device a call acts on. An admin's --force acts on
// the data of the device's owner.
func (r *Reads) dataKey(ctx context.Context, w who, device string, force bool) string {
	key := lifecycle.PushDataKey(w.Team, w.Account, device, authz.DefaultDevice(w.Account, r.Facts))
	if w.Team && force && w.Admin {
		if owners, err := r.Owners(ctx); err == nil && owners[device] != "" {
			key = lifecycle.PushDataKey(true, owners[device], device, authz.DefaultDevice(owners[device], r.Facts))
		}
	}
	return key
}

// snapshotMember is whose snapshots a call sees: the account's own on a team box, the local user's otherwise.
func (r *Reads) snapshotMember(w who) string {
	if w.Team && w.Account != "" {
		return "@" + w.Account
	}
	return "local"
}

// bundleOf is the bundle id of the app a caller names: the registry's own answer for a name of theirs or a shared app (the
// Info.plist's id), else the word itself, taken as a bundle id. A registry app whose id cannot be read is a refusal.
func (r *Reads) bundleOf(w who, name string) (bundle string, refusal *ports.AppError, err error) {
	owner := ""
	if w.Team {
		owner = w.Account
	}
	listed, err := r.Apps(owner)
	if err != nil {
		return "", nil, fmt.Errorf("list the apps: %w", err)
	}
	hit, found := lifecycle.ResolveApp(listed, name, owner, true)
	if !found {
		return name, nil, nil
	}
	if hit.BundleID == nil || *hit.BundleID == "" {
		return "", &ports.AppError{Class: "usage", What: "cannot read the bundle id of " + hit.Path, Next: "frostline apps"}, nil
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
	if saved.Next != "" {
		fields["next"] = saved.Next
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
