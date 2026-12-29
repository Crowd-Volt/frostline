package autopsy

import (
	"fmt"
	"sort"
	"strconv"
	"strings"

	"frostline/domain/limits"
)

// waitStatus is a decoded wait status or exit status: how a process ended.
type waitStatus struct {
	exitCode *int64
	stopped  *int64
	signame  string
	signal   int64
	core     bool
}

func intp(n int64) *int64 { return &n }

// decodeWaitStatus is _decode_wait_status for a hex wait(2) status.
func decodeWaitStatus(hexstr string) waitStatus {
	st, err := strconv.ParseInt(hexstr, 16, 64)
	if err != nil || st > 0xffff { // a wait status is 16 bits: a longer one is a line the app wrote
		return waitStatus{}
	}
	switch {
	case st&0x7f == 0:
		return waitStatus{exitCode: intp(st >> 8 & 0xff)}
	case st&0xff == 0x7f:
		return waitStatus{stopped: intp(st >> 8 & 0xff)}
	}
	sig := st & 0x7f
	if sig > 64 { // 0xffff is a continued process, no end: no signal is numbered past 64
		return waitStatus{}
	}
	return waitStatus{signal: sig, signame: signalName(sig), core: st&0x80 != 0}
}

// decodeExitTrace is _decode_exit_trace_status: a status over 128 is a signal's.
func decodeExitTrace(n int64) waitStatus {
	if n > 128 {
		return waitStatus{signal: n - 128, signame: signalName(n - 128), exitCode: intp(n)}
	}
	return waitStatus{exitCode: intp(n)}
}

func signalName(n int64) string {
	if name, ok := signalNames[n]; ok {
		return name
	}
	return fmt.Sprintf("SIG%d", n)
}

// failed is whether a process ended in a signal or with a status other than zero.
func (w waitStatus) failed() bool { return w.signal != 0 || w.exitCode != nil && *w.exitCode != 0 }

// ended is whether the status is a process's end: a signal or an exit code, not a stop, a continue or no status.
func (w waitStatus) ended() bool { return w.signal != 0 || w.exitCode != nil }

type faultSym struct {
	image  string
	addr   uint64
	offset uint64
}

// nativeFault is a Darling native-fault record: the fault line and the lines that name its process, symbols and stack.
type nativeFault struct {
	syms         map[string]faultSym
	file         string
	excerpt      string
	tid          string
	exe          string
	process      string
	symOrder     []string
	frames       []uint64
	line         int
	signal, code int64
	pid          int64
	pc, lr       uint64
	faultAddr    uint64
	hasPC        bool
	hasSignal    bool
	hasPID       bool
	hasFaultAddr bool
}

type abortEvent struct {
	file, caller, process, excerpt string
	sites                          []string
	line                           int
	pid                            int64
}

type abortReason struct {
	kind, namespace, code, reason, file, excerpt string
	line                                         int
}

type exitEvent struct {
	who, file, excerpt string
	tid                string
	status             waitStatus
	pc                 uint64
	pid                int64
	line               int
	hasPC, hasPID      bool
	unlaunched         bool // a receipt read before the log's first launch line, for a pid not launched yet
}

type fatalLine struct {
	who, reason, file, excerpt, layer string
	line                              int
}

type sigEvent struct {
	sender, target, file, excerpt string
	ustack                        []string
	line                          int
	sig, senderPID, targetPID     int64
	code                          int64
}

// traceCrash is a crash a trace file reports: an .ips, a gdb or lldb session, an Apple text report.
type traceCrash struct {
	signal        *Obj
	process       *Obj
	thread        value
	faultAddress  value
	abortReason   value
	kind          string
	file, excerpt string
	frames        []value
	line          int
}

type loopReap struct {
	file   string
	line   string
	status waitStatus
	ln     int
}

type serverDeath struct {
	fatal          *serverFatal
	signal         string
	file           string
	pid, exitState int64
	line           int
	hasSignal      bool
}

// serverFatal is the runner's frostline-server-fatal line for that death (D367): what darlingserver's own fatal-signal handler wrote,
// copied at its death, or wrote is false (line=none: the server ended by a signal and wrote no such line)
type serverFatal struct {
	thread                    string
	sig, code, senderPID, tid int64
	addr                      uint64
	wrote                     bool
}

type daemonLoop struct {
	name    string
	file    string
	excerpt string
	status  waitStatus
	count   int
	line    int
}

type limitHit struct {
	file string
	text string
	row  limits.Row
	ln   int
}

