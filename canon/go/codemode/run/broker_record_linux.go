//go:build linux

package run

import (
	"context"
	"encoding/base64"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"time"
	"unicode/utf8"

	"frostline/codemode/artifacts"
	"frostline/codemode/runjson"
	"frostline/codemode/runpolicy"
	"frostline/codemode/runverbs"
	"frostline/codemode/takes"
	"frostline/domain/nextstep"
)

// d.record's analysis (DESIGN-8d-record-analysis.md): at most recordElements elements and recordAnalysis for all of them.
const (
	recordElements = 5
	readTake       = "frostline artifacts save ID take.tar, tar -xf take.tar -C DIR, then frostline record analyze DIR"
	recordAnalysis = 2 * time.Second
)

// takeKeys are the take's own answer, as d.record's reply carries it.
func takeKeys() []string {
	return []string{"presented", "missed", "kept", "fps", "seconds", "clock", "scale", "time_scale", "navigation", "note", "quality_note", "encode_status"}
}

// take is d.record's take between its start and its stop.
type take struct {
	target    any
	expected  *takes.Rect
	analyze   map[string]any
	release   func() error
	directory string
	elements  []string
	count     int
	native    bool
	keep      bool
}

// recordElementsOf are the elements d.record's analyze names, refused past recordElements before the take starts.
func recordElementsOf(analyze any) ([]string, error) {
	options, ok := analyze.(map[string]any)
	if !ok {
		return nil, nil
	}
	elements, _ := options["elements"].([]any)
	if len(elements) > recordElements {
		return nil, refuse("record analyzes at most %d elements; for more, record with keep: true, then %s --element LABEL", recordElements, readTake)
	}
	channels, _ := options["channels"].([]any)
	var names []string
	for _, raw := range append(append([]any{}, elements...), channels...) {
		name, _ := raw.(string)
		if n := utf8.RuneCountInString(name); n == 0 || n > 240 || !printable(name) || strings.HasPrefix(name, "-") {
			return nil, refuse("an analyze element or channel is a label, #ID or channel name of 1 to 240 characters")
		}
	}
	for _, raw := range elements {
		names = append(names, raw.(string)) //nolint:forcetypeassert // checked above
	}
	return names, nil
}

