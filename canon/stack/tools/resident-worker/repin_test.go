package main

import (
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"syscall"
	"testing"
	"unsafe"
)

func ownCPUs(t *testing.T) []int {
	t.Helper()
	m, ok := affinity(os.Getpid())
	if !ok {
		t.Fatal("no affinity")
	}
	var cpus []int
	for c := range 64 * len(m) {
		if m[c/64]&(1<<(c%64)) != 0 {
			cpus = append(cpus, c)
		}
	}
	return cpus
}

// The follow step is asked for only when a process of the device is off its list: the same list asks nothing, another list
// does, and a process that has exited counts for nothing.
func TestRepinOnlyWhenAProcessIsOffTheList(t *testing.T) {
	cpus := ownCPUs(t)
	if len(cpus) < 2 {
		t.Skip("one CPU: no other list to move to")
	}
	child := exec.Command("sleep", "30")
	if err := child.Start(); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = child.Process.Kill(); _ = child.Wait() })
	tree := processTree(os.Getpid())
	if !slices.Contains(tree, child.Process.Pid) {
		t.Fatalf("the child %d is not in the tree %v", child.Process.Pid, tree)
	}
	same, _ := maskOf(cpus)
	other, _ := maskOf(cpus[:1])
	one := []int{child.Process.Pid}
	if offList(one, same) {
		t.Fatal("a process on the list counted as off it")
	}
	if !offList(one, other) {
		t.Fatal("a process on another list did not count")
	}
	_ = child.Process.Kill()
	_ = child.Wait()
	if offList(one, other) {
		t.Fatal("an exited process counted")
	}
}

// With no unit to look at the step still runs; a list no mask can hold is left to the step.
func TestRepinAsksTheStepWhenItCannotJudge(t *testing.T) {
	s := &supervisor{appUnit: "frostline-test-no-such-unit"}
	if !s.repinNeeded(ownCPUs(t)) || !s.repinNeeded(nil) || !s.repinNeeded([]int{4096}) {
		t.Fatal("a device that cannot be judged was not handed to the step")
	}
}

// A device that rests asks the core for its record more and more rarely; a move, seen in this process's own CPU list or in the
// record, brings the 2 s back.
func TestARestingDeviceAsksForItsRecordRarely(t *testing.T) {
	for calm, want := range map[float64]float64{0: 2, 16: 2, 80: 10, 240: 30, 90000: repinCalmMostS} {
		if got := repinEvery(calm); got != want {
			t.Errorf("repinEvery(%v) = %v, want %v", calm, got, want)
		}
	}
	sock := filepath.Join(shortDir(t), "core.sock")
	core := startFakeCore(t, sock)
	core.set(map[string]any{"id": "s"})
	s := &supervisor{device: true, sid: "s", session: "d1", coreSocket: sock, appUnit: "frostline-test-no-such-unit"}
	look := func(calm float64) (asked int) {
		s.repinNext, s.repinCalm = 0, wall()-calm
		s.recordCheck()
		return core.asked()
	}
	if look(0) != 1 { // the first look: the process's own list is new to it
		t.Fatal("no read at the start")
	}
	if next := s.repinNext - wall(); next > 2 {
		t.Fatalf("the next look is due %v s after the start", next)
	}
	s.repinAsk = 0
	if look(400) != 1 || s.repinAsk-wall() < repinCalmMostS-1 || s.repinNext-wall() > repinLookMostS {
		t.Fatalf("a device that rests: next read in %v s, next look in %v s", s.repinAsk-wall(), s.repinNext-wall())
	}
	if look(400) != 0 {
		t.Fatal("the core was asked again before it was time")
	}

	cpus := ownCPUs(t)
	if len(cpus) < 2 {
		t.Skip("one CPU: no other list to move to")
	}
	move := func(cpus []int) {
		mask, _ := maskOf(cpus)
		if _, _, e := syscall.RawSyscall(syscall.SYS_SCHED_SETAFFINITY, uintptr(os.Getpid()), unsafe.Sizeof(mask), uintptr(unsafe.Pointer(&mask))); e != 0 {
			t.Fatal(e)
		}
	}
	t.Cleanup(func() { move(cpus) })
	move(cpus[:1])
	if look(400) != 1 || s.repinAsk-wall() > 2 {
		t.Fatal("a move was not looked at")
	}

	core.set(map[string]any{"id": "s", "cpus": cpus, "cpu_budget": map[string]any{"moved_at": wall()}})
	s.repinAsk = 0
	if look(400) != 1 || !s.repinOn || s.repinAsk-wall() > 2 || len(s.queue) != 1 {
		t.Fatalf("the record says that the device moved: on %v, next read in %v s, %d steps asked", s.repinOn, s.repinAsk-wall(), len(s.queue))
	}
}

// On a device that rests, an app that has just ended or come up has the record read at once, and every 2 s while it says that a relaunch
// runs: one that was cut short is settled from that read. Then the rest goes on.
func TestARelaunchOnARestingDeviceIsFollowedClosely(t *testing.T) {
	sock := filepath.Join(shortDir(t), "core.sock")
	core := startFakeCore(t, sock)
	core.set(map[string]any{"id": "s", "state": "relaunching"})
	own, _ := affinity(os.Getpid())
	now := wall()
	s := &supervisor{device: true, sid: "s", session: "d1", coreSocket: sock, ownCPUs: own,
		repinCalm: now - 400, repinNext: now + repinLookMostS, repinAsk: now + repinCalmMostS, recordAt: now - 20}
	s.recordCheck()
	if n := core.asked(); n != 0 {
		t.Fatalf("a device that rests was asked for %d times before its time", n)
	}
	s.appTurned = true
	s.recordCheck()
	if n := core.asked(); n != 1 {
		t.Fatalf("an app has turned: %d reads, want 1", n)
	}
	if next, ask := s.repinNext-wall(), s.repinAsk-wall(); !s.appTurned || next > 2 || ask > 2 {
		t.Fatalf("a relaunch runs (%v): next look in %v s, next read in %v s", s.appTurned, next, ask)
	}
	core.set(map[string]any{"id": "s", "state": "ready"})
	s.recordAt -= 2
	s.recordCheck()
	if n := core.asked(); n != 1 || s.appTurned {
		t.Fatalf("2 s later: %d reads, still followed %v", n, s.appTurned)
	}
	s.recordCheck()
	if n := core.asked(); n != 0 || s.repinAsk-wall() < repinCalmMostS-1 {
		t.Fatalf("the relaunch is over: %d reads, next in %v s", n, s.repinAsk-wall())
	}
}
