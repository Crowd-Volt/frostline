package hostfacts

import (
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
)

// The devices of a machine share the kit's shader cache and the check of the runtime's files, and one device does the work for all: its
// compile service takes a shader request that any of them made, its launch script walks the files while the others wait for the outcome.
// Whoever does such work holds a lock (flock) on a file that has a name for it, so a device that does it is known by its locks.

// sharedWork is the work for other devices that one of the processes does now, "" for none. proc is /proc. The kernel's list of all locks
// says which of them hold one at all; only of those is it asked which file. What cannot be read is no work.
func sharedWork(proc string, processes []int) string {
	all, err := os.ReadFile(filepath.Join(proc, "locks")) //nolint:gosec // the kernel's list
	if err != nil {
		return ""
	}
	for line := range strings.Lines(string(all)) { // "1: FLOCK  ADVISORY  WRITE 4242 00:2f:7 0 EOF"; one that waits has "->" before FLOCK
		field := strings.Fields(line)
		if len(field) < 5 || field[1] != "FLOCK" {
			continue
		}
		if pid, err := strconv.Atoi(field[4]); err == nil && slices.Contains(processes, pid) {
			if work := workOf(filepath.Join(proc, field[4])); work != "" {
				return work
			}
		}
	}
	return ""
}

// workOf is the shared work whose lock the process at dir (/proc/PID) holds.
func workOf(dir string) string {
	open, err := os.ReadDir(filepath.Join(dir, "fd"))
	if err != nil {
		return ""
	}
	for _, fd := range open {
		file, err := os.Readlink(filepath.Join(dir, "fd", fd.Name()))
		if err != nil {
			continue
		}
		work := ""
		switch {
		case strings.HasSuffix(file, ".walk.lock"): // base_layer_cache.py, _RenewalWalk
			work = "it checks the runtime's files, and other devices wait for the outcome"
		case filepath.Base(file) == "serve.log": // flmslc.py, _at_work
			work = "it compiles a shader, perhaps for another device"
		default:
			continue
		}
		// open is not locked: a launch script that waits for another's walk opens the same file
		if info, err := os.ReadFile(filepath.Join(dir, "fdinfo", fd.Name())); err == nil && strings.Contains(string(info), "FLOCK") { //nolint:gosec // /proc of a device's process
			return work
		}
	}
	return ""
}
