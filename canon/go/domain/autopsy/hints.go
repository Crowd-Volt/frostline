package autopsy

import (
	"cmp"
	"fmt"
	"strings"

	"frostline/domain/nextstep"
)

var unknownFrame = map[string]bool{"": true, "??": true, "???": true, "unknown": true, "unmapped": true, "<unknown>": true, "-": true}

// notUnknown is `v not in unknown_frame` for a value that may be None: only a string can be one of the names.
func notUnknown(v value) bool {
	switch v := v.(type) {
	case nil:
		return false
	case string:
		return !unknownFrame[v]
	}
	return true
}

func isAppException(verdict *Obj) bool {
	reason := strings.ToLower(pyStr(firstTruthy(verdict.Get("abort_reason"), "")))
	summary := strings.ToLower(pyStr(firstTruthy(verdict.Get("summary"), "")))
	for _, w := range []string{"uncaught exception", "nsexception", "fatal error:", "unhandled js exception", "rctredbox", "swift"} {
		if strings.Contains(reason, w) || strings.Contains(summary, w) {
			return true
		}
	}
	return false
}

// action is a way to look further: what to do, and the command for it, which names the run's phone.
func (in *verdictInput) action(layer, text string, step nextstep.Step, evidence []string) *Obj {
	ev := make([]value, len(evidence))
	for i, e := range evidence {
		ev[i] = e
	}
	return NewObj("layer", layer, "action", text, "command", step.Said(in.phone).Next, "evidence", ev)
}

// runLog is a call that reads a log of this run, by its name: the phone may have had another one since.
func (in *verdictInput) runLog(options ...string) nextstep.Step {
	return nextstep.Frostline(append([]string{"logs", "--run", cmp.Or(in.run, "last")}, options...)...)
}

