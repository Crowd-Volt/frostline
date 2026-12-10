package budget

import (
	"bufio"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"runtime"
	"slices"
	"strings"
	"syscall"
	"testing"
	"time"

	"frostline/service"
)

const resourceCalls = 15
const workloadDirEnv = "FROSTLINE_BUDGET_WORKLOAD"

// usage is one process's cost so far. Allocations is MemStats.Mallocs, read with runtime.ReadMemStats, which empties every P's
// allocation cache first, so the count is exact. runtime/metrics' /gc/heap/allocs:objects moves only when a cached span is
// refilled or flushed: a collection inside one measured call charged it with allocations of earlier ones (one call read 2690 to
// 9376 for the same code, and a loaded box put the median past the budget). Read exactly, the medians differ by a few objects,
// idle or at three times as many busy processes as CPUs.
type usage struct {
	Verb        string `json:"verb"`
	Allocations uint64 `json:"allocations"`
	CPUNS       int64  `json:"cpu_ns"`
	RefCPUNS    int64  `json:"ref_cpu_ns"` // the reference call made just before this one (referenceCall)
}

// referenceVerb is a verb the core does not know: it answers it with a usage error and no dispatch behind it.
const referenceVerb = "budget-reference-no-such-verb"

// cpuRatioBudget holds a call's CPU against its reference call's. CPU time is not a count: on a loaded check runner the same
// binaries took 6 to 12 times as long (12-10, arm64 at load 17-19 on 8 CPUs: tap 28-55 ms, look 26-60 ms, for 9b08474fa and
// 5cfc1bc66 alike, against 4.6-4.9 and 3.7-3.9 ms on an idle one), and an absolute 30 ms failed main's release gate twice. The
// reference call shares the call's process start, connection, identification and framing, and runs just before it, in the same
// conditions: the median of the per-call ratios was tap 1.41 (arm64) to 1.57 (amd64) and look 1.11 to 1.16 idle, and lower
// loaded (1.16-1.19, 1.08-1.13). Over 2, a verb's own dispatch costs more than the whole fixed path of a call again.
const cpuRatioBudget = 2.0

type baseline struct {
	Syscalls    int    `json:"syscalls"`
	Allocations uint64 `json:"allocations"`
}

// injectEnv makes the workload add one thing to each measured call, as a change to the dispatch path would: "openat" opens one
// extra file, "socket-rw" does one round trip with plain write and read on an already-connected socket pair.
const injectEnv = "FROSTLINE_BUDGET_INJECT"

const (
	injectOpenat   = "openat"
	injectSocketRW = "socket-rw"
)

// traceWorkload builds the fixture, runs the workload once untraced (its allocation and CPU report) and once under strace, and
// returns the traced calls: the deterministic syscall count and the total of each, per verb, in call order.
func traceWorkload(t *testing.T, inject string) (out []byte, counted, everything map[string][]int) {
	t.Helper()
	if os.Getuid() == 0 {
		t.Skip("known-root-env: nested offline builds need the service user's Go module cache")
	}
	dir := t.TempDir()
	build(t, dir, "frostline/cmd/frostline-budget-fakecore")
	build(t, dir, "frostline/test/budget/callone")
	binary, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	trace := filepath.Join(dir, "syscalls")
	workload := []string{binary, "-test.run=^TestResourceWorkload$"}
	run := func(command string, args []string) ([]byte, error) {
		cmd := exec.CommandContext(t.Context(), command, args...) //nolint:gosec // own fixture and strace
		cmd.Env = append(os.Environ(), workloadDirEnv+"="+dir, "GOMAXPROCS=2")
		if inject != "" {
			cmd.Env = append(cmd.Env, injectEnv+"="+inject)
		}
		return cmd.CombinedOutput()
	}
	out, err = run(binary, workload[1:])
	if err != nil {
		t.Fatalf("workload: %v\n%s", err, out)
	}
	logRetries(t, out)
	tracer, traceErr := exec.LookPath("strace")
	if traceErr != nil {
		t.Fatalf("the Linux dispatch resource gate requires strace: %v", traceErr)
	}
	traced, err := traceTries(func() ([]byte, error) {
		// --kill-on-exit: when strace ends (also on its own failure) every tracee ends with it, so a try leaves no fake core
		// running untraced behind it.
		return run(tracer, append([]string{"-f", "--kill-on-exit", "-y", "-qq", "-s", "100", "-o", trace, "--"}, workload...))
	}, func(line string) { t.Log(line) })
	if err != nil {
		t.Fatalf("workload: %v\n%s", err, traced)
	}
	logRetries(t, traced)
	counted, everything = readTrace(t, trace)
	return out, counted, everything
}

