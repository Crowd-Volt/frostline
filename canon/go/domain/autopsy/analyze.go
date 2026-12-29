package autopsy

import (
	"fmt"
	"math"
	"regexp"
	"slices"
	"sort"
	"strconv"
	"strings"
	"time"

	"frostline/domain/nextstep"
)

// RootError is why a folder could not be opened as a root. Class is the kind of failure, named as the engine named it in the notes
// of an answer ("PermissionError" for a symbolic link, "FileNotFoundError" for a missing or not-a-folder path).
type RootError struct {
	Class, Message string
	// Refused is the name of a symbolic-linked root, noted among the refused links.
	Refused string
}

func (e *RootError) Error() string { return e.Message }

// ControllerStep says what became of a controller path.
type ControllerStep int

// The outcomes of opening a controller folder.
const (
	// ControllerFound: the folder is open.
	ControllerFound ControllerStep = iota
	// ControllerSkip: not the real path of itself (a link): the next row of the launch record is tried.
	ControllerSkip
	// ControllerStop: it cannot be read: no controller is used.
	ControllerStop
)

// ExtraRoot is a folder beside the run that holds evidence of it: the app's own run folder, the frames.
type ExtraRoot struct{ Label, Path string }

// Source is what the analysis reads and how it opens what the run names.
type Source struct {
	// Run is the run's folder, Name its name and Path the path the answer shows.
	Run        Folder
	OpenExtra  func(label, path string) (Folder, *RootError)
	OpenCtl    func(path string) (Folder, ControllerStep)
	Session    *Obj
	Device     value
	Name, Path string
	// Phone is the device whose run it is, as a command of the answer names it ("" for none).
	Phone string
	// ControllerParent is the folder the runner's controller folders are in, "" when this run may name none.
	ControllerParent string
	Extra            []ExtraRoot
	// Opened are evidence folders the caller has already pinned (an ended run's app log), read after Extra.
	Opened  []Folder
	Secrets [][]byte
	// StageReaps are the runner's host record for the run's app (R/control/<app run>/stage-reaps.json), nil when the caller read none.
	StageReaps []StageReap
}

// StageReap is one launch generation's row of the runner's host record: how its DisplayHost stage image ended, as its
// stage one wrote it to a pipe neither DisplayHost nor the app ever held, and the app and stage pids the kernel placed below the
// generation's leader. The app's stderr.log can hold any line; this record it cannot write.
type StageReap struct {
	Status       string // the wait status, hex
	Apps, Stages []int64
	PID, Waited  int64
	Killed       int64 // 1: stage one sent the SIGKILL itself
	Generation   int64
	Reaped       bool // the row has its stage image's reap; a running generation's row has only its pids
}

// renderWatchdog is the row that says DisplayHost was ended by a SIGKILL its stage one did not send: the render watchdog's timer, or
// any other SIGKILL from outside stage one, such as the kernel's OOM killer. Only the newest generation's row decides,
// as it is how the run ended and as Python's reader takes the newest generation that ran the session's app; the app it names is one
// the runner saw the kernel place in that generation, never a launch line the app could write. The reaped stage
// must be one the runner saw as the app's kernel parent (F3). nil when that row says otherwise, or the generation has not ended.
func renderWatchdog(reaps []StageReap) (row *StageReap, app int64) {
	for i := range reaps {
		if row == nil || reaps[i].Generation > row.Generation {
			row = &reaps[i]
		}
	}
	if row == nil || len(row.Apps) == 0 || !row.Reaped || row.PID != row.Waited || row.Killed != 0 || !slices.Contains(row.Stages, row.PID) ||
		decodeWaitStatus(row.Status).signal != 9 {
		return nil, 0
	}
	return row, row.Apps[len(row.Apps)-1]
}

// Options bound one analysis.
type Options struct {
	// Now is the clock (monotonic) and Seconds how long the analysis may read: 1.5 seconds.
	Now     func() time.Time
	Seconds float64
}

// DefaultSeconds is how long an analysis may read.
const DefaultSeconds = 1.5

var controllerName = regexp.MustCompile(`^app-h85-I-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{6}$`)

type discovered struct {
	root     *Root
	rel      string
	priority int
}

