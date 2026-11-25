package budget

import (
	"slices"
	"strings"
	"testing"
)

// window builds the strace -f text of one measured tap call: the markers around the given lines.
func window(lines ...string) string {
	var b strings.Builder
	b.WriteString("100 write(1, \"budget-start-tap\\n\", 13) = 13\n")
	for _, line := range lines {
		b.WriteString("200 " + line + "\n")
	}
	b.WriteString("100 write(1, \"budget-end\\n\", 11) = 11\n")
	return b.String()
}

func repeat(n int, line string) []string { return slices.Repeat([]string{line}, n) }

func countOf(t *testing.T, trace string) (counted, everything int) {
	t.Helper()
	c, e := parseTrace(t, strings.NewReader(trace))
	if len(c["tap"]) != 1 || len(e["tap"]) != 1 {
		t.Fatalf("want one window, got %v", c)
	}
	return c["tap"][0], e["tap"][0]
}

func TestTraceCountsOnlyTheClassesThatDoNotMoveWithLoad(t *testing.T) {
	base := slices.Concat(
		repeat(3, `openat(AT_FDCWD, "/etc/ld.so.cache", O_RDONLY|O_CLOEXEC) = 3`),
		repeat(2, `sendmsg(7, {msg_iov=[{iov_base="x", iov_len=1}]}, 0) = 1`),
		repeat(2, `recvmsg(7, {msg_iov=[{iov_base="x", iov_len=1}]}, 0) = 1`),
		[]string{`execve("/bin/x", ["x"], []) = 0`},
	)
	counted, _ := countOf(t, window(base...))
	if counted != 8 {
		t.Fatalf("baseline window counts %d, want 8", counted)
	}
	if over := syscallsOverBudget(counted, 8); over != "" {
		t.Fatalf("the baseline window fails its own baseline: %s", over)
	}

	// the runtime's own calls, in any number, change nothing
	noise := slices.Concat(base,
		repeat(5000, `futex(0x4000, FUTEX_WAIT_PRIVATE, 0, NULL) = 0`),
		repeat(5000, `nanosleep({tv_sec=0, tv_nsec=20000}, NULL) = 0`),
		repeat(300, `sched_yield() = 0`),
		repeat(900, `epoll_pwait(4, [], 128, 0, NULL, 0) = 0`),
		repeat(40, `clone(child_stack=NULL, flags=CLONE_VM) = 301`),
		repeat(80, `rt_sigreturn({mask=[]}) = 0`),
		repeat(60, `read(9, "", 8) = -1 EAGAIN (Resource temporarily unavailable)`),
		repeat(60, `recvmsg(7, {msg_iov=[{iov_base="", iov_len=1}]}, 0) = -1 EAGAIN (Resource temporarily unavailable)`),
		repeat(30, `read(9, "x", 8) = 1`),
		repeat(30, `close(9) = 0`),
	)
	got, all := countOf(t, window(noise...))
	if got != 8 || all <= 10000 {
		t.Fatalf("runtime noise moved the count to %d (all %d), want 8", got, all)
	}
	if over := syscallsOverBudget(got, 8); over != "" {
		t.Fatalf("runtime noise fails the budget: %s", over)
	}

	// the per-thread opens follow the client's thread count, 5 or 6: left out, finished or resumed
	threads := slices.Concat(base,
		[]string{
			`openat(AT_FDCWD, "/proc/4242/task/4243/status", O_RDONLY|O_CLOEXEC) = 8`,
			`openat(AT_FDCWD, "/proc/4242/task/4244/status", O_RDONLY|O_CLOEXEC <unfinished ...>`,
			`<... openat resumed>) = 9`,
		})
	if got, _ := countOf(t, window(threads...)); got != 8 {
		t.Fatalf("per-thread opens counted: %d, want 8", got)
	}
}

