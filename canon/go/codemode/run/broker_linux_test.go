//go:build linux

package run

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"slices"
	"strings"
	"sync"
	"testing"

	"frostline/codemode/runjson"
	"frostline/codemode/runpolicy"
)

// translateOracle is frostline_run.Broker._translate's answer for each case (python3 over a Broker with no device): the argv,
// trace target and reply kind, or the error's class and text.
const translateOracle = `{"op": "tap", "args": "{\"x\": 10, \"y\": 20.5}", "argv": ["tap", "10.0", "20.5"], "target": "10,20.5", "kind": "action"}
{"op": "tap", "args": "{\"x\": 10, \"y\": 20, \"hold_ms\": 300}", "argv": ["tap", "10.0", "20.0", "--hold-ms", "300"], "target": "10,20", "kind": "action"}
{"op": "tap", "args": "{\"ref\": \"@e3\"}", "argv": ["tap", "@e3"], "target": "@e3", "kind": "action"}
{"op": "tap", "args": "{\"ref\": \"e12~s7\"}", "argv": ["tap", "@e12~s7"], "target": "e12~s7", "kind": "action"}
{"op": "tap", "args": "{\"label\": \"Sign in\", \"contains\": true, \"index\": 2, \"wait\": 1.5, \"scroll\": 3}", "argv": ["tap", "--contains", "--index", "2", "--wait", "1.5", "--scroll", "3", "--", "Sign in"], "target": "Sign in", "kind": "action"}
{"op": "tap", "args": "{\"label\": \"OK\", \"wait\": 2}", "argv": ["tap", "--wait", "2.0", "--", "OK"], "target": "OK", "kind": "action"}
{"op": "tap", "args": "{\"label\": \"Volume\", \"set\": \"80%\"}", "argv": ["tap", "--text=Volume", "--set=80%"], "target": "Volume", "kind": "action"}
{"op": "tap", "args": "{\"label\": \"8\", \"set\": [\"-\", \"-13\"]}", "argv": ["tap", "--text=8", "--set=-", "--set=-13"], "target": "8", "kind": "action"}
{"op": "tap", "args": "{\"label\": \"Volume\", \"set\": [5]}", "error": "Refused", "message": "set must be a string"}
{"op": "tap", "args": "{\"text\": \"Hello\", \"index\": 0}", "argv": ["tap", "--text=Hello", "--index", "0"], "target": "", "kind": "action"}
{"op": "tap", "args": "{\"label\": \"x\", \"bogus\": 1}", "error": "TypedArgsError", "message": "d.tap does not take bogus. Accepted: d.tap(target: TapTarget, options?: { count?: number; holdMs?: number; contains?: boolean; index?: number; wait?: number; scroll?: number; set?: string | string[]; settle?: boolean; frames?: number; expect?: Conditions; strict?: boolean }): FrostlineAction"}
{"op": "tap", "args": "{\"x\": 5000, \"y\": 1}", "error": "ValueError", "message": "x must be <= 4000"}
{"op": "tap", "args": "{}", "error": "ValueError", "message": "tap needs (x, y), ref, or label"}
{"op": "type", "args": "{\"text\": \"hi\"}", "argv": ["type", "--", "hi"], "target": "<focused>", "kind": "action"}
{"op": "type", "args": "{\"text\": \"secret\", \"into\": \"Password\", \"submit\": \"return\", \"clear\": true, \"via\": \"hid\"}", "argv": ["type", "--into=Password", "--submit=return", "--clear", "--via", "hid", "--", "secret"], "target": "Password", "kind": "action"}
{"op": "type", "args": "{\"text\": \"x\", \"via\": \"paste\"}", "error": "ValueError", "message": "via must be hid or text"}
{"op": "swipe", "args": "{\"x1\": 100, \"y1\": 600, \"x2\": 100, \"y2\": 200}", "argv": ["swipe", "100.0", "600.0", "100.0", "200.0", "300"], "target": "100,600->100,200", "kind": "action"}
{"op": "swipe", "args": "{\"x1\": 1.5, \"y1\": 2, \"x2\": 3, \"y2\": 4, \"ms\": 500, \"curve\": \"ease\", \"fingers\": 2, \"hold_ms\": 100}", "argv": ["swipe", "1.5", "2.0", "3.0", "4.0", "500", "--curve", "ease", "--fingers", "2", "--hold-ms", "100"], "target": "1.5,2->3,4", "kind": "action"}
{"op": "swipe", "args": "{\"x1\": 1, \"y1\": 2, \"x2\": 3, \"y2\": 4, \"ms\": 5}", "error": "ValueError", "message": "ms must be >= 16"}
{"op": "look", "args": "{}", "argv": ["look"], "target": "look", "kind": "look"}
{"op": "look", "args": "{\"only\": \"buttons\", \"raw\": true}", "argv": ["look", "--only", "buttons", "--raw"], "target": "buttons", "kind": "look"}
{"op": "look", "args": "{\"zoom\": {\"x\": 0, \"y\": 10.5, \"w\": 100, \"h\": 50}}", "argv": ["look", "--zoom=0,10.5,100,50"], "target": "look", "kind": "look"}
{"op": "look", "args": "{\"labels\": 5, \"now\": true}", "argv": ["look", "--labels", "5", "--now"], "target": "look", "kind": "look"}
{"op": "look", "args": "{\"allLabels\": true}", "argv": ["look", "--all-labels"], "target": "look", "kind": "look"}
{"op": "look", "args": "{\"image\": true, \"diff\": true}", "error": "ValueError", "message": "choose one of image, zoom and diff"}
{"op": "wait", "args": "{\"label\": \"Done\"}", "argv": ["wait", "--", "Done"], "target": "Done", "kind": "wait"}
{"op": "wait", "args": "{\"label\": \"Spinner\", \"gone\": true, \"timeout\": 5}", "argv": ["wait", "--gone", "--timeout", "5.0", "--", "Spinner"], "target": "gone:Spinner", "kind": "wait"}
{"op": "wait", "args": "{\"still\": true}", "argv": ["wait", "--still", "--ms", "1000", "--timeout", "15"], "target": "still:1000ms", "kind": "wait"}
{"op": "wait", "args": "{\"still\": true, \"ms\": 200, \"timeout\": 3}", "argv": ["wait", "--still", "--ms", "200", "--timeout", "3.0"], "target": "still:200ms", "kind": "wait"}
{"op": "wait", "args": "{\"still\": true, \"ms\": 200, \"or_after\": 0.5}", "argv": ["wait", "--still", "--ms", "app:200ms", "--or-after", "app:0.500s"], "target": "still:200ms", "kind": "wait"}
{"op": "wait", "args": "{\"for\": \"quiet\", \"hold\": 2, \"timeout\": 30}", "argv": ["wait", "--for", "quiet", "--hold", "2", "--timeout", "30"], "target": "for", "kind": "wait"}
{"op": "wait", "args": "{\"for\": [\"run-done\", \"r-abc\"], \"timeout\": 12.5}", "argv": ["wait", "--for", "run-done", "r-abc", "--timeout", "12.5"], "target": "for", "kind": "wait"}
{"op": "wait", "args": "{\"or_after\": 1}", "error": "ValueError", "message": "or_after requires still"}
{"op": "logs", "args": "{\"source\": \"native\", \"grep\": \"--run=other\"}", "argv": ["logs", "--native", "--tail", "100", "--grep=--run=other", "--broker-window="], "target": "native", "kind": "logs"}
{"op": "logs", "args": "{}", "argv": ["logs", "--js", "--tail", "100", "--broker-window="], "target": "js", "kind": "logs"}
{"op": "logs", "args": "{\"source\": \"app-stdout\", \"tail\": 5, \"since_last\": true}", "argv": ["logs", "--app-stdout", "--tail", "5", "--broker-window="], "target": "app-stdout", "kind": "logs"}
{"op": "logs", "args": "{\"source\": \"nope\"}", "error": "ValueError", "message": "logs source must be js, native, or app-stdout"}
`

