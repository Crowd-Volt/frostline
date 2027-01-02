package autopsy

import (
	"fmt"
	"math/big"
	"regexp"
	"strconv"
	"strings"
)

// verdictInput is what the scan found, as the verdict reads it.
type verdictInput struct {
	unrecorded  *exitEvent // a failed bootstrap-stage line no host record decided, set by buildVerdict
	last        *lastDeath // the death it is about, in a session that started its app more than once
	syms        *symbolTable
	ev          *evidence
	sess        *Obj
	loader      string // what the loader said when it ended the app before its first picture (loaderWords)
	timelineEnd *Row
	lastCall    *callTimeout
	timelineRel string
	phone       string // the device a command names
	run         string // the run's own name
	reaps       []StageReap
	// cuts are where the scan for a death stopped reading (Budget.Cut), as they stood when the logs were all read
	cuts []Cut
	// sampled are the long logs' middles read for their death lines only (Budget.Samples)
	sampled        []Sample
	sampledDropped int
	firstUI        bool
	trustedControl bool
}

type callTimeout struct {
	argv0   value
	message value
	line    int
	hasArg  bool
}

// verdictState is the verdict being made: the object, and the evidence it cites.
type verdictState struct {
	verdict  *Obj
	evidence []value
	s        scrubber
}

func (v *verdictState) cite(file string, line int, excerpt value) {
	ref := NewObj("file", file, "line", int64(line), "excerpt", v.s.str(excerpt, excerptMax))
	if len(v.evidence) >= evidenceCap {
		return
	}
	for _, e := range v.evidence {
		if sameRef(e.(*Obj), ref) { //nolint:forcetypeassert // only refs are cited
			return
		}
	}
	v.evidence = append(v.evidence, ref)
}

func sameRef(a, b *Obj) bool {
	return a.Get("file") == b.Get("file") && a.Get("line") == b.Get("line") && a.Get("excerpt") == b.Get("excerpt")
}

func (v *verdictState) update(pairs ...any) {
	for i := 0; i+1 < len(pairs); i += 2 {
		v.verdict.Set(pairs[i].(string), pairs[i+1]) //nolint:forcetypeassert // keys are literals
	}
}

// topFrameLabel is _top_frame_label: how the first frame is named in the summary.
func topFrameLabel(frames []value) string {
	if len(frames) == 0 {
		return ""
	}
	fr := asObj(frames[0])
	if truthy(fr.Get("symbol")) {
		if truthy(fr.Get("image")) {
			return fmt.Sprintf("%s (%s)", placeName(pyStr(fr.Get("symbol"))), placeName(pyStr(fr.Get("image"))))
		}
		return placeName(pyStr(fr.Get("symbol")))
	}
	if truthy(fr.Get("image")) && truthy(fr.Get("offset")) {
		return programName(pyStr(fr.Get("image"))) + "+" + pyStr(fr.Get("offset"))
	}
	if truthy(fr.Get("address")) {
		return pyStr(fr.Get("address"))
	}
	return ""
}

var rxPlainPlace = regexp.MustCompile(`^([A-Za-z0-9_$.:~<>,*&()+-]{1,120}|[+-]\[[A-Za-z0-9_$.()]{1,80} [A-Za-z0-9_$:]{1,80}\])(\+0x[0-9a-f]{1,16}| \+ [0-9]{1,9})?$`)

// placeName is the name of a function or of its file as a line of the log gives it: one plain word stays, and so does a method of
// Objective-C, with an offset or without. Everything else is quoted and cut, like a program's name.
func placeName(symbol string) string {
	if rxPlainPlace.MatchString(symbol) {
		return symbol
	}
	return strconv.Quote(head(symbol, 160))
}

var rxPlainCite = regexp.MustCompile(`^[A-Za-z0-9._/+@-]{1,200}:[0-9]{1,18}$`)

// citedLine is FILE:LINE of a log in a line for a person, quoted like a program's name when the file's name is not plain.
func citedLine(ref string) string {
	if rxPlainCite.MatchString(ref) {
		return ref
	}
	return strconv.Quote(head(ref, 200))
}

var rxPlainName = regexp.MustCompile(`^[A-Za-z0-9._+-]{1,64}$`)

// programName is a program's name as a crash shows it: up to 64 letters, digits and . _ + - as they are, anything else in quotes and
// cut at 64 (frostline_runs.program_name, which `up` uses, does the same).
func programName(name string) string {
	switch {
	case rxPlainName.MatchString(name):
		return name
	case chars(name) > 64:
		return strconv.Quote(head(name, 64) + "...")
	}
	return strconv.Quote(name)
}