// logRetries puts the workload's budget-retry lines (referenceCall) in this test's log.
func logRetries(t *testing.T, out []byte) {
	t.Helper()
	for line := range strings.Lines(string(out)) {
		if strings.HasPrefix(line, "budget-retry ") {
			t.Log(strings.TrimSpace(line))
		}
	}
}

// straceAttempts bounds the traced run. Only strace's own loss of a dying thread (straceListenRace) is traced again.
const straceAttempts = 3

// straceListenRace is strace ending itself, not the workload failing. For any signal-delivery-stop strace asks
// PTRACE_GETSIGINFO and takes a failure for a group-stop (strace 6.8 src/strace.c, "We can get ESRCH instead, you know").
// A thread of a Go process stopped for a signal (SIGURG preemption, SIGUSR1, SIGCHLD) fails it when a sibling's exit_group
// kills it, and strace then sends PTRACE_LISTEN. With PTRACE_O_TRACEEXIT the thread is by then in its PTRACE_EVENT_EXIT stop,
// where PTRACE_LISTEN is EIO (MEASURED on the check runner, kernel 7.0), and strace treats EIO as fatal: it exits 1 with the
// trace cut short. It needs a preemption inside that window, so it shows only on a loaded runner (12-08, load ~50).
var straceListenRace = regexp.MustCompile(`strace: ptrace\(PTRACE_LISTEN,pid:\d+,sig:0\): Input/output error`)

// traceTries runs the traced workload, again (up to straceAttempts) only when strace lost track of a dying thread. strace -o
// truncates its file, so the trace read afterwards is the last run's, and that run's every call window is complete.
func traceTries(run func() ([]byte, error), logf func(string)) ([]byte, error) {
	for try := 1; ; try++ {
		out, err := run()
		if err == nil || try == straceAttempts || !straceListenRace.Match(out) {
			return out, err
		}
		logf(fmt.Sprintf("strace lost a dying thread (try %d of %d), tracing again: %s", try, straceAttempts, straceListenRace.Find(out)))
	}
}

func TestDispatchResources(t *testing.T) {
	out, observed, everything := traceWorkload(t, "")
	limit := resourceBaseline(t)
	all := map[string][]int{}
	for verb, counts := range everything {
		all[verb] = slices.Sorted(slices.Values(counts))
	}
	allocations, cpu, ratio := readUsage(t, string(out))
	for _, verb := range []string{"tap", "look"} {
		got := observed[verb]
		if len(got) != resourceCalls || len(all[verb]) != resourceCalls || len(allocations[verb]) != resourceCalls || len(cpu[verb]) != resourceCalls ||
			len(ratio[verb]) != resourceCalls {
			t.Fatalf("%s incomplete sample: syscalls=%d allocations=%d cpu=%d", verb, len(got), len(allocations[verb]), len(cpu[verb]))
		}
		slices.Sort(got)
		slices.Sort(allocations[verb])
		slices.Sort(cpu[verb])
		slices.Sort(ratio[verb])
		systemCalls, allocs, duration, times := got[resourceCalls/2], allocations[verb][resourceCalls/2], cpu[verb][resourceCalls/2], ratio[verb][resourceCalls/2]
		t.Logf("%s deterministic syscalls over %d calls: %d to %d", verb, resourceCalls, got[0], got[resourceCalls-1])
		t.Logf("%s median of %d: %d deterministic syscalls (%d with the runtime's own), %d allocations, %v CPU, %.2f times its reference call's",
			verb, resourceCalls, systemCalls, all[verb][resourceCalls/2], allocs, duration, times)
		want := limit[verb]
		if over := syscallsOverBudget(systemCalls, want.Syscalls); over != "" {
			t.Errorf("%s syscall median %d %s", verb, systemCalls, over)
		}
		// 10%, some 670 objects: the room the 20% gave over the lower counts of the old, inexact counter. The exact medians move
		// by a handful.
		if want.Allocations == 0 || allocs*10 > want.Allocations*11 {
			t.Errorf("%s allocation median %d exceeds baseline %d by more than 10%%", verb, allocs, want.Allocations)
		}
		if times > cpuRatioBudget {
			t.Errorf("%s median CPU is %.2f times its reference call's, over %.1f (median %v)", verb, times, cpuRatioBudget, duration)
		}
	}
}