// recordCall is d.record: `record DIR --background` before the script's callback, `record --stop DIR` after it.
func (b *Broker) recordCall(ctx context.Context, s *step, raw any) (map[string]any, error) {
	args, ok := raw.(map[string]any)
	if !ok {
		return nil, malformed("record needs options")
	}
	action := args["action"]
	if action == "stop" && len(args) == 1 {
		b.mu.Lock()
		open := b.activeTake != nil
		b.mu.Unlock()
		if !open {
			return nil, &takes.RegionError{Code: "capture", Message: "this script has no active take"}
		}
		return b.takeDone(s, b.takeFinish(ctx, true, nil)), nil
	}
	if action != "start" {
		return nil, malformed("record takes the action start or stop")
	}
	b.mu.Lock()
	busy := b.activeTake != nil
	b.mu.Unlock()
	if busy {
		return nil, &takes.RegionError{Code: "busy", Message: "finish the current take first"}
	}
	options := map[string]any{}
	for k, v := range args {
		if k != "action" {
			options[k] = v
		}
	}
	if bad, mismatched := recordMismatch(options); mismatched {
		key := "options"
		if bad != "" {
			key = runverbs.ShownKey(bad)
		}
		return nil, typedArgs("record", "refused "+key, key)
	}
	target := options["target"]
	if target == nil && (has(options, "frames") || has(options, "expectedEnd")) {
		return nil, refuse("record takes frames and expectedEnd with a target (the region the contact strip shows)")
	}
	analyze, _ := options["analyze"].(map[string]any)
	elements, err := recordElementsOf(options["analyze"])
	if err != nil {
		return nil, err
	}
	if b.opts.CaptureImages && target != nil && !b.imageRoom() {
		return nil, &takes.RegionError{Code: "image-budget", Message: "execute may attach at most three images"}
	}
	rec := b.opts.Token
	if b.scoped && rec != nil {
		device := devicePtr(b.deviceOf(s.c))
		pinned, refused := runpolicy.DeviceFor(rec, device)
		if refused != nil {
			return nil, refused
		}
		if !runpolicy.SameDevice(pinned, device) {
			return nil, &runpolicy.Refused{Status: 403, Kind: "scope", Message: "record requires access to the selected device"}
		}
		if refused := runpolicy.RequireVerbScope(rec, "record"); refused != nil {
			return nil, refused
		}
	}
	count, err := integer(argOr(options, "frames", int64(8)), "frames", 2, 12)
	if err != nil {
		return nil, err
	}
	scale := argOr(options, "scale", int64(1))
	if n, isInt := runjson.Int(scale); (!isInt || n != 1) && scale != "native" {
		return nil, refuse("record scale is 1 or native")
	}
	native := scale == "native"
	keep := runjson.IsTrue(options["keep"])
	owner, err := ownerSpec()
	if err != nil {
		return nil, err
	}
	words := []string{"--background", "--min-frames=1", "--owner=" + owner}
	if has(options, "seconds") {
		seconds, _ := runjson.Number(options["seconds"])
		if !(seconds >= 0.1 && seconds <= 600) {
			return nil, refuse("record seconds is between 0.1 and 600 (app seconds)")
		}
		words = append(words, "--seconds="+runjson.G(seconds))
	} else if target != nil && !native {
		words = append(words, "--seconds=wall:8s")
	}
	const maxMB = 512
	words = append(words, fmt.Sprintf("--max-mb=%d", maxMB))
	if target != nil {
		region, refused := takes.TargetArgs(options, "target")
		if refused != nil {
			return nil, refused
		}
		words = append(append(words, "--fps=15"), region...)
	}
	if native {
		words = append(words, "--native")
	}
	if runjson.Truthy(options["layers"]) || analyze != nil {
		words = append(words, "--layers")
	}
	var expected *takes.Rect
	if has(options, "expectedEnd") {
		rect, refused := takes.PointRect(options, "expectedEnd")
		if refused != nil {
			return nil, refused
		}
		expected = &rect
	}
	directory, err := b.newTakeDir()
	if err != nil {
		return nil, err
	}
	release := func() error { return nil }
	if b.scoped && rec != nil && runjson.Truthy(rec["name"]) && runjson.Truthy(rec["hash"]) {
		copies := int64(1)
		if keep {
			copies = 2
		}
		if release, err = runpolicy.Room(rec, copies*(maxMB<<20)+(32<<20), true); err != nil {
			return nil, err
		}
	}
	lease := &take{directory: directory, target: target, count: int(count), native: native, expected: expected, analyze: analyze,
		elements: elements, keep: keep, release: release}
	b.mu.Lock()
	closed := b.closed
	if !closed {
		b.activeTake = lease
	}
	b.mu.Unlock()
	if closed {
		if err := release(); err != nil {
			return nil, err
		}
		return map[string]any{"ok": false, "error": "run-stopped", "message": "the run is over"}, nil
	}
	raw = b.runCLI(ctx, s.c, append([]string{"record", directory}, words...), CallOptions{})
	b.mu.Lock()
	closed = b.closed
	b.mu.Unlock()
	if closed {
		b.takeFinish(ctx, false, lease)
		return map[string]any{"ok": false, "error": "run-stopped", "message": "the run is over"}, nil
	}
	result, isObject := raw.(map[string]any)
	if !isObject || !runjson.Truthy(result["ok"]) {
		b.takeFinish(ctx, false, lease)
		said := ""
		if isObject {
			said = b.callerWords(result["message"])
		}
		code := "capture-start"
		if isObject && (result["error"] == "busy" || result["error"] == "unsupported") {
			code = result["error"].(string) //nolint:forcetypeassert // one of two strings
		}
		message := "the take could not start"
		if said != "" {
			message += ": " + said
		}
		reply := map[string]any{"ok": false, "error": code, "message": message, "_ends": takeEnds(raw)}
		copyKeys(reply, result, wayKeys()...)
		return b.takeDone(s, reply), nil
	}
	return map[string]any{"ok": true}, nil
}

// takeEnds says whether the recorder's failed reply (or its absence) ends the run.
func takeEnds(raw any) bool {
	reply, ok := raw.(map[string]any)
	if !ok {
		return true
	}
	return EndsRun("record", reply, has(reply, "cmd"))
}

// takeDone answers a failed take through the one failure path; its _ends is the classifier's verdict.
func (b *Broker) takeDone(s *step, result map[string]any) map[string]any {
	if !runjson.IsFalse(result["ok"]) {
		return result
	}
	extra := pick(result, append(wayKeys(), "artifact")...)
	if len(extra) == 0 {
		extra = nil
	}
	return b.reject(s.c, "record", s.seq, s.t0, pyStr(result["message"]), pyStr(result["error"]), boolp(runjson.Truthy(result["_ends"])), false, extra)
}