type pathLine struct {
	file, text string
	line       int
}

// anomalyCounts are the kinds of anomaly, in the order the answer lists them.
var anomalyKinds = []string{"mach_xpc_miss", "enosys_syscall", "limit_hit", "cgroup_oom", "cgroup_pids_max", "daemon_crash_loop"}

// evidence is everything the scan of a run's files finds.
type evidence struct {
	b             *Budget
	s             scrubber
	pidTags       map[string]string
	runnerPIDTags map[string]string
	reaps         map[string][]loopReap
	spawns        map[string][]pathLine
	counts        map[string]int64
	asked         map[string]bool // the logs, by their tag, of iOS's own programs that a question starts
	setAside      []string        // how such programs ended, in the order read
	serverDeath   *serverDeath
	anomalies     []*Obj
	nativeFaults  []*nativeFault
	aborts        []*abortEvent
	abortReasons  []*abortReason
	exits         []*exitEvent
	stageExits    []*exitEvent // bootstrap-stage image lines: evidence beside the host record, never an end
	fatals        []*fatalLine
	sigEvents     []*sigEvent
	traces        []*traceCrash
	limitHits     []limitHit
	procs         []*appProc
	procByPID     map[int64]*appProc
	planTimeouts  []pathLine
	loops         []daemonLoop
	oomHits       []cgroupHit
	pidsHits      []cgroupHit
	total         int
	stamp         int64 // of the line that is read now (stampOf)
	launchSeen    bool  // the log has a launch line (rxLaunched)
	relaunches    int   // how many times a relaunch ended the app
}

type cgroupHit struct {
	file, excerpt string
	line          int
	count         int64
	countersLost  bool // the record says oom-kill but has no counters (#2513): count is unknown
}

func newEvidence(b *Budget, s scrubber) *evidence {
	e := &evidence{b: b, s: s, pidTags: map[string]string{}, runnerPIDTags: map[string]string{}, reaps: map[string][]loopReap{},
		spawns: map[string][]pathLine{}, counts: map[string]int64{}, asked: map[string]bool{}}
	for _, k := range anomalyKinds {
		e.counts[k] = 0
	}
	return e
}

// anomaly records one thing that went wrong before the end; only the last anomalyCap are kept.
type anomalyArgs struct {
	syscall *Obj
	limit   *Obj
	process string
	code    string
	service string
	excerpt string
	hasCode bool
}

func (e *evidence) addAnomaly(kind, file string, line int, detail string, a *anomalyArgs) {
	e.total++
	e.counts[kind]++
	item := NewObj("kind", kind, "file", file, "line", int64(line), "detail", e.s.text(detail, 180))
	if a.process != "" {
		item.Set("process", e.s.text(a.process, 64))
	}
	if a.hasCode {
		item.Set("code", a.code)
	}
	if a.service != "" {
		item.Set("service", e.s.text(a.service, 120))
	}
	if a.syscall != nil && a.syscall.Len() > 0 {
		item.Set("syscall", a.syscall)
	}
	if a.limit != nil && a.limit.Len() > 0 {
		item.Set("limit", a.limit)
	}
	if a.excerpt != "" {
		item.Set("excerpt", e.s.text(a.excerpt, excerptMax))
	}
	e.anomalies = append(e.anomalies, item)
	if len(e.anomalies) > anomalyCap {
		e.anomalies = e.anomalies[len(e.anomalies)-anomalyCap:]
	}
}

// inferProc is _infer_proc_from_path: the process whose log a file is, from its name.
func inferProc(rel string) string {
	base := strings.ToLower(baseName(rel))
	if strings.HasPrefix(base, "server") || strings.Contains(base, "darlingserver") {
		return "darlingserver"
	}
	if strings.HasSuffix(base, ".stderr") && base != "stderr.log" && base != "app.stderr" && base != "launch.stderr" {
		return base[:len(base)-len(".stderr")]
	}
	if strings.Contains(base, "displayhost") {
		return "DisplayHost"
	}
	return ""
}

// isDaemonName is _is_daemon_name.
func isDaemonName(name string) bool {
	if name == "" {
		return false
	}
	low := strings.ToLower(name)
	if daemonProcs[name] || strings.HasPrefix(low, "displayhost") || strings.HasPrefix(low, "darlingserver") {
		return true
	}
	if strings.HasSuffix(low, "d") {
		for d := range daemonProcs {
			if strings.EqualFold(d, low) {
				return true
			}
		}
	}
	return false
}

