package autopsy

import (
	"math/rand/v2"
	"strings"
	"testing"
)

// prefilterFrags are the fragments the pattern is made of, and near misses of them.
var prefilterFrags = []string{"frostline-limit-hit", "frostline-abort", "darling:", "darlingserver:", "darling", "linux-display ", "linux-display",
	"Unimplemented ", "Unimplemented", "ENOSYS", "enosys", "Function not implemented", "Function not", "errno", "errno=78", "errno 38", "errno  =  38",
	"errno=3", "bootstrap", "1102", "x1102", "NSCocoaErrorDomain", "oom", "oom_kill", "oom-kill", "oom_killer", "OOM", "MemoryMax", "Out of memory",
	"pids.max", "pids_max", "TasksMax", "Resource temporarily unavailable", "crash loop", "crash-loop", "crashloop", "crash  loop", "respawn",
	"restarting daemon", "Terminating app", "Fatal error:", "Assertion failed", "libc++abi", "BUG IN ", "BUG IN CLIENT", "Disconnect with invalid",
	"Invalid wlh", "EXC_", "EXC_BAD_ACCESS", "_EXC_", "Unhandled JS", "RCTRedBox", "plan-timeout", "plan timeout", "plantimeout", "plan  timeout",
	"timed out", "timeout", "time out", "timed  out", "timedout", "timeday out", "SIG", "SIG9", "SIGKILL", "SIG ", "* thread #", "*thread #",
	"thread #", "frame #", "* frame #", "*frame #", "  frame #", "Program received signal", "#1", "#12 ", "# ", "#a ", "Process:", "Process: x",
	"Exception Type:", "Crashed Thread:", "xpc", "libxpc", "xpc_", "mach", "machine", "mach-o", " ", "\t", "  ", "x", "abc", "_", "-", "=", ".", "\x1c", "\v"}

// The written-out prefilter must say what the pattern says on every line of ASCII: lines made of the fragments the pattern is made
// of, joined with the characters that decide a word boundary or a space. 40,000 lines: 200,000 took 80 s of the race run
// (2026-12-11); FuzzAsciiPrefilterIsThePattern searches further, guided by coverage and without the race detector.
func TestAsciiPrefilterIsThePattern(t *testing.T) {
	frags := prefilterFrags
	t.Parallel()
	rng := rand.New(rand.NewPCG(1, 2)) //nolint:gosec // a fixed seed makes the same lines every run
	for range 40000 {
		var b strings.Builder
		for n := rng.IntN(5); n >= 0; n-- {
			b.WriteString(frags[rng.IntN(len(frags))])
			if rng.IntN(3) == 0 {
				b.WriteString([]string{" ", "_", "-", "x", "9", ""}[rng.IntN(6)])
			}
		}
		line := b.String()
		if got, want := asciiPrefilter(line), rxLinePre.MatchString(line); got != want {
			t.Fatalf("%q: written out %v, pattern %v", line, got, want)
		}
	}
}

func FuzzAsciiPrefilterIsThePattern(f *testing.F) {
	for i, frag := range prefilterFrags {
		f.Add(frag)
		f.Add(frag + " " + prefilterFrags[(i*7+3)%len(prefilterFrags)])
	}
	f.Fuzz(func(t *testing.T, line string) {
		if len(line) > 512 { // the alternatives are a few words long: a longer line only slows the pattern (50k inputs took 33 s, 12-11)
			return
		}
		for i := range len(line) {
			if line[i] >= 0x80 {
				return // the prefilter is the pattern on ASCII; a line with other bytes goes to the pattern itself
			}
		}
		if got, want := asciiPrefilter(line), rxLinePre.MatchString(line); got != want {
			t.Fatalf("%q: written out %v, pattern %v", line, got, want)
		}
	})
}