// newTakeDir is a fresh folder for one take in the caller's workspace.
func (b *Broker) newTakeDir() (string, error) {
	root, err := runverbs.ArtifactRoot(b.opts.Token, b.opts.State)
	if err != nil {
		return "", err
	}
	workspace, err := runverbs.Workspace(b.area(root))
	if err != nil {
		return "", err
	}
	base := filepath.Join(workspace, "takes")
	if err := os.MkdirAll(base, 0o700); err != nil {
		return "", err
	}
	if resolved, err := filepath.EvalSymlinks(base); err == nil {
		base = resolved
	}
	b.mu.Lock()
	b.takeSeq++
	seq := b.takeSeq
	b.mu.Unlock()
	return filepath.Join(base, fmt.Sprintf("%s-%d", b.opts.RunID, seq)), nil
}

// ownerSpec is PID:START_TICKS of this process, the recorder's --owner lease.
func ownerSpec() (string, error) {
	stat, err := os.ReadFile("/proc/self/stat")
	if err != nil {
		return "", err
	}
	text := string(stat)
	fields := strings.Fields(text[strings.LastIndex(text, ")")+1:])
	if len(fields) < 20 {
		return "", refuse("cannot read this process's start time")
	}
	return strconv.Itoa(os.Getpid()) + ":" + fields[19], nil
}

// callerWords is a recorder's message in the caller's own spelling of its files, never a host or kit path (J6).
func (b *Broker) callerWords(raw any) string {
	text, ok := raw.(string)
	if !ok || text == "" {
		return ""
	}
	front := takes.Front(b.opts.Kit)
	text = strings.ReplaceAll(text, " "+front, "")
	text = strings.ReplaceAll(text, front, "the kit's front")
	if root, err := runverbs.ArtifactRoot(b.opts.Token, b.opts.State); err == nil {
		text = callerSpelling(text, b.area(root))
	}
	return clipRunes(text, 200)
}

// takeFinish stops the take and answers it (Broker._take_finish). lease nil is the active take.
func (b *Broker) takeFinish(ctx context.Context, publish bool, lease *take) map[string]any {
	b.mu.Lock()
	if lease == nil {
		lease = b.activeTake
	}
	if b.activeTake == lease {
		b.activeTake = nil
	}
	failed := b.firstFailure != nil
	b.mu.Unlock()
	if lease == nil {
		return map[string]any{"ok": false, "error": "capture", "message": "this script has no active take"}
	}
	var settled any
	if publish && !failed {
		settled = b.runCLI(ctx, nil, []string{"wait", "--still", "--ms", "250", "--timeout=wall:2s", "--or-after=wall:2s"}, CallOptions{MaxSeconds: 3})
	}
	words := []string{"--json"}
	if b.opts.Device != "" {
		words = append(words, "--device", b.opts.Device)
	}
	stopped := b.opts.Caller.Call(context.WithoutCancel(ctx), append(words, "record", "--stop", lease.directory), CallOptions{Cleanup: true})
	defer func() { _ = lease.release() }() // the reservation's end: what was written counts in the area's size
	defer func() {
		reply, ok := stopped.(map[string]any)
		if !ok {
			return
		}
		switch reply["error"] {
		case "still", "not-found", "no-frames", "tracking", "ambiguous", "unsupported":
		default:
			if !runjson.Truthy(reply["ok"]) {
				return
			}
		}
		_ = os.RemoveAll(lease.directory)
	}()
	return b.takeAnswer(ctx, lease, stopped, settled, publish)
}

