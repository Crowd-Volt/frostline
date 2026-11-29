package main

import (
	"encoding/json"
	"time"

	"frostline/adapters/sqlite"
	"frostline/domain/model"
	"frostline/service"
	lifecycleverbs "frostline/service/verbs/lifecycle"
)

// sessionHandler wires the internal verb _session (service/verbs/lifecycle) to the core's store and its admin test.
func sessionHandler(store lifecycleverbs.Store, facts groupFacts, state string) service.Handler {
	return (&lifecycleverbs.Session{Store: store, State: state, Gone: replaceable("/proc", service.HostBootID()), DirectAdmin: func(c *service.Request) bool { return directAdmin(c, facts) }}).Handle
}

// replaceable reports whether a new session may take the slot of a stored record that is not over. Only `up` publishes a
// new id, and it holds the device lock that it hands to its supervisor, so a record that never named one is a dead up's;
// a record with a supervisor is judged as reconcile judges it.
func replaceable(procfs, bootID string) func([]byte) bool {
	return func(doc []byte) bool {
		var r service.SessionRecord
		if json.Unmarshal(doc, &r) != nil {
			return false
		}
		return r.SupervisorPID <= 0 || service.Judge{Procfs: procfs, BootID: bootID, Now: time.Now()}.Judge(&r) != service.Alive
	}
}

// sessionKey is the store key of a tap's device: "" is the solo session.
func sessionKey(device model.DeviceID) string {
	if device == "" {
		return sqlite.SoloSession
	}
	return string(device)
}
