package autopsy

import (
	"fmt"
	"slices"
)

// relaunchRows is how many relaunches the session's record holds whole (lifecycle.RELAUNCH_ROWS).
const relaunchRows = 20

// setRelaunched marks the processes of the app that a relaunch ended. It ends them with SIGKILL, and the log cannot say whose signal
// that was, nor could it be believed: the app writes in it. The session's record can, which the core alone writes. Only a SIGKILL is
// a relaunch's: an app that crashed while one began has crashed, and so has one that the supervisor saw gone when none had begun.
func (e *evidence) setRelaunched(sess *Obj) {
	ended := relaunchEnded(sess)
	_, seen := recordedExit(sess)
	rows := len(sess.List("relaunches"))
	whole := rows != 0 && (rows < relaunchRows || sess.Has("relaunched_pids")) // an older version's record forgot the ones before its last rows
	for _, p := range e.procs {
		p.byRelaunch = ended[p.pid] && p.pid != seen && p.end == "signal" && p.signal == "SIGKILL" &&
			!slices.ContainsFunc(e.exits, func(x *exitEvent) bool { return x.pid == p.pid && x.status.failed() && x.status.signal != 9 })
		p.unsure = p.relaunched && !p.byRelaunch && !whole
		if p.byRelaunch {
			e.relaunches++
		}
	}
	if e.relaunches == 0 {
		return
	}
	// both stages of DisplayHost end with their app, by the app's own status, and each writes a line of its own that does not name the app
	passedOn := func(x *exitEvent) bool {
		p := e.launchedBefore(x.file, x.line)
		return p != nil && p.byRelaunch && p.endLine < x.line && x.status.exitCode != nil && *x.status.exitCode == 128+9
	}
	keep(&e.exits, func(x *exitEvent) bool {
		if p := e.procByPID[x.pid]; p != nil {
			return !p.byRelaunch
		}
		return x.hasPID || !passedOn(x)
	})
	keep(&e.stageExits, func(x *exitEvent) bool { return !passedOn(x) })
}

// relaunchEnded are the processes that the session's relaunches ended: each one's row says from which it started, and those of the rows
// that the record no longer holds, or that a relaunch without a new app never got, are listed by their numbers. One that was gone
// before the runner took the request ended without it.
func relaunchEnded(sess *Obj) map[int64]bool {
	ended := map[int64]bool{}
	for _, row := range sess.List("relaunches") {
		pid, _ := asObj(row).Get("from_pid").(int64)
		phases := asObj(asObj(row).Get("phases"))
		gone, saw := number(phases.Get("app_exit"))
		taken, took := number(phases.Get("request_taken"))
		if pid != 0 && (!saw || took && gone >= taken) {
			ended[pid] = true
		}
	}
	for _, pid := range sess.List("relaunched_pids") {
		if pid, ok := pid.(int64); ok {
			ended[pid] = true
		}
	}
	return ended
}

func number(v value) (float64, bool) {
	switch v := v.(type) {
	case int64:
		return float64(v), true
	case float64:
		return v, true
	}
	return 0, false
}

// launchedBefore is the start of the app that came last before a line of a log, nil when none did.
func (e *evidence) launchedBefore(file string, line int) (last *appProc) {
	for _, p := range e.procs {
		if p.launched && p.file == file && p.line <= line && (last == nil || p.line > last.line) {
			last = p
		}
	}
	return last
}

// relaunchedText tells of them beside a verdict that finds nothing wrong.
func (e *evidence) relaunchedText() string {
	if e.relaunches == 1 {
		return " The app was relaunched once."
	}
	return fmt.Sprintf(" The app was relaunched %d times.", e.relaunches)
}