// takeAnswer is the stopped take as d.record answers it: its region strip, its analysis and, with keep, its artifact.
func (b *Broker) takeAnswer(ctx context.Context, lease *take, raw, settled any, publish bool) map[string]any {
	stopped, isObject := raw.(map[string]any)
	if !isObject || !runjson.Truthy(stopped["ok"]) && stopped["error"] != "still" {
		kind := ""
		if isObject {
			kind, _ = stopped["error"].(string)
		}
		switch kind {
		case "not-found", "no-frames", "tracking", "ambiguous", "unsupported", "busy", "budget":
		default:
			kind = "capture"
		}
		message := "the take did not complete"
		if said := b.callerWords(stopped["message"]); isObject && said != "" {
			message += ": " + said
		}
		return map[string]any{"ok": false, "error": kind, "message": message, "_ends": takeEnds(raw)}
	}
	if !publish {
		return map[string]any{"ok": true}
	}
	var handle map[string]any
	if lease.keep {
		root, err := runverbs.ArtifactRoot(b.opts.Token, b.opts.State)
		var kept map[string]any
		if err == nil {
			kept, err = artifacts.Publish(root, lease.directory, "recording", b.opts.RunID, b.opts.Session, artifacts.MaxArtifact)
		}
		if err != nil {
			code := "capture"
			var failure *artifacts.Error
			if errors.As(err, &failure) {
				code = failure.Code
			}
			return map[string]any{"ok": false, "error": code, "message": fmt.Sprintf("the take was recorded but keep: true could not keep it: "+
				"%s. Without keep the reply still has the analysis, presented and missed", err.Error()), "_ends": false}
		}
		handle = kept
	}
	if stopped["error"] == "still" {
		message := pyStr(stopped["message"])
		if !runjson.Truthy(stopped["message"]) {
			message = "nothing moved during the take"
		}
		out := merged(map[string]any{"ok": false, "error": "still", "message": message, "_ends": false}, pick(stopped, wayKeys()...))
		if !hasWay(out) {
			way(out, nextstep.Words("start the take before the interaction"))
		}
		if handle != nil {
			out["artifact"] = handle
		}
		return out
	}
	result := takeReply(stopped, handle, func(text string) string { return b.callerWords(text) })
	settledReply, _ := settled.(map[string]any)
	result["settled"] = settledReply != nil && runjson.Truthy(settledReply["ok"]) && runjson.Truthy(argOr(settledReply, "still", true))
	if lease.target != nil {
		region, png, err := takes.ContactStrip(lease.directory, lease.count, lease.native, maxRunImageBytes, lease.expected)
		if err != nil { // frames the strip cannot read: the take is answered as one that did not complete
			return map[string]any{"ok": false, "error": "capture", "message": "the take did not complete: " + b.callerWords(err.Error()), "_ends": false}
		}
		strip := map[string]any{}
		for k, v := range region {
			if k != "ok" && !contains(takeKeys(), k) {
				strip[k] = v
			}
		}
		result["region"] = strip
		result["image_attached"] = b.opts.CaptureImages && b.captureImage(base64.StdEncoding.EncodeToString(png), "record", maxRunImageBytes)
		if !b.opts.CaptureImages {
			result["image_reason"] = noImageChannel
		}
	}
	if lease.analyze != nil {
		moved, _ := result["moved"].([]any)
		layersError, _ := result["layers_error"].(string)
		result["analysis"] = recordAnalysisOf(ctx, &analysisJob{front: takes.Front(b.opts.Kit), export: filepath.Join(lease.directory, "motion"),
			analyze: lease.analyze, elements: lease.elements, moved: moved, handle: handle, say: func(text string) string { return b.callerWords(text) }, layersError: layersError})
	}
	return result
}

func contains(list []string, item string) bool {
	for _, x := range list {
		if x == item {
			return true
		}
	}
	return false
}

// takeReply is d.record's reply from `record --stop`: frame timing, what was kept, and a kept take's artifact.
func takeReply(stopped, handle map[string]any, say func(string) string) map[string]any {
	result := map[string]any{"ok": true}
	for _, key := range takeKeys() {
		if v, ok := stopped[key]; ok {
			result[key] = v
		}
	}
	if handle != nil {
		result["artifact"] = handle
	}
	for _, key := range []string{"presented", "missed"} {
		if _, ok := result[key]; !ok {
			result[key] = nil
		}
	}
	if motion, ok := stopped["motion"].(map[string]any); ok {
		if failure, has := motion["error"]; has {
			result["layers_error"] = clipRunes(say(pyStr(failure)), 200)
		} else {
			moved := motion["moved"]
			if !runjson.Truthy(moved) {
				moved = []any{}
			}
			result["moved"] = moved
		}
	}
	return result
}

// analysisJob is one take's analysis: the kit's front that runs it, the take's layer export and what d.record's analyze asked.
type analysisJob struct {
	analyze     map[string]any
	handle      map[string]any
	say         func(string) string
	front       string
	export      string
	layersError string
	elements    []string
	moved       []any
}

// recordMismatch is the first option of d.record's start that does not fit the method's shape without its during callback
// (the prelude runs it): CODE.mismatch(options, shape) with shape the record args less during.
func recordMismatch(options map[string]any) (string, bool) {
	spec, _ := runverbs.Method("record")
	shape, _ := spec.Object("args")
	fields := map[string]string{}
	for _, key := range shape.Keys() {
		if key != "during" {
			fields[strings.TrimSuffix(key, "?")] = key
		}
	}
	for _, key := range sortedKeys(options) {
		if _, known := fields[key]; !known {
			return key, true
		}
	}
	for _, key := range shape.Keys() {
		name := strings.TrimSuffix(key, "?")
		if key == "during" {
			continue
		}
		item, present := options[name]
		if !present {
			if name == key {
				return name, true
			}
			continue
		}
		want, _ := shape.Get(key)
		if want == nil { // the catalog's shape: every key has one
			continue
		}
		if prop, bad := runverbs.Mismatch(item, want); bad {
			if prop != "" {
				return name + "." + prop, true
			}
			return name, true
		}
	}
	return "", false
}

