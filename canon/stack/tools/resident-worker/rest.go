package main

// A wait at rest. A helper that only waits for a descriptor, a child or a stop signal does that before the Go runtime starts: what
// the runtime sets up and such a wait never uses again (five threads and more, 1.4 MiB of private memory, page tables of its own) was
// the largest part of a device's eight waits, 12 MiB of a device at rest (MEASURED: 12 KiB and one thread without it). The process is
// asked to by its first argument, written here with spaces that it does not have:
//
//	@r SS MMMMMMMMMMMMMMMM ITEM...
//
// then comes the personality with its arguments as always. SS is 00. MM.. is a mask of the stop signals to wait for, in
// hexadecimal; who asks blocks them before the exec, so that none is lost on the way. An ITEM is a letter and eight hexadecimal digits:
//
//	f a descriptor that becomes readable          p a process that ends
//	x the same, closed when the wait is over      l a descriptor to lock (flock, exclusive)
//	t so many seconds have gone by                s every so many seconds, a path that is not what it was; last, and followed by
//	                                                16 digits (restSum) and the path itself
//
// The first of them ends the wait. "@r" has then become "@w" and SS the signal that came, 00 for none, and the runtime starts in the
// same process as it would have in the first place: the personality looks for itself at what there is. That is also what happens when
// anything about the wait fails, so a rest is never more than a delay of a wait that Go does as before.
//
// restEntry (rest_arm64.s) is the program's entry point in the kit's build (build.sh, -ldflags -E). A build without it, and one for
// another machine, starts the runtime at once: the argument then still says "@r", and such a process does not ask for a rest.

import (
	"fmt"
	"os"
	"os/signal"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"time"
	"unsafe"
)

const (
	restMost  = 8                // descriptors and processes of one rest
	restAfter = 10 * time.Second // a helper that was woken stays awake until it was quiet for so long: a rest costs an exec
)

var (
	woken   syscall.Signal // the stop signal that ended this process's rest, 0 for none
	rested  bool           // this process has been at rest
	canRest = true         // false in a build that does not know a rest, and once one could not be had
)

// takeRest takes the argument of a rest out of the program's own. It runs before anything looks at them.
func takeRest() bool {
	if len(os.Args) > 1 && strings.HasPrefix(os.Args[1], "@") {
		woken, rested = restEnd(os.Args[1])
		os.Args = slices.Delete(os.Args, 1, 2)
		canRest = rested
	}
	return rested
}

var _ = takeRest()

// restEnd reads what the wait left in its TEXT: the signal that came, and whether there was a wait at all.
func restEnd(text string) (sig syscall.Signal, done bool) {
	if len(text) < 4 || text[1] != 'w' {
		return 0, false
	}
	n, _ := strconv.ParseUint(text[2:4], 16, 8)
	return syscall.Signal(n), true
}

// restDue: may this helper, quiet since SINCE, go to rest? One that has just been woken is likely to be asked again soon.
func restDue(since time.Time) bool { return canRest && (!rested || time.Since(since) >= restAfter) }

type restItem struct {
	kind byte
	n    int
}

// restText is the argument for a rest (frostline_resident.rest_text is the same in Python).
func restText(signals []syscall.Signal, items ...restItem) string {
	mask := uint64(0)
	for _, s := range signals {
		mask |= 1 << (uint(s) - 1)
	}
	b := fmt.Appendf(nil, "@r00%016x", mask)
	for _, it := range items {
		b = fmt.Appendf(b, "%c%08x", it.kind, it.n)
	}
	return string(b)
}

// statSum is restSum of a path: which file is there and when it last changed.
func statSum(path string) uint64 {
	p, err := syscall.BytePtrFromString(path)
	if err != nil {
		return 0
	}
	return uint64(restSum(unsafe.Pointer(p)))
}

// restWatch is the last item of a rest: PATH, whose stat was SUM before the caller read it, looked at every EVERY.
func restWatch(path string, sum uint64, every time.Duration) string {
	return fmt.Sprintf("s%08x%016x%s", int(every/time.Second), sum, path)
}

// restAgain puts this process to rest once more, as ARGS (the personality first): by an exec of the same program, for the runtime cannot
// be taken down in place. KEEP are the descriptors that ARGS and TEXT name; the runtime keeps every other one to itself. SIGNALS get
// their default action first, so that one which comes on the way ends the process as it would have ended Python. When there is no rest
// to be had it returns, once, and the caller waits as before.
func restAgain(text string, args []string, signals []os.Signal, keep ...int) {
	if !canRest {
		return
	}
	canRest = false
	if len(signals) > 0 {
		signal.Reset(signals...)
	}
	for _, fd := range keep {
		_ = setCloexec(fd, false)
	}
	err := syscall.Exec("/proc/self/exe", append([]string{os.Args[0], text}, args...), os.Environ())
	logf("%s: no rest: %v", args[0], err)
	for _, fd := range keep {
		_ = setCloexec(fd, true)
	}
}
