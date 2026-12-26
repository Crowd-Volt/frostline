//go:build linux

package run

import (
	"context"
	"encoding/base64"
	"encoding/hex"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"frostline/codemode/pictures"
	"frostline/codemode/runjson"
)

// Code Mode usability (bench 11-24, findings 3 to 7; test_codemode_usability.py, ported): d.record region shapes, a clock that
// moves, assert_clean reasons, failure messages and the image reason, through the guest bridge.

// usabilityCaller is a fake CLI as one function of the call's argv.
type usabilityCaller func(argv []string) jsonValue

func (f usabilityCaller) Call(_ context.Context, argv []string, _ CallOptions) jsonValue {
	return f(argv)
}

// usabilityExample is one of stack/tools/examples/run.
func usabilityExample(t *testing.T, name string) string {
	t.Helper()
	data, err := os.ReadFile(filepath.Join("..", "..", "..", "stack", "tools", "examples", "run", name)) // #nosec G304 -- a shipped example
	if err != nil {
		t.Fatal(err)
	}
	return string(data)
}

// usabilityNumber is a JSON number of a decoded value.
func usabilityNumber(t *testing.T, v jsonValue) float64 {
	t.Helper()
	n, ok := runjson.Number(v)
	if !ok {
		t.Fatalf("%v is not a number", v)
	}
	return n
}

// usabilityObject is a decoded value as an object.
func usabilityObject(t *testing.T, v jsonValue) runjson.Object {
	t.Helper()
	o, ok := v.(runjson.Object)
	if !ok {
		t.Fatalf("%v is not an object", v)
	}
	return o
}

// usabilityList is a decoded value as a list.
func usabilityList(t *testing.T, v jsonValue) []any {
	t.Helper()
	l, ok := v.([]any)
	if !ok {
		t.Fatalf("%v is not a list", v)
	}
	return l
}

// usabilityTakeDevice is TakeDevice: a recorder that starts on `record DIR --background` and, at `record --stop DIR`, writes a
// take of the card fixture there (frames.json, 8 x 8 frames and the card's region: one move). The Python wrote it with
// frostline_region_record.crop_take from a captured card; the broker reads only the take's folder, so the fixture is written
// directly.
type usabilityTakeDevice struct {
	*fakeDevice
	directory string
	options   [][]string
	mu        sync.Mutex
}

func newUsabilityTakeDevice() *usabilityTakeDevice {
	return &usabilityTakeDevice{fakeDevice: newDevice(nil)}
}

func (d *usabilityTakeDevice) Call(ctx context.Context, argv []string, opts CallOptions) jsonValue {
	verb, rest := verbOf(argv)
	if verb == "record" && slices.Contains(rest, "--background") {
		d.mu.Lock()
		d.directory = rest[0]
		var shape []string
		for _, a := range rest {
			if strings.HasPrefix(a, "--element=") || strings.HasPrefix(a, "--rect=") {
				shape = append(shape, a)
			}
		}
		d.options = append(d.options, shape)
		d.mu.Unlock()
	} else if verb == "record" && slices.Contains(rest, "--stop") {
		d.mu.Lock()
		directory := d.directory
		d.mu.Unlock()
		if err := usabilityWriteTake(directory); err != nil {
			return runjson.Object{"ok": false, "error": "capture", "message": err.Error()}
		}
		d.fakeDevice.mu.Lock()
		d.verbs = append(d.verbs, "record-stop")
		d.fakeDevice.mu.Unlock()
		return runjson.Object{"ok": true}
	}
	return d.fakeDevice.Call(ctx, argv, opts)
}

// usabilityWriteTake writes a cropped take: 12 frames of 8 x 8 over 1.1 app seconds, and the card's region summary.
func usabilityWriteTake(directory string) error {
	frames := filepath.Join(directory, "frames")
	if err := os.MkdirAll(frames, 0o700); err != nil {
		return err
	}
	var rows []string
	for i := range 12 {
		rgba := make([]byte, 8*8*4)
		for p := 0; p < len(rgba); p += 4 {
			rgba[p], rgba[p+1], rgba[p+2], rgba[p+3] = byte(20*i), 80, 160, 255
		}
		if err := os.WriteFile(filepath.Join(frames, fmt.Sprintf("%06d.png", i)), pictures.EncodePNG(rgba, 8, 8, 1), 0o600); err != nil {
			return err
		}
		rows = append(rows, fmt.Sprintf(`{"i": %d, "t_ms": %d}`, i, i*100))
	}
	meta := `{"width": 8, "height": 8, "scale": 1, "frames": [` + strings.Join(rows, ", ") + `],
		"region": {"moves": [{"from": [10, 16, 8, 8], "to": [74, 16, 8, 8], "start_ms": 300, "end_ms": 800}], "to": [74, 16, 8, 8]}}`
	return os.WriteFile(filepath.Join(directory, "frames.json"), []byte(meta), 0o600)
}

