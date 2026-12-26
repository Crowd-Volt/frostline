//go:build linux

package run

import (
	"context"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"frostline/codemode/runjson"
	"frostline/internal/metrolog"
)

const metroText = "Starting project at /work/fern\n\x1b[1miOS\x1b[0m Bundled 812ms index.ts\n" +
	" LOG  PERF {\"calls\":2512}\n WARN  SafeAreaView has been deprecated\n \x1b[36mLOG\x1b[39m  {\n  \"a\": 1\n}\n ERROR  [TypeError: x]\n\nCall Stack\n  onPress (app/index.tsx:12:35)\n INFO  ready\n LOG  half a li"

// consoleBroker is a run on ada whose device log holds one warning, and whose app prints into log.
func consoleBroker(t *testing.T, log string, token runjson.Object) *Broker {
	t.Helper()
	caller := &fakeCaller{reply: func([]string) jsonValue {
		return runjson.Object{"ok": true, "cmd": "logs", "cursor": "1:2:3", "truncated": false,
			"lines": []any{runjson.Object{"message": "SafeAreaView has been deprecated", "level": "warn"}}}
	}}
	b, err := NewBroker(&BrokerOptions{Caller: caller, RunID: "r-console", Device: "ada", Token: token, Console: func(_ context.Context, device string) metrolog.Source {
		if device != "ada" {
			return metrolog.Source{}
		}
		return metrolog.Source{Path: log}
	}})
	if err != nil {
		t.Fatal(err)
	}
	return b
}

// metroWrites is a packager's log that has was before a run and then while its script is at work: the run asks for the log first, before
// the script's first step.
func metroWrites(t *testing.T, was, then string) func(context.Context, string) metrolog.Source {
	t.Helper()
	name, asked := filepath.Join(t.TempDir(), "metro.log"), atomic.Int32{}
	if err := os.WriteFile(name, []byte(was), 0o600); err != nil {
		t.Fatal(err)
	}
	return func(context.Context, string) metrolog.Source {
		if asked.Add(1) == 2 {
			_ = os.WriteFile(name, []byte(was+then), 0o600)
		}
		return metrolog.Source{Path: name}
	}
}

func consoleOf(reply runjson.Object) string { return string(runjson.Encode(reply["console"])) }

// What an app from Metro prints with console.log is in the answer of its script log, beside what the device logged and never among it.
func TestTheConsoleOfAnAppFromMetroIsInItsScriptLog(t *testing.T) {
	log := filepath.Join(t.TempDir(), "metro.log")
	if err := os.WriteFile(log, []byte(metroText), 0o600); err != nil {
		t.Fatal(err)
	}
	b := consoleBroker(t, log, nil)
	got := handled(t, b, `{"op": "logs", "args": {"source": "js"}}`)
	const all = `[{"level":"log","message":"PERF {\"calls\":2512}"},{"level":"warn","message":"SafeAreaView has been deprecated"},` +
		`{"level":"log","message":"{\n  \"a\": 1\n}"},{"at":"app/index.tsx:12","level":"error","message":"TypeError: x","stack":["onPress (app/index.tsx:12:35)"]},{"level":"info","message":"ready"}]`
	if lines, _ := got["lines"].([]any); got["ok"] != true || len(lines) != 1 || consoleOf(got) != all || got["console_log"] != log ||
		string(runjson.Encode(got["js_error"])) != `{"at":"app/index.tsx:12","message":"TypeError: x"}` {
		t.Fatalf("answer %s", runjson.Encode(got))
	}
	if got = handled(t, b, `{"op": "logs", "args": {"source": "js", "grep": "PERF"}}`); consoleOf(got) != `[{"level":"log","message":"PERF {\"calls\":2512}"}]` {
		t.Fatalf("grep %s", runjson.Encode(got))
	}
	file, err := os.OpenFile(log, os.O_APPEND|os.O_WRONLY, 0) //nolint:gosec // the test's own file
	if err != nil {
		t.Fatal(err)
	}
	if _, err = file.WriteString("ne\n LOG  second\n"); err != nil {
		t.Fatal(err)
	}
	_ = file.Close()
	if got = handled(t, b, `{"op": "logs", "args": {"source": "js", "since_last": true}}`); consoleOf(got) != `[{"level":"log","message":"half a line"},{"level":"log","message":"second"}]` {
		t.Fatalf("since the last read %s", runjson.Encode(got))
	}
	if got = handled(t, b, `{"op": "logs", "args": {"source": "js", "since_last": true}}`); consoleOf(got) != `[]` || has(got, "js_error") {
		t.Fatalf("nothing new %s", runjson.Encode(got))
	}
}

