//go:build linux

package run

import (
	"context"
	"math"
	"slices"
	"strings"
	"sync"
	"testing"

	"frostline/codemode/runjson"
)

// test_run_js_reducers.py's DiagnosticBroker, against the Go broker: the diagnostic ops call fixed commands, refuse a bad
// frame before any call, cap their replies and keep URLs out of the trace.

// tyCall is one inner call: its argv and its options.
type tyCall struct {
	argv []string
	opts CallOptions
}

// tyQueue answers inner calls with its replies in order (the last one again once they run out) and keeps every call.
type tyQueue struct {
	replies []string
	calls   []tyCall
	mu      sync.Mutex
}

func (q *tyQueue) Call(_ context.Context, argv []string, opts CallOptions) jsonValue {
	q.mu.Lock()
	defer q.mu.Unlock()
	q.calls = append(q.calls, tyCall{argv: slices.Clone(argv), opts: opts})
	if len(q.replies) == 0 {
		return runjson.Object{"ok": false, "error": "cli", "message": "no reply"}
	}
	reply := q.replies[0]
	if len(q.replies) > 1 {
		q.replies = q.replies[1:]
	}
	value, _ := runjson.Decode([]byte(reply))
	return value
}

func (q *tyQueue) made() []tyCall {
	q.mu.Lock()
	defer q.mu.Unlock()
	return slices.Clone(q.calls)
}

// tyPhone is a broker for device phone-a over caller.
func tyPhone(t *testing.T, caller Caller) *Broker {
	t.Helper()
	b, err := NewBroker(&BrokerOptions{Caller: caller, RunID: "test", Device: "phone-a"})
	if err != nil {
		t.Fatal(err)
	}
	return b
}

// tyHandle sends one envelope given as a Go value.
func tyHandle(b *Broker, op string, args any) runjson.Object {
	envelope := runjson.Object{"op": op}
	if args != nil {
		envelope["args"] = args
	}
	return b.HandleValue(context.Background(), runjson.Clone(envelope))
}

func TestReducersDiagnosticsDelegateToFixedCommandsAndKeepURLsOutOfTraces(t *testing.T) {
	q := &tyQueue{replies: []string{`{"ok": true, "delivered": true}`, `{"ok": true, "http_status": 204}`,
		`{"ok": true, "redacted": true, "truncated": false, "verdict": {"kind": "crash"}}`}}
	b := tyPhone(t, q)
	for i, c := range []struct {
		op      string
		args    runjson.Object
		argv    []string
		seconds float64
	}{
		// wait is the verb's frame wait, not a kill limit
		{"device_open_url", runjson.Object{"url": "demo:/account?token=fixture", "wait": 2}, []string{"device", "open-url", "--wait", "2", "demo:/account?token=fixture"}, 0},
		{"net_probe", runjson.Object{"url": "https://example.test/health", "timeout": 3}, []string{"net", "probe", "https://example.test/health"}, 3},
		{"autopsy", runjson.Object{}, []string{"autopsy"}, 0},
	} {
		if reply := tyHandle(b, c.op, c.args); reply["ok"] != true {
			t.Fatalf("%s: %v", c.op, reply)
		}
		made := q.made()
		if len(made) != i+1 {
			t.Fatalf("%s: %d calls", c.op, len(made))
		}
		last := made[i]
		if want := append([]string{"--json", "--device", "phone-a"}, c.argv...); !slices.Equal(last.argv, want) || last.opts.MaxSeconds != c.seconds {
			t.Fatalf("%s: called %q %+v, want %q max %v s", c.op, last.argv, last.opts, want, c.seconds)
		}
		trace := b.Outcome().Trace
		row, _ := runjson.DecodeObject(trace[len(trace)-1])
		if row["target"] != "" {
			t.Fatalf("%s: the trace keeps %v", c.op, row["target"])
		}
	}
}

