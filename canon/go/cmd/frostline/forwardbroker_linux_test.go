//go:build linux

package main

import "testing"

func TestTheBrokerCanMakeItselfNonDumpable(t *testing.T) {
	before, err := dumpable()
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = setDumpable(before) })
	if err = setDumpable(false); err != nil {
		t.Fatal(err)
	}
	if on, derr := dumpable(); derr != nil || on {
		t.Fatalf("still dumpable: %v %v", on, derr)
	}
}
