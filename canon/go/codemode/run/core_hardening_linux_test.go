//go:build linux

package run

import (
	"bytes"
	"context"
	"encoding/binary"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"math/rand"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"
	"unicode/utf8"

	"frostline/codemode/runjson"
)

// test_run_broker_hardening: broker teardown, budgets, framing and scope requirements.

// hdDevice is a fake front: it keeps every inner call; recordings start and stop like the real verbs.
type hdDevice struct {
	reply func(argv []string) jsonValue
	calls [][]string
	mu    sync.Mutex
}

func (d *hdDevice) Call(_ context.Context, argv []string, _ CallOptions) jsonValue {
	d.mu.Lock()
	d.calls = append(d.calls, slices.Clone(argv))
	n := len(d.calls)
	d.mu.Unlock()
	if d.reply != nil {
		return d.reply(argv)
	}
	switch {
	case slices.Contains(argv, "record") && slices.Contains(argv, "--background"):
		return runjson.Object{"ok": true, "out": fmt.Sprintf("/take/%d", n)}
	case slices.Contains(argv, "record") && slices.Contains(argv, "--stop"):
		return runjson.Object{"ok": true, "summary": "stopped"}
	}
	return runjson.Object{"ok": true, "rows": []any{}}
}

func (d *hdDevice) made() [][]string {
	d.mu.Lock()
	defer d.mu.Unlock()
	return slices.Clone(d.calls)
}

func hdBroker(t *testing.T, caller Caller, given BrokerOptions) *Broker { //nolint:gocritic // a test's options, by value for its literals
	t.Helper()
	opts := given
	opts.Caller = caller
	if opts.RunID == "" {
		opts.RunID = "r-t"
	}
	b, err := NewBroker(&opts)
	if err != nil {
		t.Fatalf("NewBroker: %v", err)
	}
	return b
}

func hdHandle(t *testing.T, b *Broker, envelope string) runjson.Object {
	t.Helper()
	reply, _ := b.Handle(context.Background(), json.RawMessage(envelope))
	got, ok := reply.(runjson.Object)
	if !ok {
		t.Fatalf("%s: reply %T %v, want an object", envelope, reply, reply)
	}
	return got
}

func TestHardBrokerHasNoHostServices(t *testing.T) {
	cli := &hdDevice{}
	for _, action := range []string{"up", "down", "restart", "status", "logs"} {
		b := hdBroker(t, cli, BrokerOptions{Device: "d1"})
		res := hdHandle(t, b, `{"op": "svc", "args": {"action": "`+action+`", "name": "web"}}`)
		if res["ok"] != false || res["error"] != "usage" {
			t.Errorf("svc %s: %v", action, res)
		}
	}
	if made := cli.made(); len(made) != 0 {
		t.Fatalf("a host service call reached the front: %q", made)
	}
}

func TestHardAMemberRunsOneScriptMoreThanTheSlots(t *testing.T) {
	state := t.TempDir()
	six := func() int { return 6 } // the default of a team member's slots
	for k := range 7 {
		locks, busy := Acquire(context.Background(), &Admission{State: state, Device: fmt.Sprintf("dev-%d", k), RunID: fmt.Sprintf("r-%d", k), DevicesUp: six})
		if locks == nil {
			t.Fatalf("run %d refused: %+v", k, busy)
		}
		t.Cleanup(locks.Release)
	}
	locks, busy := Acquire(context.Background(), &Admission{State: state, Device: "dev-extra", RunID: "r-x", DevicesUp: six})
	if locks != nil || busy == nil || busy.Holder != nil || busy.Ceiling != 7 {
		t.Fatalf("an eighth run: %v %+v", locks, busy)
	}
	res := BusyResult("dev-extra", busy, "")
	if message := runjson.Text(res["message"]); !strings.Contains(message, "run limit: 7 concurrent runs") {
		t.Fatalf("message %q", message)
	}
	if got, want := string(runjson.Encode(res["limit"])), `{"name":"runs","scope":"account","used":7,"value":7}`; got != want {
		t.Fatalf("limit %s, want %s", got, want)
	}
	if !has(res, "raise") {
		t.Fatalf("no raise: %v", res)
	}
}

