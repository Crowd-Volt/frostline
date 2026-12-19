package brokercmd

import (
	"bytes"
	"context"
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

// notRun is a compiler that must not run.
type notRun struct{ t *testing.T }

func (n notRun) Run(context.Context, string, []string) ([]byte, int, error) {
	n.t.Error("the compiler ran")
	return nil, 0, nil
}

// A script that opted out is answered without the catalog or the compiler, and a kit's check surface is rendered once while
// its capabilities stay the same.
func TestTheCatalogIsReadOnlyWhenACheckNeedsIt(t *testing.T) {
	t.Setenv("XDG_RUNTIME_DIR", t.TempDir())
	kit := t.TempDir()
	answer, err := Check(t.Context(), &typecheck.Request{Script: "// @ts-nocheck\nd.tapp()", Lang: "js"}, kit, notRun{t})
	if err != nil || string(answer) != `{"reply":{"typecheck":"skipped"}}` {
		t.Fatalf("%v %s", err, answer)
	}
	first, err := Surface(kit)
	if err != nil {
		t.Fatal(err)
	}
	again, err := Surface(kit)
	if err != nil || again != first {
		t.Fatalf("the surface was rendered again: %v", err)
	}
	lastSurface.mu.Lock()
	lastSurface.capabilities = append(lastSurface.capabilities, "another")
	lastSurface.mu.Unlock()
	if other, err := Surface(kit); err != nil || other == first {
		t.Fatalf("a surface of other capabilities was reused: %v", err)
	}
}