func TestGuestUsabilityRecordRegionDocumentedShapes(t *testing.T) {
	// fl.d.ts documents {target, during}, a rect target and frames
	for _, c := range []struct {
		name, script string
		frames       int
	}{
		{"label", `const r = d.record({target: "Card", during: () => { d.tap("Go") }}); return [r.ok, r.region.frames]`, 8},
		{"rect and frames:30", `const r = d.record({target: {rect: {x: 10, y: 16, w: 8, h: 8}}, during: () => { d.tap("Go") }, frames: 30});` +
			` return [r.ok, r.region.frames, r.frames_requested]`, 12},
	} {
		t.Run(c.name, func(t *testing.T) {
			device := newUsabilityTakeDevice()
			run := runGuest(t, c.script, device, &guestOptions{opts: &BrokerOptions{CaptureImages: true}})
			got := usabilityList(t, run.value(t))
			if !jsonEqual(t, got[:2], []any{true, c.frames}) {
				t.Fatalf("got %v, want [true %d]", got, c.frames)
			}
			if strings.Contains(c.name, "30") && !jsonEqual(t, got[2], 30) {
				t.Fatalf("frames_requested %v, want 30", got[2])
			}
			if run.firstFailure() != nil {
				t.Fatalf("first failure %v", run.firstFailure())
			}
			if !slices.Contains(device.asked(), "tap-label") {
				t.Fatalf("verbs %v lack the tap", device.asked())
			}
			if len(device.options) != 1 || len(device.options[0]) != 1 {
				t.Fatalf("record options %v, want one region", device.options)
			}
		})
	}
}

func TestGuestUsabilityRecordRegionExampleRuns(t *testing.T) {
	run := runGuest(t, usabilityExample(t, "record-a-region.js"), newUsabilityTakeDevice(), &guestOptions{opts: &BrokerOptions{CaptureImages: true}})
	if got, want := run.value(t), (runjson.Object{"frames": 12, "requested": 30, "moves": 1, "missed": nil}); !jsonEqual(t, got, want) {
		t.Fatalf("got %v, want %v", got, want)
	}
}

func TestGuestUsabilityRecordWithoutImageChannelStillMeasures(t *testing.T) {
	// a plain `frostline run` has no image channel: the take still measures and says why there is no image
	run := runGuest(t, `const r = d.record({target: "Card", during: () => { d.tap("Go") }});`+
		` return [r.ok, r.image_attached, r.image_reason, r.region.motion.moves.length > 0]`, newUsabilityTakeDevice(), nil)
	if got := run.value(t); !jsonEqual(t, got, []any{true, false, "no-image-channel", true}) {
		t.Fatalf("got %v", got)
	}
}

func TestGuestUsabilityRecordRefusalSaysWhatWasRefused(t *testing.T) {
	run := runGuest(t, `try { d.record({target: "Card", scale: 7, during: () => {}}) } catch (e) { return e.message }`,
		newUsabilityTakeDevice(), &guestOptions{opts: &BrokerOptions{CaptureImages: true}})
	if !strings.Contains(run.out, "scale") || strings.TrimSpace(run.out) == "d.record refused its options" {
		t.Fatalf("message %q", run.out)
	}
}

func TestGuestUsabilityClockLoopSeesTimePass(t *testing.T) {
	// Date.now() moved only when a device call returned: a compute loop waiting on it spun until the CPU limit
	started := time.Now()
	run := runGuest(t, "const t0 = Date.now(); let spins = 0;\n"+
		"while (Date.now() - t0 < 200 && spins < 5e6) spins++;\n"+
		"return {waited: Date.now() - t0, spun: spins > 0};", newDevice(nil), &guestOptions{timeout: 20 * time.Second})
	wall := time.Since(started)
	got := usabilityObject(t, run.value(t))
	if waited := usabilityNumber(t, got["waited"]); waited < 200 || waited >= 600 {
		t.Fatalf("waited %v", got)
	}
	if got["spun"] != true {
		t.Fatalf("spun %v", got)
	}
	if wall > 10*time.Second {
		t.Fatalf("wall %s", wall)
	}
	if calls := run.broker.Outcome().Calls; calls != 0 {
		t.Fatalf("a reading of the clock counted as %d calls", calls)
	}
}

