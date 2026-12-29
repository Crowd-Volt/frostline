package autopsy

import "strconv"

// processesCap bounds the app processes the answer lists; the ones that ended badly are kept first.
const processesCap = 32

// appProc is one app process of a run, from the logs: where it started, how it ended and the line that says why. A run that
// relaunches its app (each `launchApp` of a flow) has one per launch, and any of them can be the one that died.
type appProc struct {
	exit         *exitEvent
	exitCode     *int64
	end          string // "abort", "crash", "signal", "exit"; empty while no end is seen
	signal       string
	reason       string
	words        string // the last fatal line it wrote, at wordsLine of endFile's log: a crash right after it is explained by it
	file         string
	endFile      string
	pid          int64
	endStamp     int64 // the stamp of the line of its end (stampOf), 0 when that has none
	line         int
	endLine      int
	wordsLine    int
	reasonLocked bool
	launched     bool
	relaunched   bool // the app was launched again after this process's SIGKILL
	byRelaunch   bool // and a relaunch had sent it (setRelaunched)
	unsure       bool // and nothing says who had sent it
	byReceipt    bool // started by a receipt read before the log's first launch line
}

// failed says whether the process ended badly.
func (p *appProc) failed() bool {
	return !p.byRelaunch && (p.end == "abort" || p.end == "crash" || p.end == "signal" || p.end == "exit" && p.exitCode != nil && *p.exitCode != 0)
}

// appProcess is the record of an app pid: found, or started at the given line.
func (e *evidence) appProcess(pid int64, file string, line int) *appProc {
	if p := e.procByPID[pid]; p != nil {
		return p
	}
	if e.procByPID == nil {
		e.procByPID = map[int64]*appProc{}
	}
	p := &appProc{pid: pid, file: file, line: line}
	e.procByPID[pid] = p
	e.procs = append(e.procs, p)
	return p
}

// isAppPID says whether a pid that a log line names is one of the app's: a launched app, or one the app's own log names when no
// other process claims it.
func (e *evidence) isAppPID(pid int64, procHint string) bool {
	if e.procByPID[pid] != nil {
		return true
	}
	tag := e.pidTags[strconv.FormatInt(pid, 10)]
	return tag == "app" || tag == "" && procHint == ""
}

// appEnded records how an app process ended: an abort or a crash, once seen, is its end, and the status the launcher reaps after it
// only adds the signal.
func (e *evidence) appEnded(p *appProc, end string, ws *waitStatus, file string, line int) {
	if p.end == "abort" || p.end == "crash" {
		if p.signal == "" && ws != nil && ws.signame != "" {
			p.signal = ws.signame
		}
		return
	}
	p.end, p.endFile, p.endLine = end, file, line
	if e.stamp != 0 {
		p.endStamp = e.stamp
	}
	switch {
	case end == "abort":
		p.signal = "SIGABRT"
	case ws != nil && ws.signal != 0:
		if end != "crash" {
			p.end = "signal"
		}
		p.signal = ws.signame
	case ws != nil && ws.exitCode != nil:
		p.exitCode = ws.exitCode
	}
}

// realChild is the launcher's waitpid receipt of an app pid (rxRealChild's match m), read by the rules of the shared grammar
// (domain/autopsy/testdata/receipts/grammar.json). A pid is reaped once, and the app can write a receipt line of its own while
// it runs: of a pid's receipts the first failed one is its end, whatever came before or after it, so a clean line the app wrote
// never hides how it died. A receipt for a pid the log never launched is no process's end once the log has any
// launch line: one before the first launch line waits for finishProcesses to say.
func (e *evidence) realChild(st *scanState, m []string, line, file string, ln int) {
	if m[1] != m[2] { // a failed waitpid (waited=-errno) says nothing about the process
		return
	}
	pid := atoi64(m[1])
	p := e.procByPID[pid]
	launched := p != nil && p.launched
	if !launched && e.launchSeen {
		return
	}
	ws := decodeWaitStatus(m[3])
	ex := &exitEvent{who: "app", pid: pid, hasPID: true, status: ws, file: file, line: ln, excerpt: line, unlaunched: !launched}
	e.exits = append(e.exits, ex)
	if !ws.ended() { // a stopped or continued status, or none: no end of anything (Python's wait_end agrees)
		return
	}
	if p == nil {
		p = e.appProcess(pid, file, ln)
		p.byReceipt = true
	}
	if p.exit == nil || ws.failed() && !p.exit.status.failed() {
		p.exit, p.exitCode, st.lastExit = ex, nil, p
		e.appEnded(p, "exit", &ws, file, ln)
	}
}

// dropUnlaunchedReceipts takes back what receipts read before the log's first launch line said about pids it never launched.
func (e *evidence) dropUnlaunchedReceipts() {
	if !e.launchSeen {
		return // an old log with no launch line at all: its receipts are all it has
	}
	exits := e.exits[:0]
	for _, ex := range e.exits {
		if !ex.unlaunched {
			exits = append(exits, ex)
		}
	}
	e.exits = exits
	for _, p := range e.procs {
		if p.byReceipt && !p.launched {
			e.forgetProc(p)
		}
	}
}

