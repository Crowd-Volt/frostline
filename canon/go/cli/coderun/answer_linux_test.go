//go:build linux

package coderun

import (
	"bytes"
	"strings"
	"testing"
)

// With --json the first line of an answer is the one to read; without it a person reads what to do next too.
func TestTheAnswerOfARunIsPrintedInTheOrderItIsRead(t *testing.T) {
	out := map[string]any{"calls": 1, "error": "expectation", "hint": "mend the app", "message": "Step 1 failed", "ok": false}
	for json, want := range map[bool]string{true: `{"message":"Step 1 failed","ok":false,"error":"expectation","hint":"mend the app","calls":1}`, false: "mend the app"} {
		var shown bytes.Buffer
		printer{&Call{Stdout: &shown, JSON: json}}.result(out)
		if !strings.Contains(shown.String(), want) {
			t.Errorf("json %v: %s", json, shown.String())
		}
	}
}
