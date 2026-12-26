//go:build linux

package run

import (
	"bytes"
	"context"
	"encoding/base64"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"

	"frostline/codemode/runjson"
	"frostline/codemode/takes"
)

// test_region_recording.py's RecordBridge, against the Go broker in the guest bridge (node runs the prelude): d.record starts a
// take, runs its callback, stops the take and answers its region strip, its analysis (the kit's front's `record analyze`, a
// stand-in here that answers fixed moves) and, with keep, its artifact.

// recordMoves is what the stand-in front answers for an element's moves.
var recordMoves = []any{runjson.Object{"from": []any{json.Number("10"), json.Number("16")}, "to": []any{json.Number("74"), json.Number("16")},
	"start_ms": json.Number("300"), "end_ms": json.Number("800")}}

// recordDevice is the record worker's two answers, `record DIR --background` and `record --stop DIR` (the take written as a
// cropped card take; with --layers a layer export in DIR/motion), and ok for every other call.
type recordDevice struct {
	t           *testing.T
	startReply  runjson.Object // a start the recorder refused
	directory   string
	layersError string // what the stop says of a layer export that failed
	calls       []string
	target      []string
	mu          sync.Mutex
	layers      bool
	failTap     bool
	noExport    bool // the layer export failed: the take has no DIR/motion
}

func (d *recordDevice) Call(_ context.Context, argv []string, _ CallOptions) jsonValue {
	d.mu.Lock()
	defer d.mu.Unlock()
	if !slices.Equal(argv[:3], []string{"--json", "--device", "fake"}) {
		d.t.Errorf("a call not for fake: %q", argv)
	}
	verb, rest := verbOf(argv)
	switch {
	case verb == "record" && slices.Contains(rest, "--background"):
		d.directory = rest[0]
		if !slices.ContainsFunc(rest, func(a string) bool { return strings.HasPrefix(a, "--owner=") }) {
			d.t.Errorf("a take without its owner: %q", rest)
		}
		d.layers = slices.Contains(rest, "--layers")
		d.target = slices.DeleteFunc(slices.Clone(rest), func(a string) bool {
			return !strings.HasPrefix(a, "--element=") && !strings.HasPrefix(a, "--rect=")
		})
		d.calls = append(d.calls, "start")
		if d.startReply != nil {
			return d.startReply
		}
	case verb == "record" && slices.Contains(rest, "--stop"):
		if rest[len(rest)-1] != d.directory {
			d.t.Errorf("stop of %q, started %q", rest[len(rest)-1], d.directory)
		}
		if err := usabilityWriteTake(d.directory); err != nil {
			d.t.Error(err)
		}
		stopped := runjson.Object{"ok": true, "presented": json.Number("11"), "missed": json.Number("0"), "kept": json.Number("11")}
		if d.layers && !d.noExport {
			if err := os.MkdirAll(filepath.Join(d.directory, "motion"), 0o700); err != nil {
				d.t.Error(err)
			}
			stopped["motion"] = runjson.Object{"moved": []any{runjson.Object{"id": json.Number("42"), "label": "Card"}}}
		}
		if d.layersError != "" {
			stopped["motion"] = runjson.Object{"error": fmt.Sprintf(d.layersError, d.directory)}
		}
		d.calls = append(d.calls, "stop")
		return stopped
	default:
		d.calls = append(d.calls, verb)
		if d.failTap && verb == "tap" {
			return runjson.Object{"ok": false, "error": "not-found", "message": "Go is not visible"}
		}
	}
	return runjson.Object{"ok": true}
}

func (d *recordDevice) seen() []string {
	d.mu.Lock()
	defer d.mu.Unlock()
	return slices.Clone(d.calls)
}

