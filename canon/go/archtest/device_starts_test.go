package archtest

import (
	"go/ast"
	"go/parser"
	"go/token"
	"io/fs"
	"maps"
	"path/filepath"
	"slices"
	"strings"
	"testing"
)

// deviceStarts is every place in Go that starts a device or puts one in another's place, as the code itself names them (startsIn), and the
// test that asks there whether a device with a localhost of its own (up --own-localhost) still has it. A command of the front has no
// device before its `up`: it says the words of whoever typed it, and the core adds the account's file.
var deviceStarts = map[string]string{ //nolint:gochecknoglobals // the rule's table
	"service/verbs/lifecycle/up.go Handle":           "TestAnUpSaysWhetherItStandsInForADevice",
	"service/verbs/lifecycle/fork.go launch":         "TestAForkHasTheLocalhostOfItsParent",
	"service/verbs/lifecycle/restart.go restart":     "TestADeviceThatIsStartedAgainHasTheSameLocalhost",
	"service/verbs/lifecycle/upstate.go stateDevice": "TestUpStateKeepsWhoseLocalhostTheDeviceHas",
	"service/verbs/lifecycle/upstate.go place":       "TestUpStateKeepsWhoseLocalhostTheDeviceHas",
	"service/verbs/lifecycle/prepared.go takeOne":    "TestAPreparedDeviceOfAnotherLocalhostIsNotTheSameLaunch",
	"service/verbs/lifecycle/warm.go WarmThrough":    "TestTheWordForAnAppsOwnLocalhostGoesWithIt",
	"service/verbs/observe/safari.go Switch":         "TestSafariHasTheLocalhostOfTheAppItReplaces",
	"cli/agentdevice/commands.go cmdOpen":            "",
	"cli/compare/run.go launch":                      "",
	"cli/reviewflow/phone_linux.go open":             "",
	"cli/simctl/simctl.go up":                        "",
	"cli/rn/session.go hold":                         "",
	"cli/suite/run.go bringUp":                       "",
}

// startsIn lists the functions of file that start a device or move one: they decode an `up`, are lent one, ask the runtime for a launch,
// exchange two devices' records, or run the command itself.
func startsIn(file *ast.File, front bool) []string {
	var found []string
	for _, d := range file.Decls {
		f, ok := d.(*ast.FuncDecl)
		if !ok || f.Body == nil {
			continue
		}
		starts := false
		ast.Inspect(f.Body, func(n ast.Node) bool {
			switch n := n.(type) {
			case *ast.CallExpr:
				name, args := "", n.Args
				switch fun := n.Fun.(type) {
				case *ast.SelectorExpr:
					name = fun.Sel.Name
					if of, ok := fun.X.(*ast.SelectorExpr); name == "Boot" && (!ok || of.Sel.Name != "Runtime") {
						name = "" // a store's
					}
				case *ast.Ident:
					name = fun.Name
				}
				starts = starts || !front && (slices.Contains([]string{"Boot", "DecodeUp", "WarmApp", "swap", "move"}, name) ||
					name == "Up" && len(args) == 0 || slices.ContainsFunc(args, decodesUp))
				starts = starts || front && slices.Contains([]string{"cli", "call"}, name) && len(args) > 1 && isUp(args[1])
			case *ast.CompositeLit:
				starts = starts || front && len(n.Elts) > 0 && isUp(n.Elts[0])
			}
			return true
		})
		if starts {
			found = append(found, f.Name.Name)
		}
	}
	return found
}

// decodesUp: the decoder is handed on, to be called there.
func decodesUp(e ast.Expr) bool {
	field, ok := e.(*ast.SelectorExpr)
	return ok && field.Sel.Name == "DecodeUp"
}

func isUp(e ast.Expr) bool {
	word, ok := e.(*ast.BasicLit)
	return ok && word.Value == `"up"`
}

func TestEveryPlaceThatStartsADeviceIsAskedForItsLocalhost(t *testing.T) {
	t.Parallel()
	files, found, tests := token.NewFileSet(), map[string]bool{}, map[string]bool{}
	for _, root := range []string{"service", "cli"} {
		err := filepath.WalkDir(filepath.Join("..", root), func(path string, d fs.DirEntry, err error) error {
			if err != nil || d.IsDir() || !strings.HasSuffix(path, ".go") {
				return err
			}
			file, err := parser.ParseFile(files, path, nil, parser.SkipObjectResolution)
			if err != nil {
				return err
			}
			rel := filepath.ToSlash(strings.TrimPrefix(path, "../"))
			if strings.HasSuffix(path, "_test.go") {
				for _, d := range file.Decls {
					if f, ok := d.(*ast.FuncDecl); ok {
						tests[filepath.Dir(rel)+" "+f.Name.Name] = true
					}
				}
				return nil
			}
			for _, name := range startsIn(file, root == "cli") {
				found[rel+" "+name] = true
			}
			return nil
		})
		if err != nil {
			t.Fatal(err)
		}
	}
	for _, place := range slices.Sorted(maps.Keys(found)) {
		test, known := deviceStarts[place]
		switch {
		case !known:
			t.Errorf("%s starts a device or puts one in another's place: say in deviceStarts which test asks whether its wall is still there (service.Request.StandsIn)", place)
		case test == "" && !strings.HasPrefix(place, "cli/"):
			t.Errorf("%s has no test", place)
		case test != "" && !tests[filepath.Dir(strings.Fields(place)[0])+" "+test]:
			t.Errorf("%s: there is no %s beside it", place, test)
		}
	}
	for place := range deviceStarts {
		if !found[place] {
			t.Errorf("%s starts no device any more", place)
		}
	}
}
