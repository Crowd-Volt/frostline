package main

import "time"

// nsHoldMain: the process that keeps an account's mount namespace alive (frostline_nsd.py start_holder execs this binary
// through a descriptor it opened before joining the namespace, as root with no capability, argv[0] frostline-ns-holder).
// It does nothing until it is killed, and a static binary loads nothing from the namespace it lives in. It replaced
// coreutils sleep, which Ubuntu 26.04's multicall coreutils refuses to run from a descriptor ("Requested utility `3`
// does not match executable name", MEASURED 2026-12-18), so no account namespace could start there.
func nsHoldMain(args []string) int {
	if len(args) != 0 {
		return usage()
	}
	for {
		time.Sleep(1 << 62)
	}
}