// recordKit is a kit whose front answers `record analyze` as a script: it logs each call's words to the kit's calls.log, then
// runs body.
func recordKit(t *testing.T, body string) (kit, log string) {
	t.Helper()
	kit = t.TempDir()
	log = filepath.Join(kit, "calls.log")
	front := takes.Front(kit)
	if err := os.MkdirAll(filepath.Dir(front), 0o700); err != nil {
		t.Fatal(err)
	}
	script := "#!/bin/sh\necho \"$*\" >> " + log + "\n" + body
	if err := os.WriteFile(front, []byte(script), 0o700); err != nil { //nolint:gosec // a test's own program
		t.Fatal(err)
	}
	return kit, log
}

// analyzingKit's front answers moves for an element and the stutter fields for --stutter.
func analyzingKit(t *testing.T) (kit, log string) {
	t.Helper()
	moves := string(runjson.Encode(runjson.Object{"ok": true, "dir": "x", "moves": recordMoves}))
	return recordKit(t, `case "$*" in *--stutter*) echo '{"ok": true, "dir": "x", "missed": 1, "worst_ms": 50}' ;; *) echo '`+moves+`' ;; esac`+"\n")
}

func frontCalls(t *testing.T, log string) []string {
	t.Helper()
	data, err := os.ReadFile(log) //nolint:gosec // the test's own log
	if os.IsNotExist(err) {
		return nil
	}
	if err != nil {
		t.Fatal(err)
	}
	return strings.Split(strings.TrimSpace(string(data)), "\n")
}

// recordRun runs script on device fake with kit's front, the run's state its own.
func recordRun(t *testing.T, script string, device *recordDevice, kit string, images bool) *guestRun {
	t.Helper()
	return runGuest(t, script, device, &guestOptions{opts: &BrokerOptions{Device: "fake", Kit: kit, CaptureImages: images}})
}

func recordValue(t *testing.T, run *guestRun) runjson.Object {
	t.Helper()
	value, ok := run.value(t).(runjson.Object)
	if !ok {
		t.Fatalf("the script returned no object: %s", run.out)
	}
	return value
}

func TestRecordRunsItsCallbackBetweenStartAndStopAndAttachesOneImage(t *testing.T) {
	device := &recordDevice{t: t}
	run := recordRun(t, `const r = d.record({target: {label: "Card"}, keep: true, during: () => d.tap("Go")});
		return {ok: r.ok, frames: r.region.frames, attached: r.image_attached, presented: r.presented, missed: r.missed,
			kind: typeof r.artifact.id};`, device, t.TempDir(), true)
	got := recordValue(t, run)
	if string(runjson.Encode(got)) != `{"attached":true,"frames":8,"kind":"string","missed":0,"ok":true,"presented":11}` {
		t.Fatalf("record %s", runjson.Encode(got))
	}
	if !slices.Contains(device.target, "--element=Card") || !slices.Equal(device.seen(), []string{"start", "tap", "wait", "stop"}) {
		t.Fatalf("target %q, calls %q", device.target, device.seen())
	}
	images := run.broker.Outcome().Images
	if len(images) != 1 {
		t.Fatalf("%d images", len(images))
	}
	var block struct {
		Data string `json:"data"`
	}
	if err := json.Unmarshal(images[0], &block); err != nil {
		t.Fatal(err)
	}
	if data, err := base64.StdEncoding.DecodeString(block.Data); err != nil || !bytes.HasPrefix(data, []byte("\x89PNG")) {
		t.Fatalf("the image is no PNG (%v)", err)
	}
	if _, err := os.Stat(device.directory); !os.IsNotExist(err) {
		t.Fatalf("the take outlived its publishing: %v", err) // published as the run's recording artifact, then removed
	}
}

// root's ruling on review N1: only keep: true publishes the take; the analysis and frame timing come back either way.
func TestRecordWithoutKeepIsAnalysedAndDroppedWithNoArtifact(t *testing.T) {
	kit, _ := analyzingKit(t)
	device := &recordDevice{t: t}
	got := recordValue(t, recordRun(t, `return d.record({analyze: {elements: ["Card"]}, during: () => d.tap("Go")});`, device, kit, false))
	analysis, _ := got["analysis"].(runjson.Object)
	moves, _ := analysis["moves"].(runjson.Object)
	if _, kept := got["artifact"]; kept || pyStr(got["presented"]) != "11" || pyStr(got["missed"]) != "0" ||
		!bytes.Equal(runjson.Encode(moves["Card"]), runjson.Encode(recordMoves)) {
		t.Fatalf("record %s", runjson.Encode(got))
	}
	if _, err := os.Stat(device.directory); !os.IsNotExist(err) {
		t.Fatalf("the take was kept: %v", err)
	}
}