func TestGuestUsabilityClockTimeScale4WaitsLongerOnTheHost(t *testing.T) {
	scaled := usabilityCaller(func(argv []string) jsonValue {
		verb, _ := verbOf(argv)
		return runjson.Object{"ok": true, "cmd": verb, "rows": []any{}, "time_scale": 4}
	})
	started := time.Now()
	run := runGuest(t, "d.look();\nconst t0 = Date.now();\nlet n = 0; while (Date.now() - t0 < 200 && n++ < 5e6) {}\nreturn Date.now() - t0;",
		scaled, &guestOptions{timeout: 20 * time.Second})
	wall := time.Since(started)
	if waited := usabilityNumber(t, run.value(t)); waited < 200 || waited >= 500 {
		t.Fatalf("waited %v app ms", waited)
	}
	if wall <= 750*time.Millisecond { // about 800 ms of host time (plus the node start-up)
		t.Fatalf("wall %s", wall)
	}
}

func TestGuestUsabilityClockClampsAReadingOutOfOrder(t *testing.T) {
	// the broker stamps monotonically; the prelude still never lets Date.now() step back (a reply read late, a restarted clock)
	fake := "const stamps = [10, 50, 30, 60, 20, 90]; let i = 0;\n" +
		"globalThis.call = (op, args) => ({ok: true, run_elapsed_ms: stamps[Math.min(i++, stamps.length - 1)], call_ms: 0});\n"
	run := runGuest(t, "const seen = []; for (let k = 0; k < 6; k++) seen.push(Date.now()); return seen;", newDevice(nil),
		&guestOptions{startedMS: 1_000_000, prelude: fake})
	if got := run.value(t); !jsonEqual(t, got, []any{1_000_000, 1_000_040, 1_000_040, 1_000_050, 1_000_050, 1_000_080}) {
		t.Fatalf("seen %v", got)
	}
}

func TestGuestUsabilityClockNeverMovesBackwardsAcrossReAnchors(t *testing.T) {
	// readings between calls, the reading a device reply gives, and a change of scale in the middle (4 -> real time)
	var down atomic.Bool
	device := usabilityCaller(func(argv []string) jsonValue {
		time.Sleep(20 * time.Millisecond)
		verb, _ := verbOf(argv)
		if verb == "down" {
			down.Store(true)
		}
		reply := runjson.Object{"ok": true, "cmd": verb, "rows": []any{}, "state": "ready"}
		if !down.Load() {
			reply["time_scale"] = 4
		}
		return reply
	})
	run := runGuest(t, "const seen = [];\n"+
		"const read = () => { seen.push(Date.now()); };\n"+
		"for (let i = 0; i < 40; i++) {\n"+
		"    read(); read();\n"+
		"    if (i % 5 === 0) { d.look(); read(); }\n"+
		"    if (i === 20) { d.down(); read(); }\n"+
		"}\n"+
		"return seen", device, nil)
	seen := usabilityList(t, run.value(t))
	if len(seen) <= 80 {
		t.Fatalf("%d readings", len(seen))
	}
	usabilityNondecreasing(t, seen)
	if usabilityNumber(t, seen[len(seen)-1]) <= usabilityNumber(t, seen[0]) {
		t.Fatalf("the clock did not move: %v", seen)
	}
}

// usabilityNondecreasing fails unless the numbers are sorted.
func usabilityNondecreasing(t *testing.T, seen []any) {
	t.Helper()
	for i := 1; i < len(seen); i++ {
		if usabilityNumber(t, seen[i]) < usabilityNumber(t, seen[i-1]) {
			t.Fatalf("reading %d went back: %v", i, seen)
		}
	}
}

func TestGuestUsabilityDateNowMovesWithTheCalls(t *testing.T) {
	// the sandbox clock is frozen (the bridge reproduces it); Date.now() now follows the run's elapsed time
	slow := usabilityCaller(func(argv []string) jsonValue {
		time.Sleep(50 * time.Millisecond)
		verb, _ := verbOf(argv)
		return runjson.Object{"ok": true, "cmd": verb}
	})
	run := runGuest(t, "const t0 = Date.now(); const first = d.look(); d.look(); const spent = Date.now() - t0;"+
		" return {spent, per_call: first.call_ms, run: first.run_elapsed_ms, later: d.look().run_elapsed_ms}", slow, nil)
	got := usabilityObject(t, run.value(t))
	if usabilityNumber(t, got["spent"]) < 90 || usabilityNumber(t, got["per_call"]) < 45 || usabilityNumber(t, got["later"]) <= usabilityNumber(t, got["run"]) {
		t.Fatalf("got %v", got)
	}
}

func TestGuestUsabilityNewDateAndDateNowAgree(t *testing.T) {
	run := runGuest(t, "d.look(); return [(() => { const a = new Date().getTime(); const b = Date.now(); return a <= b && b - a < 100; })(),"+
		" new Date(0).toISOString(), typeof Date(), Date.parse('2020-01-01T00:00:00Z')]", newDevice(nil), nil)
	if got := run.value(t); !jsonEqual(t, got, []any{true, "1970-01-01T00:00:00.000Z", "string", 1577836800000}) {
		t.Fatalf("got %v", got)
	}
}

