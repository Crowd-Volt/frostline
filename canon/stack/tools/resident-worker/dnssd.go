package main

// dnssd-hold: serve.py after ready.json (see README). Parks the wait for the private mdnsd until the bound, then execs back
// into serve.py --resume-fd for its own finally block (kill, post-checks, result.json).

import (
	"crypto/sha256"
	"encoding/hex"
	"math"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"
)

const (
	// resolverEvery is how soon a device's DNS daemon takes the machine's new DNS servers, after the namespace service has shown them to
	// the device (30 s at most).
	resolverEvery = 10 * time.Second
	// resolverSettles is the time between the two reads that must say the same.
	resolverSettles = 50 * time.Millisecond
	resolverFile    = "/etc/resolv.conf"
)

// followResolver sends the daemon a SIGHUP each time the resolver file says something new: mDNSResponder reads it at its start and then
// only when told to. last is the SHA-256 of what serve.py found there just before it started the daemon ("" for no file), so a change since
// is told too. A file that is gone for a moment changes nothing yet. After a look that found nothing new it calls idle, with last and the
// file's stat from before the look.
func followResolver(child int, path, last string, every time.Duration, idle func(last string, sum uint64)) {
	sum := func() string {
		text, err := os.ReadFile(path)
		if err != nil {
			return last
		}
		s := sha256.Sum256(text)
		return hex.EncodeToString(s[:])
	}
	for ; ; time.Sleep(every) {
		was := statSum(path)
		if now, settled := newText(sum, last); settled {
			last = now
			_ = syscall.Kill(child, syscall.SIGHUP)
		} else if now == last && idle != nil {
			idle(last, was)
		}
	}
}

// newText looks whether the file says something else than last. A file that a program is writing anew in its place (two looks differ) does
// not say it yet.
func newText(sum func() string, last string) (string, bool) {
	now := sum()
	if now == last {
		return last, false
	}
	time.Sleep(resolverSettles)
	return now, now == sum()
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
	sum256 := argStr(args, "--handoff-sha256")
	var rec map[string]any
	var err error
	if okfd {
		rec, _, err = readHandoff(fd, sum256, "dnssd-hold")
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
			back["handoff_fd"], back["handoff_sha256"] = fd, sum256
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
	before, _ := rec["before"].(map[string]any) // serve.py's dns_input
	last := rStr(before, "sha256")
	if told := argStr(args, "--resolver"); told != "" { // from its rest: "-" for no file
		last = strings.TrimSuffix(told, "-")
	}
	started := time.Now()
	var leaving sync.Mutex // held for good by who takes this process away: the end of the wait, or the next rest
	go followResolver(child, resolverFile, last, resolverEvery, func(last string, sum uint64) {
		if !restDue(started) || !leaving.TryLock() {
			return
		}
		defer leaving.Unlock()
		if len(intr) > 0 {
			return
		}
		left := rNum(rec, "deadline_monotonic") - monoNow()
		restAgain(restText([]syscall.Signal{syscall.SIGINT, syscall.SIGTERM}, restItem{'p', child},
			restItem{'t', int(min(max(1, math.Ceil(left)), math.MaxInt32))})+restWatch(resolverFile, sum, resolverEvery),
			append([]string{"dnssd-hold", "--handoff-fd", strconv.Itoa(fd), "--handoff-sha256", sum256, "--resolver", last + "-", "--"}, resume...),
			[]os.Signal{syscall.SIGINT, syscall.SIGTERM}, fd)
	})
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
	leaving.Lock()
	// never reaped here: serve.py's own wait reads the exit status after the exec back
	// rec is set: without a record (no handoff fd, or a `null` one, which readHandoff refuses by its kind) the fallback above ran
	rec["kind"], rec["event"] = "dnssd-hold-resume", event //nolint:nilaway // set, as the line above says
	holdSignals(intr, syscall.SIGINT, syscall.SIGTERM)
	e := execBack(resume, rec, nil)
	logf("cannot return to Python: %v", e)
	return 1
}