type treeCandidate struct {
	root  *Root
	rel   string
	mtime float64
}

type frameCandidate struct {
	path  string
	kind  string
	mtime float64
	size  int64
}

type namedRoot struct {
	root *Root
	rel  string
}

// filePriority is _file_priority: which files are read first when there are more than can be.
func filePriority(rel string) int {
	base := strings.ToLower(baseName(rel))
	switch base {
	case "stderr.log", "server.log", "stdout.log", "run-sh.log", "supervisor.log":
		return 0
	case "session.json", "result.json", "timeline.jsonl", "agent-calls.jsonl", "memory.events", "pids.events":
		return 1
	}
	for _, suffix := range []string{".ips", ".crash", ".stacks", ".gdb", ".lldb"} {
		if strings.HasSuffix(base, suffix) {
			return 2
		}
	}
	if strings.Contains(base, "sigtrace") || strings.Contains(base, "sigkill") {
		return 2
	}
	if strings.Contains(base, "maps") || strings.Contains(base, "sym") {
		return 3
	}
	for _, suffix := range []string{".stderr", ".log", ".out", ".jsonl"} {
		if strings.HasSuffix(base, suffix) {
			return 4
		}
	}
	return 5
}

// scanned says whether the log scan reads a file of this name (lower case). A file it does not read takes no place among the
// maxScanFiles and is not told as left out: a phone in use has hundreds of them, more with every read of its screen, and with them on
// the list its autopsy never said "ok", only that something was not read.
func scanned(low string) bool {
	switch low {
	case "memory.events", "pids.events", "pids.current", "pids.max", "cgroup.events":
		return false // the controller's counters, read by name
	}
	if hasSuffixAny(low, []string{".ips", ".json", ".jsonl"}) {
		return false // records: the ones that matter are read as such, by their own readers
	}
	// bootstrap-<n>.msg are the raw requests of the phone's processes to its bootstrap server, up to 512 a phone: bytes, no lines.
	// frostline-<command>-<n>.taken and .started say that the phone took command n of a tool and began it: empty, or how long it waited.
	return (!strings.HasPrefix(low, "bootstrap-") || !strings.HasSuffix(low, ".msg")) &&
		(!strings.HasPrefix(low, "frostline-") || !hasSuffixAny(low, []string{".taken", ".started"}))
}