// ownFrameLabel is where a crash is for the person who wrote the app, with the word before it: the place itself, or the nearest call
// above it that has an image of its own when the place is inside Apple's shared cache or in no image at all (Swift's fatalError traps
// in libswiftCore: an offset in the cache helps nobody). A place with a name keeps it.
func ownFrameLabel(frames []value) string {
	at := prefixed(" at ", topFrameLabel(frames))
	for i, f := range frames {
		image, _ := asObj(f).Get("image").(string)
		switch {
		case i == 0 && truthy(asObj(f).Get("symbol")):
			return at
		case image == "" || strings.HasPrefix(image, "dyld_sim_shared_cache"):
			continue
		case i == 0:
			return at
		}
		return " in a call from " + topFrameLabel([]value{f})
	}
	return at
}

func prefixed(with, text string) string {
	if text == "" {
		return ""
	}
	return with + text
}

// guestLoader is the program every process of the phone runs in: the core's fault lines name it as the executable of each of them.
const guestLoader = "mldr"

// matchSignature is _match_signature: the runtime failure a stack or a text names, if it is a known one.
func matchSignature(frames []value, texts []value) value {
	for _, f := range frames {
		fr := asObj(f)
		img, _ := fr.Get("image").(string)
		off, ok := parseIntValue(fr.Get("offset"))
		if img != "" && ok {
			if k, found := knownSites[knownSite{img, off}]; found {
				return k.signature
			}
		}
	}
	parts := make([]string, 0, len(frames)+len(texts))
	for _, f := range frames {
		parts = append(parts, pyStr(firstTruthy(asObj(f).Get("symbol"), "")))
	}
	for _, t := range texts {
		parts = append(parts, pyStr(firstTruthy(t, "")))
	}
	blob := strings.Join(parts, " ")
	for _, sig := range signatureBySymbol {
		if sig.rx.MatchString(blob) {
			return sig.id
		}
	}
	return nil
}

// symbolizeNativeFault is _symbolize_native_fault: the frames of a native fault, named as far as the maps and symbol tables go.
func symbolizeNativeFault(nf *nativeFault, syms *symbolTable) []value {
	frames := []value{}
	idx := int64(0)
	source := fmt.Sprintf("%s:%d", nf.file, nf.line)
	if len(nf.syms) > 0 {
		order := nf.symOrder
		if len(order) == 0 {
			order = sortedKeys(nf.syms)
		}
		for _, what := range order {
			sy := nf.syms[what]
			mapped := sy.image != "anon" && sy.image != "unmapped" && sy.image != "-" && sy.image != "?"
			var sym, how string
			if mapped {
				if s, h, ok := syms.lookup(sy.image, true, int64(sy.offset)); ok { //nolint:gosec // an offset of at most 16 hex digits
					sym, how = s, h
				}
			}
			var symV, imgV, offV value
			if sym != "" {
				symV = sym
			}
			if mapped {
				imgV = sy.image
				offV = fmt.Sprintf("0x%x", sy.offset)
			}
			if how == "" {
				how = "raw"
				if mapped {
					how = "native-fault-symbol"
				}
			}
			frames = append(frames, NewObj("index", idx, "address", fmt.Sprintf("0x%x", sy.addr), "image", imgV, "offset", offV,
				"symbol", symV, "symbolized_by", how, "source", source))
			idx++
		}
	} else if nf.hasPC {
		for _, addr := range []uint64{nf.pc, nf.lr} {
			fr := syms.symbolize(addr)
			fr.Set("index", idx).Set("source", source)
			frames = append(frames, fr)
			idx++
		}
	}
	room := max(0, stackCap-len(frames))
	for _, addr := range first(nf.frames, room) {
		fr := syms.symbolize(addr)
		fr.Set("index", idx).Set("source", source)
		frames = append(frames, fr)
		idx++
	}
	return first(frames, stackCap)
}

// symbolizeAbort is _symbolize_abort: the sites of a frostline-abort line, as frames.
func symbolizeAbort(ab *abortEvent, syms *symbolTable, s scrubber) []value {
	frames := []value{}
	sites := []string{ab.caller}
	for _, x := range ab.sites {
		if x != ab.caller {
			sites = append(sites, x)
		}
	}
	source := fmt.Sprintf("%s:%d", ab.file, ab.line)
	for i, site := range first(sites, stackCap) {
		if m := rxAbortSite.FindStringSubmatch(site); m != nil {
			img, hasImg := basenameImage(m[1])
			off, _ := new(big.Int).SetString(m[2], 16)
			var sym, how string
			if off.IsInt64() {
				if s, h, ok := syms.lookup(img, hasImg, off.Int64()); ok {
					sym, how = s, h
				}
			}
			var symV, imgV value
			if sym != "" {
				symV = sym
			}
			if hasImg {
				imgV = img
			}
			if how == "" {
				how = "native-fault-symbol"
			}
			frames = append(frames, NewObj("index", int64(i), "address", nil, "image", imgV, "offset", hex0x(off), "symbol", symV,
				"symbolized_by", how, "source", source))
			continue
		}
		if addr, ok := parseInt(site); ok {
			fr := syms.symbolize(uint64(addr)) //nolint:gosec // a site read as a number; a negative one wraps as Python's mask does
			fr.Set("index", int64(i)).Set("source", source)
			frames = append(frames, fr)
			continue
		}
		frames = append(frames, NewObj("index", int64(i), "address", nil, "image", nil, "offset", nil, "symbol", head(s.text(site, -1), 160),
			"symbolized_by", "raw", "source", source))
	}
	return frames
}