// REVIEW-2006 G3: the busy reply of a device another agent session's run holds gives no run id.
func TestHardABusyDeviceNamesOnlyItsOwnSessionsRun(t *testing.T) {
	state := t.TempDir()
	admit := func(runID, session string) (*Locks, *Busy) {
		return Acquire(context.Background(), &Admission{State: state, Device: "dev-held", RunID: runID, Session: session, DevicesUp: func() int { return 50 }})
	}
	locks, busy := admit("r-theirs", "sessb")
	if locks == nil {
		t.Fatalf("refused: %+v", busy)
	}
	t.Cleanup(locks.Release)
	again, busy := admit("r-mine", "sessa")
	if again != nil {
		t.Fatal("a held device was taken")
	}
	res := BusyResult("dev-held", busy, "sessa")
	if text := string(runjson.Encode(res)); strings.Contains(text, "r-theirs") || !strings.Contains(runjson.Text(res["message"]), "another agent session runs a script here") {
		t.Fatalf("another session's busy reply: %s", text)
	}
	_, busy = admit("r-2", "sessb")
	if res = BusyResult("dev-held", busy, "sessb"); !strings.Contains(runjson.Text(res["message"]), "r-theirs") {
		t.Fatalf("the holder's own session's busy reply: %v", res)
	}
}

// run_capped's size and time cuts are the Exec caller's: a reply past MaxCallReplyBytes and a call past the run's deadline.
func TestHardExecCutsAReplyBySizeAndByTime(t *testing.T) {
	front := func(write func(ctx context.Context, w io.Writer) int) *Exec {
		e := &Exec{Front: func(ctx context.Context, _, _ []string, _ []byte, w io.Writer) int { return write(ctx, w) }, Timeout: 1}
		e.Start(time.Now().Add(time.Second), "r-t")
		return e
	}
	big := front(func(_ context.Context, w io.Writer) int {
		_, _ = w.Write(bytes.Repeat([]byte("x"), MaxCallReplyBytes+1))
		return 0
	})
	if res, _ := big.Call(context.Background(), []string{"--json", "look"}, CallOptions{}).(map[string]any); res["error"] != "budget" {
		t.Fatalf("an oversized reply: %v", res)
	}
	small := front(func(_ context.Context, w io.Writer) int {
		_, _ = io.WriteString(w, `{"ok": true}`)
		return 0
	})
	if res, _ := small.Call(context.Background(), []string{"--json", "look"}, CallOptions{}).(runjson.Object); res["ok"] != true {
		t.Fatalf("a small reply: %v", res)
	}
	t0 := time.Now()
	slow := front(func(ctx context.Context, _ io.Writer) int {
		select {
		case <-ctx.Done():
		case <-time.After(60 * time.Second):
		}
		return 1
	})
	res, _ := slow.Call(context.Background(), []string{"--json", "look"}, CallOptions{}).(map[string]any)
	if res["error"] != "timeout" || time.Since(t0) > 8*time.Second {
		t.Fatalf("a call past the run's deadline: %v after %s", res, time.Since(t0))
	}
}

func TestHardAReplyPastTheCallBudgetIsAFailedCallNotAForward(t *testing.T) {
	pad := strings.Repeat("x", 1000)
	rows := make([]any, maxReply/1000+10)
	for i := range rows {
		rows[i] = pad
	}
	b := hdBroker(t, &hdDevice{reply: func([]string) jsonValue { return runjson.Object{"ok": true, "rows": rows, "pad": "y"} }}, BrokerOptions{})
	res := hdHandle(t, b, `{"op": "rows"}`)
	if res["ok"] != false || res["error"] != "budget" {
		t.Fatalf("an oversized reply: %v", res)
	}
	if b.Outcome().FirstFailed == nil {
		t.Fatal("an oversized reply did not end the run")
	}
}