// Analyze is analyze_run: it reads the run and the folders its evidence is in, and answers the autopsy object.
func Analyze(src *Source, opt Options) *Obj {
	t0 := opt.Now()
	budget := &Budget{Now: opt.Now, Deadline: t0.Add(time.Duration(opt.Seconds * float64(time.Second)))}
	s := scrubber{secrets: src.Secrets}
	main := NewRoot(src.Run, budget)
	roots := []*Root{main}
	seen := map[string]bool{main.Identity(): true}
	var notes []string
	for _, ex := range src.Extra {
		if ex.Path == "" {
			continue
		}
		f, err := src.OpenExtra(ex.Label, ex.Path)
		if err != nil {
			if err.Refused != "" {
				budget.Refuse(err.Refused)
			}
			if len(notes) < notesCap {
				notes = append(notes, fmt.Sprintf("skipped %s: %s", ex.Label, err.Class))
			}
			continue
		}
		if !seen[f.Identity()] {
			seen[f.Identity()] = true
			roots = append(roots, NewRoot(f, budget))
		}
	}
	for _, f := range src.Opened {
		if f != nil && !seen[f.Identity()] {
			seen[f.Identity()] = true
			roots = append(roots, NewRoot(f, budget))
		}
	}

	// Phase 1: discover the files of every root
	var found []discovered
	var frames []frameCandidate
	var trees []treeCandidate
	var mapsFiles, symFiles, ipsFiles []namedRoot
	for _, r := range roots {
		r.Walk(func(rel string, mtime float64) bool {
			low := strings.ToLower(baseName(rel))
			e := ext(low)
			disp := r.Display(rel)
			if strings.HasPrefix(disp, "controller/") {
				return true
			}
			// A device's environment files (the daemons' <job>-spawn-env.txt dumps, a launch's 0600 .fl-child-* files) hold
			// variables verbatim, and this answer leaves the box (serve, report): never read. A rule on the name in every root,
			// so it holds whichever root reaches the frames folder first (roots dedupe by real path, in the session's order).
			if strings.HasPrefix(low, ".") || strings.HasSuffix(low, "-spawn-env.txt") {
				return true
			}
			kind := frameExts[e]
			if kind == "" && low == "display.rgba" {
				kind = "rgba"
			}
			if kind != "" {
				if f := r.open(rel); f != nil {
					frames = append(frames, frameCandidate{path: disp, kind: kind, mtime: f.ModTime(), size: f.Size()})
					_ = f.Close()
				}
				return true
			}
			if e == ".json" && (strings.Contains(low, "tree") || low == "ui-tree.json" || low == "ax-tree.json") {
				trees = append(trees, treeCandidate{root: r, rel: rel, mtime: mtime})
			}
			if strings.Contains(low, "maps") && (e == ".txt" || e == ".log" || e == "") && !strings.HasSuffix(low, ".json") {
				mapsFiles = append(mapsFiles, namedRoot{r, rel})
			}
			if containsAny(low, "symmap", "symbol", "shared-cache", "shared_cache") && (e == ".json" || e == ".map" || e == ".syms" || e == ".nm" || e == ".txt") {
				symFiles = append(symFiles, namedRoot{r, rel})
			}
			if e == ".ips" {
				ipsFiles = append(ipsFiles, namedRoot{r, rel})
			}
			if hasSuffixAny(low, skipBuildSuffixes) || binaryExts[e] || !scanned(low) {
				return true
			}
			found = append(found, discovered{root: r, rel: rel, priority: filePriority(rel)})
			return true
		})
	}
	sort.SliceStable(found, func(i, j int) bool {
		a, b := found[i], found[j]
		if a.priority != b.priority {
			return a.priority < b.priority
		}
		if a.root.Label() != b.root.Label() {
			return a.root.Label() < b.root.Label()
		}
		return a.rel < b.rel
	})
	filesSkipped := max(0, len(found)-maxScanFiles)
	scanList := first(found, maxScanFiles)
	if len(found) > maxScanFiles {
		skipped := found[maxScanFiles]
		budget.Cut(skipped.root.Display(skipped.rel), 0, 0, fmt.Sprintf("the scan reads at most %d files: %d from here on were not read", maxScanFiles, filesSkipped))
	}
	if len(ipsFiles) > maxIPSFiles {
		skipped := ipsFiles[maxIPSFiles]
		budget.Cut(skipped.root.Display(skipped.rel), 0, 0, fmt.Sprintf("the scan reads at most %d crash reports: %d from here on were not read",
			maxIPSFiles, len(ipsFiles)-maxIPSFiles))
	}

	// Phase 2: the maps and symbol maps, so the stacks are named in one pass
	syms := newSymbolTable()
	for _, m := range first(mapsFiles, 8) {
		syms.loadMaps(m.root, m.rel, budget)
	}
	for _, m := range first(symFiles, 8) {
		syms.loadSymbolMap(m.root, m.rel, budget)
	}

	// Phase 3: the session, the controller and the timeline
	sess := NewObj()
	if src.Session != nil {
		for _, k := range src.Session.Keys() {
			sess.Set(k, src.Session.Get(k))
		}
	}
	if sess.Len() == 0 {
		if doc, ok := main.ReadJSON("session.json", maxJSONBytes); ok {
			if o, isObj := doc.(*Obj); isObj {
				sess = o
			}
		}
	}
	controller := runnerController(main, src, budget)
	var cgroupRecord value
	if controller != nil {
		if doc, ok := controller.ReadJSON("unit-cgroup.json", maxJSONBytes); ok {
			cgroupRecord = doc
		}
	}

	var timelineEnd *Row
	firstUI := sess.Get("ui") == true // the record of a device that came up says so; a native app's timeline does not
	timelineRel := ""
	for _, r := range roots {
		for _, cand := range []string{"run/timeline.jsonl", "timeline.jsonl"} {
			for _, row := range r.ReadJSONL(cand) {
				timelineRel = r.Display(cand)
				ev := row.Doc.Get("event")
				if ev == "first-ui" || ev == "first-ui-frame" || ev == "first_ui" || ev == "ui-ready" {
					firstUI = true
				}
				if ev == "end" || truthy(row.Doc.Get("reason")) {
					rowCopy := row
					timelineEnd = &rowCopy
				}
			}
			if timelineRel != "" {
				break
			}
		}
		if timelineRel != "" {
			break
		}
	}

	var lastCall *callTimeout
	var transcriptTree value
	transcriptSource := ""
	for _, row := range main.ReadJSONL("agent-calls.jsonl") {
		res := asObj(row.Doc.Get("result"))
		argv, _ := row.Doc.Get("argv").([]value)
		if res.Get("ok") == false && res.Get("error") == "timeout" {
			c := &callTimeout{line: row.Line, message: s.str(res.Get("message"), 180), hasArg: len(argv) > 0}
			if len(argv) > 0 {
				c.argv0 = argv[0]
			}
			lastCall = c
		}
		if len(argv) > 0 && isUITreeVerb(argv[0]) {
			if _, ok := res.Get("nodes").([]value); ok {
				transcriptTree, transcriptSource = res, fmt.Sprintf("agent-calls.jsonl:%d", row.Line)
			}
		}
	}

	// Phase 4: the controller's cgroup counters
	ev := newEvidence(budget, s)
	if controller != nil {
		ev.cgroupCounters(cgroupRecord)
	}

	// Phase 5: the crash reports, then every log, for faults, aborts, signals, anomalies and daemon loops
	filesScanned := 0
	for _, f := range first(ipsFiles, maxIPSFiles) {
		raw, ok := f.root.ReadJSONText(f.rel, maxJSONBytes)
		if !ok || raw == "" {
			continue
		}
		parsed, err := parseIPS(raw, f.root.Display(f.rel), syms, s, budget)
		if err != nil {
			budget.ArtifactError(f.root.Display(f.rel), err.Error())
			continue
		}
		if parsed != nil {
			ev.traces = append(ev.traces, traceFromObj(parsed))
			filesScanned++
		}
	}
	if controller != nil {
		scanList = append([]discovered{{root: controller, rel: "app.stderr"}}, scanList...)
	}
	for _, d := range scanList {
		if !budget.TimeLeft() {
			budget.Cut(d.root.Display(d.rel), 0, 0, "the time budget ran out before this file and the ones after it were read")
			break
		}
		lines := d.root.ReadLines(d.rel)
		if len(lines) == 0 {
			continue
		}
		filesScanned++
		ev.scanFile(d.rel, d.root.Display(d.rel), lines, controller != nil && d.root == controller)
	}
	ev.daemonLoops()
	ev.setAsked()
	ev.finishProcesses()
	ev.setRelaunched(sess)
	last := ev.lastDeathOf(sess)
	ev.only(last)

	// Phase 6: the verdict and the layer. The cuts so far are the scan's for a death; the UI's reads after it are not.
	if budget.Expired() {
		budget.Cut("", 0, 0, "the time budget ran out before the scan ended")
	}
	cuts, cutsDropped := budget.Cuts()
	samples, samplesDropped := budget.Samples()
	in := &verdictInput{phone: src.Phone, run: src.Name, syms: syms, ev: ev, sess: sess, last: last, timelineEnd: timelineEnd, timelineRel: timelineRel, lastCall: lastCall, firstUI: firstUI,
		trustedControl: controller != nil, loader: loaderWords(sess), reaps: src.StageReaps, cuts: cuts, sampled: samples, sampledDropped: samplesDropped}
	verdict, hints := buildVerdict(in, s)

	// Phase 7: the UI at death and the last frames
	ui := NewObj("available", false, "tree_source", nil, "focused_element", nil, "visible_alerts", []value{}, "top_level_views", []value{},
		"node_count", int64(0), "frames", []value{})
	sort.SliceStable(trees, func(i, j int) bool {
		a, b := trees[i], trees[j]
		if a.mtime != b.mtime {
			return a.mtime > b.mtime
		}
		return a.rel > b.rel
	})
	summarized := false
	for _, t := range first(trees, maxScanFiles) {
		if !budget.TimeLeft() {
			summarized = true
			break
		}
		doc, ok := t.root.ReadJSON(t.rel, maxJSONBytes)
		if !ok {
			continue
		}
		switch doc.(type) {
		case *Obj, []value:
			if sum := summarizeTree(doc, t.root.Display(t.rel), s, budget); sum != nil {
				ui.Update(sum)
			}
			summarized = true
		}
		if summarized {
			break
		}
	}
	if !summarized && transcriptTree != nil {
		if sum := summarizeTree(transcriptTree, transcriptSource, s, budget); sum != nil {
			ui.Update(sum)
		}
	}
	sort.SliceStable(frames, func(i, j int) bool {
		a, b := frames[i], frames[j]
		if a.mtime != b.mtime {
			return a.mtime > b.mtime
		}
		return a.path > b.path
	})
	shown := []value{}
	for _, f := range first(frames, framesCap) {
		shown = append(shown, NewObj("path", f.path, "kind", f.kind, "timestamp_utc", isoTime(f.mtime), "mtime", roundMillis(f.mtime), "bytes", f.size))
	}
	ui.Set("frames", shown)

	appMeta := asObj(sess.Get("app"))
	var appOut value
	if appMeta.Len() > 0 {
		srcName := baseName(strings.TrimRight(pyStr(firstTruthy(appMeta.Get("source"), "")), "/"))
		var name value
		if strings.HasSuffix(srcName, ".app") {
			name = srcName[:len(srcName)-4]
		} else if d := appMeta.Get("display"); truthy(d) {
			name = d
		}
		appOut = NewObj("name", name, "bundle_id", appMeta.Get("bundle_id"), "version", appMeta.Get("version"))
	}

	budget.TimeLeft()
	if len(cuts) > 0 && verdict.Str("kind") == "unknown" {
		hints.Set("rationale", "No fatal evidence was found in the part of the run that was read, but the scan was cut (scan_cut): "+
			"the app may have died in the part that was not.")
		read := in.action("unknown", "Search the whole native log for an abort or a fatal line the scan did not read.",
			nextstep.Frostline("logs", "--run", src.Name, "--native", "--all", "--grep", `frostline-abort|libc\+\+abi|Fatal error|Unhandled JS Exception`), nil)
		hints.Set("next_actions", append([]value{read}, hints.List("next_actions")...))
	} else if budget.Truncated && verdict.Str("kind") == "ok" {
		hints.Set("confidence", "low")
		hints.Set("rationale", "No fatal evidence was found. Some of the run was left out (truncated): the middle of a long log is read for "+
			"its process and fatal lines only (sampled), and a line too long to keep is left out whole, a cut when it holds a death mark.")
	}
	elapsed := roundTenth(float64(opt.Now().Sub(t0)) / float64(time.Millisecond))
	kind := verdict.Str("kind")
	next := nextstep.Frostline("logs", "--run", src.Name, "--native", "--tail", "40").Said(src.Phone).Next
	if acts := hints.List("next_actions"); len(acts) > 0 {
		if command := asObj(acts[0]).Str("command"); command != "" {
			next = command
		}
	}
	device := firstTruthy(src.Device, sess.Get("device"))

	anomalies := make([]value, len(ev.anomalies))
	for i, a := range ev.anomalies {
		anomalies[i] = a
	}
	counts := NewObj()
	for _, k := range anomalyKinds {
		counts.Set(k, ev.counts[k])
	}
	refused := budget.refused
	if refused == nil {
		refused = []string{}
	}
	notesV := make([]value, 0, len(notes))
	for _, n := range notes {
		notesV = append(notesV, n)
	}
	refusedV := make([]value, len(refused))
	for i, r := range refused {
		refusedV[i] = r
	}
	artErrors := NewObj()
	for _, file := range budget.errorOrder {
		artErrors.Set(s.text(file, -1), budget.errors[file])
	}
	truncated := budget.Truncated
	if !budget.TimeLeft() {
		truncated = true
	}
	pairs := []value{
		"ok", true,
		"cmd", "autopsy",
		"schema_version", int64(schemaVersion),
		"run", NewObj("name", src.Name, "path", src.Path, "device", device, "state", mapRunState(kind, sess), "app", appOut, "elapsed_ms", elapsed),
		"verdict", verdict,
	}
	if len(cuts) > 0 {
		// density-5: where the scan for a death stopped reading, so a reader knows what the verdict did not see
		items := make([]value, len(cuts))
		for i, c := range cuts {
			at := noneIfZero(c.Byte)
			if c.Line > 0 {
				at = c.Byte // a line's start is known, the first line's too
			}
			items[i] = NewObj("file", noneIfZero(c.File), "line", noneIfZero(int64(c.Line)), "byte", at, "why", c.Why)
		}
		pairs = append(pairs, "scan_cut", NewObj("total", int64(len(cuts)+cutsDropped), "returned", int64(len(cuts)), "items", items))
	}
	if len(samples) > 0 {
		// SEC-2608: a long log's middle was read for its death lines only, by design and no cut: said, so no reader takes it for a full read
		items := make([]value, len(samples))
		for i, m := range samples {
			items[i] = NewObj("file", m.File, "from_byte", m.From, "to_byte", m.To, "lines", int64(m.Lines), "long_lines", int64(m.Long))
		}
		pairs = append(pairs, "sampled", NewObj("total", int64(len(samples)+samplesDropped), "returned", int64(len(samples)), "items", items))
	}
	if procs, total := ev.processesOut(); procs != nil {
		// a run that launched its app more than once: how each launch ended, any of them can be the one that died
		pairs = append(pairs, "processes", NewObj("total", int64(total), "returned", int64(len(procs)), "items", procs))
	}
	out := NewObj(append(pairs,
		"anomalies", NewObj("total_seen", int64(ev.total), "returned", int64(len(anomalies)), "cap", int64(anomalyCap), "counts_by_kind", counts, "items", anomalies),
		"ui_state", ui,
		"hints", hints,
		"artifacts", NewObj("files_scanned", int64(filesScanned), "files_skipped", int64(filesSkipped), "refused_symlinks", refusedV, "notes", notesV,
			"truncated_lines", int64(budget.TruncatedLines)),
		"redacted", true,
		"artifact_errors", artErrors,
		"truncated", truncated,
		"next", next,
	)...)
	cleaned, _ := s.recursive(out).(*Obj)
	return enforceBudget(cleaned, maxOutputBytes)
}