func syscallName(nr int64) string {
	if n, ok := bsdSyscalls[nr]; ok {
		return n
	}
	return fmt.Sprintf("syscall_%d", nr)
}

func atoi64(s string) int64 {
	n, _ := strconv.ParseInt(s, 10, 64)
	return n
}

func hex64(s string) uint64 {
	n, _ := strconv.ParseUint(s, 16, 64)
	return n
}

// scanState is what one file's scan keeps between lines.
type scanState struct {
	curNF     *nativeFault
	pendingNF map[string]*nativeFault
	curSig    *sigEvent
	curLLDB   *traceCrash
	curGDB    *traceCrash
	curCrash  *traceCrash
	lastExit  *appProc // the app process this log saw end last
	// pendingReason is a fatal line of the app's log seen before any launch; curApp the app pid this log launched last.
	sigSection    string
	pendingReason string
	pendingOrd    []string
	curApp        int64
}

func (st *scanState) flush(e *evidence) {
	if st.curNF != nil {
		e.nativeFaults = append(e.nativeFaults, st.curNF)
		st.curNF = nil
	}
}

func (st *scanState) pend(tid, file string, ln int, line string) *nativeFault {
	if p, ok := st.pendingNF[tid]; ok {
		return p
	}
	p := &nativeFault{tid: tid, syms: map[string]faultSym{}, file: file, line: ln, excerpt: line}
	st.pendingNF[tid] = p
	st.pendingOrd = append(st.pendingOrd, tid)
	return p
}

// scanFile reads one log's lines for faults, aborts, exits, anomalies and daemon lifecycle.
func (e *evidence) scanFile(rel, disp string, lines []Line, runnerWritten bool) {
	low := strings.ToLower(baseName(rel))
	procHint := inferProc(rel)
	st := &scanState{pendingNF: map[string]*nativeFault{}}
	for _, l := range lines {
		if !e.b.TimeLeft() {
			break
		}
		e.scanLine(st, l, disp, low, procHint, runnerWritten)
	}
	st.flush(e)
	for _, tid := range st.pendingOrd {
		p := st.pendingNF[tid]
		if p != nil && (len(p.syms) > 0 || p.hasFaultAddr) {
			e.nativeFaults = append(e.nativeFaults, p)
		}
	}
	if st.curSig != nil {
		e.sigEvents = append(e.sigEvents, st.curSig)
	}
}