type oracleCase struct {
	Op      string   `json:"op"`
	Args    string   `json:"args"`
	Error   string   `json:"error"`
	Message string   `json:"message"`
	Target  string   `json:"target"`
	Kind    string   `json:"kind"`
	Argv    []string `json:"argv"`
}

// fakeCaller answers every inner call with reply(argv) and keeps the argv it was given.
type fakeCaller struct {
	reply func(argv []string) jsonValue
	calls [][]string
	mu    sync.Mutex
}

func (f *fakeCaller) Call(_ context.Context, argv []string, _ CallOptions) jsonValue {
	f.mu.Lock()
	f.calls = append(f.calls, slices.Clone(argv))
	f.mu.Unlock()
	return f.reply(argv)
}

func (f *fakeCaller) made() [][]string {
	f.mu.Lock()
	defer f.mu.Unlock()
	return slices.Clone(f.calls)
}

func newTestBroker(t *testing.T, caller Caller, token runjson.Object) *Broker {
	t.Helper()
	b, err := NewBroker(&BrokerOptions{Caller: caller, Token: token, RunID: "r-1"})
	if err != nil {
		t.Fatalf("NewBroker: %v", err)
	}
	return b
}

func TestTranslateMatchesPythonOracle(t *testing.T) {
	b := newTestBroker(t, &fakeCaller{reply: func([]string) jsonValue { return nil }}, nil)
	lines := bufio.NewScanner(strings.NewReader(translateOracle))
	for lines.Scan() {
		var want oracleCase
		if err := json.Unmarshal(lines.Bytes(), &want); err != nil {
			t.Fatalf("oracle line %q: %v", lines.Text(), err)
		}
		t.Run(want.Op+" "+want.Args, func(t *testing.T) {
			args, err := runjson.Decode([]byte(want.Args))
			if err != nil {
				t.Fatalf("decode args: %v", err)
			}
			argv, target, kind, err := b.translate(&step{c: &call{}}, want.Op, true, args)
			if want.Error != "" {
				checkTranslateError(t, &want, err)
				return
			}
			if err != nil {
				t.Fatalf("translate refused: %v", err)
			}
			if !slices.Equal(argv, want.Argv) || target != want.Target || kind != want.Kind {
				t.Fatalf("translate = %q %q %q, want %q %q %q", argv, target, kind, want.Argv, want.Target, want.Kind)
			}
		})
	}
}