// noneIfZero is null for a part of a cut's place that is not known.
func noneIfZero[T comparable](v T) value {
	var zero T
	if v == zero {
		return nil
	}
	return v
}

func isUITreeVerb(v value) bool {
	s, ok := v.(string)
	return ok && (s == "ui-tree" || s == "find" || s == "look")
}

func containsAny(s string, subs ...string) bool {
	for _, sub := range subs {
		if strings.Contains(s, sub) {
			return true
		}
	}
	return false
}

func hasSuffixAny(s string, suffixes []string) bool {
	for _, suffix := range suffixes {
		if strings.HasSuffix(s, suffix) {
			return true
		}
	}
	return false
}

// mapRunState is _map_run_state: the run's state, as the verdict puts it.
func mapRunState(kind string, sess *Obj) string {
	switch kind {
	case "crash", "abort":
		return "crashed"
	case "oom":
		return "oom"
	case "resource-limit":
		return "limit-hit"
	case "timeout", "hang":
		return "hung"
	case "daemon-crash-loop":
		return "failed"
	case "exit-nonzero", "exit-early":
		return "exited"
	}
	if truthy(sess.Get("state")) {
		return pyStr(sess.Get("state"))
	}
	if kind == "ok" {
		return "ok"
	}
	return "unknown"
}

