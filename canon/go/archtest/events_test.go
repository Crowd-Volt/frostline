package archtest

import (
	"go/ast"
	"go/parser"
	"go/token"
	"io/fs"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
)

// samplerPackage is the one package that may sleep, tick or re-arm a timer in a loop. Everything else waits on an event
// (pidfd, inotify, a blocking flock, a channel, a protocol reply) or asks the sampler, which makes the caller say why there
// is no event (ENGINE-DESIGN, addendum 12-01: "no implicit state machines, no IPC polling").
const samplerPackage = "internal/sampler"

// pollLedger is the polls that are still in the code, by file and function, each with the census row (inbox/go-core/FROM-E0c.md)
// that says what it waits for and what replaces it. A poll that is not here fails the build; an entry whose poll is gone fails it
// too, so the list can only shrink. It is the list of what the core still looks at again and again.
var pollLedger = map[string]string{ //nolint:gochecknoglobals // a ledger that only shrinks
	"service/verbs/lifecycle/up.go:wait":    "R8: up waits on the session record by a look every quarter second",
	"service/verbs/lifecycle/wait.go:sleep": "R5, R7: wait --for polls the session record, and a Python step each second for file, run, cache and background",
	"service/verbs/input/input.go:sleep":    "D2-D7: the type, tap-label and scroll verbs pause between looks at the screen",
}

// TestNoPollingOutsideTheSampler fails on a sleep, a ticker or a timer re-armed in a loop anywhere in the product code.
//
//   - time.Sleep, time.NewTicker and time.Tick are refused outside the sampler: they exist only to look again later.
//   - time.After and time.NewTimer are deadlines when they sit in a select that runs once, and they stay allowed there. Inside a
//     for or range body they are a retry or poll loop and are refused: use sampler.Until, Wake, Heartbeat or Backoff.
//   - sampler.Pause and sampler.PauseOrWake in a for or range body are the same loop with the timer one call away: refused,
//     unless the function is in pollLedger.
//   - A function called sleep, pause, wait, nap or delay that makes a timer or calls sampler.Pause is a sleep in disguise (the
//     loop that calls it has no timer of its own to see): refused unless it is in pollLedger.
func TestNoPollingOutsideTheSampler(t *testing.T) {
	root := os.DirFS("..")
	files := token.NewFileSet()
	seen := map[string]bool{}
	err := fs.WalkDir(root, ".", func(path string, entry fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		if entry.IsDir() {
			if path != "." && (strings.HasPrefix(entry.Name(), ".") ||
				entry.Name() == "testdata" || entry.Name() == "vendor" || entry.Name() == "tools") ||
				within(path, samplerPackage) || pollTestSupport[path] {
				return fs.SkipDir
			}
			return nil
		}
		if !strings.HasSuffix(path, ".go") || strings.HasSuffix(path, "_test.go") || strings.HasSuffix(path, "_gen.go") {
			return nil
		}
		source, err := fs.ReadFile(root, path)
		if err != nil {
			return err
		}
		file, err := parser.ParseFile(files, filepath.ToSlash(path), source, parser.SkipObjectResolution)
		if err != nil {
			return err
		}
		for _, f := range pollingIn(files, file) {
			key := filepath.ToSlash(path) + ":" + f.function
			if _, listed := pollLedger[key]; listed {
				seen[key] = true
				continue
			}
			t.Errorf("%s: %s (in %s)", f.at, f.what, f.function)
		}
		return nil
	})
	if err != nil {
		t.Fatal(err)
	}
	for key, row := range pollLedger {
		if !seen[key] {
			t.Errorf("pollLedger lists %s (%s), which no longer polls: delete the entry", key, row)
		}
	}
}

// pollTestSupport are the packages of test helpers that live outside _test.go files: not product code.
var pollTestSupport = map[string]bool{ //nolint:gochecknoglobals // a fixed list
	"adapters/guest/guesttest": true, "domain/domaintest": true, "service/servicetest": true, "domain/redact/redacttest": true,
}

// poll is one finding of the rule.
type poll struct{ at, what, function string }

// pollingIn lists the polling calls of one file.
func pollingIn(files *token.FileSet, file *ast.File) []poll {
	timeName, samplerName := importName(file, "time"), importName(file, "frostline/internal/sampler")
	if timeName == "" && samplerName == "" {
		return nil
	}
	var found []poll
	var visit func(node ast.Node, inLoop bool, function string)
	visit = func(node ast.Node, inLoop bool, function string) {
		ast.Inspect(node, func(n ast.Node) bool {
			switch n := n.(type) {
			case *ast.FuncDecl:
				if n.Body == nil {
					return false
				}
				if sleepName(n.Name.Name) && makesWait(n.Body, timeName, samplerName) {
					found = append(found, poll{files.Position(n.Pos()).String(), n.Name.Name + " is a sleep helper; use an event, or the sampler", n.Name.Name})
				}
				visit(n.Body, false, n.Name.Name)
				return false
			case *ast.ForStmt:
				for _, part := range []ast.Node{n.Init, n.Cond} {
					if part != nil {
						visit(part, inLoop, function)
					}
				}
				if n.Post != nil {
					visit(n.Post, true, function)
				}
				visit(n.Body, true, function)
				return false
			case *ast.RangeStmt:
				visit(n.X, inLoop, function)
				visit(n.Body, true, function)
				return false
			case *ast.CallExpr:
				selector, ok := n.Fun.(*ast.SelectorExpr)
				if !ok {
					return true
				}
				pkg, ok := selector.X.(*ast.Ident)
				if !ok {
					return true
				}
				at := files.Position(n.Pos()).String()
				switch {
				case pkg.Name == timeName && timeName != "":
					switch selector.Sel.Name {
					case "Sleep", "NewTicker", "Tick":
						found = append(found, poll{at, "time." + selector.Sel.Name + " polls; wait for an event or ask internal/sampler", function})
					case "After", "NewTimer":
						if inLoop {
							found = append(found, poll{at, "time." + selector.Sel.Name + " in a loop is a poll or a retry; use sampler.Until, Wake, Heartbeat or Backoff", function})
						}
					}
				case pkg.Name == samplerName && samplerName != "":
					if inLoop && (selector.Sel.Name == "Pause" || selector.Sel.Name == "PauseOrWake") {
						found = append(found, poll{at, "sampler." + selector.Sel.Name + " in a loop is a poll; wait for the event, or use sampler.Until, Wake or Backoff", function})
					}
				}
			}
			return true
		})
	}
	visit(file, false, "")
	return found
}