func TestHardNoInnerCallStartsAfterTheRunDeadline(t *testing.T) {
	cli := &hdDevice{}
	b := hdBroker(t, cli, BrokerOptions{Deadline: time.Now().Add(-time.Second)})
	if res := hdHandle(t, b, `{"op": "rows"}`); res["error"] != "timeout" {
		t.Fatalf("a call after the deadline: %v", res)
	}
	if made := cli.made(); len(made) != 0 {
		t.Fatalf("an inner call started after the deadline: %q", made)
	}
}

func TestHardTheFailureLookupIsChargedToTheCallBudget(t *testing.T) {
	failing := &hdDevice{reply: func(argv []string) jsonValue {
		if slices.Contains(argv, "tap") {
			return runjson.Object{"ok": false, "cmd": "tap", "error": "device-failed", "message": "gone"}
		}
		return runjson.Object{"ok": true, "rows": []any{}}
	}}
	b := hdBroker(t, failing, BrokerOptions{MaxCalls: 10})
	hdHandle(t, b, `{"op": "tap", "args": {"label": "x"}}`)
	if b.calls != 2 || b.Outcome().Calls != 1 { // the call and the look it triggered; the script made one
		t.Fatalf("charged %d, told %d, want 2 and 1: %q", b.calls, b.Outcome().Calls, failing.made())
	}
}

func TestHardEveryEnvelopeIsChargedValidOrNot(t *testing.T) {
	cli := &hdDevice{}
	for _, bad := range []string{`[]`, `"str"`, `7`, `null`, `{"op": "rows", "extra": 1}`, `{"args": {}}`, `{"op": 7}`, `not json`} {
		b := hdBroker(t, cli, BrokerOptions{MaxCalls: 5})
		if res := hdHandle(t, b, bad); res["ok"] != false {
			t.Errorf("%s answered %v", bad, res)
		}
		if outcome := b.Outcome(); outcome.Calls != 1 || len(outcome.Trace) != 1 {
			t.Errorf("%s: %d calls, %d trace rows; want one of each", bad, outcome.Calls, len(outcome.Trace))
		}
	}
	if made := cli.made(); len(made) != 0 {
		t.Fatalf("a bad envelope reached the front: %q", made)
	}
	// and a guest that keeps sending after its run failed is cut off, never answered forever
	b := hdBroker(t, cli, BrokerOptions{MaxCalls: 1 << 30})
	hangup := false
	for range maxAfterFailure + 5 {
		_, hangup = b.Handle(context.Background(), json.RawMessage(`[]`))
	}
	if !hangup || b.Outcome().Calls != 1 {
		t.Fatalf("hangup %v after %d calls", hangup, b.Outcome().Calls)
	}
}

// Placeholders the fuzz writes as strings and swaps for JSON text the encoder cannot write: lone surrogates and NaN.
var hdRaw = map[string]string{"@@hi@@": `"\ud800"`, "@@lo@@": `"a\udfffb"`, "@@nan@@": `NaN`, "@@inf@@": `Infinity`} //nolint:gochecknoglobals // test table

