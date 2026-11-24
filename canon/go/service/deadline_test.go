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
