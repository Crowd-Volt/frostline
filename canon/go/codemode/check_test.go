package codemode

import (
	"flag"
	"os"
	"regexp"
	"slices"
	"strings"
	"testing"
)

var updateCheckTypes = flag.Bool("update", false, "rewrite canon/stack/tools/fl.d.ts and testdata/fl.check.d.ts from the catalog")

func checkTypes(t *testing.T) string {
	t.Helper()
	surface, err := Load(nil)
	if err != nil {
		t.Fatal(err)
	}
	text, err := surface.CheckTypes()
	if err != nil {
		t.Fatal(err)
	}
	return text
}

// fl.d.ts is the one rendering of the catalog's declarations: the kit ships it and the MCP server serves the same Types().
// This test is its generator (go test ./codemode -run TypesFile -update, in canon/go).
func TestTypesFileIsCurrent(t *testing.T) {
	const file = "../../stack/tools/fl.d.ts"
	surface, err := Load(nil)
	if err != nil {
		t.Fatal(err)
	}
	got := surface.Types()
	if *updateCheckTypes {
		if writeErr := os.WriteFile(file, []byte(got), 0o644); writeErr != nil { //nolint:gosec // a source file
			t.Fatal(writeErr)
		}
	}
	want, err := os.ReadFile(file)
	if err != nil {
		t.Fatal(err)
	}
	if got != string(want) {
		t.Fatalf("Types() differs from canon/stack/tools/fl.d.ts (go test ./codemode -run TypesFile -update):\n%s", firstDifference(got, string(want)))
	}
}

// The golden file is what the pre-run type check reads, so a catalog change shows its effect in review.
func TestCheckTypesMatchTheGoldenFile(t *testing.T) {
	got := checkTypes(t)
	if *updateCheckTypes {
		if err := os.WriteFile("testdata/fl.check.d.ts", []byte(got), 0o644); err != nil { //nolint:gosec // a source file
			t.Fatal(err)
		}
	}
	want, err := os.ReadFile("testdata/fl.check.d.ts")
	if err != nil {
		t.Fatal(err)
	}
	if got != string(want) {
		t.Fatalf("CheckTypes() differs from testdata/fl.check.d.ts (go test ./codemode -run CheckTypes -update):\n%s", firstDifference(got, string(want)))
	}
}

func TestCheckTypesHaveOneSignaturePerMethod(t *testing.T) {
	surface, err := Load(nil)
	if err != nil {
		t.Fatal(err)
	}
	text := checkTypes(t)
	opened := regexp.MustCompile(`^interface (Frostline(?:Device|\w+Namespace)) \{$`)
	method := regexp.MustCompile(`^  (\w+)\(`)
	seen := map[string]int{}
	owner := ""
	for line := range strings.SplitSeq(text, "\n") {
		if m := opened.FindStringSubmatch(line); m != nil {
			owner = m[1]
		} else if line == "}" {
			owner = ""
		} else if m := method.FindStringSubmatch(line); m != nil && owner != "" {
			seen[owner+"."+m[1]]++
		}
	}
	if len(seen) != len(surface.documented()) {
		t.Errorf("%d methods declared, %d documented", len(seen), len(surface.documented()))
	}
	for name, count := range seen {
		want := 1
		switch name {
		case "FrostlineDevice.wait": // the predicate form is its own signature
			want = 2
		case "FrostlineDevice.on": // the two forms that create a name must not widen the names the others take
			want = 3
		case "FrostlineDevice.when": // each event's handler gets its own event's type
			want = 5
		}
		if count != want {
			t.Errorf("%s has %d signatures, want %d", name, count, want)
		}
	}
	for _, line := range []string{
		"  up(app: UpArguments | string, options?: UpOptions): FrostlineLifecycle;",
		"  swipe(x1: SwipeArguments | number, y1?: number, x2?: number, y2?: number, ms?: number): FrostlineAction;",
		"  watch(options: WatchOptions): FrostlineWatch;",
		"  status(options?: Record<string, never>): FrostlineLifecycle;",
		"  wait(predicate: () => unknown, options?: { timeout?: number; every?: number }): FrostlineWait;",
	} {
		if !strings.Contains(text, line+"\n") {
			t.Errorf("missing %q", line)
		}
	}
}

// d.motion.analyze({capture: d.motion.stop()}) works at run time (the prelude passes the path on), so both files say it.
func TestMotionReadersTakeWhatMotionStopReturns(t *testing.T) {
	surface, err := Load(nil)
	if err != nil {
		t.Fatal(err)
	}
	for name, text := range map[string]string{"fl.d.ts": surface.Types(), "fl.check.d.ts": checkTypes(t)} {
		readers := 0
		for line := range strings.SplitSeq(text, "\n") {
			if strings.Contains(line, "capture?:") {
				readers++
				if !strings.Contains(line, "capture?: string | { capture: string }") {
					t.Errorf("%s: %s", name, line)
				}
			}
		}
		if readers == 0 {
			t.Errorf("%s declares no capture option", name)
		}
	}
}

func TestMergedOptionsAcceptEveryKeyOfEverySignature(t *testing.T) {
	declared, params, err := mergeSignatures("M", []string{
		"a: string, options?: { x?: number; y: string }", "a: string, options: { y: boolean; z: number }",
	})
	if err != nil {
		t.Fatal(err)
	}
	if want := []string{"type MOptions = { x?: number; y: string | boolean; z?: number };"}; !slices.Equal(declared, want) {
		t.Errorf("declared %q", declared)
	}
	if params != "a: string, options?: MOptions" {
		t.Errorf("params %q", params)
	}
	if got := splitTop("a: () => void, b: Map<string, number>", ','); !slices.Equal(got, []string{"a: () => void", "b: Map<string, number>"}) {
		t.Errorf("splitTop %q", got)
	}
	if _, _, err := mergeSignatures("M", []string{"not a signature"}); err == nil {
		t.Error("a signature without a typed name merged")
	}
}

// The aliases the check accepts are the ones the worker renames.
func TestCheckAliasesAreTheWorkersOwn(t *testing.T) {
	prelude, err := os.ReadFile("../../stack/tools/prelude.js")
	if err != nil {
		t.Fatal(err)
	}
	renames := regexp.MustCompile(`alias\(path, args, "(\w+)", "(\w+)"\)`).FindAllStringSubmatch(string(prelude), -1)
	if len(renames) == 0 {
		t.Fatal("the prelude renames nothing: delete workerAliases")
	}
	accepted := ""
	for _, signatures := range workerAliases {
		accepted += strings.Join(signatures, " ")
	}
	for _, rename := range renames {
		if !regexp.MustCompile(`\b` + rename[1] + `\??:`).MatchString(accepted) {
			t.Errorf("the worker accepts %q for %q and the check does not", rename[1], rename[2])
		}
	}
}