func hexAddr(n uint64) string { return "0x" + strconv.FormatUint(n, 16) }

// fatalDetail is what the runner's frostline-server-fatal line adds to a darlingserver death (D367, #3039): the words after "died
// (SIGSEGV)", and the fault address and thread for the verdict; empty without such a line. The words say the line is the server's
// log's, and name a sender only where the kernel
// filled it in (F2: SI_USER 0, SI_TKILL -6; a queued signal's si_pid is the sender's choice)
func (d *serverDeath) fatalDetail() (detail string, faultAddr, thread value) {
	f := d.fatal
	switch {
	case f == nil:
		return "", nil, nil
	case !f.wrote:
		return "; it wrote no fatal-signal line", nil, nil
	}
	thread = NewObj("tid", f.tid, "name", f.thread, "index", nil)
	detail = fmt.Sprintf("; its log names its %s thread (tid %d)", f.thread, f.tid)
	switch {
	case f.code > 0:
		faultAddr = hexAddr(f.addr)
		detail += ", fault address " + hexAddr(f.addr)
	case f.code == 0 || f.code == -6:
		if f.senderPID > 0 {
			detail += fmt.Sprintf(", sent by pid %d", f.senderPID)
		}
	default:
		detail += ", sent by a queued signal (sender not verified)"
	}
	return detail, faultAddr, thread
}