func checkTranslateError(t *testing.T, want *oracleCase, err error) {
	t.Helper()
	if err == nil {
		t.Fatalf("translate passed, want %s %q", want.Error, want.Message)
	}
	var typed *typedArgsError
	switch want.Error {
	case "TypedArgsError":
		if !errors.As(err, &typed) {
			t.Fatalf("error %T %v, want a typed-arguments error", err, err)
		}
	case "ValueError":
		if errors.As(err, &typed) || !isValueError(err) {
			t.Fatalf("error %T %v, want a value error", err, err)
		}
	}
	if err.Error() != want.Message {
		t.Fatalf("message %q, want %q", err.Error(), want.Message)
	}
}

func TestEnvironHidesAuthorityAndSetsRun(t *testing.T) {
	e := &Exec{
		Base:   []string{"PATH=/bin", runpolicy.MCPAuthEnv + "=secret", "FROSTLINE_RUN_ID=r-old", "FROSTLINE_OUTPUT=human", "HOME=/h"},
		Env:    map[string]string{"FROSTLINE_OUTPUT": "json"},
		Hidden: []string{runpolicy.MCPAuthEnv},
	}
	got := e.Environ("r-1")
	want := []string{"PATH=/bin", "HOME=/h", "FROSTLINE_OUTPUT=json", "FROSTLINE_RUN_ID=r-1"}
	if !slices.Equal(got, want) {
		t.Fatalf("Environ = %q, want %q", got, want)
	}
	// No run named: the caller's own FROSTLINE_RUN_ID passes, the authority still does not.
	got = e.Environ("")
	want = []string{"PATH=/bin", "FROSTLINE_RUN_ID=r-old", "HOME=/h", "FROSTLINE_OUTPUT=json"}
	if !slices.Equal(got, want) {
		t.Fatalf("Environ without a run = %q, want %q", got, want)
	}
}