func TestGuestUsabilityRunElapsedNeverMovesBackwards(t *testing.T) {
	// tree and wait stamped an unrounded time, every other call a rounded one: 10.08 after 10.1 (review of #1487)
	device := newDevice(map[string]guestReply{"look": runjson.Object{"ok": true, "cmd": "look", "rows": []any{}},
		"wait-stable": runjson.Object{"ok": true, "cmd": "wait-stable"}})
	run := runGuest(t, "const seen = [];\n"+
		"for (let i = 0; i < 80; i++) {\n"+
		"    const reply = [() => d.look(), () => d.wait({still: true}), () => call('tree', {compact: false}), () => d.status()][i % 4]();\n"+
		"    seen.push(reply.run_elapsed_ms);\n"+
		"}\n"+
		"return seen", device, nil)
	seen := usabilityList(t, run.value(t))
	if len(seen) != 80 {
		t.Fatalf("%d readings", len(seen))
	}
	usabilityNondecreasing(t, seen)
	for _, v := range seen {
		text := string(runjson.Encode(v))
		if dot := strings.IndexByte(text, '.'); dot >= 0 && len(text)-dot-1 > 1 {
			t.Fatalf("%s is not rounded to 0.1: %v", text, seen)
		}
	}
}

func TestGuestUsabilityTimeIsAppTimeOnAScaledDevice(t *testing.T) {
	// SKILL.md: durations are app time. At --time-scale 8, 160 ms of host time is 20 ms of app time
	scaled := usabilityCaller(func(argv []string) jsonValue {
		time.Sleep(160 * time.Millisecond)
		verb, _ := verbOf(argv)
		return runjson.Object{"ok": true, "cmd": verb, "rows": []any{}, "time_scale": 8}
	})
	run := runGuest(t, "const t0 = Date.now(); const r = d.look(); d.look(); return {spent: Date.now() - t0, call: r.call_ms, scale: r.time_scale}", scaled, nil)
	got := usabilityObject(t, run.value(t))
	call, spent := usabilityNumber(t, got["call"]), usabilityNumber(t, got["spent"])
	if !jsonEqual(t, got["scale"], 8) || call < 10 || call > 60 || spent < 30 || spent > 120 {
		t.Fatalf("got %v", got)
	}
}

func TestGuestUsabilityScaleIsReadBeforeTheReplyIsProjected(t *testing.T) {
	// status, up, down, relaunch, rotate and appearance replies are projected: time_scale was gone before the broker looked
	scaled := usabilityCaller(func(argv []string) jsonValue {
		time.Sleep(160 * time.Millisecond)
		verb, _ := verbOf(argv)
		return runjson.Object{"ok": true, "cmd": verb, "state": "ready", "time_scale": 8}
	})
	run := runGuest(t, "const first = d.status(); return [first.call_ms, first.time_scale]", scaled, nil)
	got := usabilityList(t, run.value(t))
	if call := usabilityNumber(t, got[0]); !jsonEqual(t, got[1], 8) || call < 10 || call > 60 {
		t.Fatalf("got %v", got)
	}
}

func TestGuestUsabilityRestartIntoRealTimeResetsTheScale(t *testing.T) {
	// a run that takes a --time-scale 8 device down and up again unscaled kept dividing by 8
	var down atomic.Bool
	restarted := usabilityCaller(func(argv []string) jsonValue {
		time.Sleep(160 * time.Millisecond)
		verb, _ := verbOf(argv)
		if verb == "down" {
			down.Store(true)
		}
		reply := runjson.Object{"ok": true, "cmd": verb, "rows": []any{}, "state": "ready"}
		if !down.Load() {
			reply["time_scale"] = 8
		}
		return reply
	})
	run := runGuest(t, "const scaled = d.look().call_ms; d.down(); d.up('App'); const real = d.look().call_ms; return [scaled, real]", restarted, nil)
	got := usabilityList(t, run.value(t))
	if scaled, unscaled := usabilityNumber(t, got[0]), usabilityNumber(t, got[1]); scaled < 10 || scaled > 60 || unscaled < 120 {
		t.Fatalf("got %v", got)
	}
}