// DESIGN-8d gate: the reply's analysis is `frostline record analyze TAKE/motion --element X --json` (and --stutter).
func TestRecordAnalysisIsWhatRecordAnalyzePrintsOnTheTake(t *testing.T) {
	kit, log := analyzingKit(t)
	device := &recordDevice{t: t}
	got := recordValue(t, recordRun(t, `return d.record({layers: true, analyze: {elements: ["Card"], stutter: true}, during: () => d.tap("Go")});`,
		device, kit, false))
	if !device.layers {
		t.Fatal("the take had no layer export")
	}
	export := filepath.Join(device.directory, "motion")
	if calls := frontCalls(t, log); !slices.Equal(calls, []string{"record analyze " + export + " --element Card --json",
		"record analyze " + export + " --stutter --json"}) {
		t.Fatalf("front calls %q", calls)
	}
	analysis, _ := got["analysis"].(runjson.Object)
	moved, _ := got["moved"].([]any)
	first, _ := moved[0].(runjson.Object)
	if pyStr(got["presented"]) != "11" || pyStr(first["id"]) != "42" {
		t.Fatalf("record %s", runjson.Encode(got))
	}
	want := runjson.Object{"moves": runjson.Object{"Card": recordMoves}, "stutter": runjson.Object{"missed": json.Number("1"), "worst_ms": json.Number("50")}}
	if !bytes.Equal(runjson.Encode(analysis), runjson.Encode(want)) {
		t.Fatalf("analysis %s, want %s", runjson.Encode(analysis), runjson.Encode(want))
	}
}

func TestRecordAnalysisWithoutElementsFitsTheElementThatMovedMost(t *testing.T) {
	kit, log := analyzingKit(t)
	device := &recordDevice{t: t}
	got := recordValue(t, recordRun(t, `return d.record({analyze: {}, during: () => d.tap("Go")});`, device, kit, false))
	if !device.layers {
		t.Fatal("analyze did not turn the layer export on")
	}
	analysis, _ := got["analysis"].(runjson.Object)
	// by its layer id: a label can be shared
	if !bytes.Equal(runjson.Encode(analysis["moves"]), runjson.Encode(runjson.Object{"#42": recordMoves})) {
		t.Fatalf("analysis %s", runjson.Encode(analysis))
	}
	if calls := frontCalls(t, log); len(calls) != 1 || !strings.HasSuffix(calls[0], " --element #42 --json") {
		t.Fatalf("front calls %q", calls)
	}
}

// Review r3/r4: a busy layer export (refused by the background parent) or an unsupported start reaches the script as its own
// code, with its next, never as capture-start, and no message names the kit's front path, quoted or not.
func TestARefusedStartKeepsItsCodeAndNextAndNamesNoKitPath(t *testing.T) {
	kit := t.TempDir()
	front := takes.Front(kit)
	for _, c := range []struct{ code, message string }{
		{"busy", "another take on this device keeps the layer export (pid 4242): stop it first"},
		{"unsupported", "the kit's front " + front + " is missing, and the take's moves are read with it"},
		{"unsupported", "[Errno 8] Exec format error: '" + front + "'"},
	} {
		device := &recordDevice{t: t, startReply: runjson.Object{"ok": false, "error": c.code, "message": c.message, "next": "frostline record --stop DIR"}}
		got := recordValue(t, recordRun(t, `try { d.record({layers: true, during: () => d.tap("Go")}) } catch (e) {
			return {code: e.code, next: e.next, message: e.message} }`, device, kit, false))
		if got["code"] != c.code || got["next"] != "frostline record --stop DIR" || strings.Contains(runjson.Text(got["message"]), front) {
			t.Errorf("%s: %s", c.message, runjson.Encode(got))
		}
	}
}

