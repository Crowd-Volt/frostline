package service

import (
	"testing"
	"time"

	"frostline/domain/model"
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
		args  Args
		ms    int64
		scale model.TimeScale
		want  time.Duration
	}{
		{flagsOnly{"return"}, 0, 1, 60 * time.Second},
		{waits, 0, 1, 660 * time.Second},
		{waits, 1000, 4, time.Second},
		// REVIEW-1764b N1: --expect-timeout is app time. At scale 4, 160 app s is 640 wall s; at 20, 40 app s is 800.
		{waits, 0, 4, 2460 * time.Second},
		{waits, 0, 20, 60*time.Second + time.Hour},
		{waits, 0, 0, 660 * time.Second},
		{flagsOnly{"return"}, 0, 20, 60 * time.Second},
	} {
		start := time.Unix(123, 0)
		scale := func() model.TimeScale { return c.scale }
		if got := awaitedDeadline(start, c.ms, &verb, c.args, scale).Sub(start); got != c.want {
			t.Fatalf("%v, %d ms, scale %d: %s, want %s", c.args.Flags(), c.ms, c.scale, got, c.want)
		}
	}
}

type flagsOnly []string

func (f flagsOnly) Argv() []string  { return f }
func (f flagsOnly) Flags() []string { return f }
func (flagsOnly) Force() bool       { return false }
func (flagsOnly) Sub() string       { return "" }
