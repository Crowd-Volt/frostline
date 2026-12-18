package brokercmd

import (
	"bytes"
	"encoding/json"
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

// The answer says how long the check's catalog, place and whole took, so the run journal can name what a new script costs.
func TestCheckAnswersItsStages(t *testing.T) {
	t.Setenv("XDG_RUNTIME_DIR", t.TempDir())
	kit := t.TempDir()
	answer, err := Check(t.Context(), &typecheck.Request{Script: "d.look()", Lang: "js"}, kit,
		&typecheck.Pinned{Folder: CompilerFolder(kit), Self: "/nonexistent", Jail: JailCommand})
	if err != nil {
		t.Fatal(err)
	}
	var decoded struct {
		Stages map[string]float64 `json:"stages_ms"`
	}
	if err = json.Unmarshal(answer, &decoded); err != nil {
		t.Fatal(err)
	}
	for _, name := range []string{"catalog", "place", "pin", "total"} {
		if _, ok := decoded.Stages[name]; !ok {
			t.Errorf("no %s stage in %s", name, answer)
		}
	}
}