func TestGuestUsabilityTimeBeforeAScaleChangeKeepsTheOldScale(t *testing.T) {
	// 0.8 s of host time at --time-scale 8 is 100 ms of app time, whatever the next reply says
	b := guestBroker(t, newDevice(nil), &BrokerOptions{RunID: "r-gap"})
	b.mu.Lock()
	b.timeScale = 8
	b.stamped = time.Now().Add(-800 * time.Millisecond)
	b.mu.Unlock()
	reply := b.HandleValue(context.Background(), runjson.Object{"op": "device", "args": runjson.Object{"path": "down", "options": runjson.Object{}}})
	b.mu.Lock()
	scale := b.timeScale
	b.mu.Unlock()
	if elapsed := usabilityNumber(t, reply["run_elapsed_ms"]); scale != 1 || elapsed < 90 || elapsed > 300 {
		t.Fatalf("scale %d, reply %v", scale, reply)
	}
}

func TestGuestUsabilityClockReadingsArePaced(t *testing.T) {
	// a Date.now() loop is not a call, so nothing else bounds the broker's work for it
	b := guestBroker(t, newDevice(nil), &BrokerOptions{RunID: "r-pace"})
	started := time.Now()
	for range 400 {
		if reply := b.HandleValue(context.Background(), runjson.Object{"op": "clock", "args": runjson.Object{}}); reply["ok"] != true {
			t.Fatalf("clock %v", reply)
		}
	}
	if spent := time.Since(started); spent < time.Duration(float64(400*clockMinInterval)*0.9) {
		t.Fatalf("400 readings took %s", spent)
	}
	if calls := b.Outcome().Calls; calls != 0 {
		t.Fatalf("calls %d", calls)
	}
}

func TestGuestUsabilityClockLoopDoesNotHoldUpARealCall(t *testing.T) {
	b := guestBroker(t, newDevice(map[string]guestReply{"look": runjson.Object{"ok": true, "cmd": "look", "rows": []any{}}}), &BrokerOptions{RunID: "r-busy"})
	ctx := context.Background()
	var stop atomic.Bool
	var readings atomic.Int64
	var spinner sync.WaitGroup
	spinner.Go(func() {
		for !stop.Load() {
			b.HandleValue(ctx, runjson.Object{"op": "clock", "args": runjson.Object{}})
			readings.Add(1)
		}
	})
	time.Sleep(50 * time.Millisecond)
	var slowest time.Duration
	for range 20 {
		began := time.Now()
		if reply := b.HandleValue(ctx, runjson.Object{"op": "device", "args": runjson.Object{"path": "look", "options": runjson.Object{}}}); reply["ok"] != true {
			stop.Store(true)
			t.Fatalf("look %v", reply)
		}
		slowest = max(slowest, time.Since(began))
		time.Sleep(10 * time.Millisecond)
	}
	stop.Store(true)
	spinner.Wait()
	if slowest >= 200*time.Millisecond { // not queued behind the readings
		t.Fatalf("slowest look %s", slowest)
	}
	if n := readings.Load(); n <= 10 || n >= 20*1000 { // the spinner ran meanwhile, paced
		t.Fatalf("%d readings", n)
	}
}

func TestGuestUsabilityMalformedClockCallIsRefused(t *testing.T) {
	b := guestBroker(t, newDevice(nil), &BrokerOptions{RunID: "r-clk"})
	ctx := context.Background()
	if reply := b.HandleValue(ctx, runjson.Object{"op": "clock", "args": runjson.Object{"x": 1}}); reply["error"] != "usage" {
		t.Fatalf("clock with an argument: %v", reply)
	}
	if reply := b.HandleValue(ctx, runjson.Object{"op": "clock", "args": runjson.Object{}, "extra": 1}); reply["error"] != "usage" {
		t.Fatalf("clock with an extra key: %v", reply)
	}
	if first := b.Outcome().FirstFailed; first != nil {
		t.Fatalf("first failure %v", first)
	}
}

func TestGuestUsabilityClockStartsAtTheRunStart(t *testing.T) {
	before := time.Now().UnixMilli()
	run := runGuest(t, "d.look(); return Date.now()", newDevice(nil), nil)
	if now := usabilityNumber(t, run.value(t)); now < float64(before) || now > float64(time.Now().UnixMilli()+5) {
		t.Fatalf("Date.now() %v, run started at %d", now, before)
	}
}

func TestGuestUsabilityAssertCleanSaysWhatWasIncomplete(t *testing.T) {
	screen := uiTree("Home")
	screen["ax_skipped"], screen["ax_budget_hit"] = 3, true
	run := runGuest(t, "return fl.assert_clean()", newDevice(map[string]guestReply{"look": screen}), nil)
	got := usabilityObject(t, run.value(t))
	if got["ok"] != false {
		t.Fatalf("ok %v", got)
	}
	if !jsonEqual(t, got["incomplete"], []any{"3 accessibility node(s) were skipped", "the accessibility read hit its time budget"}) {
		t.Fatalf("incomplete %v", got["incomplete"])
	}
	if !jsonEqual(t, got["issues"], []any{"Observation incomplete: 3 accessibility node(s) were skipped; the accessibility read hit its time budget"}) {
		t.Fatalf("issues %v", got["issues"])
	}
}

