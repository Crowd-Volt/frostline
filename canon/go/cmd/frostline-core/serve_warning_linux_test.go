package main

import (
	"testing"

	"frostline/adapters/hostfacts"
	lv "frostline/service/verbs/lifecycle"
)

// doctor's serve-address row is wired: the core's lifecycle reads ask where this account's serve listens. So is the row of a cut-off install.
func TestCoreLifecycleReadsAskWhereTheServeListens(t *testing.T) {
	reads := lv.ReadsOf(&hostfacts.Lifecycle{State: t.TempDir()}, 1)
	if reads.ServeWarning == nil {
		t.Fatal("the core's doctor has no ServeWarning")
	}
	if reads.CutInstall == nil {
		t.Fatal("the core's doctor does not look for an install that was cut off")
	}
}