// isoTime is _iso: a time as the answer shows it.
func isoTime(mtime float64) value {
	if math.IsNaN(mtime) || math.IsInf(mtime, 0) {
		return nil
	}
	sec := math.Floor(mtime)
	return time.Unix(int64(sec), 0).UTC().Format("2006-01-02T15:04:05Z")
}

// roundMillis is round(x, 3), and roundTenth round(x, 1): exact decimal rounding of the binary value, as Python does it.
func roundMillis(x float64) float64 {
	r, _ := strconv.ParseFloat(strconv.FormatFloat(x, 'f', 3, 64), 64)
	return r
}

func roundTenth(x float64) float64 {
	r, _ := strconv.ParseFloat(strconv.FormatFloat(x, 'f', 1, 64), 64)
	return r
}

// cgroupCounters notes the OOM kills and the pids limit hits the launch cgroup counted.
func (e *evidence) cgroupCounters(record value) {
	files := asObj(asObj(asObj(record).Get("cgroup")).Get("files"))
	const source = "controller/unit-cgroup.json"
	for _, c := range []struct{ name, counter string }{{"memory.events", "oom_kill"}, {"pids.events", "max"}} {
		raw, ok := files.Get(c.name).(string)
		if !ok || chars(raw) > maxLineBytes {
			continue
		}
		for _, line := range splitLines(raw) {
			key, value, _ := strings.Cut(line, " ")
			count, ok := parseInt(value)
			if key != c.counter || !ok || count == 0 || count < 0 {
				continue
			}
			if c.name == "memory.events" {
				e.oomHits = append(e.oomHits, cgroupHit{file: source, line: 1, count: count, excerpt: line})
				e.addAnomaly("cgroup_oom", source, 1, fmt.Sprintf("cgroup memory.events %s=%d", key, count),
					&anomalyArgs{code: key, hasCode: true, excerpt: line})
			} else {
				e.pidsHits = append(e.pidsHits, cgroupHit{file: source, line: 1, count: count, excerpt: line})
				e.addAnomaly("cgroup_pids_max", source, 1, fmt.Sprintf("cgroup pids.events max=%d", count),
					&anomalyArgs{code: "pids.max", hasCode: true, excerpt: line})
			}
			break
		}
	}
	// #2513: the unit's cgroup was gone at the memory kill and the stop hook wrote no record, so the supervisor wrote the user
	// manager's oom-kill result from the journal with no counters. A memory kill all the same: say so, with its count unknown.
	rec := asObj(record)
	if len(e.oomHits) > 0 || rec.Get("service_result") != "oom-kill" {
		return
	}
	excerpt := "service_result oom-kill"
	if note, ok := rec.Get("note").(string); ok && note != "" && chars(note) <= maxLineBytes {
		excerpt = note
	}
	e.oomHits = append(e.oomHits, cgroupHit{file: source, line: 1, excerpt: excerpt, countersLost: true})
	e.addAnomaly("cgroup_oom", source, 1, "unit service_result=oom-kill (counters lost)",
		&anomalyArgs{code: "oom_kill", hasCode: true, excerpt: excerpt})
}