// forgetProc takes a process out of the answer.
func (e *evidence) forgetProc(p *appProc) {
	delete(e.procByPID, p.pid)
	procs := e.procs[:0]
	for _, q := range e.procs {
		if q != p {
			procs = append(procs, q)
		}
	}
	e.procs = procs
}

// appLaunched starts the process a launch line names. The app process this log saw end last by SIGKILL is marked relaunched: a
// relaunch (each launchApp of a flow) stops the app with SIGKILL and launches it again, but the log cannot tell that kill from an
// OOM kill or anyone else's, nor from a line the app wrote itself, so the mark changes no verdict: setRelaunched asks the record.
func (e *evidence) appLaunched(st *scanState, pid int64, file string, line int) {
	if prev := st.lastExit; prev != nil && prev.end == "signal" && prev.signal == "SIGKILL" {
		prev.relaunched = true
	}
	st.curApp, st.pendingReason, st.lastExit = pid, "", nil
	if p := e.procByPID[pid]; p != nil && p.byReceipt && !p.launched {
		e.forgetProc(p) // a receipt before its own launch line: not the launcher's
	}
	e.appProcess(pid, file, line).launched = true
}

// crashWords is how many lines before a crash can hold the app's words about it (frostline_runs.CRASH_WORDS): an app that goes on
// after such a line, a JS exception it caught, says nothing about a crash long after it.
const crashWords = 20

// wordsBefore says the process wrote its last fatal line right before the crash that nf's lines tell of: Swift's own errors (a
// force-unwrapped nil, a fatalError) end in a trap, not in abort(), and only this line says which one it was.
func (p *appProc) wordsBefore(nf *nativeFault) bool {
	return p.words != "" && p.wordsLine < nf.line && nf.line-p.wordsLine <= crashWords
}

// appReason keeps the first fatal line of the app's log as the reason of the process it belongs to: the one launched last in the
// same log, or else the next one that aborts there.
func (e *evidence) appReason(st *scanState, reason string, line int) {
	if st.curApp != 0 {
		if p := e.procByPID[st.curApp]; p != nil {
			p.words, p.wordsLine = reason, line
			if !p.reasonLocked && p.reason == "" {
				p.reason = reason
			}
		}
		return
	}
	if st.pendingReason == "" {
		st.pendingReason = reason
	}
}

// appAbort is a frostline-abort line of an app pid.
func (e *evidence) appAbort(st *scanState, pid int64, procHint, file string, line int) {
	if !e.isAppPID(pid, procHint) {
		return
	}
	p := e.appProcess(pid, file, line)
	if p.reason == "" && st.pendingReason != "" {
		p.reason = st.pendingReason
	}
	st.pendingReason = ""
	p.reasonLocked = true // a later fatal line in the log is another process's
	e.appEnded(p, "abort", nil, file, line)
}

// finishProcesses lets the native faults that name an app pid end their process.
func (e *evidence) finishProcesses() {
	e.dropUnlaunchedReceipts()
	e.stamp = 0 // no line is read any more: an end keeps the stamp its receipt gave it
	for _, nf := range e.nativeFaults {
		if !nf.hasPID {
			continue
		}
		if p := e.procByPID[nf.pid]; p != nil {
			ws := waitStatus{signal: nf.signal, signame: signalName(nf.signal)}
			e.appEnded(p, "crash", &ws, nf.file, nf.line)
		}
	}
}

// processesOut is the answer's list of app processes when the logs launched more than one: each one's end, the worst first kept
// when there are more than the cap, in the order they started. A run with one app process says it all in its verdict.
func (e *evidence) processesOut() (list []value, total int) {
	launched := 0
	for _, p := range e.procs {
		if p.launched {
			launched++
		}
	}
	if launched < 2 {
		return nil, len(e.procs)
	}
	keep := map[*appProc]bool{}
	for _, p := range e.procs {
		if len(keep) < processesCap && p.failed() {
			keep[p] = true
		}
	}
	for i := len(e.procs) - 1; i >= 0 && len(keep) < processesCap; i-- {
		keep[e.procs[i]] = true
	}
	for _, p := range e.procs {
		if !keep[p] {
			continue
		}
		end, file, line := p.end, p.endFile, p.endLine
		if end == "" {
			end, file, line = "no-end", p.file, p.line // still running, or stopped with its session
		}
		if p.byRelaunch {
			end = "relaunch"
		}
		var reason, exitCode, sig, relaunched value
		if p.failed() && p.reason != "" {
			reason = p.reason
		}
		if p.exitCode != nil {
			exitCode = *p.exitCode
		}
		if p.signal != "" {
			sig = p.signal
		}
		if p.relaunched {
			relaunched = true
		}
		list = append(list, NewObj("pid", p.pid, "end", end, "signal", sig, "exit_code", exitCode, "reason", reason,
			"relaunched", relaunched, "file", file, "line", int64(line)))
	}
	return list, len(e.procs)
}
