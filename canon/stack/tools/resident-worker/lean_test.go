package main

import (
	"math"
	"runtime"
	"runtime/debug"
	"testing"
)

var garbage []byte

// A resident is a wait: one P, garbage that is collected before it is worth a second look, and no memory limit, which kept the
// collector running while it idled.
func TestLeanRunsOnOnePAndHoldsLittleGarbage(t *testing.T) {
	procs := runtime.GOMAXPROCS(0)
	defer runtime.GOMAXPROCS(procs)
	percent := debug.SetGCPercent(100)
	defer debug.SetGCPercent(percent)
	lean()
	if got := runtime.GOMAXPROCS(0); got != 1 {
		t.Fatalf("GOMAXPROCS = %d, want 1", got)
	}
	if got := debug.SetMemoryLimit(-1); got != math.MaxInt64 {
		t.Fatalf("lean set a memory limit of %d", got)
	}
	var before, after runtime.MemStats
	runtime.ReadMemStats(&before)
	for range 5000 { // 10 MiB in pieces, as a loop that reads a folder makes them
		garbage = make([]byte, 2048)
	}
	runtime.ReadMemStats(&after)
	if n := after.NumGC - before.NumGC; n < 6 {
		t.Fatalf("10 MiB of garbage were collected %d times: it gathers for hours", n)
	}
}

func heapHeld() uint64 {
	var m runtime.MemStats
	runtime.ReadMemStats(&m)
	return m.HeapSys - m.HeapReleased
}

func TestSettledGivesTheGarbageOfATakeoverBack(t *testing.T) {
	garbage = make([]byte, 16<<20)
	for i := range garbage {
		garbage[i] = 1
	}
	full := heapHeld()
	garbage = nil
	settled()
	if left := heapHeld(); left+(15<<20) > full {
		t.Fatalf("%d of %d KiB of heap are still held", left>>10, full>>10)
	}
}