// splitLines is str.splitlines().
func splitLines(s string) []string {
	var out []string
	start := 0
	runes := []rune(s)
	pos := make([]int, 0, len(runes)+1)
	for i := range s {
		pos = append(pos, i)
	}
	pos = append(pos, len(s))
	for i := 0; i < len(runes); i++ {
		r := runes[i]
		switch r {
		case '\n', '\v', '\f', '\x1c', '\x1d', '\x1e', '\x85', ' ', ' ':
			out = append(out, s[start:pos[i]])
			start = pos[i+1]
		case '\r':
			out = append(out, s[start:pos[i]])
			if i+1 < len(runes) && runes[i+1] == '\n' {
				i++
			}
			start = pos[i+1]
		}
	}
	if start < len(s) {
		out = append(out, s[start:])
	}
	return out
}

// daemonLoops notes the daemons that were reaped or respawned over and over, and a darlingserver that died.
func (e *evidence) daemonLoops() {
	for _, name := range sortedKeys(e.reaps) {
		reaps := e.reaps[name]
		if len(reaps) < 2 {
			continue
		}
		last := reaps[len(reaps)-1]
		how := last.status.signame
		if how == "" {
			how = "exit " + pyInt(last.status.exitCode)
		}
		detail := fmt.Sprintf("daemon %s crash-looped (%d exits, last %s)", name, len(reaps), how)
		e.loops = append(e.loops, daemonLoop{name: name, count: len(reaps), file: last.file, line: last.ln, status: last.status, excerpt: last.line})
		e.addAnomaly("daemon_crash_loop", last.file, last.ln, detail, &anomalyArgs{process: name, code: how, hasCode: true, excerpt: last.line})
	}
	for _, tag := range sortedKeys(e.spawns) {
		spawns := e.spawns[tag]
		if _, reaped := e.reaps[tag]; len(spawns) < 3 || reaped {
			continue
		}
		last := spawns[len(spawns)-1]
		detail := fmt.Sprintf("daemon %s respawned %d times (last pid=%s)", tag, len(spawns), last.text)
		e.loops = append(e.loops, daemonLoop{name: tag, count: len(spawns), file: last.file, line: last.line, excerpt: detail})
		e.addAnomaly("daemon_crash_loop", last.file, last.line, detail, &anomalyArgs{process: tag, code: "respawn-loop", hasCode: true, excerpt: detail})
	}
	if d := e.serverDeath; d != nil {
		how := "exit " + strconv.FormatInt(d.exitState, 10)
		if d.hasSignal && d.signal != "" {
			how = d.signal
		}
		// D367: the fault line's detail is here too: a verdict an app crash after the server's death decides (the app's next server
		// call traps) would otherwise drop it
		detail, _, _ := d.fatalDetail()
		e.addAnomaly("daemon_crash_loop", d.file, d.line, fmt.Sprintf("darlingserver died (%s)%s", how, detail),
			&anomalyArgs{process: "darlingserver", code: how, hasCode: true})
	}
}