func TestGuestUsabilityAssertCleanSkipsLogReadsOnceTheBudgetIsSpent(t *testing.T) {
	device := newDevice(map[string]guestReply{"look": func([]string) jsonValue {
		time.Sleep(200 * time.Millisecond)
		return uiTree("Home")
	}})
	run := runGuest(t, "return fl.assert_clean({check_logs: true, timeout: 0.1})", device, nil)
	got := usabilityObject(t, run.value(t))
	if !slices.Equal(device.asked(), []string{"look"}) {
		t.Fatalf("verbs %v", device.asked())
	}
	if !jsonEqual(t, got["incomplete"], []any{"the js log check was skipped: the 0.1 s budget was spent",
		"the native log check was skipped: the 0.1 s budget was spent"}) {
		t.Fatalf("incomplete %v", got["incomplete"])
	}
	if usabilityNumber(t, got["elapsed_ms"]) < 150 {
		t.Fatalf("elapsed %v", got["elapsed_ms"])
	}
}

func TestGuestUsabilityAssertCleanChecksTheBudgetBeforeTheSecondLogRead(t *testing.T) {
	// a slow first read must not buy a second one (review of #1487)
	device := newDevice(map[string]guestReply{"logs": func([]string) jsonValue {
		time.Sleep(150 * time.Millisecond)
		return runjson.Object{"ok": true, "cmd": "logs", "cursor": "1:2:3", "lines": []any{}, "truncated": false}
	}})
	run := runGuest(t, "return fl.assert_clean({check_logs: true, timeout: 0.1})", device, nil)
	got := usabilityObject(t, run.value(t))
	if !slices.Equal(device.asked(), []string{"look", "logs"}) {
		t.Fatalf("verbs %v", device.asked())
	}
	if !jsonEqual(t, got["incomplete"], []any{"the native log check was skipped: the 0.1 s budget was spent"}) {
		t.Fatalf("incomplete %v", got["incomplete"])
	}
}

func TestGuestUsabilityAssertCleanCleanScreen(t *testing.T) {
	run := runGuest(t, "return fl.assert_clean()", newDevice(nil), nil)
	if got := usabilityObject(t, run.value(t)); got["ok"] != true {
		t.Fatalf("got %v", got)
	}
}

func TestGuestUsabilityExpectSaysWhatWasUnmetAndTheScreen(t *testing.T) {
	device := newDevice(map[string]guestReply{"expect": runjson.Object{"ok": false, "cmd": "expect", "error": "expectation",
		"first_unmet": "visible 'Done'", "screen": runjson.Object{"labels": []any{"Home", "Go"}, "diff": nil}}})
	run := runGuest(t, `try { d.expect({visible: "Done"}) } catch (e) { return [e.code, e.message, e.first_unmet, e.screen.labels] }`, device, nil)
	got := usabilityList(t, run.value(t))
	message, _ := got[1].(string)
	if got[0] != "expectation" || message == "expect failed (expectation)" || !strings.Contains(message, "visible 'Done'") ||
		!strings.Contains(message, "Home | Go") || !jsonEqual(t, got[2:], []any{"visible 'Done'", []any{"Home", "Go"}}) {
		t.Fatalf("got %v", got)
	}
}

func TestGuestUsabilityTheVerbsOwnWordsSurvive(t *testing.T) {
	device := newDevice(map[string]guestReply{"frame": runjson.Object{"ok": false, "cmd": "frame", "error": "unsupported",
		"message": "frame freeze needs a CPU variant"}})
	run := runGuest(t, "try { d.frame.freeze() } catch (e) { return e.message }", device, nil)
	if got := strings.TrimSpace(run.out); got != "frame freeze needs a CPU variant" {
		t.Fatalf("out %q", got)
	}
}

func TestGuestUsabilityFrameFreezeUnsupportedSaysWhyAndWhatToDo(t *testing.T) {
	said := "this device started without frame stepping (no FRAMES/display.step: a launch from an older kit, or --variant noframestep)"
	next := "frostline up MyApp --variant framestep"
	device := newDevice(map[string]guestReply{"frame": runjson.Object{"ok": false, "cmd": "frame", "error": "unsupported", "message": said, "next": next}})
	run := runGuest(t, "try { d.frame.freeze() } catch (e) { return [e.code, e.next, e.reply.next, e.message] }", device, nil)
	got := usabilityList(t, run.value(t))
	message, _ := got[3].(string)
	if !jsonEqual(t, got[:3], []any{"unsupported", next, next}) || !strings.HasPrefix(message, said) {
		t.Fatalf("got %v", got)
	}
}

