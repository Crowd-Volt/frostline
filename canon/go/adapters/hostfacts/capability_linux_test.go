package hostfacts

import (
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"testing"

	"frostline/domain/capability"
)

// The XCTest files are there when setup put additions-xct in machine.json, as `test xctest` reads it; a box with no machine.json
// is not set up, and one whose machine.json cannot be read is a fact the box could not tell.
func TestXCTestFilesReadsMachineJSON(t *testing.T) {
	t.Parallel()
	state := t.TempDir()
	if f := xctestFiles(state); !f.Known || f.OK || !strings.Contains(f.Saw, "not set up") {
		t.Fatalf("no machine.json: %+v", f)
	}
	write := func(text string) {
		if err := os.WriteFile(filepath.Join(state, "machine.json"), []byte(text), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	write(`{"derived":{"base":{}}}`)
	if f := xctestFiles(state); !f.Known || f.OK || !strings.Contains(f.Step.Said("").Hint, "--xctest-platform") {
		t.Fatalf("no XCTest files: %+v", f)
	}
	write(`{"derived":{"additions-xct":{"xctest":{"version":"26.6"}}}}`)
	if f := xctestFiles(state); !f.Known || !f.OK {
		t.Fatalf("XCTest files: %+v", f)
	}
	write(`[`)
	if f := xctestFiles(state); f.Known {
		t.Fatalf("an unreadable record: %+v", f)
	}
}

// The shader tools are flmsl_service.TOOLS on PATH: one missing names it and the packages to install.
func TestShaderToolsFactNamesWhatIsMissing(t *testing.T) {
	t.Parallel()
	all := func(string) (string, error) { return "/usr/bin/x", nil }
	if f := shaderToolsFact(all); !f.Known || !f.OK {
		t.Fatalf("%+v", f)
	}
	noOpt := func(name string) (string, error) {
		if name == "opt-19" {
			return "", errors.New("not found")
		}
		return "/usr/bin/" + name, nil
	}
	if f := shaderToolsFact(noOpt); f.OK || !strings.Contains(f.Saw, "not installed: opt-19 ") || f.Step.Said("").Next != "sudo apt install clang-19 llvm-19 llvm-19-dev" {
		t.Fatalf("%+v", f)
	}
}

// runtimeServices is every launchd service the kit's default runtime record lists, plus the launcher's demand jobs, and the
// launcher's variant tokens: what the catalog's Services, Missing and Off are checked against.
func runtimeServices(t *testing.T) (services map[string]bool, launcher string, tokens map[string]bool) {
	t.Helper()
	stack := filepath.Join("..", "..", "..", "stack")
	files, err := filepath.Glob(filepath.Join(stack, "runtimes", "ios-*.json"))
	if err != nil || len(files) == 0 {
		t.Fatalf("no runtime records under %s: %v", stack, err)
	}
	services = map[string]bool{}
	defaults := 0
	for _, f := range files {
		data, readErr := os.ReadFile(f) //nolint:gosec // test: the repository's own runtime records
		if readErr != nil {
			t.Fatal(readErr)
		}
		var rec struct {
			Daemons map[string][]struct {
				Service string `json:"service"`
			} `json:"daemons"`
			Default bool `json:"default"`
		}
		if decodeErr := json.Unmarshal(data, &rec); decodeErr != nil {
			t.Fatalf("%s: %v", f, decodeErr)
		}
		if !rec.Default {
			continue
		}
		defaults++
		for _, list := range rec.Daemons {
			for _, d := range list {
				services[d.Service] = true
			}
		}
	}
	if defaults != 1 {
		t.Fatalf("want one default runtime record, found %d", defaults)
	}
	data, err := os.ReadFile(filepath.Join(stack, "runner", "launch.py")) //nolint:gosec // test: the repository's launcher
	if err != nil {
		t.Fatal(err)
	}
	launcher = string(data)
	quoted := regexp.MustCompile(`'(com\.apple\.[A-Za-z0-9.]+)'`)
	_, jobs, found := strings.Cut(launcher, "\nSYSTEM_DEMAND_JOBS = (")
	if !found {
		t.Fatal("launch.py has no SYSTEM_DEMAND_JOBS tuple")
	}
	for line := range strings.Lines(jobs) { // the tuple's lines, comments left out, to the line that closes it
		code, _, _ := strings.Cut(line, "#")
		for _, m := range quoted.FindAllStringSubmatch(code, -1) {
			services[m[1]] = true
		}
		if strings.HasSuffix(strings.TrimSpace(code), ")") {
			break
		}
	}
	tokens = map[string]bool{}
	for _, set := range []string{"ACCEPTED_TOKENS", "SERVICE_TOKENS"} {
		body := regexp.MustCompile(`(?s)\n` + set + ` = frozenset\(\{(.*?)\}\)`).FindStringSubmatch(launcher)
		if body == nil {
			t.Fatalf("launch.py has no %s", set)
		}
		for _, m := range regexp.MustCompile(`'([a-z0-9]+)'`).FindAllStringSubmatch(body[1], -1) {
			tokens[m[1]] = true
		}
	}
	return services, launcher, tokens
}

// heldBack are the services of iOS that an app's question does not start (runtime/ui-runtime-inputs/service_table.py). Every other one that the
// runtime has starts when the app asks for it, unless the launch has noappsvc.
func heldBack(t *testing.T) map[string]bool {
	t.Helper()
	data, err := os.ReadFile(filepath.Join("..", "..", "..", "..", "runtime", "ui-runtime-inputs", "service_table.py")) //nolint:gosec // test: the repository's file
	if err != nil {
		t.Fatal(err)
	}
	held := map[string]bool{}
	for _, list := range []string{"NEVER", "PLAYED", "EVERY_START"} {
		_, body, found := strings.Cut(string(data), "\n"+list+" = {\n")
		body, _, closed := strings.Cut(body, "\n}\n")
		if !found || !closed {
			t.Fatalf("service_table.py has no %s", list)
		}
		for _, m := range regexp.MustCompile(`(?m)^    '([^']+)': `).FindAllStringSubmatch(body, -1) {
			held["com.apple."+m[1]] = true
		}
	}
	return held
}

// commandPaths are the operations of the command catalog (canon/stack/tools/verbs.json), by path ("device push").
func commandPaths(t *testing.T) map[string]bool {
	t.Helper()
	data, err := os.ReadFile(filepath.Join("..", "..", "..", "stack", "tools", "verbs.json")) //nolint:gosec // test: the repository's catalog
	if err != nil {
		t.Fatal(err)
	}
	var catalog struct {
		Operations map[string]json.RawMessage `json:"operations"`
	}
	if err := json.Unmarshal(data, &catalog); err != nil || len(catalog.Operations) == 0 {
		t.Fatalf("verbs.json has no operations: %v", err)
	}
	out := make(map[string]bool, len(catalog.Operations))
	for path := range catalog.Operations {
		out[path] = true
	}
	return out
}

// The catalog says what the kit holds: a service it names as provided is one the runtime record or the launcher's demand jobs
// list, or one that starts when the app asks for it (and then noappsvc switches it off); a service it names as missing appears in neither
// (nor anywhere in the launcher) and is held back from the app's question, and an off switch is a token the
// launcher accepts, and a command an unsupported entry waits for (NoVerb) is not yet in the command catalog. A runtime or a
// command that changes one of them fails here until the catalog says so.
func TestCapabilityCatalogMatchesTheKit(t *testing.T) {
	services, launcher, tokens := runtimeServices(t)
	verbs, held := commandPaths(t), heldBack(t)
	for _, c := range capability.Catalog() {
		if c.NoVerb != "" && verbs[c.NoVerb] {
			t.Errorf("%s is unsupported for want of %q, which the command catalog now has: update the entry", c.Name, c.NoVerb)
		}
		for _, s := range c.Services {
			switch {
			case services[s]:
			case held[s]:
				t.Errorf("%s names %s as provided, but service_table.py holds it back", c.Name, s)
			case !slices.Contains(c.Off, "noappsvc"):
				t.Errorf("%s names %s as provided, which starts with the app's question alone: noappsvc switches it off", c.Name, s)
			}
		}
		for _, s := range c.Missing {
			if services[s] || strings.Contains(launcher, "'"+s+"'") || strings.Contains(launcher, `"`+s+`"`) {
				t.Errorf("%s names %s as missing, but this kit hosts it: update the catalog", c.Name, s)
			}
			if !held[s] {
				t.Errorf("%s names %s as missing, but it starts when an app asks for it: update the catalog", c.Name, s)
			}
			if c.Status != capability.Unsupported {
				t.Errorf("%s lacks %s but is %s", c.Name, s, c.Status)
			}
		}
		for _, off := range c.Off {
			if !tokens[off] {
				t.Errorf("%s is switched off by %q, a token the launcher does not accept", c.Name, off)
			}
		}
	}
}

// ALPHA-KNOWN-ISSUES.md lists every capability name under its status, as the catalog has it.
func TestKnownIssuesListsTheCapabilities(t *testing.T) {
	t.Parallel()
	data, err := os.ReadFile(filepath.Join("..", "..", "..", "docs", "ALPHA-KNOWN-ISSUES.md")) //nolint:gosec // test: the repository's doc
	if err != nil {
		t.Fatal(err)
	}
	_, section, _ := strings.Cut(string(data), "\n## Check what a test needs first\n")
	section, _, _ = strings.Cut(section, "\n## ")
	listed := map[string]capability.Status{}
	var status capability.Status
	for line := range strings.Lines(section) {
		if head, rest, found := strings.Cut(strings.TrimPrefix(line, "- "), ": "); found && strings.HasPrefix(line, "- ") {
			status, line = capability.Status(head), rest
		} else if !strings.HasPrefix(line, "  ") {
			continue
		}
		line = regexp.MustCompile(`\([^)]*\)`).ReplaceAllString(line, "")
		for word := range strings.SplitSeq(line, ",") {
			if name := strings.TrimSpace(word); name != "" {
				listed[name] = status
			}
		}
	}
	for _, c := range capability.Catalog() {
		if listed[c.Name] != c.Status {
			t.Errorf("ALPHA-KNOWN-ISSUES.md lists %s as %q; the catalog says %s", c.Name, listed[c.Name], c.Status)
		}
		delete(listed, c.Name)
	}
	for name := range listed {
		t.Errorf("ALPHA-KNOWN-ISSUES.md lists %s, which the catalog lacks", name)
	}
}