func (e *evidence) scanLine(st *scanState, l Line, disp, low, procHint string, runnerWritten bool) {
	ln, rawLine := l.N, l.Text
	if runnerWritten {
		if m := rxServerDied.FindStringSubmatch(rawLine); len(m) > 4 && m[4] == "False" {
			d := &serverDeath{pid: atoi64(m[1]), exitState: atoi64(m[2]), line: ln, file: disp}
			if m[3] != "-" {
				d.signal, d.hasSignal = m[3], true
			}
			e.serverDeath = d
		}
		if m := rxServerFatal.FindStringSubmatch(rawLine); len(m) > 7 && e.serverDeath != nil && e.serverDeath.pid == atoi64(m[1]) {
			f := &serverFatal{}
			if m[2] != "" {
				addr, _ := strconv.ParseUint(m[4], 16, 64)
				f = &serverFatal{wrote: true, sig: atoi64(m[2]), code: atoi64(m[3]), addr: addr, senderPID: atoi64(m[5]), tid: atoi64(m[6]), thread: m[7]}
			}
			// SEC-3056 F4: a line for another signal than the death's is not this death's (the runner already checks)
			if n, ok := signalNumbers[e.serverDeath.signal]; !f.wrote || ok && n == f.sig {
				e.serverDeath.fatal = f
			}
		}
	}
	inState := st.curSig != nil || st.curLLDB != nil || st.curGDB != nil || st.curCrash != nil
	if !inState && !linePrefilter(rawLine) {
		return
	}
	e.stamp = stampOf(rawLine)
	line := pyRstrip(rawLine)
	if i := strings.LastIndex(line, "mono_us="); i >= 0 {
		prefix, stamp := line[:i], line[i+len("mono_us="):]
		if prefix != "" && pySpaceLast(prefix) && isDecimal(stamp) {
			line = pyRstrip(prefix)
		}
	}
	if line == "" {
		return
	}

	// 0) The launcher's lines, first: they match as read (rawLine; the shared grammar takes the stamp and a CRLF end itself) and are
	// anchored at the line's end, so no real line is both one of them and any pattern below. The app can leave text shaped like an
	// abort or a limit hit unterminated and crash: the receipt glued to it must still be read before that text claims the line
	//
	if m := rxLaunched.FindStringSubmatch(rawLine); m != nil {
		e.pidTags[m[1]] = "app"
		e.launchSeen = true
		e.appLaunched(st, atoi64(m[1]), disp, ln)
		return
	}
	if m := rxRealChild.FindStringSubmatch(rawLine); m != nil {
		e.realChild(st, m, line, disp, ln)
		return
	}
	if m := rxStageImage.FindStringSubmatch(rawLine); m != nil {
		// SEC-2595 R2: evidence only. The app shares this log and can write the line itself, so it never decides the verdict; the
		// runner's host record (Source.StageReaps) says how DisplayHost ended, and a line of the same stage is cited beside it
		// a failed waitpid (waited=-errno) says nothing about the process; killed=1 is stage one's own kill (a relaunch)
		if m[1] == m[2] && m[4] == "0" {
			e.stageExits = append(e.stageExits, &exitEvent{who: "DisplayHost", pid: atoi64(m[1]), hasPID: true, status: decodeWaitStatus(m[3]), file: disp, line: ln, excerpt: line})
		}
		return
	}

	// 1) frostline-limit-hit
	if at := strings.Index(line, limits.Mark); at >= 0 {
		if row, ok := limits.ParseLine([]byte(line[at:])); ok {
			isHit := row.Action != "high-water"
			if isHit && runnerWritten {
				e.limitHits = append(e.limitHits, limitHit{row: row, file: disp, ln: ln, text: line})
			}
			owner, what, known := limits.Lookup(row.Name)
			if !known {
				owner, what = row.Lane, row.Name
				if owner == "" {
					owner = "runtime"
				}
			}
			process := row.Proc
			if process == "" {
				process = procHint
			}
			lim := NewObj("name", row.Name, "value", optInt(row.Value), "limit", optInt(row.Limit), "action", row.Action, "count", row.N,
				"hit", isHit, "owner", owner, "what", what)
			e.addAnomaly("limit_hit", disp, ln, fmt.Sprintf("%s %s (%s/%s)", row.Name, row.Action, pyInt(row.Value), pyInt(row.Limit)),
				&anomalyArgs{process: process, code: row.Name, hasCode: true, limit: lim, excerpt: line})
			return
		}
	}

	// 2) Darling native-fault and abort hooks
	if m := rxNfAddr.FindStringSubmatch(line); m != nil {
		tgt := st.curNF
		if tgt == nil || tgt.tid != m[1] {
			tgt = st.pend(m[1], disp, ln, line)
		}
		tgt.pid, tgt.hasPID = atoi64(m[2]), true
		tgt.signal, tgt.hasSignal = atoi64(m[3]), true
		tgt.code = atoi64(m[4])
		tgt.faultAddr, tgt.hasFaultAddr = hex64(m[5]), true
		if m[6] != "" {
			tgt.exe = m[6]
		}
		return
	}
	if m := rxNfSymbol.FindStringSubmatch(line); m != nil {
		tgt := st.curNF
		if tgt == nil || tgt.tid != m[1] {
			tgt = st.pend(m[1], disp, ln, line)
		}
		what := m[2]
		img, _ := basenameImage(m[4])
		tgt.syms[what] = faultSym{addr: hex64(m[3]), image: img, offset: hex64(m[5])}
		known := false
		for _, w := range tgt.symOrder {
			known = known || w == what
		}
		if !known {
			tgt.symOrder = append(tgt.symOrder, what)
		}
		return
	}
	if m := rxNativeFault.FindStringSubmatch(line); m != nil {
		st.flush(e)
		fault := &nativeFault{tid: m[1], signal: atoi64(m[2]), hasSignal: true, code: atoi64(m[3]), pc: hex64(m[4]), hasPC: true,
			lr: hex64(m[5]), syms: map[string]faultSym{}, file: disp, line: ln, process: procHint, excerpt: line}
		if pend := st.pendingNF[m[1]]; pend != nil {
			delete(st.pendingNF, m[1])
			for i, t := range st.pendingOrd {
				if t == m[1] {
					st.pendingOrd = append(st.pendingOrd[:i:i], st.pendingOrd[i+1:]...)
					break
				}
			}
			if pend.hasPID && pend.pid != 0 {
				fault.pid, fault.hasPID = pend.pid, true
			}
			if pend.exe != "" {
				fault.exe = pend.exe
			}
			if pend.hasFaultAddr && pend.faultAddr != 0 {
				fault.faultAddr, fault.hasFaultAddr = pend.faultAddr, true
			}
			if len(pend.syms) > 0 {
				fault.syms, fault.symOrder = pend.syms, pend.symOrder
			}
		}
		st.curNF = fault
		return
	}
	if m := rxNfFrame.FindStringSubmatch(line); m != nil && st.curNF != nil && m[1] == st.curNF.tid {
		st.curNF.frames = append(st.curNF.frames, hex64(m[3]))
		return
	}
	if m := rxFlAbort.FindStringSubmatch(line); m != nil {
		var sites []string
		for _, x := range strings.Split(m[3], ",") {
			if x != "" {
				sites = append(sites, x)
			}
		}
		e.aborts = append(e.aborts, &abortEvent{pid: atoi64(m[1]), caller: m[2], sites: sites, file: disp, line: ln, process: procHint, excerpt: line})
		e.appAbort(st, atoi64(m[1]), procHint, disp, ln)
		return
	}
	if m := rxAbortReason.FindStringSubmatch(line); m != nil {
		ns := atoi64(m[3])
		name, ok := osReasonNamespaces[ns]
		if !ok {
			name = strconv.FormatInt(ns, 10)
		}
		e.abortReasons = append(e.abortReasons, &abortReason{kind: m[1], namespace: name, code: m[4], reason: pyStrip(m[6]), file: disp, line: ln, excerpt: line})
		return
	}
	if m := rxExitTrace.FindStringSubmatch(line); m != nil {
		who := procHint
		if who == "" {
			who = "app"
		}
		e.exits = append(e.exits, &exitEvent{who: who, tid: m[2], pc: hex64(m[3]), hasPC: true, status: decodeExitTrace(atoi64(m[1])), file: disp, line: ln, excerpt: line})
		return
	}

	// 3) DisplayHost and launcher lifecycle lines
	if m := rxAsked.FindStringSubmatch(line); m != nil {
		e.asked[strings.ToLower(m[1]+m[2]+m[3])] = true
		return
	}
	if m := rxDaemonSpawn.FindStringSubmatch(line); m != nil && runnerWritten {
		e.pidTags[m[2]], e.runnerPIDTags[m[2]] = m[1], m[1]
		e.spawns[m[1]] = append(e.spawns[m[1]], pathLine{file: disp, text: m[2], line: ln})
		return
	}
	if m := rxDaemonReap.FindStringSubmatch(line); m != nil && runnerWritten {
		name := m[2]
		if name == "" {
			name = e.runnerPIDTags[m[3]]
		}
		if name == "" {
			name = "daemon#" + m[1]
		}
		e.reaps[name] = append(e.reaps[name], loopReap{file: disp, ln: ln, status: decodeWaitStatus(m[4]), line: line})
		return
	}
	if m := rxLdFatal.FindStringSubmatch(line); m != nil {
		e.fatals = append(e.fatals, &fatalLine{who: "DisplayHost", reason: "DisplayHost fatal: " + m[1], file: disp, line: ln, excerpt: line, layer: "daemon"})
		return
	}

	// 4) Mach and XPC lookup misses
	if strings.Contains(line, "bootstrap-reply") {
		e.bootstrapReply(line, disp, ln, procHint)
		return
	}
	if rxXpcBad.MatchString(line) {
		m := rxXpc1102a.FindStringSubmatch(line)
		if m == nil {
			m = rxXpc1102b.FindStringSubmatch(line)
		}
		if m != nil {
			code := "lookup-failed"
			if rx1102Word.MatchString(line) {
				code = "1102"
			}
			e.addAnomaly("mach_xpc_miss", disp, ln, fmt.Sprintf("Mach/XPC lookup miss for %s (%s)", m[1], code),
				&anomalyArgs{process: procHint, code: code, hasCode: true, service: m[1], excerpt: line})
			return
		}
	}
	if m := rxCheckinFail.FindStringSubmatch(line); m != nil {
		e.addAnomaly("mach_xpc_miss", disp, ln, "bootstrap_check_in failed for "+m[1],
			&anomalyArgs{process: procHint, code: "checkin-failed", hasCode: true, service: m[1], excerpt: line})
		return
	}
	if m := rxXpcCocoa.FindStringSubmatch(line); m != nil {
		e.addAnomaly("mach_xpc_miss", disp, ln, "XPC connection error NSCocoaErrorDomain Code="+m[1],
			&anomalyArgs{process: procHint, code: m[1], hasCode: true, service: m[2], excerpt: line})
		return
	}
	if m := rxDsMachErr.FindStringSubmatch(line); m != nil {
		process := e.pidTags[m[5]]
		if process == "" {
			process = "darlingserver"
		}
		e.addAnomaly("mach_xpc_miss", disp, ln, fmt.Sprintf("darlingserver mach_msg %s error mr=%s msgh_id=%s", m[1], m[2], m[3]),
			&anomalyArgs{process: process, code: m[2], hasCode: true, excerpt: line})
		return
	}

	// 5) unimplemented system calls
	if m := rxUnimplSys.FindStringSubmatch(line); m != nil {
		nr := atoi64(m[1])
		name := syscallName(nr)
		e.addAnomaly("enosys_syscall", disp, ln, fmt.Sprintf("Unimplemented BSD syscall %d (%s) -> ENOSYS", nr, name),
			&anomalyArgs{process: procHint, code: "ENOSYS", hasCode: true, syscall: NewObj("number", nr, "name", name), excerpt: line})
		return
	}
	if m := rxUnimplTrap.FindStringSubmatch(line); m != nil {
		nr := atoi64(m[1])
		e.addAnomaly("enosys_syscall", disp, ln, fmt.Sprintf("Unimplemented machdep trap %d -> ENOSYS", nr),
			&anomalyArgs{process: procHint, code: "ENOSYS", hasCode: true, syscall: NewObj("number", nr, "name", fmt.Sprintf("machdep_trap_%d", nr)), excerpt: line})
		return
	}
	if m := rxUnkSys.FindStringSubmatch(line); m != nil {
		nr := atoi64(m[2])
		name := fmt.Sprintf("machdep_trap_%d", nr)
		if m[1] == "syscall" {
			name = syscallName(nr)
		}
		e.addAnomaly("enosys_syscall", disp, ln, fmt.Sprintf("Unknown %s %d (%s) -> ENOSYS", m[1], nr, name),
			&anomalyArgs{process: procHint, code: "ENOSYS", hasCode: true, syscall: NewObj("number", nr, "name", name), excerpt: line})
		return
	}
	if rxEnosys.MatchString(line) {
		e.addAnomaly("enosys_syscall", disp, ln, "ENOSYS / Function not implemented",
			&anomalyArgs{process: procHint, code: "ENOSYS", hasCode: true, excerpt: line})
		return
	}

	// 7) plan and input timeouts
	if rxPlanTimeout.MatchString(line) {
		e.planTimeouts = append(e.planTimeouts, pathLine{file: disp, text: line, line: ln})
	}

	// 8) sigtrace events
	ms1 := rxSigtraceHdr.FindStringSubmatch(line)
	var ms2 []string
	if ms1 == nil {
		ms2 = rxSigtraceL3.FindStringSubmatch(line)
	}
	if ms1 != nil || ms2 != nil {
		if st.curSig != nil {
			e.sigEvents = append(e.sigEvents, st.curSig)
		}
		if ms1 != nil {
			st.curSig = &sigEvent{sig: atoi64(ms1[1]), senderPID: atoi64(ms1[3]), sender: ms1[4], targetPID: atoi64(ms1[5]), target: ms1[6], code: atoi64(ms1[7]),
				file: disp, line: ln, excerpt: line}
		} else if len(ms2) > 7 {
			st.curSig = &sigEvent{sig: atoi64(ms2[1]), targetPID: atoi64(ms2[2]), senderPID: atoi64(ms2[3]), sender: ms2[4], code: atoi64(ms2[5]), target: ms2[6],
				file: disp, line: ln, excerpt: line}
		}
		st.sigSection = ""
		return
	}
	if st.curSig != nil {
		s := pyStrip(line)
		switch {
		case s == "ustack:" || s == "USTACK":
			st.sigSection = "ustack"
			return
		case s == "kstack:" || s == "KSTACK" || s == "END" || strings.HasPrefix(s, "#"):
			st.sigSection = ""
			return
		case st.sigSection == "ustack" && s != "":
			st.curSig.ustack = append(st.curSig.ustack, s)
			return
		}
	}

	// 9) LLDB, GDB and text crash traces
	if e.traceLine(st, line, disp, ln, low, procHint) {
		return
	}

	// 10) fatal and exception text
	if rxFatalText.MatchString(line) {
		who := procHint
		if who == "" {
			who = "app"
		}
		e.fatals = append(e.fatals, &fatalLine{who: who, reason: e.s.text(line, 200), file: disp, line: ln, excerpt: e.s.text(line, excerptMax)})
		if procHint == "" {
			e.appReason(st, e.s.text(line, 200), ln)
		}
		return
	}
	if m := rxJSFatal.FindStringSubmatch(line); m != nil {
		reason := m[1]
		if reason == "" {
			reason = m[2]
		}
		if reason == "" {
			reason = line
		}
		e.fatals = append(e.fatals, &fatalLine{who: "app", reason: e.s.text(reason, 200), file: disp, line: ln, excerpt: e.s.text(line, excerptMax), layer: "app"})
		e.appReason(st, e.s.text(reason, 200), ln)
	}
}