func resourceBaseline(t *testing.T) map[string]baseline {
	t.Helper()
	raw, err := os.ReadFile("resource_baseline_linux.json")
	if err != nil {
		t.Fatal(err)
	}
	var entries map[string]map[string]baseline
	if err := json.Unmarshal(raw, &entries); err != nil {
		t.Fatal(err)
	}
	arch := entries[runtime.GOARCH]
	if len(arch) == 0 {
		t.Fatalf("missing dispatch resource baseline for %s", runtime.GOARCH)
	}
	return arch
}

// requireOverBudget traces the workload with one injected addition per call and requires both verbs to be over the baseline.
func requireOverBudget(t *testing.T, inject, what string) {
	t.Helper()
	_, counted, _ := traceWorkload(t, inject)
	limit := resourceBaseline(t)
	for _, verb := range []string{"tap", "look"} {
		got := slices.Sorted(slices.Values(counted[verb]))
		if len(got) != resourceCalls {
			t.Fatalf("%s incomplete sample: %d", verb, len(got))
		}
		median := got[resourceCalls/2]
		over := syscallsOverBudget(median, limit[verb].Syscalls)
		t.Logf("%s with %s: median %d against baseline %d: %q", verb, what, median, limit[verb].Syscalls, over)
		if over == "" {
			t.Errorf("%s: %s per call (median %d, baseline %d) did not fail the budget", verb, what, median, limit[verb].Syscalls)
		}
	}
}

// TestExtraOpenatFailsTheBudget is the budget's own check: one extra openat in each call, on top of the real dispatch path,
// must put the deterministic median over the baseline, while the baseline run passes.
func TestExtraOpenatFailsTheBudget(t *testing.T) {
	requireOverBudget(t, injectOpenat, "one extra openat")
}

// TestExtraSocketWriteReadFailsTheBudget: the wire layer round-trips with sendmsg and recvmsg today (it carries descriptors and
// credentials), but a path that wrote and read a connected socket with plain write and read must be seen as well. The
// workload does one such round trip per call on an already-connected socket pair.
func TestExtraSocketWriteReadFailsTheBudget(t *testing.T) {
	requireOverBudget(t, injectSocketRW, "one write and one read on a connected socket")
}

// TestResourceWorkload runs the same fresh client and resident server under trace and without trace.
func TestResourceWorkload(t *testing.T) {
	dir := os.Getenv(workloadDirEnv)
	if dir == "" {
		t.Skip("subprocess workload")
	}
	server := startCore(t, filepath.Join(dir, "frostline-budget-fakecore"), true)
	client := filepath.Join(dir, "callone")
	pair := socketPair(t)
	for _, verb := range []string{"tap", "look"} {
		args := `{}`
		if verb == "tap" {
			args = `{"x":10,"y":20}`
		}
		for i := range resourceCalls + 2 {
			var before usage
			var reference int64
			if i >= 2 {
				reference = referenceCall(t, &server, client)
				before = coreUsage(t, &server)
				_, _ = fmt.Fprintln(os.Stdout, "budget-start-"+verb)
				inject(t, pair)
			}
			cmd := exec.CommandContext(t.Context(), client, server.socket, verb, args) //nolint:gosec // built by the test
			cmd.Env = append(os.Environ(), "FROSTLINE_BUDGET_COLLECT=1")
			start := time.Now()
			out, err := cmd.CombinedOutput()
			if i >= 2 {
				_, _ = fmt.Fprintln(os.Stdout, "budget-end")
			}
			if err != nil || !strings.Contains(string(out), `"ok":true`) {
				t.Fatalf("%s call failed: %v after %v: %q", verb, err, time.Since(start), out)
			}
			if i < 2 {
				continue
			}
			after := coreUsage(t, &server)
			data := usage{
				Verb:        verb,
				Allocations: after.Allocations - before.Allocations + clientAllocations(t, string(out)),
				CPUNS:       after.CPUNS - before.CPUNS + (cmd.ProcessState.UserTime() + cmd.ProcessState.SystemTime()).Nanoseconds(),
				RefCPUNS:    reference,
			}
			raw, err := json.Marshal(data)
			if err != nil {
				t.Fatal(err)
			}
			_, _ = fmt.Fprintf(os.Stdout, "budget-usage %s\n", raw)
		}
	}
}