// sleepName says whether a function's name is that of a wait-a-bit helper.
func sleepName(name string) bool {
	switch strings.ToLower(name) {
	case "sleep", "pause", "wait", "nap", "delay":
		return true
	}
	return false
}

// makesWait says whether a body calls time.NewTimer, time.After or time.Sleep, or the sampler's Pause or PauseOrWake.
func makesWait(body *ast.BlockStmt, timeName, samplerName string) bool {
	found := false
	ast.Inspect(body, func(n ast.Node) bool {
		call, ok := n.(*ast.CallExpr)
		if !ok {
			return !found
		}
		sel, ok := call.Fun.(*ast.SelectorExpr)
		if !ok {
			return !found
		}
		pkg, ok := sel.X.(*ast.Ident)
		if !ok {
			return !found
		}
		switch {
		case timeName != "" && pkg.Name == timeName && (sel.Sel.Name == "NewTimer" || sel.Sel.Name == "After" || sel.Sel.Name == "Sleep"):
			found = true
		case samplerName != "" && pkg.Name == samplerName && (sel.Sel.Name == "Pause" || sel.Sel.Name == "PauseOrWake"):
			found = true
		}
		return !found
	})
	return found
}

// importName is the name the file gives the package at path, or "" when it does not import it.
func importName(file *ast.File, path string) string {
	for _, spec := range file.Imports {
		got, err := strconv.Unquote(spec.Path.Value)
		if err != nil || got != path {
			continue
		}
		if spec.Name != nil {
			return spec.Name.Name
		}
		if i := strings.LastIndex(path, "/"); i >= 0 {
			return path[i+1:]
		}
		return path
	}
	return ""
}

// TestThePollingRuleSeesWhatItIsFor feeds the rule code that polls and code that waits for a deadline.
func TestThePollingRuleSeesWhatItIsFor(t *testing.T) {
	cases := []struct {
		name, source string
		want         int
	}{
		{"a sleep", `package p; import "time"; func f() { time.Sleep(time.Second) }`, 1},
		{"a ticker", `package p; import "time"; func f() { t := time.NewTicker(time.Second); _ = t }`, 1},
		{"a tick", `package p; import "time"; func f() { _ = time.Tick(time.Second) }`, 1},
		{"a timer in a loop", `package p; import "time"; func f(c chan int) { for { select { case <-c: case <-time.After(time.Second): } } }`, 1},
		{"a timer in a range", `package p; import "time"; func f(c []int) { for range c { _ = time.NewTimer(time.Second) } }`, 1},
		{"a timer in a closure in a loop", `package p; import "time"; func f(c []int) { for range c { func() { _ = time.After(time.Second) }() } }`, 1},
		{"a deadline outside a loop", `package p; import "time"; func f(c chan int) { select { case <-c: case <-time.After(time.Second): } }`, 0},
		{"a deadline whose loop is only its header", `package p; import "time"; func f(n int) { for i := 0; i < n; i++ {}; _ = time.After(time.Second) }`, 0},
		{"a sleep helper", `package p; import "time"; func sleep(d time.Duration) { t := time.NewTimer(d); <-t.C }`, 1},
		{"a renamed time import", `package p; import clock "time"; func f() { clock.Sleep(1) }`, 1},
		{"a timer helper that is not a sleep", `package p; import "time"; func joinWithin(d time.Duration) { t := time.NewTimer(d); <-t.C }`, 0},
		{"no time import", `package p; func f() { Sleep(1) }`, 0},
		{"the sampler's pause in a loop", `package p; import "frostline/internal/sampler"; func f(n int) { for i := 0; i < n; i++ { _ = sampler.Pause(nil, 1) } }`, 1},
		{"the sampler's pause once", `package p; import "frostline/internal/sampler"; func f() { _ = sampler.Pause(nil, 1) }`, 0},
		{"the sampler's wake in a range", `package p; import "frostline/internal/sampler"; func f(c []int) { for range c { _ = sampler.PauseOrWake(nil, 1) } }`, 1},
		{"a sleep helper over the sampler", `package p; import "frostline/internal/sampler"; func pause(d int) { _ = sampler.Pause(nil, 1) }`, 1},
	}
	for _, c := range cases {
		files := token.NewFileSet()
		file, err := parser.ParseFile(files, "x.go", c.source, 0)
		if err != nil {
			t.Fatalf("%s: %v", c.name, err)
		}
		if got := pollingIn(files, file); len(got) != c.want {
			t.Errorf("%s: %d findings %v, want %d", c.name, len(got), got, c.want)
		}
	}
}