// bootstrapReply notes a refused bootstrap lookup of a "bootstrap-reply" line.
func (e *evidence) bootstrapReply(line, disp string, ln int, procHint string) {
	_, payload, found := strings.Cut(line, "linux-display bootstrap-reply ")
	if !found {
		return
	}
	words := strings.FieldsFunc(payload, pySpace)
	if len(words) < 2 || !strings.HasPrefix(words[0], "routine=") || !strings.HasPrefix(words[1], "service=") {
		return
	}
	service := words[1][len("service="):]
	fields := map[string]string{}
	for _, w := range words[2:] {
		k, v, ok := strings.Cut(w, "=")
		if _, seen := fields[k]; ok && !seen && (k == "error" || k == "rc" || k == "sender") {
			fields[k] = v
		}
	}
	errN, hasErr := parseInt(fields["error"])
	if _, present := fields["error"]; !present {
		hasErr = false
	}
	rc, hasRC := parseInt(fields["rc"])
	if _, present := fields["rc"]; !present {
		hasRC = false
	}
	if hasErr && (errN != 0 || hasRC && rc != 0) {
		process := e.pidTags[fields["sender"]]
		if process == "" {
			process = procHint
		}
		e.addAnomaly("mach_xpc_miss", disp, ln, fmt.Sprintf("bootstrap lookup failed for %s (error=%d)", service, errN),
			&anomalyArgs{process: process, code: strconv.FormatInt(errN, 10), hasCode: true, service: service, excerpt: line})
	}
}