func TestFrontWords(t *testing.T) {
	cases := []struct {
		argv   []string
		public bool
	}{
		{[]string{"--json", "look", "--out", "/w/a.png"}, true},
		{[]string{"--json", "--device", "p1", "look", "--out=/w/a.png"}, true},
		{[]string{"--device=p1", "look", "--only", "buttons", "--out", "/w/a.png"}, true},
		{[]string{"--json", "look"}, false},
		{[]string{"--json", "look", "--broker-frame"}, false},
		{[]string{"--json", "tap", "--out", "/w/a.png"}, false},
		{[]string{"--json", "--device", "look", "tap", "--out", "/w/a.png"}, false}, // "look" is the device's name here
		{[]string{"--json", "logs", "--grep=look", "--out", "x"}, false},
		{[]string{"_dispatch", "look", "--out", "x"}, false},
	}
	for _, c := range cases {
		got := frontWords(c.argv)
		want := append([]string{"_dispatch", "--"}, c.argv...)
		if c.public {
			want = c.argv
		}
		if !slices.Equal(got, want) {
			t.Errorf("frontWords(%q) = %q, want %q", c.argv, got, want)
		}
	}
}

// pinnedToken is a delegated token pinned to one device.
func pinnedToken() runjson.Object {
	return runjson.Object{"name": "t", "hash": strings.Repeat("ab", 32), "scopes": []any{"device"}, "devices": []any{"pdev"}}
}

func deviceListCaller() *fakeCaller {
	return &fakeCaller{reply: func(argv []string) jsonValue {
		if slices.Equal(argv, []string{"--json", "device", "list"}) {
			return runjson.Object{"ok": true, "devices": []any{
				runjson.Object{"device": "mine"},
				runjson.Object{"device": "other"},
				runjson.Object{"device": "pool-internal", "internal": true},
			}}
		}
		return runjson.Object{"ok": false, "error": "cli", "message": "unexpected call"}
	}}
}

func TestDeviceNamesPinnedTokenListsOnlyItsPin(t *testing.T) {
	ctx := context.Background()
	caller := deviceListCaller()
	b := newTestBroker(t, caller, pinnedToken())
	if got := b.deviceNames(ctx); !slices.Equal(got, []string{"pdev"}) {
		t.Fatalf("deviceNames = %q, want only the pin", got)
	}
	reply, err := b.search(ctx, runjson.Object{"query": "on"})
	if err != nil {
		t.Fatalf("search: %v", err)
	}
	if got, want := onTypes(t, reply), `type DeviceName = "pdev";`; got != want {
		t.Fatalf("search declares d.on's names as %q, want only the pin %q", got, want)
	}
	if made := caller.made(); len(made) != 0 {
		t.Fatalf("a pinned token's names listed the caller's devices: %q", made)
	}

	unpinned := runjson.Object{"name": "t", "hash": strings.Repeat("ab", 32), "scopes": []any{"device"}}
	b = newTestBroker(t, caller, unpinned)
	if got := b.deviceNames(ctx); got != nil {
		t.Fatalf("deviceNames of a token without a pin = %q, want nil (no name passes)", got)
	}
}

func TestDeviceNamesCallerListsLiveDevices(t *testing.T) {
	ctx := context.Background()
	caller := deviceListCaller()
	b := newTestBroker(t, caller, nil)
	if got := b.deviceNames(ctx); !slices.Equal(got, []string{"mine", "other"}) {
		t.Fatalf("deviceNames = %q, want the live non-internal devices", got)
	}
	reply, err := b.search(ctx, runjson.Object{"query": "on"})
	if err != nil {
		t.Fatalf("search: %v", err)
	}
	if got, want := onTypes(t, reply), `type DeviceName = "mine" | "other";`; got != want {
		t.Fatalf("search declares d.on's names as %q, want the live devices %q", got, want)
	}
	broken := &fakeCaller{reply: func([]string) jsonValue { return runjson.Object{"ok": true} }}
	if got := newTestBroker(t, broken, nil).deviceNames(ctx); got != nil {
		t.Fatalf("deviceNames of a reply without rows = %q, want nil", got)
	}
}

// onTypes is the types search() declares for d.on.
func onTypes(t *testing.T, page map[string]any) string {
	t.Helper()
	items, _ := page["items"].([]any)
	for _, item := range items {
		if row, ok := item.(map[string]any); ok && row["path"] == "d.on" {
			types, _ := row["types"].(string)
			return types
		}
	}
	t.Fatalf("search for on has no d.on: %s", runjson.Encode(page))
	return ""
}