func TestGuestUsabilityUnknownURLSchemeSaysItIsNotRegistered(t *testing.T) {
	// the client's refusal was shown as 'd.device.openUrl refused its options'
	refused := runjson.Object{"ok": false, "cmd": "open-url", "error": "usage", "message": "The installed app does not register this URL scheme.",
		"url_schemes": []any{"demo", "toy"}}
	run := runGuest(t, `try { d.device.openUrl({url: "nosuch://x/y?token=secret"}) } catch (e) { return [e.name, e.code, e.message, e.url_schemes] }`,
		newDevice(map[string]guestReply{"device": refused}), nil)
	got := usabilityList(t, run.value(t))
	message, _ := got[2].(string)
	if !jsonEqual(t, []any{got[0], got[1], got[3]}, []any{"FrostlineError", "scheme-not-registered", []any{"demo", "toy"}}) {
		t.Fatalf("got %v", got)
	}
	if !strings.Contains(message, "'nosuch'") || !strings.Contains(message, "demo, toy") || strings.Contains(message, "token") {
		t.Fatalf("message %q", message)
	}
	if run.firstFailure() != nil {
		t.Fatalf("first failure %v", run.firstFailure())
	}
}

func TestGuestUsabilityLookWithoutImageChannelSaysWhy(t *testing.T) {
	run := runGuest(t, "const r = d.look({image: true}); return [r.image_attached, r.image_reason, typeof r.png_b64]",
		newDevice(map[string]guestReply{"look": runjson.Object{"ok": true, "cmd": "look", "rows": []any{}}}), nil)
	if got := run.value(t); !jsonEqual(t, got, []any{false, "no-image-channel", "undefined"}) {
		t.Fatalf("got %v", got)
	}
}

// usabilityLooks is every look argv of the device's calls.
func usabilityLooks(device *fakeDevice) [][]string {
	var looks [][]string
	for _, argv := range device.calls() {
		if verb, _ := verbOf(argv); verb == "look" {
			looks = append(looks, argv)
		}
	}
	return looks
}

func TestGuestUsabilityZoomRectAndStringReachLookAsOneRegion(t *testing.T) {
	// d.look({zoom: {x,y,w,h}}) and zoom: "0,180,402,280" both pass as --zoom=x,y,w,h
	device := newDevice(map[string]guestReply{"look": runjson.Object{"ok": true, "cmd": "look", "labels": []any{}}})
	runGuest(t, `d.look({zoom: {x: 0, y: 180, w: 402, h: 280}}); d.look({zoom: "0,180,402,280"}); return 1`, device, nil).value(t)
	var zooms [][]string
	for _, argv := range usabilityLooks(device) {
		var zoom []string
		for _, a := range argv {
			if strings.HasPrefix(a, "--zoom") {
				zoom = append(zoom, a)
			}
		}
		zooms = append(zooms, zoom)
	}
	if want := [][]string{{"--zoom=0,180,402,280"}, {"--zoom=0,180,402,280"}}; !jsonEqual(t, zooms, want) {
		t.Fatalf("zooms %q", zooms)
	}
}

func TestGuestUsabilityRawAsksLookForEveryNamedNode(t *testing.T) {
	// a default look leaves out covered views, keyboard keys, id-only text and repeats; raw: true is the opt-in
	device := newDevice(map[string]guestReply{"look": runjson.Object{"ok": true, "cmd": "look", "labels": []any{}}})
	runGuest(t, "d.look(); d.look({raw: true, labels: 80}); return 1", device, nil).value(t)
	looks := usabilityLooks(device)
	if len(looks) != 2 || slices.Contains(looks[0], "--raw") || !slices.Contains(looks[1], "--raw") {
		t.Fatalf("looks %q", looks)
	}
}

func TestGuestUsabilityZoomWithoutAChannelSaysWhy(t *testing.T) {
	run := runGuest(t, "const r = d.look({zoom: {x: 0, y: 0, w: 10, h: 10}}); return [r.image_attached, r.image_reason]",
		newDevice(map[string]guestReply{"look": runjson.Object{"ok": true, "cmd": "look", "rows": []any{}}}), nil)
	if got := run.value(t); !jsonEqual(t, got, []any{false, "no-image-channel"}) {
		t.Fatalf("got %v", got)
	}
}

func TestGuestUsabilityWithAChannelTheImageIsAttached(t *testing.T) {
	raw, err := hex.DecodeString("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d49444154789c6360f8cfc0f01f0005000201a5f645400000000049454e44ae426082")
	if err != nil {
		t.Fatal(err)
	}
	device := newDevice(map[string]guestReply{"look": runjson.Object{"ok": true, "cmd": "look", "rows": []any{}, "png_b64": base64.StdEncoding.EncodeToString(raw)}})
	run := runGuest(t, "const r = d.look({image: true}); return [r.image_attached, r.image_reason ?? null]", device,
		&guestOptions{opts: &BrokerOptions{CaptureImages: true}})
	if got := usabilityList(t, run.value(t)); got[0] != true {
		t.Fatalf("got %v", got)
	}
	if images := run.broker.Outcome().Images; len(images) != 1 {
		t.Fatalf("%d images attached", len(images))
	}
}

