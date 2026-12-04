package main

import (
	"os"
	"os/exec"
	"slices"
	"testing"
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