// referenceCall makes one call of referenceVerb through the same client and core, measured like a measured call: the core's
// CPU across it plus the client process's own. It runs before the next call's trace window opens, so none of its syscalls are
// counted.
//
// A reference call the core dropped at its admission deadline (service.CallReadLimit from accept: the call frame had not
// arrived) is made again, at most referenceAttempts times in all, each time with a budget-retry line saying so. Under strace on
// a loaded runner a client can stall that long between connect and send; callone then exits 70 or 71 with nothing to print
// (MEASURED 12-10: a 6 s delay injected into its sendmsg gives exit 70 and no output, 4 s still the usage error). Any other
// outcome fails the workload with its exit status, time and output.
func referenceCall(t *testing.T, server *budgetCore, client string) int64 {
	t.Helper()
	for attempt := 1; ; attempt++ {
		before := coreUsage(t, server)
		cmd := exec.CommandContext(t.Context(), client, server.socket, referenceVerb, `{}`) //nolint:gosec // built by the test
		cmd.Env = append(os.Environ(), "FROSTLINE_BUDGET_COLLECT=1")
		start := time.Now()
		out, err := cmd.CombinedOutput() // a usage error, so a non-zero exit
		took := time.Since(start)
		if strings.Contains(string(out), `"error":"usage"`) {
			after := coreUsage(t, server)
			return after.CPUNS - before.CPUNS + (cmd.ProcessState.UserTime() + cmd.ProcessState.SystemTime()).Nanoseconds()
		}
		if !droppedAtAdmission(cmd.ProcessState, out, took) || attempt == referenceAttempts {
			t.Fatalf("reference call (attempt %d of %d) did not end in a usage error: %v after %v: %q", attempt, referenceAttempts, err, took, out)
		}
		_, _ = fmt.Fprintf(os.Stdout, "budget-retry reference call %d of %d: exit %d with no output after %v, past the core's %v admission deadline\n",
			attempt, referenceAttempts, cmd.ProcessState.ExitCode(), took.Round(time.Millisecond), service.CallReadLimit)
	}
}

// referenceAttempts bounds referenceCall's tries.
const referenceAttempts = 3

// droppedAtAdmission is callone's answer when the core closed the connection before the call frame came: a failed send (70) or
// receive (71), nothing printed, and at least the admission deadline gone since the client started.
func droppedAtAdmission(state *os.ProcessState, out []byte, took time.Duration) bool {
	code := state.ExitCode()
	return (code == 70 || code == 71) && len(out) == 0 && took >= service.CallReadLimit
}

// socketPair is a connected unix socket pair, made before the measured calls and used by inject("socket-rw") inside them.
func socketPair(t *testing.T) [2]int {
	t.Helper()
	fds, err := syscall.Socketpair(syscall.AF_UNIX, syscall.SOCK_STREAM|syscall.SOCK_CLOEXEC, 0)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = syscall.Close(fds[0]); _ = syscall.Close(fds[1]) })
	return [2]int{fds[0], fds[1]}
}

// inject adds what injectEnv names to the measured call that is about to run.
func inject(t *testing.T, pair [2]int) {
	t.Helper()
	switch os.Getenv(injectEnv) {
	case injectOpenat:
		extra, err := os.Open(os.DevNull)
		if err != nil {
			t.Fatal(err)
		}
		_ = extra.Close()
	case injectSocketRW:
		buf := []byte{'x'}
		if _, err := syscall.Write(pair[0], buf); err != nil {
			t.Fatal(err)
		}
		if _, err := syscall.Read(pair[1], buf); err != nil {
			t.Fatal(err)
		}
	}
}