// The other readers of the log have what they had: another source, a handler of d.when("log"), a delegated run, an app without Metro.
func TestOnlyAScriptsOwnReadOfTheScriptLogHasTheConsole(t *testing.T) {
	log := filepath.Join(t.TempDir(), "metro.log")
	if err := os.WriteFile(log, []byte(metroText), 0o600); err != nil {
		t.Fatal(err)
	}
	for name, got := range map[string]runjson.Object{
		"handler":   handled(t, consoleBroker(t, log, nil), `{"op": "device", "args": {"path": "logs", "options": {"source": "js"}, "cursor": "events-1"}}`),
		"delegated": handled(t, consoleBroker(t, log, runjson.Object{"scopes": []any{"drive"}, "devices": []any{"ada"}, "name": "ci", "hash": strings.Repeat("5", 64)}), `{"op": "logs", "args": {"source": "js"}}`),
		"no Metro":  handled(t, consoleBroker(t, "", nil), `{"op": "logs", "args": {"source": "js"}}`),
		"log gone":  handled(t, consoleBroker(t, log+".gone", nil), `{"op": "logs", "args": {"source": "js"}}`),
	} {
		if lines, _ := got["lines"].([]any); got["ok"] != true || len(lines) != 1 || has(got, "console") {
			t.Errorf("%s: %s", name, runjson.Encode(got))
		}
	}
}

// A long log is read from its end, and never from the middle of a line.
func TestAConsoleIsReadFromItsEnd(t *testing.T) {
	log := filepath.Join(t.TempDir(), "metro.log")
	if err := os.WriteFile(log, []byte(strings.Repeat(" LOG  "+strings.Repeat("x", 100)+"\n", 5000)+" LOG  last\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	read, err := metrolog.Read(log, 0, "")
	info, statErr := os.Stat(log)
	if err != nil || statErr != nil || len(read.Rows) == 0 {
		t.Fatalf("no rows: %v, %v", err, statErr)
	}
	first, last := read.Rows[0].Message, read.Rows[len(read.Rows)-1].Message
	if !read.Cut || read.End != info.Size() || last != "last" || first != strings.Repeat("x", 100) {
		t.Fatalf("%d rows, cut %v, end %d of %d", len(read.Rows), read.Cut, read.End, info.Size())
	}
}

// A run that failed names the app's JavaScript error, which is often why: eight of eight agents asked for it next. One that is right does not.
func TestAFailedRunNamesTheAppsJavaScriptError(t *testing.T) {
	log := filepath.Join(t.TempDir(), "metro.log")
	if err := os.WriteFile(log, []byte(metroText+"\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	ended := func(b *Broker, status int) runjson.Object {
		return finish(t.Context(), &Env{}, b, &finished{started: time.Now(), req: &Request{Device: "ada"}, runID: "r-console", status: status, outCap: 4096, maxCalls: 10})
	}
	if got := ended(consoleBroker(t, log, nil), 1); got["ok"] != false || string(runjson.Encode(got["js_error"])) != `{"at":"app/index.tsx:12","message":"TypeError: x"}` {
		t.Errorf("failed: %s", runjson.Encode(got))
	}
	if small := CapResult(runjson.Object{"ok": false, "message": "m", "js_error": strings.Repeat("e", 700)}, 256); has(small, "js_error") || runjson.Size(small) > 256 {
		t.Errorf("over its budget: %s", runjson.Encode(small))
	}
	for name, got := range map[string]runjson.Object{
		"right": ended(consoleBroker(t, log, nil), 0), "no Metro": ended(consoleBroker(t, "", nil), 1),
		"delegated": ended(consoleBroker(t, log, runjson.Object{"scopes": []any{"drive"}, "devices": []any{"ada"}, "name": "ci", "hash": strings.Repeat("5", 64)}), 1),
	} {
		if has(got, "js_error") {
			t.Errorf("%s: %s", name, runjson.Encode(got))
		}
	}
}

// The line belongs to the call that the script died of. A failure that it caught before has none, whatever the script died of later.
func TestACaughtFailureHasNoLineOfAnother(t *testing.T) {
	const died = "FrostlineError: x\n    at <anonymous> (<run>:3:3)\n"
	first := map[string]any{"id": 1, "call": map[string]any{"verb": "tap", "target": "A", "ms": 1.0}}
	for id, want := range map[int]bool{1: true, 2: false} {
		result := map[string]any{"error": "not-found", "message": "x"}
		(&finished{req: &Request{Script: "a();\nb();\nc();"}}).failedCall(result, first, map[string]any{"failure_id": id}, died, 1)
		if call, _ := result["failed_call"].(map[string]any); has(call, "line") != want {
			t.Errorf("the script died of failure %d: %v", id, call)
		}
	}
}

// What a script printed over the answer's own cap is cut and said to be; the rest of the answer stays.
func TestTheOutputOfAScriptIsCutAtTheCap(t *testing.T) {
	b := consoleBroker(t, "", nil)
	got := finish(t.Context(), &Env{}, b, &finished{started: time.Now(), req: &Request{Device: "ada"}, runID: "r-long", stdout: []byte(strings.Repeat("x", 900)), outCap: 600, maxCalls: 10})
	if printed := runjson.Text(got["stdout"]); got["truncated"] != true || printed == "" || len(printed) > 600 || got["message"] == nil {
		t.Errorf("%s", runjson.Encode(got))
	}
}