func TestReducersInvalidBridgeFramesAreRejectedBeforeAnyCall(t *testing.T) {
	for _, c := range []struct {
		args any
		op   string
	}{
		{runjson.Object{}, "open_url"},
		{runjson.Object{"url": "--flag:abc"}, "open_url"},
		{runjson.Object{"url": "demo:"}, "open_url"},
		{runjson.Object{"url": "demo:" + strings.Repeat("é", 2050)}, "open_url"},
		{runjson.Object{"url": "demo:x\ny"}, "open_url"},
		{runjson.Object{"url": "demo:x", "wait": false}, "open_url"},
		{runjson.Object{"url": "demo:x", "wait": 21}, "open_url"},
		{runjson.Object{"url": "https:" + strings.Repeat("x", 301)}, "net_probe"},
		{runjson.Object{"url": "https://example.test", "allow_private": true}, "net_probe"},
		{runjson.Object{"url": "https://example.test", "timeout": math.NaN()}, "net_probe"},
		{runjson.Object{"url": "https://example.test", "timeout": nil}, "net_probe"},
		{runjson.Object{"run": "../other"}, "autopsy"},
		{nil, "autopsy"},
		{runjson.Object{"source": "service"}, "logs"},
		{runjson.Object{"tail": 101}, "logs"},
		{runjson.Object{"tail": true}, "logs"},
		{runjson.Object{"since_last": 1}, "logs"},
		{runjson.Object{"grep": strings.Repeat("x", 257)}, "logs"},
		{runjson.Object{"cursor": 1}, "logs"},
	} {
		q := &tyQueue{}
		b := tyPhone(t, q)
		if reply := b.HandleValue(context.Background(), runjson.Object{"op": c.op, "args": c.args}); reply["error"] != "usage" {
			t.Errorf("%s %v: %v, want a usage refusal", c.op, c.args, reply)
		}
		if reply := tyHandle(b, "autopsy", nil); reply["error"] != "run-stopped" {
			t.Errorf("%s %v: the next call got %v, want run-stopped", c.op, c.args, reply)
		}
		if made := q.made(); len(made) != 0 {
			t.Errorf("%s %v: a refused frame reached the device: %v", c.op, c.args, made)
		}
	}
}

func TestReducersLogsReplyCapsWholeRowsAndCursorsStayPerSource(t *testing.T) {
	old := strings.Repeat(`"old", `, 101)
	row := `{"message": "` + strings.Repeat("å", 1000) + `", "level": "fatal", "private_field": "ignored"}`
	rows := strings.TrimSuffix(strings.Repeat(row+", ", 100), ", ")
	q := &tyQueue{replies: []string{
		`{"ok": true, "cursor": "1:2:3", "truncated": false, "lines": [` + old + `"latest"]}`,
		`{"ok": true, "cursor": "4:5:6", "truncated": false, "lines": [` + rows + `]}`,
		`{"ok": true, "cursor": "1:2:8", "truncated": false, "lines": ["new"]}`,
	}}
	b := tyPhone(t, q)
	native := tyHandle(b, "logs", runjson.Object{"source": "native"})
	lines, _ := native["lines"].([]any)
	if len(lines) != 100 || lines[len(lines)-1] != "latest" || native["truncated"] != true {
		t.Fatalf("native: %d lines, last %v, truncated %v", len(lines), lines[len(lines)-1], native["truncated"])
	}
	js := tyHandle(b, "logs", runjson.Object{"since_last": true})
	if size := runjson.Size(js); size > 16*1024 || js["truncated"] != true {
		t.Fatalf("js: %d bytes, truncated %v", size, js["truncated"])
	}
	lines, _ = js["lines"].([]any)
	if first := string(runjson.Encode(lines[0])); first != `{"level":"fatal","message":"`+strings.Repeat("å", 1000)+`"}` {
		t.Fatalf("js first row %s", first)
	}
	made := q.made()
	if argv := made[len(made)-1].argv; argv[len(argv)-1] != "--broker-window=" {
		t.Fatalf("a first read of js has a window: %q", argv)
	}
	native = tyHandle(b, "logs", runjson.Object{"source": "native", "since_last": true, "grep": "(a+)+$"})
	if lines, _ = native["lines"].([]any); len(lines) != 1 || lines[0] != "new" {
		t.Fatalf("native since last: %v", native["lines"])
	}
	made = q.made()
	if argv := made[len(made)-1].argv; !slices.Equal(argv[len(argv)-2:], []string{"--grep=(a+)+$", "--broker-window=1:2:3"}) {
		t.Fatalf("native since last called %q", argv)
	}
}

func TestReducersAutopsyRefusesUnredactedOrOversizedReplies(t *testing.T) {
	for _, c := range []struct {
		reply, kind string
	}{
		{`{"ok": true, "redacted": false}`, "protocol-error"},
		{`{"ok": true, "redacted": true, "verdict": "` + strings.Repeat("x", autopsyBytes) + `"}`, "budget"},
	} {
		q := &tyQueue{replies: []string{c.reply}}
		result := tyHandle(tyPhone(t, q), "autopsy", nil)
		if result["error"] != c.kind || has(result, "verdict") || len(q.made()) != 1 {
			t.Errorf("%s: %v after %d calls", c.kind, result, len(q.made()))
		}
	}
}