// buildVerdict is _build_verdict_and_hints: the death, in the order of what is most certain, then the layer to look at.
func buildVerdict(in *verdictInput, s scrubber) (verdict, hints *Obj) {
	ev := in.ev
	v := &verdictState{s: s}
	v.verdict = NewObj(
		"kind", "unknown",
		"severity", "unknown",
		"summary", "No crash, abort, hang, or limit failure detected in available run artifacts.",
		"signal", nil, "exit_code", nil, "fault_address", nil, "abort_reason", nil,
		"faulting_process", nil, "faulting_thread", nil, "signature", nil,
		"stack_frames", []value{},
		"evidence", []value{},
	)

	var abortReasonText value
	if len(ev.abortReasons) > 0 {
		ar := ev.abortReasons[len(ev.abortReasons)-1]
		if ar.reason != "" {
			abortReasonText = fmt.Sprintf("%s (%s): %s", ar.namespace, ar.code, ar.reason)
		} else {
			abortReasonText = fmt.Sprintf("%s (%s)", ar.namespace, ar.code)
		}
		v.cite(ar.file, ar.line, ar.excerpt)
	}

	bad := firstFailedExit(ev.exits)
	var watchdog *sigEvent
	for _, se := range ev.sigEvents {
		if se.sig == 9 && se.code == -2 {
			watchdog = se
			break
		}
	}
	// SEC-2595 R2: DisplayHost's end from the runner's host record only (its newest generation, SEC-2595-delta D2)
	reap, reapApp := renderWatchdog(in.reaps)

	switch {
	case len(ev.oomHits) > 0:
		h := ev.oomHits[0]
		v.cite(h.file, h.line, h.excerpt)
		summary := fmt.Sprintf("A process was killed by cgroup OOM (oom_kill=%d at %s:%d).", h.count, h.file, h.line)
		if h.countersLost {
			summary = fmt.Sprintf("The kernel killed the device's unit at its memory ceiling (oom-kill, counters lost, at %s:%d).", h.file, h.line)
		}
		v.update("kind", "oom", "severity", "fatal",
			"summary", summary,
			"signal", NewObj("number", int64(9), "name", "SIGKILL", "code", nil), "exit_code", int64(137))

	case in.loader != "":
		// the supervisor read these words in the app's log when the app had ended before its first picture: in quotes, as they are the app's
		v.cite("session.json", 1, "loader_line="+strconv.Quote(in.loader))
		v.update("kind", "abort", "severity", "fatal", "summary", "The app did not start, its loader ended it: "+strconv.Quote(head(in.loader, 400))+".",
			"abort_reason", in.loader, "faulting_process", processObj("app", nil, "app"))

	case len(ev.nativeFaults) > 0:
		nf := ev.nativeFaults[0]
		frames := symbolizeNativeFault(nf, in.syms)
		var sigName value
		var procName string
		if nf.hasSignal && nf.signal != 0 {
			sigName = signalName(nf.signal)
		}
		switch {
		case nf.exe != "" && nf.exe != guestLoader:
			procName = nf.exe
		case in.ev.pidTags[tagKey(nf.hasPID, nf.pid)] != "":
			procName = in.ev.pidTags[tagKey(nf.hasPID, nf.pid)]
		case in.ev.pidTags[nf.tidKey()] != "":
			procName = in.ev.pidTags[nf.tidKey()]
		case nf.process != "":
			procName = nf.process
		case nf.exe != "":
			procName = nf.exe
		default:
			procName = "app"
		}
		who, reasonText := programName(procName), abortReasonText
		if p := ev.procByPID[nf.pid]; nf.hasPID && p != nil && p.wordsBefore(nf) {
			// in quotes, with control characters written out: these are the app's words
			who = "The app wrote " + strconv.Quote(head(p.words, 160)) + " and then"
			v.cite(nf.file, p.wordsLine, p.words)
			if reasonText == nil {
				reasonText = p.words
			}
		}
		sigID := matchSignature(frames, []value{abortReasonText, nf.excerpt})
		v.cite(nf.file, nf.line, nf.excerpt)
		var signal, exitCode, faultAddr value
		kind := "crash"
		if nf.hasSignal && nf.signal != 0 {
			signal = NewObj("number", nf.signal, "name", sigName, "code", nf.code)
			exitCode = 128 + nf.signal
			if nf.signal == 6 {
				kind = "abort"
			}
		}
		if nf.hasFaultAddr {
			faultAddr = hexAddr(nf.faultAddr)
		}
		sigText := "signal"
		if sigName != nil {
			sigText = sigName.(string) //nolint:forcetypeassert // set just above
		}
		var pid value
		if nf.hasPID {
			pid = nf.pid
		}
		var tid value
		if t, ok := parseInt(nf.tid); ok {
			tid = t
		}
		v.update("kind", kind, "severity", "fatal", "summary", fmt.Sprintf("%s crashed with %s%s.", who, sigText, ownFrameLabel(frames)),
			"signal", signal, "exit_code", exitCode, "fault_address", faultAddr, "abort_reason", reasonText,
			"faulting_process", processObj(procName, pid, roleOf(procName)), "faulting_thread", NewObj("tid", tid, "name", nil, "index", nil),
			"signature", sigID, "stack_frames", frames)

	case len(ev.aborts) > 0:
		ab := ev.aborts[0]
		reasonText := abortReasonText
		if p := ev.procByPID[ab.pid]; reasonText == nil && p != nil && p.reason != "" {
			reasonText = p.reason // the app's own last words: libc++abi's uncaught exception, a Swift fatal error
		}
		frames := symbolizeAbort(ab, in.syms, s)
		procName := ev.pidTags[strconv.FormatInt(ab.pid, 10)]
		if procName == "" {
			procName = orApp(ab.process)
		}
		sigID := matchSignature(frames, []value{abortReasonText, ab.excerpt})
		v.cite(ab.file, ab.line, ab.excerpt)
		top := topFrameLabel(frames)
		where := ""
		if top != "" {
			where = " in " + top
		}
		v.update("kind", "abort", "severity", "fatal", "summary", fmt.Sprintf("%s aborted (SIGABRT)%s.", programName(procName), where),
			"signal", NewObj("number", int64(6), "name", "SIGABRT", "code", nil), "exit_code", int64(134), "abort_reason", reasonText,
			"faulting_process", processObj(procName, ab.pid, roleOf(procName)), "signature", sigID, "stack_frames", frames)

	case len(ev.traces) > 0:
		tc := ev.traces[0]
		frames := tc.frames
		sigID := matchSignature(frames, []value{tc.abortReason, abortReasonText})
		v.cite(tc.file, tc.line, tc.excerpt)
		proc := tc.process
		if proc == nil || proc.Len() == 0 {
			proc = processObj("app", nil, "app")
		}
		top := topFrameLabel(frames)
		verb := "crashed"
		if tc.kind == "abort" {
			verb = "aborted"
		}
		with := ""
		if tc.signal != nil && truthy(tc.signal.Get("name")) {
			with = " with " + pyStr(tc.signal.Get("name"))
		}
		at := ""
		if top != "" {
			at = " at " + top
		}
		var signal, exitCode value
		if tc.signal != nil && tc.signal.Len() > 0 {
			signal = tc.signal
			if truthy(tc.signal.Get("number")) {
				if n, ok := tc.signal.Get("number").(int64); ok {
					exitCode = 128 + n
				}
			}
		}
		stack := make([]value, min(len(frames), stackCap))
		copy(stack, frames)
		v.update("kind", tc.kind, "severity", "fatal", "summary", fmt.Sprintf("%s %s%s%s.", programName(pyStr(firstTruthy(proc.Get("name"), "app"))), verb, with, at),
			"signal", signal, "exit_code", exitCode, "fault_address", tc.faultAddress, "abort_reason", firstTruthy(tc.abortReason, abortReasonText),
			"faulting_process", proc, "faulting_thread", tc.thread, "signature", sigID, "stack_frames", stack)

	case ev.serverDeath != nil:
		d := ev.serverDeath
		how := "exit " + strconv.FormatInt(d.exitState, 10)
		if d.hasSignal && d.signal != "" {
			how = d.signal
		}
		var signal value
		if d.hasSignal && d.signal != "" {
			var number value
			if n, ok := signalNumbers[strings.ToUpper(d.signal)]; ok {
				number = n
			}
			signal = NewObj("number", number, "name", d.signal, "code", nil)
		}
		v.cite(d.file, d.line, fmt.Sprintf("darlingserver died (%s)", how))
		// D367 (#3039): darlingserver's own fatal-signal line, as the runner copied it at the death: where, on which thread, who sent it
		detail, faultAddr, thread := d.fatalDetail()
		if f := d.fatal; f != nil && f.wrote {
			if o, ok := signal.(*Obj); ok {
				o.Set("code", f.code)
			}
		}
		v.update("kind", "daemon-crash-loop", "severity", "fatal", "summary", fmt.Sprintf("darlingserver died (%s) during the run%s.", how, detail),
			"signal", signal, "exit_code", d.exitState, "fault_address", faultAddr, "faulting_process", processObj("darlingserver", d.pid, "darlingserver"),
			"faulting_thread", thread)

	case len(ev.loops) > 0:
		l := ev.loops[0]
		v.cite(l.file, l.line, l.excerpt)
		var signal, exitCode value
		if l.status.signal != 0 {
			signal = NewObj("number", l.status.signal, "name", l.status.signame, "code", nil)
		}
		if l.status.exitCode != nil {
			exitCode = *l.status.exitCode
		}
		v.update("kind", "daemon-crash-loop", "severity", "fatal", "summary", fmt.Sprintf("Daemon %s entered a crash-loop (%d exits).", programName(l.name), l.count),
			"signal", signal, "exit_code", exitCode, "faulting_process", processObj(l.name, nil, "daemon"))

	case watchdog != nil:
		v.cite(watchdog.file, watchdog.line, watchdog.excerpt)
		v.update("kind", "hang", "severity", "fatal", "summary", fmt.Sprintf("Render watchdog SIGKILL (SI_TIMER) terminated %s.", programName(watchdog.target)),
			"signal", NewObj("number", int64(9), "name", "SIGKILL", "code", int64(-2)), "exit_code", int64(137),
			"faulting_process", processObj(watchdog.target, watchdog.targetPID, roleOf(watchdog.target)), "signature", "render-watchdog")

	case reap != nil:
		for _, se := range ev.stageExits {
			if se.pid == reap.PID { // the stage's own line, beside the record: evidence, as the record decided
				v.cite(se.file, se.line, se.excerpt)
				break
			}
		}
		v.cite("stage-reaps.json", 1, fmt.Sprintf("generation %d stage image pid=%d waited=%d status=%s killed=0 app=%d", reap.Generation, reap.PID,
			reap.Waited, reap.Status, reapApp))
		v.update("kind", "hang", "severity", "fatal", "summary", fmt.Sprintf("Render watchdog SIGKILL terminated DisplayHost (stage image pid %d, app pid %d).", reap.PID, reapApp),
			"signal", NewObj("number", int64(9), "name", "SIGKILL", "code", nil), "exit_code", int64(137),
			"faulting_process", processObj("DisplayHost", reap.PID, roleOf("DisplayHost")), "signature", "render-watchdog")

	case len(ev.pidsHits) > 0 || len(ev.limitHits) > 0:
		if len(ev.pidsHits) > 0 {
			h := ev.pidsHits[0]
			v.cite(h.file, h.line, h.excerpt)
			v.update("kind", "resource-limit", "severity", "fatal",
				"summary", fmt.Sprintf("Run hit cgroup pids.max / task budget limit (%s:%d).", h.file, h.line),
				"faulting_process", processObj("device-cgroup", nil, "daemon"))
		} else {
			h := ev.limitHits[0]
			v.cite(h.file, h.ln, h.text)
			proc := h.row.Proc
			if proc == "" {
				proc = "runtime"
			}
			var pid value
			if h.row.PID != nil {
				pid = *h.row.PID
			}
			role := "app"
			if h.row.Proc != "" && isDaemonName(h.row.Proc) {
				role = "daemon"
			}
			v.update("kind", "resource-limit", "severity", "error",
				"summary", fmt.Sprintf("Run hit Frostline limit %s (%s/%s, action=%s) in %s.", h.row.Name, pyInt(h.row.Value), pyInt(h.row.Limit), h.row.Action, programName(proc)),
				"faulting_process", processObj(proc, pid, role))
		}

	case bad != nil:
		ws := bad.status
		v.cite(bad.file, bad.line, bad.excerpt)
		var frames []value
		if bad.hasPC && bad.pc != 0 {
			fr := in.syms.symbolize(bad.pc)
			fr.Set("index", int64(0)).Set("source", fmt.Sprintf("%s:%d", bad.file, bad.line))
			frames = []value{fr}
		} else {
			frames = []value{}
		}
		kind := "exit-nonzero"
		if ws.signal == 6 {
			kind = "abort"
		} else if ws.signal != 0 {
			kind = "crash"
		}
		sigText := fmt.Sprintf("exit code %s", pyInt(ws.exitCode))
		if ws.signame != "" && ws.signal != 0 {
			sigText = ws.signame
		}
		var signal, exitCode, pid value
		if ws.signal != 0 {
			signal = NewObj("number", ws.signal, "name", ws.signame, "code", nil)
		}
		switch {
		case ws.exitCode != nil:
			exitCode = *ws.exitCode
		case ws.signal != 0:
			exitCode = 128 + ws.signal
		}
		if bad.hasPID {
			pid = bad.pid
		}
		v.update("kind", kind, "severity", "fatal", "summary", fmt.Sprintf("%s exited with %s.", programName(bad.who), sigText), "signal", signal,
			"exit_code", exitCode, "abort_reason", abortReasonText, "faulting_process", processObj(bad.who, pid, roleOf(bad.who)), "stack_frames", frames)

	case appExitFailed(in.sess):
		ae := in.sess.Obj("app_exit")
		sigNameV := ae.Get("exit_signal")
		sigNum, hasNum := signalNumbers[strings.ToUpper(pyStr(firstTruthy(sigNameV, "")))]
		v.cite("session.json", 1, "app_exit="+marshalPy(ae))
		kind := "exit-nonzero"
		if hasNum && sigNum == 6 {
			kind = "abort"
		} else if truthy(sigNameV) {
			kind = "crash"
		}
		var signal value
		if truthy(sigNameV) {
			var number value
			if hasNum {
				number = sigNum
			}
			signal = NewObj("number", number, "name", sigNameV, "code", nil)
		}
		what := sigNameV
		if !truthy(what) {
			what = "status " + pyStr(ae.Get("exit_status"))
		}
		v.update("kind", kind, "severity", "fatal", "summary", fmt.Sprintf("App (pid %s) exited with %s.", pyStr(ae.Get("pid")), pyStr(what)),
			"signal", signal, "exit_code", ae.Get("exit_status"), "faulting_process", processObj("app", ae.Get("pid"), "app"))

	case len(ev.fatals) > 0:
		fl := ev.fatals[0]
		v.cite(fl.file, fl.line, fl.excerpt)
		sigID := matchSignature(nil, []value{fl.reason})
		low := strings.ToLower(fl.reason)
		kind := "crash"
		if strings.Contains(low, "abort") || strings.Contains(low, "exception") || strings.Contains(low, "fatal error") {
			kind = "abort"
		}
		v.update("kind", kind, "severity", "fatal", "summary", fmt.Sprintf("%s fatal error: %s", programName(fl.who), strconv.Quote(head(fl.reason, 140))), "abort_reason", fl.reason,
			"faulting_process", processObj(fl.who, nil, roleOf(fl.who)), "signature", sigID)

	case leftByItself(in.sess):
		ae := in.sess.Obj("app_exit")
		v.cite("session.json", 1, "app_exit="+marshalPy(ae))
		v.update("kind", "exit-early", "severity", "error", "summary", "The app ended by itself with exit status 0 before its start was finished: nothing crashed.",
			"exit_code", int64(0), "faulting_process", processObj("app", ae.Get("pid"), "app"))

	case isTimeoutOrHang(in):
		in.timeoutVerdict(v)

	case okSession(in.sess) && len(in.cuts) == 0:
		v.update("kind", "ok", "severity", "ok",
			"summary", fmt.Sprintf("Run is %s with no crash, hang, OOM, or limit failure detected.", pyStr(in.sess.Get("state"))))
	}
	in.last.tell(v)
	if k := v.verdict.Str("kind"); (k == "ok" || k == "unknown") && ev.relaunches != 0 {
		v.update("summary", v.verdict.Str("summary")+ev.relaunchedText())
	}
	if v.verdict.Str("kind") == "unknown" && len(in.cuts) > 0 && in.last != nil {
		v.update("summary", fmt.Sprintf("%s The scan was cut: %s.", v.verdict.Str("summary"), cutText(in.cuts[0])))
	} else if v.verdict.Str("kind") == "unknown" && len(in.cuts) > 0 {
		// density-5 (REPRO cv-openlink-exit): the app may have died in the part that was not read, so this is never ok, and it says where
		what := "No crash, abort, hang, or limit failure detected"
		if okSession(in.sess) {
			what = fmt.Sprintf("Run is %s with no crash, hang, OOM, or limit failure", pyStr(in.sess.Get("state")))
		}
		v.update("summary", fmt.Sprintf("%s in what was read, but the scan was cut: %s.", what, cutText(in.cuts[0])))
	} else if k := v.verdict.Str("kind"); (k == "ok" || k == "unknown") && len(in.sampled) > 0 {
		v.update("summary", v.verdict.Str("summary")+" "+sampledText(in.sampled, in.sampledDropped))
	}

	for _, key := range []string{"ended_by_ios", "go_refused"} { // Apple's own rule, or a Go library the phone left alone, in the words of `up`
		if by := in.sess.Obj("app_exit").Obj(key); by != nil {
			v.update("summary", v.verdict.Str("summary")+" "+by.Str("why")+".")
		}
	}
	if text := ev.setAsideText(); text != "" {
		v.verdict.Set("summary", v.verdict.Str("summary")+" "+text)
	}

	for _, f := range v.verdict.List("stack_frames") {
		fr := asObj(f)
		src := pyStr(firstTruthy(fr.Get("source"), ""))
		i := strings.LastIndexByte(src, ':')
		if i < 0 {
			continue
		}
		source, line := src[:i], src[i+1:]
		if source != "" && isDecimal(line) {
			if n, err := strconv.Atoi(line); err == nil {
				v.cite(source, n, firstTruthy(fr.Get("symbol"), fr.Get("image"), fr.Get("address")))
			}
		}
	}
	for _, a := range ev.anomalies[max(0, len(ev.anomalies)-4):] {
		line, _ := a.Get("line").(int64)
		v.cite(a.Str("file"), int(line), firstTruthy(a.Get("excerpt"), a.Get("detail")))
	}
	if reap == nil && in.loader == "" { // the stage ends with the app that the loader ended
		// SEC-2595-delta D3: a failed bootstrap-stage line with no host record is shown as what it is, the app-writable log's claim,
		// beside whatever the verdict is; it never becomes it
		if se := unrecordedStage(ev); se != nil && !tellsTheSameEnd(se, v.verdict) {
			in.unrecorded = se
			v.cite(se.file, se.line, se.excerpt)
			v.verdict.Set("summary", v.verdict.Str("summary")+" "+unrecordedText(se, in.reaps))
		}
	}
	v.verdict.Set("evidence", v.evidence)
	return v.verdict, classifyHints(v.verdict, in, v.evidence)
}

