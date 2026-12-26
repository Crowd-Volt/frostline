//go:build linux

package run

import (
	"strings"
	"testing"

	"frostline/codemode/runjson"
)

// An answer that is printed whole and cut at the output budget has its verdict before the cut.
func TestAReplyStartsWithWhatWasFound(t *testing.T) {
	device := &mcpDevice{t: t, reply: func([]string) runjson.Object {
		return runjson.Object{"ok": true, "cmd": "autopsy", "redacted": true, "truncated": false, "hints": runjson.Object{},
			"anomalies": runjson.Object{"items": []any{strings.Repeat("mach_xpc_miss ", 500)}}, "artifacts": runjson.Object{"files_scanned": 3},
			"verdict": runjson.Object{"evidence": []any{strings.Repeat("e", 900)}, "kind": "abort", "severity": "fatal", "exit_code": 134, "summary": "The app did not start: GreensKit"}}
	}}
	result := mcpRun(t, `return d.autopsy()`, nil, false, device)
	text := runjson.Text(result["stdout"])
	want := `{"ok":true,"verdict":{"summary":"The app did not start: GreensKit","kind":"abort","severity":"fatal",`
	if !strings.HasPrefix(text, want) || strings.Index(text, `"anomalies"`) < strings.Index(text, `"hints"`) {
		t.Fatalf("printed %s", clipRunes(text, 400))
	}
}

func TestAReplyKeepsEveryField(t *testing.T) {
	reply := runjson.Object{"b": 1, "ok": false, "a": []any{runjson.Object{"y": 1, "ok": true}}, "error": "x", "trace": nil, "nested": runjson.Object{"z": 1, "message": "<m>"}}
	const want = `{"ok":false,"error":"x","a":[{"ok":true,"y":1}],"b":1,"nested":{"message":"<m>","z":1},"trace":null}`
	if got := string(orderedReply(reply, replyLevels)); got != want {
		t.Fatalf("%s", got)
	}
	if got := string(orderedReply(nil, replyLevels)); got != "null" {
		t.Fatalf("%s", got)
	}
}
