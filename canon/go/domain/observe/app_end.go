package observe

import (
	"encoding/json"
	"fmt"
	"strings"

	"frostline/domain/nextstep"
)

// What a reply says of an app that ended while its device's session stayed up. The words come from the supervisor's record of the
// exit (the session's app_exit), which may still be missing: the device knows that a process is gone before anybody knows why.

// appEndNext is the way on after an exit that nothing else explains (frostline_runs.app_gone).
func appEndNext() nextstep.Step {
	return nextstep.Frostline("autopsy").Hint("autopsy says why it exited, logs shows its last lines; then relaunch starts it again").
		Or(nextstep.Frostline("logs", "--native", "--tail", "40"), nextstep.Frostline("relaunch"))
}

// watchdogNext is the way on after an exit by the render watchdog (frostline_runs.WATCHDOG_NEXT).
func watchdogNext() nextstep.Step {
	return nextstep.Frostline("device", "list").Hint("run fewer devices, takes or builds at once on this machine, then relaunch; autopsy shows the evidence").
		Or(nextstep.Frostline("relaunch"), nextstep.Frostline("autopsy"))
}

// RenderWatchdog is the killed_by of an app that Frostline's own watchdog took down.
const RenderWatchdog = "render-watchdog"

// OwnCheck is the killed_by of an app that Frostline's own check of the files a device starts from ended (frostline_runs.OWN_CHECK).
const OwnCheck = "own-check"

// ownCheckNext is the way on after it (frostline_runs.OWN_CHECK_NEXT).
func ownCheckNext() nextstep.Step {
	return nextstep.Frostline("doctor").Hint("take the device down if you started it, then start the app again; if it ends so again, doctor looks at the files")
}

// AppEnd is an exit as a reply words it.
type AppEnd struct {
	// How is " (exit status 0)" or " (SIGTRAP)", and Why ": " and what is known of the reason. Either is "" when nothing says it.
	How string
	Why string
	// KilledBy is RenderWatchdog or OwnCheck when that was it, and Next the way on.
	KilledBy string
	Next     nextstep.Step
}

// Text is the end after what (as in "the app ended").
func (e *AppEnd) Text(what string) string { return what + e.How + e.Why }

// ReadAppEnd words the supervisor's record of an exit; nil is a record nobody has written yet.
func ReadAppEnd(record []byte) *AppEnd {
	var account struct {
		Status   *int64 `json:"exit_status"`
		Watchdog *struct {
			Budget *int64 `json:"budget_s"`
			Stall  *int64 `json:"stall_pct"`
		} `json:"watchdog"`
		Signal   string `json:"exit_signal"`
		FaultAt  string `json:"fault_at"` // "at HelloWorld+0x735e4", when the log says where
		KilledBy string `json:"killed_by"`
		OwnCheck string `json:"own_check"` // what the check found
	}
	end := &AppEnd{Next: appEndNext()}
	if len(record) == 0 || json.Unmarshal(record, &account) != nil {
		return end
	}
	switch {
	case account.Status != nil:
		end.How = fmt.Sprintf(" (exit status %d)", *account.Status)
	case account.Signal != "":
		end.How = " (" + strings.TrimSpace(account.Signal+" "+account.FaultAt) + ")"
	}
	if account.KilledBy == OwnCheck { // frostline_errors.own_check_text
		end.KilledBy, end.Next = OwnCheck, ownCheckNext()
		end.Why = ": Frostline ended it: its own check of the files a phone starts from failed: " + account.OwnCheck
		return end
	}
	reason := AbortReason(record) // density-5: the abort's reason the supervisor recorded, said as Python's app_gone says it
	if account.KilledBy != RenderWatchdog || account.Watchdog == nil {
		if reason != "" {
			end.Why = ": " + AbortedText(reason)
		}
		return end
	}
	budget := int64(25) // the calm budget, when the log named none
	if account.Watchdog.Budget != nil {
		budget = *account.Watchdog.Budget
	}
	stall := ""
	if account.Watchdog.Stall != nil {
		stall = fmt.Sprintf(" (host stall %d%% when it was armed)", *account.Watchdog.Stall)
	}
	end.KilledBy, end.Next = RenderWatchdog, watchdogNext()
	end.Why = fmt.Sprintf(": Frostline's render watchdog killed the device's DisplayHost, not your app: no frame finished within its "+
		"%d s budget%s. The host was too busy (or a render hung)", budget, stall)
	if reason != "" {
		end.Why += "; " + AbortedAlsoText(reason)
	}
	return end
}
