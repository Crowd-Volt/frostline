package budget

import (
	"errors"
	"strings"
	"testing"
)

// The line strace printed when it lost a dying thread in a full check (12-08, lab-check2), as the traced run returned it.
const straceLostThread = "budget-usage {\"verb\":\"tap\",\"allocations\":6775,\"cpu_ns\":18470000}\n" +
	"/usr/bin/strace: ptrace(PTRACE_LISTEN,pid:3495462,sig:0): Input/output error\n"

func TestTraceTriesAgainOnlyWhenStraceLostADyingThread(t *testing.T) {
	exit1 := errors.New("exit status 1")
	cases := []struct {
		name  string
		runs  [][]byte // each try's output; a nil entry is a try that succeeds
		tries int
		fails bool
	}{
		{"strace lost a thread once", [][]byte{[]byte(straceLostThread), nil}, 2, false},
		{"it never stops losing one", [][]byte{[]byte(straceLostThread), []byte(straceLostThread), []byte(straceLostThread), nil}, straceAttempts, true},
		{"the workload failed", [][]byte{[]byte("--- FAIL: TestResourceWorkload\ntap call failed\n"), nil}, 1, true},
		{"another strace error", [][]byte{[]byte("/usr/bin/strace: ptrace(PTRACE_SEIZE,pid:1): Operation not permitted\n"), nil}, 1, true},
		{"another PTRACE_LISTEN errno", [][]byte{[]byte("/usr/bin/strace: ptrace(PTRACE_LISTEN,pid:7,sig:0): No such process\n"), nil}, 1, true},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			tries := 0
			var logged []string
			out, err := traceTries(func() ([]byte, error) {
				r := c.runs[tries]
				tries++
				if r == nil {
					return []byte("traced\n"), nil
				}
				return r, exit1
			}, func(line string) { logged = append(logged, line) })
			if tries != c.tries || (err != nil) != c.fails {
				t.Fatalf("tries=%d err=%v out=%q, want tries=%d fails=%v", tries, err, out, c.tries, c.fails)
			}
			if len(logged) != tries-1 {
				t.Fatalf("logged %q after %d tries", logged, tries)
			}
			for _, line := range logged {
				if !strings.Contains(line, "PTRACE_LISTEN,pid:3495462") {
					t.Fatalf("the retry log does not name strace's line: %q", line)
				}
			}
		})
	}
}