func hdJunk(rng *rand.Rand, depth int) any {
	pick := func(xs ...any) any { return xs[rng.Intn(len(xs))] }
	switch kind := rng.Intn(14); {
	case kind == 0:
		return pick(json.Number("1"+strings.Repeat("0", 400)), json.Number("-1"+strings.Repeat("0", 400)), json.Number("1e308"),
			json.Number("18446744073709551616"), json.Number("-1"), json.Number("0"), json.Number("1"), json.Number("2147483648"))
	case kind == 1:
		return pick("@@nan@@", "@@inf@@", json.Number("1e308"), json.Number("-0.0"), json.Number("0.5"), json.Number("1e-320"), json.Number("1e400"))
	case kind == 2:
		return pick("@@hi@@", "@@lo@@", "x\x00y", "\x1b[2J", strings.Repeat("é", 300), "", " ", "-x", "../../etc", " ", strings.Repeat("a", 70000))
	case kind == 3:
		return pick(true, false, nil)
	case kind == 4 && depth < 4:
		list := []any{}
		for range rng.Intn(4) {
			list = append(list, hdJunk(rng, depth+1))
		}
		return list
	case kind == 5 && depth < 4:
		m := map[string]any{}
		keys := []string{"x", "y", "label", "text", "ref", "name", "only", "seconds", "dir", "env", "ms", "hold", "action", "query", "tail"}
		for range rng.Intn(4) {
			m[keys[rng.Intn(len(keys))]] = hdJunk(rng, depth+1)
		}
		return m
	}
	words := []string{"tap", "type", "swipe", "key", "rows", "tree", "look", "locate", "recipe", "svc", "take", "wait", "back", "@e1~s1",
		"all", "buttons", "start", "stop", "status", "logs", "a b", "Ω", "7"}
	return words[rng.Intn(len(words))]
}

func hdEnvelope(rng *rand.Rand) any {
	ops := []any{"tap", "type", "swipe", "key", "back", "wait", "rows", "tree", "look", "locate", "recipe", "svc", "take", "exec", "add",
		json.Number("7"), nil, []any{}, ""}
	if rng.Float64() < 0.15 {
		return hdJunk(rng, 0) // not an envelope at all
	}
	env := map[string]any{"op": ops[rng.Intn(len(ops))]}
	keys := strings.Fields("x y x1 y1 x2 y2 ms label text ref name only seconds hold count timeout wait index hold_ms action dir env " +
		"query tail target submit via labels image diff all compact video still gone contains replace")
	if rng.Float64() < 0.9 {
		args := map[string]any{}
		for range rng.Intn(5) {
			args[keys[rng.Intn(len(keys))]] = hdJunk(rng, 0)
		}
		env["args"] = args
	}
	if rng.Float64() < 0.1 {
		extra := []string{"x", "status", "ok", "next"}
		env[extra[rng.Intn(len(extra))]] = hdJunk(rng, 0)
	}
	return env
}

// hdText is the envelope as the guest's JSON text, the placeholders swapped for what only a JavaScript encoder writes.
func hdText(v any) []byte {
	text := runjson.Encode(v)
	for placeholder, raw := range hdRaw {
		text = bytes.ReplaceAll(text, []byte(`"`+placeholder+`"`), []byte(raw))
	}
	return text
}

func TestHardFuzzedEnvelopesNeverPanicAndNeverReachTheFrontMalformed(t *testing.T) {
	rng := rand.New(rand.NewSource(20261121)) // #nosec G404 -- a reproducible fuzz
	cli := &hdDevice{}
	outcomes := map[string]bool{}
	for range 4000 {
		b := hdBroker(t, cli, BrokerOptions{Device: "d1"})
		text := hdText(hdEnvelope(rng))
		reply, _ := b.Handle(context.Background(), text)
		res, ok := reply.(runjson.Object)
		if !ok || !has(res, "ok") {
			t.Fatalf("%s answered %v", text, reply)
		}
		if b.Outcome().Calls < 1 {
			t.Fatalf("%s was not charged", text)
		}
		if res["ok"] == true {
			outcomes["ok"] = true
		} else {
			outcomes[runjson.Text(res["error"])] = true
		}
	}
	if !outcomes["usage"] || !outcomes["ok"] {
		t.Fatalf("outcomes %v, want usage and ok among them", outcomes)
	}
	for _, argv := range cli.made() { // whatever got through is plain, encodable text without NUL
		for _, word := range argv {
			if !utf8.ValidString(word) || strings.ContainsRune(word, 0) {
				t.Fatalf("argv %q reached the front", argv)
			}
		}
	}
}

