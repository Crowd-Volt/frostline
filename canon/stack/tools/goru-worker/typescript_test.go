package main

import (
	"context"
	"strings"
	"testing"
	"time"
)

func TestTypeScriptRemovesTypesWithoutChecking(t *testing.T) {
	// This deliberately contradicts the annotation.
	result := stripTypeScript("interface Person { name: string }\n\nconst n: number = 'text';\n\nthrow Error(String(n))")
	js := result.Code
	positions, err := decodePositions(result.Map)
	if result.Error != "" || err != nil || strings.Contains(js, "interface") || strings.Contains(js, ": number") {
		t.Fatalf("strip types: %q (%v)", js, err)
	}
	stack := "Error\n    at <eval> (<input>:2:7)"
	if mapped := mapStack(stack, 100, positions); !strings.Contains(mapped, "at <anonymous> (<run>:5:") {
		t.Fatalf("mapped location: %s", mapped)
	}
}

func TestTypeScriptSyntaxErrorKeepsLine(t *testing.T) {
	result := stripTypeScript("\n\nconst n: = 0;")
	if !strings.HasPrefix(result.Error, "<run>:3:") {
		t.Fatalf("syntax diagnostic: %v", result.Error)
	}
}

func TestJavaScriptKeepsSource(t *testing.T) {
	const script = "\nconst n = 'text';"
	js, positions, err := prepareSource(context.Background(), script, "js")
	if err != nil || js != script || positions != nil {
		t.Fatalf("JavaScript passed through a transform: %q (%v)", js, err)
	}
	if got := mapStack("at <input>:2:8", 101, nil); got != "at <run>:2:8" {
		t.Fatalf("mapped location: %s", got)
	}
}

func TestAStackShowsTheScriptsFramesAndDropsThePreludes(t *testing.T) {
	stack := "TypeError: no\n    at usage (<cmdline>:57:20)\n    at f (<input>:3:5)\n    at <eval> (<input>:4:1)\n" +
		"    at <anonymous> (<cmdline>:101:38)\n    at <anonymous> (<cmdline>:101:1)\n"
	want := "TypeError: no\n    at f (<run>:3:5)\n    at <anonymous> (<run>:4:1)\n"
	if got := mapStack(stack, 101, nil); got != want {
		t.Fatalf("mapped stack:\n%s\nwant:\n%s", got, want)
	}
	// onboarding audit 12-16: a failed call's error, as an agent saw it on .41
	failed := "FrostlineError: no visible node labelled 'Tabs'\n    at FrostlineError (<cmdline>:447:27)\n    at checked (<cmdline>:481:87)\n" +
		"    at send (<cmdline>:512:69)\n    at invoke (<cmdline>:517:71)\n    at method (<cmdline>:894:56)\n    at <eval> (<input>:3:3)\n" +
		"    at <anonymous> (<cmdline>:901:1)\n"
	if got := mapStack(failed, 901, nil); got != "FrostlineError: no visible node labelled 'Tabs'\n    at <anonymous> (<run>:3:3)\n" {
		t.Fatalf("a failed call's stack:\n%s", got)
	}
	// a fault inside the prelude, with no frame of the script: its frames are where it happened
	inner := "TypeError: x\n    at usage (<cmdline>:57:20)\n    at <anonymous> (<cmdline>:101:1)\n"
	if got := mapStack(inner, 101, nil); got != "TypeError: x\n    at usage (<cmdline>:57:20)\n" {
		t.Fatalf("a prelude-only stack:\n%s", got)
	}
}

func TestAScriptsErrorNamesItsOwnLines(t *testing.T) {
	// the kit's prelude ends with a newline: the boot's line is where the boot is, not the source's last
	for _, prelude := range []string{testPrelude(), testPrelude() + "\n", testPrelude() + "\n// the end\n\n"} {
		result, _ := runWarm(t, prelude, 0, map[string]any{"Script": "const f = () => {\n  null.x;\n};\nf();"}, okAnswer)
		if result.Code != 1 || !strings.Contains(result.Output, "at f (<run>:2:") || !strings.Contains(result.Output, "at <anonymous> (<run>:4:") ||
			strings.Contains(result.Output, "<cmdline>") || strings.Contains(result.Output, "<input>") {
			t.Fatalf("prelude %q: code %d, stack %q", prelude, result.Code, result.Output)
		}
	}
}

func TestTypeScriptDelimiterBudgetPrecedesTransformation(t *testing.T) {
	source := strings.Repeat("const value = {}; // test fixture\n", 1000)
	_, _, err := prepareSource(context.Background(), source, "ts")
	if err == nil || !strings.Contains(err.Error(), "delimiter budget") {
		t.Fatalf("expected preflight budget rejection, got %v", err)
	}
}

func TestAStuckTransformStopsAtItsDeadlineAndRetiresTheWorker(t *testing.T) {
	release := make(chan struct{})
	defer close(release)
	transformTS = func(string) tsResult { <-release; return tsResult{} }
	defer func() { transformTS = stripTypeScript; mustRetire.Store(false) }()
	start := time.Now()
	_, _, err := prepareSource(context.Background(), "const n: number = 1", "ts")
	if err == nil || !strings.Contains(err.Error(), "TypeScript transform stopped") {
		t.Fatalf("stuck transform: %v", err)
	}
	if elapsed := time.Since(start); elapsed > 2*tsTransformDeadline {
		t.Fatalf("stopped after %v", elapsed)
	}
	if !mustRetire.Load() {
		t.Fatal("the worker would serve again with a transform still running")
	}
}

func TestAPanickingTransformIsAFailedRunNotACrash(t *testing.T) {
	transformTS = func(string) tsResult { panic("parser fault") }
	defer func() { transformTS = stripTypeScript }()
	if _, _, err := prepareSource(context.Background(), "const n: number = 1", "ts"); err == nil {
		t.Fatal("a parser panic was not reported")
	}
}
