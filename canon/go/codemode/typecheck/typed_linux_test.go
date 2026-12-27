package typecheck

import (
	"strings"
	"testing"
)

// A script with types runs without being told that it is TypeScript: these are the forms that agents write. What only TypeScript has is
// refused in JavaScript in any case, so no script that ran before is read in another way.
func TestAScriptWithTypesIsTypeScript(t *testing.T) {
	tsc, surface := compiler(t), kitSurface(t)
	for _, script := range []string{
		`const found: string[] = []; for (const l of d.look().labels ?? []) found.push(l.label); return found;`,
		`interface Row { label: string } const row = {label: "a"} as Row; return row.label;`,
		`type Mode = "a" | "b"; const mode: Mode = "a"; return mode;`,
		`function first<T>(rows: T[]): T | undefined { return rows[0]; } return first(d.look().labels!);`,
	} {
		report := checkScript(t, surface, tsc, "js", script)
		if report.Verdict != Passed || report.Lang != "ts" || len(report.Diagnostics) != 0 {
			t.Errorf("%s: %+v", script, report)
		}
	}
	// a wrong call is still refused, by its own reason
	report := checkScript(t, surface, tsc, "js", `const x: number = 1; d.tpa("Open");`)
	if report.Verdict != Refused || len(report.Diagnostics) != 1 || !strings.Contains(report.Diagnostics[0].Message, "tpa") {
		t.Errorf("%+v", report)
	}
	if report = checkScript(t, surface, tsc, "js", `const x = 1; d.tap("Open");`); report.Verdict != Passed || report.Lang != "" {
		t.Errorf("plain JavaScript: %+v", report)
	}
}

// Options in two halves are how agents write a wait with a timeout: the check says nothing about them, and the worker joins them.
func TestOptionsInTwoHalvesPass(t *testing.T) {
	tsc, surface := compiler(t), kitSurface(t)
	for _, script := range []string{
		`d.wait({label: "Spinner", gone: true}, {timeout: 15});`,
		`d.wait({still: true}, {timeout: 15});`,
		`d.all().wait({label: "Spinner"}, {timeout: 15});`,
	} {
		if report := checkScript(t, surface, tsc, "js", script); report.Verdict != Passed || len(report.Diagnostics)+len(report.Warnings) != 0 {
			t.Errorf("%s: %+v", script, report)
		}
	}
}

// Machine-only operations (like net.forward) are omitted from fl.d.ts so agents never treat them as script methods;
// if a script still guesses d.net.forward, typecheck refuses it before execution and names the MCP tool.
func TestMachineOnlyMethodRefusedAtTypecheck(t *testing.T) {
	tsc, surface := compiler(t), kitSurface(t)
	report := checkScript(t, surface, tsc, "ts", `d.net.forward({port: 8081});`)
	if report.Verdict != Refused || len(report.Diagnostics) != 1 {
		t.Fatalf("expected refusal for d.net.forward, got %+v", report)
	}
	if !strings.Contains(report.Diagnostics[0].DidYouMean, "MCP tool net") {
		t.Fatalf("expected DidYouMean to point to MCP tool net, got %+v", report.Diagnostics[0])
	}
}