func TestHardNumericAndUnicodeConversionErrorsAreUsageNotCrashes(t *testing.T) {
	huge := "1" + strings.Repeat("0", 400)
	cli := &hdDevice{}
	for _, envelope := range []string{
		`{"op": "tap", "args": {"x": ` + huge + `, "y": 1}}`,
		`{"op": "swipe", "args": {"x1": 0, "y1": 0, "x2": -` + huge + `, "y2": 1}}`,
		`{"op": "tap", "args": {"x": NaN, "y": 1}}`,
		`{"op": "locate", "args": {"query": "q\ud83d"}}`,
		`{"op": "take", "args": {"action": "start", "seconds": ` + huge + `}}`,
		`{"op": "wait", "args": {"label": "x", "timeout": Infinity}}`,
		`{"op": "wait", "args": {"label": "x", "timeout": 1e400}}`,
		`{"op": "key", "args": {"name": "a", "count": ` + huge + `}}`,
	} {
		b := hdBroker(t, cli, BrokerOptions{})
		if res := hdHandle(t, b, envelope); res["ok"] != false || res["error"] != "usage" {
			t.Errorf("%s: %v", envelope, res)
		}
	}
	if made := cli.made(); len(made) != 0 {
		t.Fatalf("a refused value reached the front: %q", made)
	}
	// A lone surrogate is no conversion error here: the decoder reads it as U+FFFD, so the call carries valid text.
	for _, envelope := range []string{`{"op": "tap", "args": {"label": "a\ud800b"}}`, `{"op": "type", "args": {"text": "\udfff"}}`} {
		hdHandle(t, hdBroker(t, cli, BrokerOptions{}), envelope)
	}
	for _, argv := range cli.made() {
		for _, word := range argv {
			if !utf8.ValidString(word) {
				t.Fatalf("argv %q is not valid text", argv)
			}
		}
	}
}

// hdFrame is what readFrame makes of a stream, as the pump sees it: a body, a clean end, or a broken stream.
func hdFrame(stream []byte) ([]byte, error) {
	return readFrame(bytes.NewReader(stream), maxRequest)
}

func TestHardFramesOfRandomBytesAreAValidationErrorOrACleanClose(t *testing.T) {
	rng := rand.New(rand.NewSource(99)) // #nosec G404 -- a reproducible fuzz
	frame := func(body []byte) []byte {
		return append(binary.BigEndian.AppendUint32(nil, uint32(len(body))), body...) // #nosec G115 -- small
	}
	for k := range 300 {
		var body []byte
		switch k % 6 {
		case 0:
			body = make([]byte, 1+rng.Intn(199))
			_, _ = rng.Read(body)
		case 1:
			body = []byte(`{"op": "rows", "args": ` + strings.Repeat("[", 1000+rng.Intn(4000)) + "}")
		case 2:
			body = []byte(`{"op":"tap","args":{"x":` + strings.Repeat("9", 6000) + "}}")
		case 3:
			body = []byte(`{"op":"type","args":{"text":"\ud800"}}`)
		case 4:
			body = []byte("\xff\xfe{\"op\"}")
		default:
			body = []byte(`{"op":"rows","args":{}}`)
		}
		got, err := hdFrame(frame(body))
		if err != nil {
			t.Fatalf("a whole frame: %v", err)
		}
		if !json.Valid(got) {
			continue // the pump's protocol failure
		}
		b := hdBroker(t, &hdDevice{}, BrokerOptions{Device: "d1"})
		if reply, _ := b.Handle(context.Background(), got); reply == nil {
			t.Fatalf("frame %q answered nothing", got)
		}
	}
	if _, err := hdFrame(binary.BigEndian.AppendUint32(nil, maxRequest+1)); err == nil || !strings.Contains(err.Error(), "exceeds byte limit") {
		t.Fatalf("an oversized frame: %v", err)
	}
	// a truncated header or body is a broken stream, not a close (goru review finding 6)
	for _, partial := range [][]byte{{0, 0}, []byte("\x00\x00\x00\x10{\"op\""), {0, 0, 0, 0x10}} {
		if _, err := hdFrame(partial); !errors.Is(err, io.ErrUnexpectedEOF) {
			t.Errorf("stream %q: %v, want a broken stream", partial, err)
		}
	}
	if _, err := hdFrame(nil); !errors.Is(err, io.EOF) { // a close at a frame boundary is the clean end
		t.Fatalf("a clean close: %v", err)
	}
}