// runnerController opens the controller folder a verified agent run links to: one in the box's own controller-runs folder, named as
// the runner names them, that is its own real path.
func runnerController(main *Root, src *Source, b *Budget) *Root {
	if src.ControllerParent == "" || src.OpenCtl == nil {
		return nil
	}
	for _, row := range main.ReadJSONL("run/launch.stdout") {
		p, ok := row.Doc.Get("controller").(string)
		if row.Doc.Get("installed") != true || !ok {
			continue
		}
		clean := CleanPath(p)
		dir, name := splitPath(clean)
		if dir != src.ControllerParent || !controllerName.MatchString(name) {
			continue
		}
		f, step := src.OpenCtl(clean)
		switch step {
		case ControllerFound:
			return NewRoot(f, b)
		case ControllerSkip:
			continue
		case ControllerStop:
			return nil
		}
	}
	return nil
}

// CleanPath is str(Path(p)): the empty parts and "." parts of the path go, ".." stays.
func CleanPath(p string) string {
	abs := strings.HasPrefix(p, "/")
	var parts []string
	for _, part := range strings.Split(p, "/") {
		if part != "" && part != "." {
			parts = append(parts, part)
		}
	}
	out := strings.Join(parts, "/")
	if abs {
		return "/" + out
	}
	if out == "" {
		return "."
	}
	return out
}

