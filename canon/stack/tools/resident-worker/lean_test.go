package main

import (
	"math"
	"runtime"
	"runtime/debug"
	"testing"
)

// A resident is a wait: one P, and no memory limit or GC target that would keep the collector running while it idles.
func TestLeanRunsOnOnePWithTheDefaultCollector(t *testing.T) {
	procs := runtime.GOMAXPROCS(0)
	defer runtime.GOMAXPROCS(procs)
	percent := debug.SetGCPercent(100)
	defer debug.SetGCPercent(percent)
	lean()
	if got := runtime.GOMAXPROCS(0); got != 1 {
		t.Fatalf("GOMAXPROCS = %d, want 1", got)
	}
	if got := debug.SetGCPercent(100); got != 100 {
		t.Fatalf("lean changed the GC target to %d", got)
	}
	if got := debug.SetMemoryLimit(-1); got != math.MaxInt64 {
		t.Fatalf("lean set a memory limit of %d", got)
	}
}