func newTrace(kind string, signal *Obj, abortReason value, process *Obj, thread value, file string, ln int, line string) *traceCrash {
	return &traceCrash{kind: kind, signal: signal, abortReason: abortReason, process: process, thread: thread, file: file, line: ln, excerpt: line}
}

func processObj(name string, pid value, role string) *Obj {
	return NewObj("name", name, "pid", pid, "role", role)
}

func roleOf(name string) string {
	if isDaemonName(name) {
		return "daemon"
	}
	return "app"
}

func orApp(s string) string {
	if s == "" {
		return "app"
	}
	return s
}

func sigObj(name string) *Obj {
	var number value
	if n, ok := signalNumbers[name]; ok {
		number = n
	}
	return NewObj("number", number, "name", name, "code", nil)
}

// traceLine reads the lines of a debugger session or crash report; it says whether it took the line.
func (e *evidence) traceLine(st *scanState, line, disp string, ln int, low, procHint string) bool {
	if m := rxLldbThread.FindStringSubmatch(line); m != nil {
		stop := m[4]
		sigName := ""
		if sm := rxSigName.FindStringSubmatch(stop); sm != nil {
			sigName = sm[1]
		} else if strings.Contains(stop, "EXC_BAD_ACCESS") {
			sigName = "SIGSEGV"
		} else if strings.Contains(stop, "EXC_BREAKPOINT") {
			sigName = "SIGTRAP"
		}
		kind := "crash"
		if sigName == "SIGABRT" {
			kind = "abort"
		}
		var signal *Obj
		if sigName != "" {
			signal = sigObj(sigName)
		}
		var reason value
		if r := pyStrip(stop); r != "" {
			reason = r
		}
		var tid, name value
		if n, ok := parseInt(m[2]); ok && m[2] != "" {
			tid = n
		}
		if m[3] != "" {
			name = m[3]
		}
		thread := NewObj("tid", tid, "name", name, "index", atoi64(m[1]))
		st.curLLDB = newTrace(kind, signal, reason, processObj(orApp(procHint), nil, roleOf(procHint)), thread, disp, ln, line)
		e.traces = append(e.traces, st.curLLDB)
		return true
	}
	if m := rxLldbFrame.FindStringSubmatch(line); m != nil {
		if st.curLLDB == nil {
			st.curLLDB = newTrace("crash", nil, nil, processObj(orApp(procHint), nil, "app"), nil, disp, ln, line)
			e.traces = append(e.traces, st.curLLDB)
		}
		if len(st.curLLDB.frames) < stackCap {
			img, ok := basenameImage(m[3])
			var imgV, offV value
			if ok {
				imgV = img
			}
			if m[5] != "" {
				offV = fmt.Sprintf("0x%x", atoi64(m[5]))
			}
			st.curLLDB.frames = append(st.curLLDB.frames, NewObj("index", atoi64(m[1]), "address", m[2], "image", imgV, "offset", offV,
				"symbol", pyStrip(m[4]), "symbolized_by", "lldb", "source", fmt.Sprintf("%s:%d", disp, ln)))
		}
		return true
	}
	if m := rxGdbSig.FindStringSubmatch(line); m != nil {
		kind := "crash"
		if m[1] == "SIGABRT" {
			kind = "abort"
		}
		var reason value
		if r := pyStrip(m[2]); r != "" {
			reason = r
		}
		st.curGDB = newTrace(kind, sigObj(m[1]), reason, processObj(orApp(procHint), nil, roleOf(procHint)), nil, disp, ln, line)
		e.traces = append(e.traces, st.curGDB)
		return true
	}
	if m := rxGdbFrame.FindStringSubmatch(line); m != nil && (st.curGDB != nil || strings.HasSuffix(low, ".gdb") || strings.HasSuffix(low, ".bt") || strings.HasSuffix(low, ".stacks")) {
		if st.curGDB == nil {
			st.curGDB = newTrace("crash", nil, nil, processObj(orApp(procHint), nil, "app"), nil, disp, ln, line)
			e.traces = append(e.traces, st.curGDB)
		}
		if len(st.curGDB.frames) < stackCap {
			src := m[4]
			if src == "" {
				src = m[5]
			}
			img, ok := basenameImage(src)
			var imgV, addr value
			if ok {
				imgV = img
			}
			if m[2] != "" {
				addr = m[2]
			}
			st.curGDB.frames = append(st.curGDB.frames, NewObj("index", atoi64(m[1]), "address", addr, "image", imgV, "offset", nil,
				"symbol", m[3], "symbolized_by", "gdb", "source", fmt.Sprintf("%s:%d", disp, ln)))
		}
		return true
	}
	if m := rxCrashProc.FindStringSubmatch(line); m != nil {
		st.curCrash = newTrace("crash", nil, nil, processObj(pyStrip(m[1]), atoi64(m[2]), "app"), nil, disp, ln, line)
		e.traces = append(e.traces, st.curCrash)
		return true
	}
	if st.curCrash != nil {
		c := st.curCrash
		if m := rxCrashExc.FindStringSubmatch(line); m != nil {
			c.abortReason = m[1]
			if m[2] != "" {
				c.signal = sigObj(m[2])
				if m[2] == "SIGABRT" {
					c.kind = "abort"
				}
			}
			return true
		}
		if m := rxCrashThread.FindStringSubmatch(line); m != nil {
			c.thread = NewObj("tid", nil, "name", nil, "index", atoi64(m[1]))
			return true
		}
		if m := rxCrashFrame.FindStringSubmatch(line); m != nil && len(c.frames) < stackCap {
			img, ok := basenameImage(m[2])
			var imgV value
			if ok {
				imgV = img
			}
			c.frames = append(c.frames, NewObj("index", atoi64(m[1]), "address", m[3], "image", imgV, "offset", nil,
				"symbol", e.s.text(pyStrip(m[4]), 160), "symbolized_by", "crash-log", "source", fmt.Sprintf("%s:%d", disp, ln)))
			return true
		}
	}
	return false
}

func optInt(p *int64) value {
	if p == nil {
		return nil
	}
	return *p
}

// pyInt is str() of an optional integer: None when it is absent.
func pyInt(p *int64) string {
	if p == nil {
		return "None"
	}
	return strconv.FormatInt(*p, 10)
}

func pySpaceLast(s string) bool {
	for i := len(s); i > 0; {
		r, size := lastRune(s[:i])
		_ = size
		return pySpace(r)
	}
	return false
}

func lastRune(s string) (rune, int) {
	for i := len(s) - 1; i >= 0; i-- {
		if s[i]&0xc0 != 0x80 {
			for _, r := range s[i:] {
				return r, len(s) - i
			}
		}
	}
	return 0, 0
}

func isDecimal(s string) bool {
	if s == "" {
		return false
	}
	for _, r := range s {
		if !isNd(r) {
			return false
		}
	}
	return true
}

func sortedKeys[V any](m map[string]V) []string {
	keys := make([]string, 0, len(m))
	for k := range m {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	return keys
}