// TestOneExtraOpenatOrRoundTripFailsTheBudget: a change to the dispatch path that adds one file open, or one round trip,
// is over the baseline, finished or split across an <unfinished ...> line.
func TestOneExtraOpenatOrRoundTripFailsTheBudget(t *testing.T) {
	base := slices.Concat(
		repeat(3, `openat(AT_FDCWD, "/etc/ld.so.cache", O_RDONLY|O_CLOEXEC) = 3`),
		repeat(2, `sendmsg(7, {msg_iov=[{iov_base="x", iov_len=1}]}, 0) = 1`),
		repeat(2, `recvmsg(7, {msg_iov=[{iov_base="x", iov_len=1}]}, 0) = 1`),
	)
	baseline, _ := countOf(t, window(base...))
	cases := map[string][]string{
		"an extra openat":                {`openat(AT_FDCWD, "/var/lib/frostline/state.json", O_RDONLY|O_CLOEXEC) = 11`},
		"an extra openat, split":         {`openat(AT_FDCWD, "/var/lib/frostline/state.json", O_RDONLY <unfinished ...>`, `<... openat resumed>) = 11`},
		"an extra failed openat":         {`openat(AT_FDCWD, "/var/lib/frostline/gone", O_RDONLY) = -1 ENOENT (No such file or directory)`},
		"an extra stat":                  {`newfstatat(AT_FDCWD, "/var/lib/frostline", {st_mode=S_IFDIR}, 0) = 0`},
		"an extra round trip":            {`sendmsg(7, {msg_iov=[{iov_base="x", iov_len=1}]}, 0) = 1`, `recvmsg(7, {msg_iov=[{iov_base="x", iov_len=1}]}, 0) = 1`},
		"an extra process":               {`execve("/bin/helper", ["helper"], []) = 0`},
		"an extra connect":               {`connect(8, {sa_family=AF_UNIX, sun_path="/run/frostline.sock"}, 21) = 0`},
		"an extra open of /proc/PID/cwd": {`openat(AT_FDCWD, "/proc/4242/cwd", O_RDONLY) = 12`},
		"a write and a read on a socket": {`write(7<socket:[4711]>, "x", 1) = 1`, `read(7<socket:[4711]>, "x", 1) = 1`},
		"a socket read, split":           {`read(7<socket:[4711]>, <unfinished ...>`, `<... read resumed>"x", 1) = 1`},
		"a socket writev":                {`writev(7<socket:[4711]>, [{iov_base="x", iov_len=1}], 1) = 1`},
	}
	for name, extra := range cases {
		got, _ := countOf(t, window(slices.Concat(base, extra)...))
		if over := syscallsOverBudget(got, baseline); over == "" {
			t.Errorf("%s: count %d against baseline %d did not fail the budget", name, got, baseline)
		}
	}
	if over := syscallsOverBudget(baseline, 0); over == "" {
		t.Error("a missing baseline did not fail the budget")
	}
}

// TestPipesFilesAndRetriedSocketReadsAreNotARoundTrip: read and write count only on a socket, and only when they did something.
func TestPipesFilesAndRetriedSocketReadsAreNotARoundTrip(t *testing.T) {
	base := []string{`sendmsg(7<socket:[4711]>, {msg_iov=[{iov_base="x", iov_len=1}]}, 0) = 1`}
	baseline, _ := countOf(t, window(base...))
	noise := slices.Concat(base,
		repeat(40, `read(9<pipe:[12]>, "x", 8) = 1`),
		repeat(40, `write(1<pipe:[13]>, "x", 1) = 1`),
		repeat(40, `read(10<anon_inode:[eventfd]>, "\1\0\0\0\0\0\0\0", 8) = 8`),
		repeat(40, `read(3</proc/self/maps>, "x", 8) = 8`),
		repeat(40, `read(7<socket:[4711]>, 0xc000, 8) = -1 EAGAIN (Resource temporarily unavailable)`),
		repeat(40, `write(7<socket:[4711]>, "x", 1) = -1 EINTR (Interrupted system call)`),
	)
	if got, _ := countOf(t, window(noise...)); got != baseline {
		t.Fatalf("pipes, files and retried socket reads moved the count from %d to %d", baseline, got)
	}
}
