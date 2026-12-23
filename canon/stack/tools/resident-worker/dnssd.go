package main

// dnssd-hold: serve.py after ready.json (see README). Parks the wait for the private mdnsd until the bound, then execs back
// into serve.py --resume-fd for its own finally block (kill, post-checks, result.json).

import (
	"bytes"
	"os"
	"path/filepath"
	"syscall"
	"time"
)

// resolverEvery is how soon a device's DNS daemon takes the machine's new DNS servers, after the namespace service has shown them to
// the device (30 s at most).
const resolverEvery = 10 * time.Second

// followResolver sends the daemon a SIGHUP each time the resolver file says something new: mDNSResponder reads it at its start and then
// only when told to. A file that is gone for a moment changes nothing.
func followResolver(child int, path string, every time.Duration) {
	last, _ := os.ReadFile(path)
	seen, _ := os.Stat(path)
	for range time.Tick(every) {
		st, err := os.Stat(path)
		if err != nil || seen != nil && os.SameFile(seen, st) && seen.ModTime().Equal(st.ModTime()) && seen.Size() == st.Size() {
			continue
		}
		now, err := os.ReadFile(path)
		if err != nil {
			continue
		}
		if seen = st; !bytes.Equal(now, last) {
			last = now
			_ = syscall.Kill(child, syscall.SIGHUP)
		}
	}
}

func dnssdMain(args []string) int {
	var resume []string
	for i, a := range args {
		if a == "--" {
			resume = args[i+1:]
			args = args[:i]
			break
		}
	}
	if len(resume) < 2 || !filepath.IsAbs(resume[0]) {
		logf("dnssd-hold: no resume argv")
		return 2
	}
	fd, okfd := handoffFD(args)
	sum := argStr(args, "--handoff-sha256")
	var rec map[string]any
	var err error
	if okfd {
		rec, _, err = readHandoff(fd, sum, "dnssd-hold")
		_ = setCloexec(fd, true)
	} else {
		err = os.ErrInvalid
	}
	child := rInt(rec, "child_pid")
	if err == nil && child <= 1 {
		err = os.ErrInvalid
	}
	if err != nil {
		logf("fallback: %v", err)
		// #1184 review 1: Python's cleanup context is its own sealed record; it goes back untouched (the fd stays open
		// across the exec) and serve.py re-verifies it against the digest it wrote.
		back := map[string]any{"kind": "dnssd-hold-resume", "v": 1, "event": "stay", "why": err.Error()}
		var keep []int
		if okfd && fd > 2 {
			back["handoff_fd"], back["handoff_sha256"] = fd, sum
			keep = []int{fd}
		}
		holdSignals(nil, syscall.SIGINT, syscall.SIGTERM)
		e := execBack(resume, back, keep)
		logf("cannot return to Python: %v", e)
		return 1
	}
	// #1184 review 3: SIGINT is KeyboardInterrupt in serve.py's wait, which runs its cleanup: go back for it. r3: SIGTERM
	// too (serve.py's handler ends its wait the same way and writes result.json)
	intr := earlySig // subscribed in init (r4)
	// the deadline is on CLOCK_MONOTONIC (Python's time.monotonic), which execve does not reset
	var ts syscall.Timespec
	clockMonotonic(&ts)
	now := float64(ts.Sec) + float64(ts.Nsec)/1e9
	remaining := rNum(rec, "deadline_monotonic") - now
	if remaining < 0.1 {
		remaining = 0.1
	}
	go followResolver(child, "/etc/resolv.conf", resolverEvery)
	waited := make(chan string, 1)
	go func() {
		event := "deadline"
		if pfd, err := pidfdOpen(child); err == nil {
			if len(pollIn([]int{pfd}, int(remaining*1000))) > 0 {
				event = "exited"
			}
			_ = syscall.Close(pfd)
		} else {
			end := time.Now().Add(time.Duration(remaining * float64(time.Second)))
			for time.Now().Before(end) {
				if st := procState(child); st == "" || st == "Z" {
					event = "exited"
					break
				}
				time.Sleep(50 * time.Millisecond)
			}
		}
		waited <- event
	}()
	var event string
	select {
	case event = <-waited:
	case sig := <-intr:
		event = "interrupt"
		if sig == syscall.SIGTERM {
			event = "terminate"
		}
	}
	// never reaped here: serve.py's own wait reads the exit status after the exec back
	// rec is set: without a record (no handoff fd, or a `null` one, which readHandoff refuses by its kind) the fallback above ran
	rec["kind"], rec["event"] = "dnssd-hold-resume", event //nolint:nilaway // set, as the line above says
	holdSignals(intr, syscall.SIGINT, syscall.SIGTERM)
	e := execBack(resume, rec, nil)
	logf("cannot return to Python: %v", e)
	return 1
}