// recordAnalysisOf is `frostline record analyze` of the take's layer export: each element's moves and, with stutter, the
// missed frames (record_analysis). No element named: the layer that moved most, by its id.
func recordAnalysisOf(ctx context.Context, a *analysisJob) map[string]any {
	export, analyze, elements, moved, handle, say, layersError := a.export, a.analyze, a.elements, a.moved, a.handle, a.say, a.layersError
	if info, err := os.Stat(export); layersError != "" || err != nil || !info.IsDir() {
		note := "the take has no layer export"
		if layersError != "" {
			note += ": " + layersError
		}
		return map[string]any{"moves": map[string]any{}, "note": note}
	}
	if len(elements) == 0 && len(moved) > 0 {
		if row, ok := moved[0].(map[string]any); ok {
			elements = []string{"#" + pyStr(row["id"])}
		}
	}
	channels, _ := analyze["channels"].([]any)
	type job struct {
		name  string
		words []string
	}
	var jobs []job
	for _, name := range elements {
		words := []string{"--element", name}
		if len(channels) > 0 {
			names := make([]string, len(channels))
			for i, c := range channels {
				names[i] = pyStr(c)
			}
			words = append(words, "--channel", strings.Join(names, ","))
		}
		jobs = append(jobs, job{name: name, words: words})
	}
	if runjson.Truthy(analyze["stutter"]) {
		jobs = append(jobs, job{name: "--stutter", words: []string{"--stutter"}})
	}
	result := map[string]any{"moves": map[string]any{}}
	if len(jobs) == 0 {
		result["note"] = "nothing moved in the layer export"
		return result
	}
	refused := map[string]any{}
	order := make([]string, 0, len(jobs))
	budget := fmt.Sprintf("past the %s s analysis budget", runjson.G(recordAnalysis.Seconds()))
	deadline := time.Now().Add(recordAnalysis)
	moves := result["moves"].(map[string]any) //nolint:forcetypeassert // set above
	for _, j := range jobs {
		left := time.Until(deadline)
		if left <= 0 {
			refused[j.name] = budget
			order = append(order, j.name)
			continue
		}
		reply, err := takes.Analyzed(ctx, a.front, export, left, j.words...)
		if err != nil {
			why := say(err.Error())
			if region := (*takes.RegionError)(nil); errors.As(err, &region) && region.Code == "timeout" {
				why = budget
			}
			refused[j.name] = clipRunes(why, 300)
			order = append(order, j.name)
			continue
		}
		if j.name == "--stutter" {
			stutter := map[string]any{}
			for k, v := range reply {
				if k != "ok" && k != "dir" {
					stutter[k] = v
				}
			}
			result["stutter"] = stutter
		} else {
			list := reply["moves"]
			if !runjson.Truthy(list) {
				list = []any{}
			}
			moves[j.name] = list
		}
	}
	if len(refused) > 0 {
		result["refused"] = refused
		for _, why := range refused {
			if strings.Contains(pyStr(why), "analysis budget") {
				where := "a take kept with keep: true"
				if handle != nil {
					where = "the kept take"
				}
				result["error"] = "budget"
				result["message"] = fmt.Sprintf("the analysis stopped at its %s s budget; frostline record analyze reads %s in full", runjson.G(recordAnalysis.Seconds()), where)
				break
			}
		}
		way(result, readInFull(handle, order[0]))
	}
	return result
}

// readInFull reads the first refused part of an analysis from the take itself, which no budget bounds: handle is the kept take, nil for none.
func readInFull(handle map[string]any, first string) nextstep.Step {
	what := first
	if first != "--stutter" {
		what = "--element " + nextstep.ShellQuote(first)
	}
	unpack := "unpack take.tar into a folder and give that folder to `record analyze` with " + what
	if handle == nil {
		return nextstep.Words("record again with keep: true and save the take with `artifacts save`; then " + unpack)
	}
	return nextstep.Frostline("artifacts", "save", pyStr(handle["id"]), "take.tar").Hint("then " + unpack)
}
