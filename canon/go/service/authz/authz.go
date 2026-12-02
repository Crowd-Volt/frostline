// Package authz classifies the verbs the service admits and words its permission refusals. The core runs as one account and admits only
// that account's own processes, so there is no rule that depends on who the caller is: what remains is what the verb is (a read, a
// store verb, a step the core runs itself) and the name a device may have.
package authz

import (
	"fmt"
	"regexp"

	"frostline/schema"
)

// readOnly reports the verbs that read no one device's session (frostline_users.READ_ONLY).
func readOnly(v string) bool {
	switch v {
	case "devices", "wait", "ps", "apps", "help", "selftest", "version", "skill", "_shot", "receipt":
		return true
	}
	return false
}

// deviceReads reports frostline_users.DEVICE_READS.
func deviceReads(v string) bool {
	switch v {
	case "status", "screenshot", "ui-tree", "ocr", "find", "wait-for", "wait-stable", "look", "stats", "logs",
		"record", "audio", "snapshot", "_evidence", "expect":
		return true
	}
	return false
}

// resolvedReads reports frostline_users.RESOLVED_READS.
func resolvedReads(v string) bool {
	switch v {
	case "devices", "ps", "run", "wait", "doctor", "report", "autopsy", "_read-run", "_shot":
		return true
	}
	return false
}

// IsRead reports a verb of any read set: a verb that changes state cannot register as read-only, and a read cannot declare it
// changes state (service.NewNatives).
func IsRead(v string) bool { return readOnly(v) || deviceReads(v) || resolvedReads(v) }

// Diagnostic reports the verbs that say what the box is doing (`doctor`, `ps`): they get call slots of their own (the server's
// MaxDiagCalls), so an account that holds its whole share of calls can still run them. `ps` is also what the runtime steps of a
// running call ask for the account's processes: refused for those calls' own share, the call that made it failed.
func Diagnostic(v string) bool { return v == "doctor" || v == "ps" }

// StoreVerb reports the internal verbs that read and write the core's own database (the session and ownership stores).
// The CLI's tools call them while a call of the same account runs, so the service gives them a lane and connection slots of
// their own: a store call is never refused because the calls it serves fill the device lane or the account's call slots.
// The manifest declares core_role "store".
func StoreVerb(v string) bool { return schema.StoreVerb(v) }

// InternalStep reports the steps the core runs itself, as the caller, for one of its own verbs (`up`, `relaunch` and `down` run `_runtime`, `test` runs `_test-step`,
// `add` runs `_warm-app`; status, stats and wait ask `_runtime state`; `record` runs `_record-capture`). Each declares core_role
// "step" in its manifest, and that is the whole list. No call from any route may name one: the service answers it as an unknown
// command, and the step itself refuses to run unless the core started it.
func InternalStep(v string) bool { return schema.CoreStep(v) }

var deviceRE = regexp.MustCompile(`^[0-9A-Za-z][0-9A-Za-z-]{0,15}$`)

// Denial is a refusal in the CLI's own words: one JSON line {ok:false, error:"permission", message, next, ...} and exit 2.
type Denial struct {
	Message string
	Next    string
}

func (d *Denial) Error() string { return d.Message }

// DeviceNameError is frostline_users.device_name_error: "" when the name is acceptable.
func DeviceNameError(name string, allowAuto bool) string {
	switch {
	case name == "":
		return ""
	case name == "auto" && allowAuto:
		return ""
	case name == "auto":
		return "--device auto is for up; name the device"
	case !deviceRE.MatchString(name):
		return fmt.Sprintf("device must match %s: at most %d characters (got %d), starting with an ASCII letter or digit; "+
			"the rest may also include hyphens", "[0-9A-Za-z][0-9A-Za-z-]{0,15}", 16, len([]rune(name)))
	}
	return ""
}