func TestHardTerminalControlCharactersAreEscapedForDisplay(t *testing.T) {
	shown := FormatHuman(runjson.Object{
		"ok": false, "stdout": "a\x1b]0;owned\x07b\x1b[2J\n", "error": "script-error", "message": "x\u009b31m",
		"trace": []any{map[string]any{"verb": "tap", "target": "\x1b[31m", "ms": json.Number("1.0"), "ok": true}},
	})
	for _, ch := range []string{"\x1b", "\x07", "\u009b"} {
		if strings.Contains(shown, ch) {
			t.Fatalf("%q shown raw: %q", ch, shown)
		}
	}
	if !strings.Contains(shown, `\x1b`) || !strings.Contains(shown, "\n") {
		t.Fatalf("shown %q", shown)
	}
}

// A user manager that does not take the limits refuses the run: a scope without them, or a launcher that failed.
func TestHardAScopeThatDoesNotTakeTheLimitsRefuses(t *testing.T) {
	folder := t.TempDir()
	for name, value := range map[string]string{"memory.max": "max", "memory.swap.max": "max", "pids.max": "max", "cpu.max": "max 100000", "cgroup.procs": "42"} {
		if err := os.WriteFile(filepath.Join(folder, name), []byte(value+"\n"), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	if err := checkScope(folder, 42); err == nil || !strings.Contains(err.Error(), "did not enforce") {
		t.Fatalf("a scope without its limits: %v", err)
	}
	exited := make(chan struct{})
	close(exited)
	broken := &Worker{exited: exited, stderr: &capped{limit: launchOutput}}
	_, _ = broken.stderr.Write([]byte("Failed to connect to bus: No medium found\n"))
	err := broken.Contained(context.Background())
	if err == nil || !errors.Is(err, ErrUnavailable) || !strings.Contains(err.Error(), "Failed to connect to bus") {
		t.Fatalf("a launcher that failed: %v", err)
	}
}

// MEASURED: a real scope takes the limits. A stand-in worker (a pinned shell script) is started by the real launcher.
func TestHardARealScopeEnforcesTheLimits(t *testing.T) {
	probe := exec.CommandContext(context.Background(), systemdRun, "--user", "--scope", "--quiet", "--collect", "/bin/true") // #nosec G204 -- fixed tools
	probe.Env = userBus()
	if probe.Run() != nil {
		t.Skip("needs a systemd user manager")
	}
	goru := filepath.Join(t.TempDir(), "frostline-goru")
	hdWritePinned(t, goru, []byte("#!/bin/sh\nexec /bin/sleep 30\n"))
	w, err := Start(goru, "")
	if err != nil {
		t.Fatalf("Start: %v", err)
	}
	defer w.Kill()
	if err = w.Contained(context.Background()); err != nil {
		t.Fatalf("Contained: %v", err)
	}
	folder := scopeFolder(os.Getuid(), w.unit)
	for name, want := range map[string]string{"memory.max": fmt.Sprint(1 << 30), "memory.swap.max": "0", "pids.max": "64", "cpu.max": "100000 100000"} {
		got, err := os.ReadFile(filepath.Join(folder, name)) // #nosec G304 -- the test's own scope
		if err != nil || strings.TrimSpace(string(got)) != want {
			t.Errorf("%s = %q (%v), want %q", name, got, err, want)
		}
	}
}
