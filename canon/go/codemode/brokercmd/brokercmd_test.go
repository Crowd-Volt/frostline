package brokercmd

import (
	"bytes"
	"strings"
	"testing"

	"frostline/codemode"
)

func TestOnlyThePrivateCommandsAreAnswered(t *testing.T) {
	for _, argv := range [][]string{nil, {"look"}, {TypecheckCommand, "x"}, {JailCommand}, {"_search"}} {
		var out, errs bytes.Buffer
		if _, handled := Run(t.Context(), argv, strings.NewReader(""), &out, &errs, t.TempDir()); handled {
			t.Errorf("%q was answered", argv)
		}
	}
}

// search() declares DeviceName from the names the broker passes, and no union without them: the command lists no
// device itself, so a pinned token's search cannot name another.
func TestSearchDeclaresOnlyTheBrokersNames(t *testing.T) {
	for _, tc := range []struct {
		argv     []string
		declares bool
	}{
		{[]string{codemode.SearchCommand, `{"query":"on"}`, `["pdev"]`}, true},
		{[]string{codemode.SearchCommand, `{"query":"on"}`}, false},
		{[]string{codemode.SearchCommand, `{"query":"on"}`, "null"}, false},
	} {
		var out, errs bytes.Buffer
		if code, handled := Run(t.Context(), tc.argv, strings.NewReader(""), &out, &errs, t.TempDir()); !handled || code != 0 {
			t.Fatalf("%q: %d %q", tc.argv, code, errs.String())
		}
		const union, named = `type DeviceName = \"pdev\";`, `type DeviceName = \"`
		if tc.declares && !strings.Contains(out.String(), union) || !tc.declares && strings.Contains(out.String(), named) {
			t.Errorf("%q: %.900s", tc.argv, out.String())
		}
	}
	var out, errs bytes.Buffer
	if code, _ := Run(t.Context(), []string{codemode.SearchCommand, `{"query":"on"}`, "pdev"}, strings.NewReader(""), &out, &errs, t.TempDir()); code == 0 {
		t.Errorf("names that are no list: %q", out.String())
	}
}

// A kit without the compiler says the check is unavailable, and a request that is not one fails.
func TestTypecheckWithoutACompiler(t *testing.T) {
	t.Setenv("XDG_RUNTIME_DIR", t.TempDir())
	var out, errs bytes.Buffer
	code, handled := Run(t.Context(), []string{TypecheckCommand}, strings.NewReader(`{"script": "d.look()", "lang": "js"}`), &out, &errs, t.TempDir())
	if !handled || code != 0 || !strings.Contains(out.String(), `"typecheck":"unavailable"`) {
		t.Fatalf("%d %q %q", code, out.String(), errs.String())
	}
	out.Reset()
	if code, _ = Run(t.Context(), []string{TypecheckCommand}, strings.NewReader("["), &out, &errs, t.TempDir()); code == 0 || out.Len() != 0 {
		t.Fatalf("%d %q", code, out.String())
	}
}
