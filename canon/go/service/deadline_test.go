package service

import (
	"testing"
	"time"
)

func TestLegacyWallDeadline(t *testing.T) {
	start := time.Unix(123, 0)
	short := 60.0
	legacy := Verb{Impl: ImplLegacy}
	flow := Verb{Name: "flow", Impl: ImplLegacy}
	gesture := Verb{Impl: ImplLegacy, Guard: Guard{DefaultDeadlineS: &short}}
	for _, c := range []struct {
		verb *Verb
		ms   int64
		want time.Duration
	}{
		{&legacy, 0, 600 * time.Second},
		{&flow, 0, 30 * time.Second},
		{&flow, 120_000, 30 * time.Second},
		{&flow, 1000, time.Second},
		{&gesture, 0, 60 * time.Second},
		{&gesture, 86400000, 600 * time.Second},
		{&gesture, 1000, time.Second},
	} {
		if got := callDeadline(start, c.ms, c.verb).Sub(start); got != c.want {
			t.Fatalf("duration %s for %d ms request, want %s", got, c.ms, c.want)
		}
	}
}

// REVIEW-1764 B1: stock Python gave a command 60 s plus twice what it asked for, so `--expect-timeout 90` was waited out. A
// Go swipe or key with a condition gets the legacy maximum; frostline expect bounds its own wait.
func TestAnInputWithAnExpectationIsNotCutAtTheVerbsDefault(t *testing.T) {
	short := 60.0
	verb := Verb{Name: "key", Impl: ImplGo, Guard: Guard{DefaultDeadlineS: &short}}
	waits := flagsOnly{"return", "--expect-visible=Results", "--expect-timeout=90"}
	for _, c := range []struct {
		args Args
		ms   int64
		want time.Duration
	}{
		{flagsOnly{"return"}, 0, 60 * time.Second},
		{waits, 0, 660 * time.Second},
		{waits, 1000, time.Second},
	} {
		start := time.Unix(123, 0)
		if got := awaitedDeadline(start, c.ms, &verb, c.args).Sub(start); got != c.want {
			t.Fatalf("%v, %d ms: %s, want %s", c.args.Flags(), c.ms, got, c.want)
		}
	}
}

type flagsOnly []string

func (f flagsOnly) Argv() []string  { return f }
func (f flagsOnly) Flags() []string { return f }
func (flagsOnly) Force() bool       { return false }
func (flagsOnly) Sub() string       { return "" }
