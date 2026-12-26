//go:build linux

package run

import (
	"context"
	"path/filepath"
	"slices"
	"strings"
	"testing"

	"frostline/codemode/runjson"
	"frostline/codemode/typecheck"
)

// A script with types, given as JavaScript (or with nothing said), runs as the TypeScript that the check found it to be.
func TestAScriptThatTheCheckFoundToBeTypeScriptRunsAsIt(t *testing.T) {
	goru := hdWorker(t)
	device := &mcpDevice{t: t, reply: func([]string) runjson.Object { return runjson.Object{"ok": true} }}
	state := t.TempDir()
	env := &Env{
		Take:      func(_ context.Context, prelude string) (*Worker, error) { return Start(goru, prelude) },
		DevicesUp: func() int { return 1 },
		Exec:      &Exec{Front: device.front},
		Checked: NewChecked(func(_ context.Context, request *typecheck.Request) ([]byte, error) {
			report := typecheck.Report{Verdict: typecheck.Passed, Lang: "ts"}
			return report.Broker(request.Lang)
		}),
		State:  state,
		Policy: filepath.Join(state, "no-policy"),
	}
	result := Run(context.Background(), env, &Request{Script: "const labels: string[] = ['a', 'b']; return labels.length as number", Device: "d2",
		Timeout: 60, OutTokens: DefaultOutTokens})
	if got := strings.TrimSpace(runjson.Text(result["stdout"])); result["ok"] != true || got != "2" {
		t.Fatalf("run %s", runjson.Encode(result))
	}
}

// What a script prints of an object can be read: the worker's own console said [object Object].
const printing = `console.log({a: 1}); console.log("text", 2, null, undefined, true); console.log([{b: "x"}, 3]);
console.log(new Error("lost")); console.log({at: new Map([["k", 1]])}, new Set([1, 2]), 10n);
console.log([1, 2], ["a", "b c"], [[1], 2], []); console.log(String(new Date(0)) === "x");
const loop = {}; loop.self = loop; console.log(loop); console.log(d.look()); console.warn({w: 1}); console.error("e")`

const printedText = `{"a":1}
text 2 null undefined true
[{"b":"x"},3]
Error: lost
{"at":{}} [1,2] 10
1,2 a,b c [[1],2] 
false
[object Object]
`

func TestAScriptPrintsObjectsAsJSON(t *testing.T) {
	device := &mcpDevice{t: t, reply: func([]string) runjson.Object { return runjson.Object{"ok": true, "labels": []any{}, "verdict": "ok"} }}
	result := mcpRun(t, printing, nil, false, device)
	got := runjson.Text(result["stdout"])
	look, _, _ := strings.Cut(strings.TrimPrefix(got, printedText), "\n")
	if row, isObject := runjson.DecodeObject([]byte(look)); result["ok"] != true || !strings.HasPrefix(got, printedText) || !isObject || row["verdict"] != "ok" ||
		!strings.HasSuffix(got, "{\"w\":1}\ne\n") {
		t.Fatalf("run %s\nprinted %s", runjson.Encode(result), got)
	}
}

// Options that a script gives in two objects are one: agents write a wait and its timeout so. The same name in both is refused.
func TestOptionsInTwoHalvesAreOne(t *testing.T) {
	device := &mcpDevice{t: t, reply: func([]string) runjson.Object { return runjson.Object{"ok": true, "waited_ms": 5} }}
	result := mcpRun(t, `d.wait({label: "Spinner", gone: true}, {timeout: 15});
try { d.wait({label: "Spinner", timeout: 3}, {timeout: 15}) } catch (e) { return e.message }`, nil, false, device)
	made := device.made()
	if len(made) != 1 || !slices.Contains(made[0], "--gone") || !slices.Contains(made[0], "--timeout") || !slices.Contains(made[0], "15.0") {
		t.Fatalf("calls %q, run %s", made, runjson.Encode(result))
	}
	if !strings.Contains(runjson.Text(result["stdout"]), "received timeout twice") {
		t.Fatalf("run %s", runjson.Encode(result))
	}
}
