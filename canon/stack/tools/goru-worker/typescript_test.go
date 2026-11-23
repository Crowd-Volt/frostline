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
	stack := "Error\n    at <anonymous> (<cmdline>:102:7)"
	if mapped := mapStack(stack, 100, positions); !strings.Contains(mapped, "<run>:5:") {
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
	if got := mapStack("at <cmdline>:103:8", 101, nil); got != "at <run>:2:8" {
		t.Fatalf("mapped location: %s", got)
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