// classifyHints is _classify_hints: the layer the failure is in (the app, the runtime, a daemon, a limit, a timeout), how sure that
// is, and what to run next with the evidence to read.
func classifyHints(verdict *Obj, in *verdictInput, evidence []value) *Obj {
	ev := in.ev
	citations := []string{}
	for _, e := range first(evidence, 6) {
		o := asObj(e)
		citations = append(citations, fmt.Sprintf("%s:%s", pyStr(o.Get("file")), pyStr(o.Get("line"))))
	}
	kind := verdict.Str("kind")
	sigID := verdict.Get("signature")
	frames := verdict.List("stack_frames")
	proc := asObj(verdict.Get("faulting_process"))
	var topImg, topSym value
	if len(frames) > 0 {
		topImg, topSym = asObj(frames[0]).Get("image"), asObj(frames[0]).Get("symbol")
	}
	attributable := notUnknown(topImg) || notUnknown(topSym)
	counts := ev.counts

	var layer, confidence, rationale string
	var next []*Obj
	action, deeper := in.action, nextstep.Frostline("autopsy", "--json")
	signal := asObj(verdict.Get("signal"))
	switch {
	case in.loader != "":
		layer, confidence = "app", "high"
		rationale = "The build does not load on this device: the loader ended it before a line of its own code ran."
		what, _ := in.sess.Get("loader_next").(string)
		if what == "" {
			what = "Read what the loader looked for and where."
		}
		next = append(next, action("app", what, in.runLog("--native", "--grep", "dyld"), citations))

	case kind == "oom" || kind == "resource-limit":
		layer, confidence = "resource-limit", "high"
		switch {
		case len(ev.oomHits) > 0:
			rationale = "The runner recorded an OOM kill in the launch cgroup."
			next = append(next, action("resource-limit", "Inspect memory growth before the OOM kill and reduce peak allocation or raise device memory budget.",
				nextstep.Frostline("frame", "stats", "--seconds", "5", "--json"), cgroupRefs(ev.oomHits, citations)))
		case len(ev.pidsHits) > 0:
			rationale = "cgroup pids.max / TasksMax ceiling was reached, blocking thread or process creation."
			next = append(next, action("resource-limit", "Audit thread/process leaks or raise the device TasksMax/pids.max budget.",
				nextstep.Frostline("device", "list", "--json"), cgroupRefs(ev.pidsHits, citations)))
		default:
			lim := ev.limitHits[0].row
			rationale = fmt.Sprintf("Frostline fixed bound %s was hit (%s/%s, action=%s).", lim.Name, pyInt(lim.Value), pyInt(lim.Limit), lim.Action)
			owner := lim.Lane
			if owner == "" {
				owner = "runtime"
			}
			var refs []string
			for i := range first(ev.limitHits, 3) {
				refs = append(refs, fmt.Sprintf("%s:%d", ev.limitHits[i].file, ev.limitHits[i].ln))
			}
			if refs == nil {
				refs = citations
			}
			next = append(next, action("resource-limit", fmt.Sprintf("Report Frostline limit %s (owner: %s) or stay below limit %s.", lim.Name, owner, pyInt(lim.Limit)),
				in.runLog("--native", "--grep", "frostline-limit-hit"), refs))
		}

	case kind == "daemon-crash-loop":
		layer, confidence = "daemon", "high"
		rationale = fmt.Sprintf("A host/system daemon (%s) died or crash-looped during the run.", programName(pyStr(firstTruthy(proc.Get("name"), "daemon"))))
		service := "list"
		if n := pyStr(proc.Get("name")); proc.Get("name") != nil && n != "darlingserver" && n != "app" && rxPlainName.MatchString(n) {
			service = n
		}
		next = append(next, action("daemon", "Inspect the daemon stderr log and restart the device cleanly with frostline down.",
			in.runLog("--service", service, "--tail", "40"), citations))

	case kind == "timeout" || kind == "hang" || sigID == "startup-stall" || sigID == "input-stall" || sigID == "render-watchdog":
		layer, confidence = "timeout", "medium"
		rationale = "The app or render loop stopped making progress before the timeout/watchdog bound."
		next = append(next, action("timeout", "Check UI tree/frames at stall time; if the hang reproduces, run frostline autopsy while it hangs for the live threads.",
			deeper, citations))

	case (signal.Get("name") == "SIGSEGV" || signal.Get("number") == int64(11)) && !attributable:
		layer, confidence = "unknown", "low"
		rationale = "SIGSEGV was recorded without an attributable faulting frame."
		next = append(next, action("unknown", "Reproduce the crash and read the run's native logs for the faulting frame.", deeper, citations))

	case isRuntimeSignature(sigID) || runtimeImage(topImg) && !isAppException(verdict):
		layer, confidence = "runtime", "medium"
		if sigID != nil {
			rationale = fmt.Sprintf("Matched known Frostline/Darling runtime signature %s.", pyStr(sigID))
		} else {
			rationale = fmt.Sprintf("Top faulting frame is inside runtime library %s (%s).", placeName(pyStr(topImg)), placeName(pyStr(firstTruthy(topSym, "unsymbolized"))))
		}
		next = append(next, action("runtime", "Inspect preceding Mach/XPC misses and ENOSYS syscalls around the faulting frame.", deeper, citations))

	case kind == "exit-early":
		layer, confidence = "app", "medium"
		rationale = "The app's own code ended it: it called exit(0), or its main() returned."
		next = append(next, action("app", "Look for exit() and for a main() that returns; the app's last lines say how far it came.",
			in.runLog("--native", "--tail", "40"), citations))

	case kind == "crash" || kind == "abort" || kind == "exit-nonzero":
		switch {
		case len(frames) == 0 && (counts["enosys_syscall"] > 0 || counts["mach_xpc_miss"] >= 3) && !isAppException(verdict):
			layer, confidence = "runtime", "medium"
			rationale = "Crash occurred with unimplemented syscalls or Mach/XPC misses and no app-level exception."
			next = append(next, action("runtime", "Check the cited ENOSYS / Mach lookup failures immediately before exit.", deeper, citations))
		case signal.Get("name") == "SIGKILL":
			// SEC-2595-delta D3: SIGKILL is sent from outside the process (the runner, the kernel's OOM killer, a host watchdog), so it is
			// no evidence the app's own code failed
			layer, confidence = "unknown", "low"
			rationale = "The process was ended by SIGKILL, which comes from outside it; no record says who sent it."
			next = append(next, action("unknown", "Read the run's native logs and the runner's record for who sent the SIGKILL.",
				in.runLog("--native", "--tail", "40"), citations))
		default:
			layer = "app"
			confidence = "low"
			if attributable || isAppException(verdict) {
				confidence = "medium"
			}
			rationale = "Fault originated in application code or an uncaught app exception."
			next = append(next, action("app", "Inspect the top application stack frame / exception reason and reproduce with native logs.",
				in.runLog("--native", "--tail", "40"), citations))
		}

	case kind == "ok":
		layer, confidence = "none", "high"
		rationale = "No fatal fault or resource exhaustion observed."
		next = append(next, action("none", "Run looks healthy; inspect native logs if unexpected app behavior occurred.", nextstep.Frostline("run", "show", "--json"), citations))

	default:
		layer, confidence = "unknown", "low"
		rationale = "Insufficient crash or timeout artifacts in the run directory to classify a root cause."
		next = append(next, action("unknown", "Reproduce it and run frostline autopsy while the device is up (it adds the live threads), then read the native logs.", deeper, citations))
	}

	if layer != "runtime" && in.loader == "" && (counts["enosys_syscall"] > 0 || counts["mach_xpc_miss"] > 0) {
		var cites []string
		for _, a := range ev.anomalies {
			if k := a.Str("kind"); k == "enosys_syscall" || k == "mach_xpc_miss" {
				cites = append(cites, fmt.Sprintf("%s:%s", a.Str("file"), pyStr(a.Get("line"))))
			}
		}
		if len(cites) > 4 {
			cites = cites[len(cites)-4:]
		}
		if len(cites) > 0 {
			next = append(next, action("runtime", fmt.Sprintf("Review %d Mach/XPC miss(es) and %d ENOSYS syscall(s) recorded before failure.",
				counts["mach_xpc_miss"], counts["enosys_syscall"]), deeper, cites))
		}
	}

	if se := in.unrecorded; se != nil {
		// SEC-2595-delta D3: the stage line is the app-writable log's claim, listed as that (evidence_sources trust), never the layer
		next = append(next, action("runtime", unrecordedText(se, in.reaps), in.runLog("--native", "--grep", "bootstrap-stage"),
			[]string{fmt.Sprintf("%s:%d", se.file, se.line)}))
	}

	actions := []value{}
	for _, a := range next {
		var sources []value
		for _, src := range a.List("evidence") {
			file := pyStr(src)
			trust := "app-writable"
			if i := strings.LastIndexByte(file, ':'); i >= 0 && in.trusted(file[:i]) {
				trust = "runner-written"
			}
			sources = append(sources, NewObj("source", file, "trust", trust))
		}
		if sources == nil {
			sources = []value{}
		}
		a.Set("evidence_sources", sources)
		actions = append(actions, a)
	}
	return NewObj("suspected_layer", layer, "confidence", confidence, "rationale", rationale, "next_actions", first(actions, 5))
}

func (in *verdictInput) trusted(file string) bool {
	return in.trustedControl && (file == "controller/unit-cgroup.json" || file == "controller/app.stderr")
}

func cgroupRefs(hits []cgroupHit, fallback []string) []string {
	var refs []string
	for _, h := range first(hits, 3) {
		refs = append(refs, fmt.Sprintf("%s:%d", h.file, h.line))
	}
	if refs == nil {
		return fallback
	}
	return refs
}

func isRuntimeSignature(sig value) bool {
	s, _ := sig.(string)
	switch s {
	case "libxpc-invalid-recv-port", "libdispatch-invalid-wlh", "libdispatch-workloop-return-uaf", "simple-abort", "attributegraph-precondition":
		return true
	}
	return false
}

func runtimeImage(img value) bool {
	s, ok := img.(string)
	return ok && runtimeImages[s]
}