func tagKey(has bool, n int64) string {
	if !has || n == 0 {
		return ""
	}
	return strconv.FormatInt(n, 10)
}

func (n *nativeFault) tidKey() string { return n.tid }

func firstFailedExit(exits []*exitEvent) *exitEvent {
	for _, e := range exits {
		if e.status.failed() {
			return e
		}
	}
	return nil
}

func appExitFailed(sess *Obj) bool {
	ae, ok := sess.Get("app_exit").(*Obj)
	if !ok {
		return false
	}
	return truthy(ae.Get("exit_signal")) || !isNoneOrZero(ae.Get("exit_status"))
}

// loaderWords are the loader's own words for an app that it ended before its first picture, by the session's record; "" for any other.
func loaderWords(sess *Obj) string {
	if !truthy(sess.Get("app_exited_before_ui")) || len(sess.List("relaunches")) > 0 {
		return ""
	}
	line, _ := sess.Get("loader_line").(string)
	return line
}

// leftByItself says the app of a start that failed had ended with exit status 0, by the supervisor's record.
func leftByItself(sess *Obj) bool {
	ae, ok := sess.Get("app_exit").(*Obj)
	return ok && sess.Get("ui") == false && ae.Has("exit_status") && ae.Get("exit_status") != nil && isNoneOrZero(ae.Get("exit_status"))
}

