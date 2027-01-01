// frostline-resident: the per-device resident waits that the Python launch path parks into (exec in place, same PID).
// Standard library only. See canon/stack/tools/resident-worker/README.md and inbox DESIGN-go-device-worker.md.
package main

import (
	"fmt"
	"os"
	"os/signal"
	"runtime"
	"runtime/debug"
	"strconv"
	"syscall"
	"unsafe"
)

func logf(format string, args ...any) {
	fmt.Fprintf(os.Stderr, "frostline-resident: "+format+"\n", args...)
}

func usage() int {
	fmt.Fprintln(os.Stderr, "usage: frostline-resident launch-worker --sha256 PIN | supervise SID --handoff-fd N --handoff-sha256 HEX | dnssd-hold|msl-hold --handoff-fd N --handoff-sha256 HEX -- ARGV... | runner|monitor --handoff-fd N --handoff-sha256 HEX -- ARGV... | launch supervise|tree ARGS... | mount ARGS... | view ARGS... | tree-identity ROOT TOKEN | launch-wait SOCKET | host-wait CHILD LISTENER TREE FOLDER NAME SCRIPT | tree-wait WORKER CHANNEL SCRIPT | ns-hold | clock-hold PAGE_FD CONTROL_FD LOCK_FD NOTE_DIR")
	return 2
}

// The resident personalities are waits: each runs on one P and has no memory limit. A 4 MiB soft memory
// limit (below what the runtime itself holds) and GOGC 20 kept the collector running on all 8 CPUs: MEASURED lab 6,
// 2026-11-26, one idle device on 8 CPUs, monitor + supervisor + stall watcher 0.028 CPU-s/s at about 920 context switches/s
// (0.047 in the first 40 s), against 0.0041 at about 110 with these settings, for 2.3 MiB more private memory per device
// across the five resident processes.
//
// The collector's target alone does not do that: it says how much garbage may gather before the next collection, 4 MiB at 100 and
// 1 MiB at 25. A wait that reads a folder now and then takes hours to gather either, and holds it all that time: MEASURED 2026-12-27,
// twelve devices at rest, the monitor 6.3 and the supervisor 5.5 MiB private, the waits that allocate nothing 1.3 to 1.5.
func lean() {
	runtime.GOMAXPROCS(1)
	debug.SetGCPercent(25)
}

// settled: the record that a personality took over is read; what reading it took goes back to the system, once.
func settled() {
	debug.FreeOSMemory()
}

// nameProcess: an exec through /proc/self/fd/N names the process "N". PR_SET_NAME names only the calling thread, and
// /proc/PID/comm is the first thread's, so it must be called from init: Go runs every init on the startup thread, while
// main may be moved to another one (MEASURED arm64 2026-12-04: named from main, 4 of 4,998 parked runners kept "N").
func nameProcess() {
	name := []byte("frostline-resid\x00")
	_, _, _ = syscall.RawSyscall(syscall.SYS_PRCTL, syscall.PR_SET_NAME, uintptr(unsafe.Pointer(&name[0])), 0)
}

// earlySig: subscribe as early as Go code runs (init) to narrow the startup window after execve. The Go runtime still
// unblocks SIGINT and SIGTERM on its threads before init() runs, so SIGINT/SIGTERM across exec switches (both Python->Go
// and Go->Python) are best-effort; `frostline down` is the guaranteed cleanup path.
var earlySig = make(chan os.Signal, 4)

// termSig: the runner's SIGTERM from run.sh before the unit's kill (root 12-13; endOnTerm)
var termSig = make(chan os.Signal, 1)

func init() {
	nameProcess()
	// Exec resets the dumpability protection set by the Python supervisor.
	if _, _, errno := syscall.RawSyscall6(syscall.SYS_PRCTL, syscall.PR_SET_DUMPABLE, 0, 0, 0, 0, 0); errno != 0 {
		logf("disable resident dumpability: %v", errno)
		os.Exit(1)
	}
	if len(os.Args) > 1 {
		switch os.Args[1] {
		case "monitor":
			signal.Notify(earlySig, syscall.SIGTERM)
		case "dnssd-hold":
			signal.Notify(earlySig, syscall.SIGINT, syscall.SIGTERM)
			if woken != 0 {
				earlySig <- woken // the one that ended its rest
			}
		case "runner":
			signal.Notify(earlySig, syscall.SIGINT)
			signal.Notify(termSig, syscall.SIGTERM)
		case "launch-wait":
			listenForStops()
		case "host-wait", "tree-wait":
			interrupted = defaultStops()
		}
	}
}

// listenForStops: from here on a stop signal is a message to the service.
func listenForStops() {
	signal.Notify(stopSig, launchStops...)
	if woken != 0 {
		stopSig <- woken // the one that ended its rest
	}
}

func main() {
	lean()
	if len(os.Args) < 2 {
		os.Exit(usage())
	}
	switch os.Args[1] {
	case "launch-worker":
		os.Exit(launchWorkerMain(os.Args[2:]))
	case "supervise":
		os.Exit(superviseMain(os.Args[2:]))
	case "dnssd-hold":
		os.Exit(dnssdMain(os.Args[2:]))
	case "msl-hold":
		os.Exit(mslHoldMain(os.Args[2:]))
	case "runner":
		os.Exit(runnerMain(os.Args[2:]))
	case "monitor":
		os.Exit(monitorMain(os.Args[2:]))
	case "framelogs-once": // tests and scripts: one copy now, the same output as frostline_framelogs.py FRAMES OUT
		if len(os.Args) != 6 {
			os.Exit(usage())
		}
		fc, _ := strconv.ParseInt(os.Args[4], 10, 64)
		tc, _ := strconv.ParseInt(os.Args[5], 10, 64)
		f := &frameLogs{On: true, Frames: os.Args[2], Out: os.Args[3], FileCap: fc, TotalCap: tc, Head: fc / 2, Period: 2,
			Files: map[string]*flFile{}, clock: wall}
		f.sync(true)
		os.Exit(0)
	case "launch":
		os.Exit(launchMain(os.Args[2:]))
	case "mount":
		os.Exit(mountMain(os.Args[2:]))
	case "view":
		os.Exit(viewMain(os.Args[2:]))
	case "tree-identity":
		os.Exit(treeIdentityMain(os.Args[2:]))
	case "launch-wait":
		os.Exit(launchWaitMain(os.Args[2:]))
	case "host-wait":
		os.Exit(hostWaitMain(os.Args[2:]))
	case "tree-wait":
		os.Exit(treeWaitMain(os.Args[2:]))
	case "ns-hold":
		os.Exit(nsHoldMain(os.Args[2:]))
	case "clock-hold":
		os.Exit(clockHoldMain(os.Args[2:]))
	case "version":
		fmt.Println("frostline-resident 1")
		os.Exit(0)
	}
	os.Exit(usage())
}
