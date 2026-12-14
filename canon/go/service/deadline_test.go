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
	gesture := Verb{Impl: ImplLegacy, Guard: Guard{DefaultDeadlineS: &short}}
	for _, c := range []struct {
		verb *Verb
		ms   int64
		want time.Duration
	}{
		{&legacy, 0, 600 * time.Second},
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
func (flagsOnly) Sub() string       { return "" }

// A `wait --for CONDITION --timeout S` bounds itself; the call deadline must not be the verb's shorter default. 4.38.26's
// canary: `wait --for cache-ready --timeout 2400` after an update ended at 300 s with error deadline while the cache built.
func TestAConditionWaitGetsItsOwnTimeout(t *testing.T) {
	cat := catalog(t)
	short := 300.0
	verb := Verb{Name: "wait", Impl: ImplGo, Guard: Guard{DefaultDeadlineS: &short}}
	for _, c := range []struct {
		raw  string
		ms   int64
		want time.Duration
	}{
		{`{"cond":["cache-ready"],"timeout":2400}`, 0, 2430 * time.Second},
		{`{"cond":["file","/tmp/x"],"timeout":330}`, 0, 360 * time.Second},
		{`{"cond":["cache-ready"],"timeout":60}`, 0, 300 * time.Second},
		{`{"cond":["cache-ready"]}`, 0, 300 * time.Second},
		{`{"cond":["cache-ready"],"timeout":2400}`, 5000, 5 * time.Second},
		{`{"label":"Done","timeout":900}`, 0, 300 * time.Second}, // a label's --timeout is app time: not this rule
		{`{"cond":["cache-ready"],"timeout":1e12}`, 0, 24*time.Hour + 30*time.Second},
	} {
		args, err := SchemaDecoder(cat, "wait")([]byte(c.raw))
		if err != nil || args == nil {
			t.Fatalf("%s: %v", c.raw, err)
		}
		start := time.Unix(123, 0)
		if got := awaitedDeadline(start, c.ms, &verb, args, func() model.TimeScale { return 1 }).Sub(start); got != c.want {
			t.Fatalf("%s, %d ms: %s, want %s", c.raw, c.ms, got, c.want)
		}
	}
}

// `down --timeout S` bounds its own waits by S, so the call must not end first at the verb's default.
func TestADownGetsItsOwnTimeout(t *testing.T) {
	cat := catalog(t)
	short := 300.0
	verb := Verb{Name: "down", Impl: ImplGo, Guard: Guard{DefaultDeadlineS: &short}}
	for _, c := range []struct {
		raw  string
		ms   int64
		want time.Duration
	}{
		{`{"all":true,"timeout":600}`, 0, 660 * time.Second},
		{`{"timeout":600}`, 0, 660 * time.Second},
		{`{"all":true}`, 0, 300 * time.Second},
		{`{"timeout":10}`, 0, 300 * time.Second},
		{`{"timeout":600}`, 5000, 5 * time.Second},
	} {
		args, err := SchemaDecoder(cat, "down")([]byte(c.raw))
		if err != nil || args == nil {
			t.Fatalf("%s: %v", c.raw, err)
		}
		start := time.Unix(123, 0)
		if got := awaitedDeadline(start, c.ms, &verb, args, func() model.TimeScale { return 1 }).Sub(start); got != c.want {
			t.Fatalf("%s, %d ms: %s, want %s", c.raw, c.ms, got, c.want)
		}
	}
}

// DESIGN-density-6-admission §9c: an `up` may wait in the box's own line (--queue S, else 600 s) and, with --queue S, a team
// box's line after it; its call does not end first at the verb's default. A caller's own --deadline stays its bound.
func TestAnUpGetsItsWaitInLine(t *testing.T) {
	cat := catalog(t)
	short := 300.0
	verb := Verb{Name: "up", Impl: ImplGo, Guard: Guard{DefaultDeadlineS: &short}}
	for _, c := range []struct {
		raw  string
		ms   int64
		want time.Duration
	}{
		{`{}`, 0, 900 * time.Second},
		{`{"queue":100}`, 0, 500 * time.Second},
		{`{"queue":5000}`, 0, 3900 * time.Second},
		{`{}`, 5000, 5 * time.Second},
	} {
		args, err := SchemaDecoder(cat, "up")([]byte(c.raw))
		if err != nil || args == nil {
			t.Fatalf("%s: %v", c.raw, err)
		}
		start := time.Unix(123, 0)
		if got := awaitedDeadline(start, c.ms, &verb, args, func() model.TimeScale { return 1 }).Sub(start); got != c.want {
			t.Fatalf("%s, %d ms: %s, want %s", c.raw, c.ms, got, c.want)
		}
	}
}