func splitPath(p string) (dir, name string) {
	i := strings.LastIndexByte(p, '/')
	switch {
	case i < 0:
		return ".", p
	case i == 0:
		return "/", p[1:]
	}
	return p[:i], p[i+1:]
}

// traceFromObj reads the crash an .ips report parsed into back as a trace.
func traceFromObj(o *Obj) *traceCrash {
	t := &traceCrash{kind: o.Str("kind"), file: o.Str("file"), excerpt: o.Str("excerpt"), thread: o.Get("thread"), faultAddress: o.Get("fault_address"),
		abortReason: o.Get("abort_reason"), signal: o.Obj("signal"), process: o.Obj("process"), frames: o.List("frames")}
	if n, ok := o.Get("line").(int64); ok {
		t.line = int(n)
	}
	return t
}

// ReadSession reads the session record a saved run holds, as the engine does before it asks about the run: a record that cannot be
// read, is too big or is not an object is none.
func ReadSession(f Folder, opt Options) *Obj {
	b := &Budget{Now: opt.Now, Deadline: opt.Now().Add(time.Duration(opt.Seconds * float64(time.Second)))}
	doc, ok := NewRoot(f, b).ReadJSON("session.json", maxJSONBytes)
	if !ok {
		return nil
	}
	o, _ := doc.(*Obj)
	return o
}
