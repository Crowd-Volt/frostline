package authz

import (
	"go/ast"
	"go/parser"
	"go/token"
	"io/fs"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"testing"

	"frostline/schema"
)

// The authz name lists are functions of the catalog (each verb's manifest declares core_role and guard), not lists of their own.
// These tests hold the declarations to the rules the lists carried.

// runtimeJob is a verb the core starts as a detached job (ports.RuntimeJobs, L5), not a step: no marker, and the kit's install
// runs it as the account too (`_cache-kick --app` after a setup).
func runtimeJob(name string) bool { return name == "_cache-kick" }

// memberTyped is an underscore verb the person's own client helpers run (_shot, _scrub, _blob ...): not a step of the core.
func memberTyped(name string) bool {
	role, ok := schema.RoleOf(name)
	return ok && strings.HasPrefix(name, "_") && role.SharedBox == "member"
}

// A step the core runs itself and a store verb are disjoint kinds: a step is never typed by anyone and never one a member may type,
// and a store verb names no device.
func TestTheDeclaredRolesAreConsistent(t *testing.T) {
	roles := schema.Roles()
	if len(roles) < 60 {
		t.Fatalf("only %d verbs have a declared role", len(roles))
	}
	for name, role := range roles {
		if InternalStep(name) && (role.SharedBox != "runtime/admin" || memberTyped(name) || !strings.HasPrefix(name, "_")) {
			t.Errorf("%s is a core step and must be a runtime/admin underscore verb nobody may type (shared_box %q)", name, role.SharedBox)
		}
		if StoreVerb(name) && (role.SharedBox != "runtime/admin" || role.DeviceGate != "exempt" || InternalStep(name)) {
			t.Errorf("%s is a store verb: runtime/admin, naming no device, and not a step (%+v)", name, role)
		}
	}
}

// The steps the core's adapters and verbs run are exactly the steps the service refuses to take a name for: a step added to the
// runtime adapter without core_role "step" in its manifest fails here, and so does a declared step nothing runs.
func TestEveryStepTheCoreRunsIsDeclaredAndEveryDeclaredStepIsRun(t *testing.T) {
	used := map[string]bool{}
	for _, dir := range []string{"../../adapters/pyruntime", "../verbs/lifecycle"} {
		err := filepath.WalkDir(dir, func(path string, entry fs.DirEntry, err error) error {
			if err != nil || entry.IsDir() || !strings.HasSuffix(path, ".go") || strings.HasSuffix(path, "_test.go") {
				return err
			}
			source, readErr := os.ReadFile(path) //nolint:gosec // this repository's own sources
			if readErr != nil {
				return readErr
			}
			file, parseErr := parser.ParseFile(token.NewFileSet(), path, source, parser.SkipObjectResolution)
			if parseErr != nil {
				return parseErr
			}
			ast.Inspect(file, func(node ast.Node) bool {
				if lit, ok := node.(*ast.BasicLit); ok && lit.Kind == token.STRING {
					if value, unquoteErr := strconv.Unquote(lit.Value); unquoteErr == nil {
						if _, declared := schema.RoleOf(value); declared && strings.HasPrefix(value, "_") {
							used[value] = true
						}
					}
				}
				return true
			})
			return nil
		})
		if err != nil {
			t.Fatal(err)
		}
	}
	var steps []string
	for name := range schema.Roles() {
		if InternalStep(name) {
			steps = append(steps, name)
		}
	}
	slices.Sort(steps)
	for name := range used {
		if !InternalStep(name) && !memberTyped(name) && !StoreVerb(name) && !runtimeJob(name) {
			t.Errorf("%s is run by the core's adapters or verbs and declares no core_role: add core_role \"step\" to verbs/%s.json", name, name)
		}
	}
	for _, name := range steps {
		if !used[name] {
			t.Errorf("%s declares core_role \"step\" and nothing in the core runs it", name)
		}
	}
	if !slices.Contains(steps, "_record-capture") || !slices.Contains(steps, "_runtime") {
		t.Fatalf("steps %v miss _record-capture or _runtime", steps)
	}
}