func coreUsage(t *testing.T, server *budgetCore) usage {
	t.Helper()
	if err := server.process.Signal(syscall.SIGUSR1); err != nil {
		t.Fatal(err)
	}
	line, err := server.output.ReadString('\n')
	if err != nil {
		t.Fatal(err)
	}
	var data usage
	if _, scanErr := fmt.Sscanf(line, "budget-core %d %d", &data.Allocations, &data.CPUNS); scanErr != nil {
		t.Fatalf("invalid core resource report: %q: %v", line, scanErr)
	}
	return data
}

func clientAllocations(t *testing.T, out string) uint64 {
	t.Helper()
	for line := range strings.SplitSeq(out, "\n") {
		var allocations uint64
		if _, err := fmt.Sscanf(line, "budget-client %d", &allocations); err == nil {
			return allocations
		}
	}
	t.Fatalf("client missing allocation count: %q", out)
	return 0
}

func readUsage(t *testing.T, out string) (map[string][]uint64, map[string][]time.Duration, map[string][]float64) {
	t.Helper()
	allocs, cpu, ratio := map[string][]uint64{}, map[string][]time.Duration{}, map[string][]float64{}
	for line := range strings.SplitSeq(out, "\n") {
		raw, ok := strings.CutPrefix(line, "budget-usage ")
		if !ok {
			continue
		}
		var data usage
		if err := json.Unmarshal([]byte(raw), &data); err != nil {
			t.Fatal(err)
		}
		allocs[data.Verb] = append(allocs[data.Verb], data.Allocations)
		cpu[data.Verb] = append(cpu[data.Verb], time.Duration(data.CPUNS))
		if data.RefCPUNS <= 0 {
			t.Fatalf("%s call without a reference call: %s", data.Verb, raw)
		}
		ratio[data.Verb] = append(ratio[data.Verb], float64(data.CPUNS)/float64(data.RefCPUNS))
	}
	return allocs, cpu, ratio
}

// deterministic is the set of syscalls the budget counts: the ones a change to the dispatch path adds or removes, whatever
// the load. Opening and touching files, sockets (a round trip is a sendmsg and a recvmsg), pipes and process starts. Measured
// per call, these are the same number call after call (tap 66 on amd64: 25 open, 17 path, 21 socket, 3 process, once the per-thread /proc opens
// below are left out). Everything else moves with the box and is left out: the Go runtime's futex, nanosleep,
// sched_yield, epoll_pwait, clone, rt_sig*, tgkill, madvise and mmap, and also read, write and close, whose count follows
// pipe and wakeup timing (read 73 to 81 and close 34 to 36 per call, and the median of the total jumped 9 between runs).
// A loaded runner measured 1126 against 906 for the same code (inbox/go-core/observe-evidence/tap-strace) with no change
// in the file or socket calls. An extra file read is an extra openat; an extra round trip is an extra sendmsg and recvmsg.
var deterministic = syscallSet(`
		open openat openat2 creat
		stat lstat newfstatat statx access faccessat faccessat2 readlink readlinkat getdents getdents64
		unlink unlinkat rename renameat renameat2 mkdir mkdirat rmdir link linkat symlink symlinkat
		chmod fchmod fchmodat ftruncate truncate fsync fdatasync flock
		socket socketpair connect accept accept4 bind listen shutdown sendto recvfrom sendmsg recvmsg
		getsockopt setsockopt getsockname getpeername
		execve pipe pipe2`)

func syscallSet(names string) map[string]bool {
	set := map[string]bool{}
	for _, name := range strings.Fields(names) {
		set[name] = true
	}
	return set
}

// socketIO is read and write on a socket: `strace -y` names the descriptor's kind, so a plain write or read on a connected socket
// is a round trip the budget sees even if the wire layer never makes one that way. On a pipe, an eventfd or a file they are not
// counted (pipe reads follow wakeup timing). A non-blocking attempt that found nothing (EAGAIN) is dropped like any other.
var socketIO = regexp.MustCompile(`^(?:read|write|readv|writev)\([0-9]+<socket:`)

// perThread matches a path under /proc/PID/task/TID: the core reads each thread of a client it identifies, so how many of these
// it opens is the client's Go runtime thread count, 5 or 6 from call to call (two more opens when it has one more). That is the
// scheduler's choice and not the dispatch path's, so those opens are not counted.
var perThread = regexp.MustCompile(`"/proc/[0-9]+/task/[0-9]+/`)

