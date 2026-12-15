package main

import (
	"testing"

	"frostline/adapters/hostfacts"
	lv "frostline/service/verbs/lifecycle"
)

// doctor's serve-address row is wired: the core's lifecycle reads ask where this account's serve listens.
func TestCoreLifecycleReadsAskWhereTheServeListens(t *testing.T) {
	if lv.ReadsOf(&hostfacts.Lifecycle{State: t.TempDir()}, 1).ServeWarning == nil {
		t.Fatal("the core's doctor has no ServeWarning")
	}
}