func TestAFailedCallbackStillStopsTheTake(t *testing.T) {
	device := &recordDevice{t: t, failTap: true}
	run := recordRun(t, `d.record({target: {label: "Card"}, during: () => d.tap("Go")});`, device, t.TempDir(), false)
	result := run.result(t, nil)
	if result["ok"] != false || result["error"] != "not-found" {
		t.Fatalf("run %s", runjson.Encode(result))
	}
	// the take is still settled, stopped and dropped (the failure's own look comes after)
	if calls := device.seen(); len(calls) < 4 || !slices.Equal(calls[:4], []string{"start", "tap", "wait", "stop"}) {
		t.Fatalf("calls %q", calls)
	}
	if _, err := os.Stat(device.directory); !os.IsNotExist(err) {
		t.Fatalf("the take was kept: %v", err)
	}
}

// Review N3: no export (or a failed one) is a note, never a front run or a `next` that points at a take without it.
func TestATakeWithNoLayerExportSkipsTheAnalysisAndNamesNoHostPath(t *testing.T) {
	for _, missing := range []bool{true, false} {
		kit, log := analyzingKit(t)
		device := &recordDevice{t: t, noExport: missing}
		if !missing {
			device.layersError = "motion stop could not write %s/motion"
		}
		run := recordRun(t, `return d.record({analyze: {elements: ["Card"]}, during: () => d.tap("Go")});`, device, kit, false)
		got := recordValue(t, run)
		analysis, _ := got["analysis"].(runjson.Object)
		if calls := frontCalls(t, log); len(calls) != 0 {
			t.Fatalf("missing %v: the front ran %q", missing, calls)
		}
		if missing && string(runjson.Encode(analysis)) != `{"moves":{},"note":"the take has no layer export"}` {
			t.Fatalf("analysis %s", runjson.Encode(analysis))
		}
		if !missing && (len(analysis) != 2 || !regexp.MustCompile(`^the take has no layer export: motion stop could not write out/`).MatchString(runjson.Text(analysis["note"]))) {
			t.Fatalf("analysis %s", runjson.Encode(analysis))
		}
		if strings.Contains(run.out, run.broker.opts.State) {
			t.Fatalf("the reply names the host path: %s", run.out)
		}
	}
}

func TestAMissingFrontIsRefusedWithoutTheKitPath(t *testing.T) {
	run := recordRun(t, `return d.record({analyze: {elements: ["Card"]}, during: () => d.tap("Go")});`, &recordDevice{t: t},
		"/nonexistent/kit", false)
	analysis, _ := recordValue(t, run)["analysis"].(runjson.Object)
	refused, _ := analysis["refused"].(runjson.Object)
	if !strings.HasPrefix(runjson.Text(refused["Card"]), "the kit's front is missing") || strings.Contains(run.out, "/nonexistent") {
		t.Fatalf("analysis %s", runjson.Encode(analysis))
	}
}