// The run's result, as run_script built it in the contained worker (InTheWorker): here from node through finish.

func TestGuestUsabilityResultLoopThatNeverCallsFinishes(t *testing.T) {
	started := time.Now()
	run := runGuest(t, "const t0 = Date.now(); let n = 0; while (Date.now() - t0 < 200 && n++ < 5e6) {} return Date.now() - t0", newDevice(nil), nil)
	result := run.result(t, nil)
	if result["ok"] != true {
		t.Fatalf("result %v", result)
	}
	waited, err := strconv.Atoi(strings.TrimSpace(result["stdout"].(string))) //nolint:forcetypeassert // the result's stdout is text
	if err != nil || waited < 200 || waited >= 600 {
		t.Fatalf("stdout %q", result["stdout"])
	}
	if time.Since(started) > 15*time.Second || !jsonEqual(t, result["calls"], 0) {
		t.Fatalf("result %v", result)
	}
}

func TestGuestUsabilityResultClockFollowsTheCalls(t *testing.T) {
	slow := usabilityCaller(func(argv []string) jsonValue {
		time.Sleep(150 * time.Millisecond)
		verb, _ := verbOf(argv)
		return runjson.Object{"ok": true, "cmd": verb, "rows": []any{}}
	})
	result := runGuest(t, "const t0 = Date.now(); d.look(); d.look(); return Date.now() - t0", slow, nil).result(t, nil)
	spent, err := strconv.Atoi(strings.TrimSpace(fmt.Sprint(result["stdout"])))
	if result["ok"] != true || err != nil || spent < 280 {
		t.Fatalf("result %v", result)
	}
}

func TestGuestUsabilityResultCaughtMissGoesOnUncaughtFailsWithEvidence(t *testing.T) {
	screen := runjson.Object{"ok": true, "cmd": "look", "rows": []any{runjson.Object{"label": "Home"}}}
	caught := runGuest(t, `try { d.tap("x") } catch (e) {} d.look(); return "went on"`,
		newDevice(map[string]guestReply{"tap-label": missReply(), "look": screen}), nil).result(t, nil)
	if caught["ok"] != true || strings.TrimSpace(fmt.Sprint(caught["stdout"])) != "went on" {
		t.Fatalf("caught %v", caught)
	}
	failed := runGuest(t, `d.tap("Definitely Not Here 123")`, newDevice(map[string]guestReply{"tap-label": missReply(), "look": screen}), nil).result(t, nil)
	call, _ := failed["failed_call"].(map[string]any)
	if failed["ok"] != false || failed["error"] != "not-found" || call["verb"] != "tap" || !jsonEqual(t, failed["screen"], runjson.Object{"labels": []any{"Home"}}) {
		t.Fatalf("failed %v", failed)
	}
	device := newDevice(map[string]guestReply{"tap-label": runjson.Object{"ok": false, "error": "timeout", "message": "lost"}})
	stopped := runGuest(t, `try { d.tap("x") } catch (e) {} d.look()`, device, nil).result(t, nil)
	if stopped["ok"] != false || stopped["error"] != "timeout" {
		t.Fatalf("stopped %v", stopped)
	}
	if !slices.Equal(device.asked(), []string{"tap-label", "look"}) { // the script's own look was refused; one diagnostic lookup ran
		t.Fatalf("verbs %v", device.asked())
	}
}

func TestGuestUsabilityResultExamplesRun(t *testing.T) {
	result := runGuest(t, usabilityExample(t, "try-then-branch.js"), newDevice(map[string]guestReply{"tap-label": missReply()}), nil).result(t, nil)
	if result["ok"] != true || strings.TrimSpace(fmt.Sprint(result["stdout"])) != "not on this screen" {
		t.Fatalf("result %v", result)
	}
}

func TestGuestUsabilityExampleTimeAScreenRead(t *testing.T) {
	slow := usabilityCaller(func(argv []string) jsonValue {
		time.Sleep(30 * time.Millisecond)
		verb, _ := verbOf(argv)
		return runjson.Object{"ok": true, "cmd": verb, "rows": []any{}}
	})
	got := usabilityObject(t, runGuest(t, usabilityExample(t, "time-a-call.js"), slow, nil).value(t))
	if usabilityNumber(t, got["ms"]) < 25 {
		t.Fatalf("got %v", got)
	}
}
