package main

import (
	"io"
	"os"
	"syscall"
	"testing"
	"time"
)

// A starved DisplayHost can stay mid-update longer than captureNoRecord. A record that is there but torn, or a copy into
// the frame file still in progress, is waited for within the capture's own time; only a missing record ends early (#2835's
// rule for frostline_demand, here for the worker's capture).
var stalled = captureNoRecord * 3 / 2

func TestATornActivityRecordIsWaitedForWithinTheCapturesOwnTime(t *testing.T) {
	f := newFixture(t)
	f.start(t)
	dh := startDisplayHost(t, f.frames, 402*874*4)
	dh.tornAct.Store(true)
	dh.publish(0)
	done := make(chan struct{})
	go func() { // DisplayHost finishes its update after the stall
		defer close(done)
		time.Sleep(stalled)
		dh.tornAct.Store(false)
		dh.publish(0)
	}()
	t.Cleanup(func() { <-done })
	r, fd := captureCall(t, f, 2, capParams(t, f, 5000))
	res, ok := r["result"].(map[string]any)
	if !ok || fd < 0 {
		t.Fatalf("a record torn for %v ended a 5 s capture: %v", stalled, r)
	}
	_ = syscall.Close(fd)
	if rc := res["receipt"].(map[string]any); !ahead(uint64(rc["served"].(float64)), uint64(rc["request"].(float64))) {
		t.Fatalf("%v", rc)
	}
}

func TestACopyStillInProgressIsWaitedForWithinTheCapturesOwnTime(t *testing.T) {
	f := newFixture(t)
	f.start(t)
	size := 402 * 874 * 4
	dh := startDisplayHost(t, f.frames, size)
	dh.draw(0x5a)
	dh.publish(7)
	dh.silent.Store(true)
	dh.mu.Lock() // a copy into the frame file begins: FLPR odd, and stays odd for the stall
	dh.prSeq.Add(1)
	dh.writePR()
	done := make(chan struct{})
	go func() {
		defer close(done)
		time.Sleep(stalled)
		dh.prSeq.Add(1)
		dh.writePR()
		dh.mu.Unlock()
	}()
	t.Cleanup(func() { <-done })
	p := capParams(t, f, 5000)
	p["held"] = true
	r, fd := captureCall(t, f, 2, p)
	if _, ok := r["result"].(map[string]any); !ok || fd < 0 {
		t.Fatalf("a copy in progress for %v ended a 5 s capture: %v", stalled, r)
	}
	file := os.NewFile(uintptr(fd), "frame")
	defer func() { _ = file.Close() }()
	if data, err := io.ReadAll(file); err != nil || len(data) != size || data[0] != 0x5a {
		t.Fatalf("%d bytes, %v", len(data), err)
	}
}