// The analysis's cap is the call's: a front still running at the budget is stopped, no later fit is started, and the refusal
// names the command that reads the take in full (the kept take's id, or keep: true first).
func TestASlowAnalysisStopsAtTheBudgetAndStartsNothingAfterIt(t *testing.T) {
	const unpack = "unpack take.tar into a folder and give that folder to `record analyze` with --element 'Pay $5'"
	for _, keep := range []bool{true, false} {
		kit, log := recordKit(t, "exec sleep 5\n")
		started := time.Now()
		got := recordValue(t, recordRun(t, fmt.Sprintf(`return d.record({keep: %v, analyze: {elements: ["Pay $5"], stutter: true}, during: () => d.tap("Go")}).analysis;`, keep),
			&recordDevice{t: t}, kit, false))
		waited := time.Since(started)
		refused, _ := got["refused"].(runjson.Object)
		next, hint, where := "^frostline artifacts save [0-9a-f]{32} take[.]tar$", "then "+unpack, "the kept take"
		if !keep {
			next, hint, where = "^$", "record again with keep: true and save the take with `artifacts save`; then "+unpack, "a take kept with keep: true"
		}
		if got["error"] != "budget" || len(refused) != 2 || !strings.Contains(runjson.Text(refused["Pay $5"]), "analysis budget") ||
			!regexp.MustCompile(next).MatchString(runjson.Text(got["next"])) || got["hint"] != hint || !strings.Contains(runjson.Text(got["message"]), where) {
			t.Errorf("keep %v: analysis %s", keep, runjson.Encode(got))
		}
		if calls := frontCalls(t, log); len(calls) != 1 || waited > 4*time.Second { // the stutter read was never started; not the front's 5 s
			t.Errorf("keep %v: front calls %q after %v", keep, calls, waited)
		}
	}
}

func TestSixElementsAreRefusedBeforeTheTake(t *testing.T) {
	device := &recordDevice{t: t}
	run := recordRun(t, `d.record({analyze: {elements: ["A", "B", "C", "D", "E", "F"]}, during: () => d.tap("Go")});`, device, t.TempDir(), false)
	result := run.result(t, nil)
	message := runjson.Text(result["message"])
	if result["ok"] != false || !strings.Contains(message, "at most 5 elements") || !strings.Contains(message,
		"record with keep: true, then frostline artifacts save ID take.tar, tar -xf take.tar -C DIR, then frostline record analyze DIR --element LABEL") {
		t.Fatalf("run %s", runjson.Encode(result))
	}
	if calls := device.seen(); len(calls) != 0 {
		t.Fatalf("calls %q", calls)
	}
	caller := &fakeCaller{reply: func([]string) jsonValue { return runjson.Object{"ok": true} }}
	b, err := NewBroker(&BrokerOptions{Caller: caller, RunID: "rec", Device: "fake", State: t.TempDir()})
	if err != nil {
		t.Fatal(err)
	}
	refused := mcpHandle(t, b, `{"op": "record", "args": {"action": "start", "analyze": {"elements": ["A", "B", "C", "D", "E", "F"]}}}`)
	if refused["ok"] != false || !strings.Contains(runjson.Text(refused["message"]), "at most 5 elements") || len(caller.made()) != 0 {
		t.Fatalf("broker %v, calls %q", refused, caller.made())
	}
}

func TestRecordPermissionIsCheckedBeforeStartAndAFourthImageDoesNotStopIt(t *testing.T) {
	caller := &fakeCaller{reply: func([]string) jsonValue { return runjson.Object{"ok": true} }}
	request := `{"op": "record", "args": {"action": "start", "target": "Card"}}`
	installOnly, err := NewBroker(&BrokerOptions{Caller: caller, RunID: "rec", Device: "fake", CaptureImages: true, State: t.TempDir(),
		Token: mcpToken([]any{"install"}, "fake")})
	if err != nil {
		t.Fatal(err)
	}
	if out := mcpHandle(t, installOnly, request); out["error"] != "scope" {
		t.Fatalf("install-only token: %v", out)
	}
	b, err := NewBroker(&BrokerOptions{Caller: caller, RunID: "rec", Device: "fake", CaptureImages: true, State: t.TempDir()})
	if err != nil {
		t.Fatal(err)
	}
	for range 3 {
		if !b.captureImage(nil, base64.StdEncoding.EncodeToString(mcpPNG(t, 2, 2, []byte{1, 2, 3, 255})), "", maxRunImageBytes) {
			t.Fatal("the budget's images were not taken")
		}
	}
	if len(caller.made()) != 0 {
		t.Fatalf("calls %q", caller.made())
	}
	if out := mcpHandle(t, b, request); out["error"] == "image-budget" || len(caller.made()) == 0 {
		t.Fatalf("a recording after three pictures: %v, calls %q", out, caller.made())
	}
}