const tapAccepted = "d.tap(target: TapTarget, options?: { count?: number; holdMs?: number; contains?: boolean; index?: number; wait?: number; scroll?: number; set?: string | string[]; settle?: boolean; frames?: number; expect?: Conditions; strict?: boolean }): FrostlineAction"

func handled(t *testing.T, b *Broker, envelope string) runjson.Object {
	t.Helper()
	req, err := runjson.Decode([]byte(envelope))
	if err != nil {
		t.Fatalf("decode %s: %v", envelope, err)
	}
	reply := b.HandleValue(context.Background(), req)
	for _, stamp := range []string{"run_elapsed_ms", "call_ms"} {
		if _, ok := reply[stamp].(json.Number); !ok {
			t.Fatalf("reply has no %s stamp: %v", stamp, reply)
		}
		delete(reply, stamp)
	}
	return reply
}

func TestHandleValueOkCall(t *testing.T) {
	caller := &fakeCaller{reply: func(argv []string) jsonValue { return runjson.Object{"ok": true, "cmd": argv[1], "tapped": true} }}
	b := newTestBroker(t, caller, nil)
	reply := handled(t, b, `{"op": "device", "args": {"path": "tap", "options": {"target": {"x": 10, "y": 20}}}}`)
	if got, want := string(runjson.Encode(reply)), `{"cmd":"tap","ok":true,"tapped":true}`; got != want {
		t.Fatalf("reply %s, want %s", got, want)
	}
	if made := caller.made(); len(made) != 1 || !slices.Equal(made[0], []string{"--json", "tap", "10.0", "20.0"}) {
		t.Fatalf("inner calls %q, want one tap 10.0 20.0", made)
	}
	outcome := b.Outcome()
	if outcome.Calls != 1 || outcome.FirstFailed != nil || len(outcome.Trace) != 1 {
		t.Fatalf("outcome %+v, want one call and no failure", outcome)
	}
	row, ok := runjson.DecodeObject(outcome.Trace[0])
	if !ok || row["verb"] != "tap" || row["target"] != "10,20" || row["ok"] != true {
		t.Fatalf("trace row %s", outcome.Trace[0])
	}
}

func TestHandleValueRefusedCalls(t *testing.T) {
	caller := &fakeCaller{reply: func([]string) jsonValue { return runjson.Object{"ok": true} }}
	b := newTestBroker(t, caller, nil)

	// A typed method's unknown option: a usage refusal the script may catch; the run goes on.
	reply := handled(t, b, `{"op": "device", "args": {"path": "tap", "options": {"target": {"x": 10, "y": 20}, "bogus": 1}}}`)
	want := runjson.Object{"ok": false, "error": "usage", "message": "d.tap refused bogus. Accepted: " + tapAccepted,
		"failure_id": json.Number("1"), "argument": "bogus", "accepted": tapAccepted}
	if got := string(runjson.Encode(reply)); got != string(runjson.Encode(want)) {
		t.Fatalf("typed refusal %s, want %s", got, runjson.Encode(want))
	}
	if b.Outcome().FirstFailed != nil {
		t.Fatal("a typed option refusal ended the run")
	}

	// An out-of-range value on the op form: a usage refusal that ends the run (Broker._handle's ValueError).
	reply = handled(t, b, `{"op": "tap", "args": {"x": 5000, "y": 1}}`)
	message := "x must be <= 4000. Accepted: " + tapAccepted
	want = runjson.Object{"ok": false, "error": "usage", "message": message, "failure_id": json.Number("2"), "accepted": tapAccepted}
	if got := string(runjson.Encode(reply)); got != string(runjson.Encode(want)) {
		t.Fatalf("value refusal %s, want %s", got, runjson.Encode(want))
	}
	first := b.Outcome().FirstFailed
	if first == nil || first["message"] != message || first["error"] != "usage" {
		t.Fatalf("first failure %v, want the refused tap", first)
	}
	if made := caller.made(); len(made) != 0 {
		t.Fatalf("a refused call reached the device: %q", made)
	}
}
