//go:build linux

package run

import (
	"context"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/codemode/runjson"
)

const metroText = "Starting project at /work/fern\n\x1b[1miOS\x1b[0m Bundled 812ms index.ts\n" +
	" LOG  PERF {\"calls\":2512}\n WARN  SafeAreaView has been deprecated\n \x1b[36mLOG\x1b[39m  {\n  \"a\": 1\n}\n ERROR  [TypeError: x]\n INFO  ready\n LOG  half a li"

// consoleBroker is a run on ada whose device log holds one warning, and whose app prints into log.
func consoleBroker(t *testing.T, log string, token runjson.Object) *Broker {
	t.Helper()
	caller := &fakeCaller{reply: func([]string) jsonValue {
		return runjson.Object{"ok": true, "cmd": "logs", "cursor": "1:2:3", "truncated": false,
			"lines": []any{runjson.Object{"message": "SafeAreaView has been deprecated", "level": "warn"}}}
	}}
	b, err := NewBroker(&BrokerOptions{Caller: caller, RunID: "r-console", Device: "ada", Token: token, Console: func(_ context.Context, device string) string {
		if device != "ada" {
			return ""
		}
		return log
	}})
	if err != nil {
		t.Fatal(err)
	}
	return b
}

func consoleOf(reply runjson.Object) string { return string(runjson.Encode(reply["console"])) }

// What an app from Metro prints with console.log is in the answer of its script log, beside the warnings and errors and never among them.
func TestTheConsoleOfAnAppFromMetroIsInItsScriptLog(t *testing.T) {
	log := filepath.Join(t.TempDir(), "metro.log")
	if err := os.WriteFile(log, []byte(metroText), 0o600); err != nil {
		t.Fatal(err)
	}
	b := consoleBroker(t, log, nil)
	got := handled(t, b, `{"op": "logs", "args": {"source": "js"}}`)
	const all = `[{"level":"log","message":"PERF {\"calls\":2512}"},{"level":"log","message":"{\n  \"a\": 1\n}"},{"level":"info","message":"ready"}]`
	if lines, _ := got["lines"].([]any); got["ok"] != true || len(lines) != 1 || consoleOf(got) != all || got["console_log"] != log {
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
	if got = handled(t, b, `{"op": "logs", "args": {"source": "js", "since_last": true}}`); consoleOf(got) != `[]` {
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
	rows, end, cut, err := readConsole(log, 0, "")
	info, statErr := os.Stat(log)
	if statErr != nil || info == nil || len(rows) == 0 {
		t.Fatalf("no rows: %v, %v", err, statErr)
	}
	last, _ := rows[len(rows)-1].(map[string]any)
	first, _ := rows[0].(map[string]any)
	if err != nil || !cut || end != info.Size() || last["message"] != "last" || first["message"] != strings.Repeat("x", 100) {
		t.Fatalf("%d rows, cut %v, end %d of %d, %v", len(rows), cut, end, info.Size(), err)
	}
}
