package main

import (
	"context"
	"encoding/json"
	"time"

	"frostline/adapters/hostfacts"
	"frostline/adapters/sqlite"
	"frostline/domain/model"
	"frostline/ports"
	"frostline/service"
	lifecycleverbs "frostline/service/verbs/lifecycle"
)

// sessionHandler is _session (service/verbs/lifecycle) over a store, with no launch boost.
func sessionHandler(store lifecycleverbs.Store, state string) service.Handler {
	return sessionVerb(store, state, nil).Handle
}

// sessionVerb is the _session verb itself, which the lifecycle family then gives its prepared devices (Deps.Sessions).
func sessionVerb(store lifecycleverbs.Store, state string, boost ports.LaunchBoost) *lifecycleverbs.Session {
	return &lifecycleverbs.Session{Store: store, State: state, Gone: replaceable(service.HostBootID()), Boost: boost}
}

// replaceable reports whether a new session may take the slot of a stored record that is not over. Only `up` publishes a
// new id, holding the device lock it hands to its supervisor: a record that never named one is a dead up's; one that did
// is judged as reconcile judges it.
func replaceable(bootID string) func([]byte) bool {
	return func(doc []byte) bool {
		var r service.SessionRecord
		if json.Unmarshal(doc, &r) != nil {
			return false
		}
		return r.SupervisorPID <= 0 || service.Judge{BootID: bootID, Now: time.Now()}.Judge(&r) != service.Alive
	}
}

// orphaned is why a stored record not over is orphaned as a stop reads it (service.Judge), "" while it lives.
func orphaned(runs func(int, uint64) bool, bootID string) func([]byte) string {
	return func(doc []byte) string {
		var r service.SessionRecord
		if json.Unmarshal(doc, &r) != nil {
			return ""
		}
		if v := (service.Judge{Runs: runs, BootID: bootID, Now: time.Now()}).Judge(&r); v != service.Alive {
			return v.Why()
		}
		return ""
	}
}

// runSessions is the store's copy of a session's record in its run.
func runSessions(store *sqlite.Store) func(context.Context, string) ([]byte, bool, error) {
	return func(ctx context.Context, sid string) ([]byte, bool, error) {
		return store.RunDoc(ctx, sid, ports.RunSession)
	}
}

// sessionKey is the store key of a tap's device: "" is the solo session.
func sessionKey(device model.DeviceID) string {
	if device == "" {
		return sqlite.SoloSession
	}
	return string(device)
}

// treeDown is a Down on a lab tree's state (cli/labstop): the Stopper with no kit custody.
func treeDown(state, runs string, rec lifecycleverbs.DownSessions, stopped func(context.Context, string) ([]byte, bool, error)) *lifecycleverbs.Down {
	d := &lifecycleverbs.Down{Sessions: rec, Claim: hostfacts.StandbyClaimer(state), Exit: hostfacts.WaitExit}
	d.Stopper = &hostfacts.Stopper{State: state, Runs: runs, NoBackground: true, Records: d, Orphan: orphaned(nil, service.HostBootID()), Stopped: stopped}
	return d
}