// isNoneOrZero is `v in (None, 0)`.
func isNoneOrZero(v value) bool {
	switch v := v.(type) {
	case nil:
		return true
	case int64:
		return v == 0
	case float64:
		return v == 0
	case bool:
		return !v
	}
	return false
}

func okSession(sess *Obj) bool {
	state := sess.Get("state")
	return (state == "ready" || state == "ended") && sess.Get("ui") != false && isNoneOrZero(sess.Get("runsh_exit"))
}

// sampledText says what of a long log a verdict of no death read: its middle for process and fatal lines only, stderr.log's
// first. The file's name is the app's choice and is quoted, so it cannot read as part of the sentence.
func sampledText(samples []Sample, dropped int) string {
	m := samples[0]
	for _, s := range samples {
		if baseName(s.File) == "stderr.log" {
			m = s
			break
		}
	}
	text := fmt.Sprintf("%q bytes %d to %d (%d lines) were read only for process and fatal lines", m.File, m.From, m.To, m.Lines)
	switch more := len(samples) - 1 + dropped; {
	case more == 1:
		text += ", and the middle of 1 more log"
	case more > 1:
		text += fmt.Sprintf(", and the middles of %d more logs", more)
	}
	switch {
	case m.Long == 1:
		text += "; 1 line too long to keep was left out, holding no death mark"
	case m.Long > 1:
		text += fmt.Sprintf("; %d lines too long to keep were left out, none holding a death mark", m.Long)
	}
	return text + "."
}