// retried reports a result that is the runtime polling and not work: a non-blocking read, recvmsg or write that found nothing
// ready (EAGAIN) or was interrupted by the scheduler's preemption signal (EINTR). How many times that happens is timing.
func retried(result string) bool {
	return strings.Contains(result, "= -1 EAGAIN") || strings.Contains(result, "= -1 EINTR") || strings.Contains(result, "= ? ERESTART")
}

// syscallsOverBudget is "" when the deterministic syscall count of a call is within its baseline. The counted classes do not
// move with load, so the limit is the baseline itself: one extra openat or round trip fails it. A lower count passes; lower
// the baseline in resource_baseline_linux.json to keep the gain.
func syscallsOverBudget(got, baseline int) string {
	switch {
	case baseline <= 0:
		return "has no baseline"
	case got > baseline:
		return fmt.Sprintf("exceeds baseline %d: a syscall class that does not vary with load grew (a file, a socket or a process)", baseline)
	}
	return ""
}

func readTrace(t *testing.T, path string) (counted, everything map[string][]int) {
	t.Helper()
	file, err := os.Open(path) //nolint:gosec // trace path is inside this test's temporary directory
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = file.Close() })
	return parseTrace(t, file)
}

// parseTrace reads `strace -f` output. Per call window (between the budget-start-VERB and budget-end writes) it counts the
// deterministic syscalls (counted) and, for the log only, every syscall (everything). A syscall is counted where it
// finishes: a line that ends in "<unfinished ...>" waits for its "<... name resumed>" line, which holds the result.
func parseTrace(t *testing.T, input io.Reader) (counted, everything map[string][]int) {
	t.Helper()
	counted, everything = map[string][]int{}, map[string][]int{}
	maxSyncs := map[string]int{}
	scanner := bufio.NewScanner(input)
	scanner.Buffer(make([]byte, 0, 64*1024), 1024*1024)
	pending := map[string]string{}
	var verb string
	var det, total, syncs int
	for scanner.Scan() {
		line := scanner.Text()
		pid, name, ok := strings.Cut(line, " ")
		if !ok {
			continue
		}
		name = strings.TrimLeft(name, " ")
		if strings.HasPrefix(name, "write(") {
			switch {
			case strings.Contains(name, `"budget-start-tap\n"`):
				verb, det, total, syncs = "tap", 0, 0, 0
				continue
			case strings.Contains(name, `"budget-start-look\n"`):
				verb, det, total, syncs = "look", 0, 0, 0
				continue
			case verb != "" && strings.Contains(name, `"budget-end\n"`):
				if verb == "look" && syncs != 0 || verb == "tap" && syncs > 2 {
					t.Errorf("%s call issued %d fsync/fdatasync syscalls", verb, syncs)
				}
				counted[verb] = append(counted[verb], det)
				everything[verb] = append(everything[verb], total)
				maxSyncs[verb] = max(maxSyncs[verb], syncs)
				verb = ""
				continue
			}
		}
		if verb == "" {
			continue
		}
		if call, unfinished := strings.CutSuffix(name, " <unfinished ...>"); unfinished {
			pending[pid] = call // the thread's call goes on in a "<... name resumed>" line of the same pid
			continue
		}
		var syscall string
		if rest, resumed := strings.CutPrefix(name, "<... "); resumed {
			syscall, _, _ = strings.Cut(rest, " ")
			name = pending[pid] + " " + rest // the arguments came with the first half, the result with this one
			delete(pending, pid)
		} else if before, _, found := strings.Cut(name, "("); found && !strings.HasPrefix(name, "<") && !strings.HasPrefix(name, "+++") && !strings.HasPrefix(name, "---") {
			syscall = before
		} else {
			continue
		}
		total++
		if syscall == "fsync" || syscall == "fdatasync" {
			syncs++
		}
		if syscall == "execve" && strings.Contains(name, "python") {
			t.Errorf("%s call started Python: %s", verb, line)
		}
		if (deterministic[syscall] || socketIO.MatchString(name)) && !retried(name) && !perThread.MatchString(name) {
			det++
		}
	}
	if err := scanner.Err(); err != nil {
		t.Fatal(err)
	}
	t.Logf("maximum sync syscalls per call: tap %d, look %d", maxSyncs["tap"], maxSyncs["look"])
	return counted, everything
}
