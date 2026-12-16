package brokercmd

import (
	"bytes"
	"strings"
	"testing"

	"frostline/codemode/typecheck"
)

func TestOnlyTheJailIsAnswered(t *testing.T) {
	for _, argv := range [][]string{nil, {"look"}, {"_typecheck"}, {JailCommand}, {"_search", "{}"}} {
		var errs bytes.Buffer
		if _, handled := Run(argv, &errs, t.TempDir()); handled {
			t.Errorf("%q was answered", argv)
		}
	}
}

// A kit without the compiler says the check is unavailable.
func TestCheckWithoutACompiler(t *testing.T) {
	t.Setenv("XDG_RUNTIME_DIR", t.TempDir())
	kit := t.TempDir()
	answer, err := Check(t.Context(), &typecheck.Request{Script: "d.look()", Lang: "js"}, kit,
		&typecheck.Pinned{Folder: CompilerFolder(kit), Self: "/nonexistent", Jail: JailCommand})
	if err != nil || !strings.Contains(string(answer), `"typecheck":"unavailable"`) {
		t.Fatalf("%v %q", err, answer)
	}
}