// cutText says where a cut is: the file, line and byte when known, and why.
func cutText(c Cut) string {
	if c.File == "" {
		return c.Why
	}
	where := fmt.Sprintf("%q", c.File) // the app's choice of name, quoted
	if c.Line > 0 {
		where += fmt.Sprintf(" line %d", c.Line)
	}
	if c.Byte > 0 {
		where += fmt.Sprintf(" (byte %d)", c.Byte)
	}
	return where + ": " + c.Why
}

// isTimeoutOrHang is _is_timeout_or_hang.
func isTimeoutOrHang(in *verdictInput) bool {
	if in.timelineEnd != nil && !in.firstUI {
		reason := strings.ToLower(pyStr(firstTruthy(in.timelineEnd.Doc.Get("reason"), "")))
		for _, w := range []string{"timeout", "bound", "no-first-ui", "stall", "hang", "watchdog"} {
			if strings.Contains(reason, w) {
				return true
			}
		}
	}
	if len(in.ev.planTimeouts) > 0 || in.lastCall != nil {
		return true
	}
	if in.sess.Get("ui") == false {
		return true
	}
	reason := strings.ToLower(pyStr(firstTruthy(in.sess.Get("reason"), "")))
	if in.sess.Get("state") == "failed" {
		for _, w := range []string{"timeout", "timed out", "no first ui", "stall", "hang", "bound"} {
			if strings.Contains(reason, w) {
				return true
			}
		}
	}
	return false
}

func (in *verdictInput) timeoutVerdict(v *verdictState) {
	app := func() *Obj { return processObj("app", nil, "app") }
	switch {
	case in.timelineEnd != nil && !in.firstUI:
		row := in.timelineEnd
		rel := in.timelineRel
		if rel == "" {
			rel = "timeline.jsonl"
		}
		v.cite(rel, row.Line, firstTruthy(row.Doc.Get("reason"), "run ended"))
		reason := firstTruthy(row.Doc.Get("reason"), "no first UI before timeout")
		v.update("kind", "timeout", "severity", "fatal", "summary", fmt.Sprintf("Startup stall / timeout: %s (no first UI captured).", pyStr(reason)),
			"abort_reason", pyStr(reason), "faulting_process", app(), "signature", "startup-stall")
	case len(in.ev.planTimeouts) > 0:
		p := in.ev.planTimeouts[0]
		v.cite(p.file, p.line, p.text)
		v.update("kind", "hang", "severity", "error", "summary", fmt.Sprintf("Input/UI hang: injected input plan timed out (%s).", citedLine(fmt.Sprintf("%s:%d", p.file, p.line))),
			"faulting_process", app(), "signature", "input-stall")
	case in.lastCall != nil:
		c := in.lastCall
		argv0 := "cmd"
		if c.hasArg {
			argv0 = pyStr(c.argv0)
		}
		v.cite("agent-calls.jsonl", c.line, fmt.Sprintf("%s timeout: %s", argv0, pyStr(c.message)))
		run := "run"
		if c.hasArg {
			run = pyStr(c.argv0)
		}
		v.update("kind", "timeout", "severity", "error", "summary", fmt.Sprintf("Command timeout during %s: %s", run, pyStr(c.message)),
			"abort_reason", c.message, "faulting_process", app())
	default:
		reason := pyStr(firstTruthy(in.sess.Get("reason"), "session failed without first UI"))
		v.cite("session.json", 1, fmt.Sprintf("state=%s reason=%s", pyStr(in.sess.Get("state")), reason))
		v.update("kind", "timeout", "severity", "fatal", "summary", "Run timed out / stalled: "+head(v.s.text(reason, -1), 140), "abort_reason", reason,
			"faulting_process", app())
	}
}

// unrecordedStage is the first bootstrap-stage line that says DisplayHost failed, when the runner's host record decided nothing.
func unrecordedStage(ev *evidence) *exitEvent {
	for _, se := range ev.stageExits {
		if se.status.failed() {
			return se
		}
	}
	return nil
}

// tellsTheSameEnd says a stage line only repeats how the app ended: the stage ends with the app's own exit status, 128 and the signal
// after a crash. Every crash has such a line, and beside the verdict it says nothing.
func tellsTheSameEnd(se *exitEvent, verdict *Obj) bool {
	code, ok := verdict.Get("exit_code").(int64)
	return ok && se.status.exitCode != nil && *se.status.exitCode == code
}

// unrecordedText says what an unrecorded stage line is: the app could have written it, and there is no record to check it against.
func unrecordedText(se *exitEvent, reaps []StageReap) string {
	how := "a failure"
	if se.status.signame != "" {
		how = se.status.signame
	} else if se.status.exitCode != nil {
		how = "exit code " + strconv.FormatInt(*se.status.exitCode, 10)
	}
	why := "there is no host record for this run (older kit)"
	if len(reaps) > 0 {
		why = "the host record does not say DisplayHost was killed"
	}
	return fmt.Sprintf("A bootstrap-stage line (%s) says DisplayHost ended with %s; the app can write such a line and %s, so it is not the verdict.",
		citedLine(fmt.Sprintf("%s:%d", se.file, se.line)), how, why)
}
