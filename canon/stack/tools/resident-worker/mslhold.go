package main

// msl-hold: flmslc.py serve once it had no work for a while (see README). Waits for a request in the shader cache's req/ folder,
// then execs back into flmslc.py serve, which claims and compiles it.
//
// The phones of one kit share the cache, so every sleeping service sees every request. The first one to put down the request's
// mark (CACHE/tmp/wake-KEY, O_EXCL, in a folder no guest writes) wakes for it; the others sleep on. They look again after
// mslOther, and one of them wakes when the request still lies there: the phone of the first one may be paused, or gone.

import (
	"errors"
	"os"
	"path/filepath"
	"regexp"
	"syscall"
	"time"
)

const (
	mslAwake = 10 * time.Millisecond  // a service that is awake takes a request in this time: then nobody wakes for it
	mslOther = time.Second            // so long another sleeper's mark holds
	mslLook  = 5 * time.Second        // a look without an event (one can be lost, a folder made again): well within the 20 s an app waits
	mslPoll  = 500 * time.Millisecond // looks without a watch
	mslBatch = 512                    // names read at a time: a guest may fill the folder, and every request is still found
	mslMask  = syscall.IN_CREATE | syscall.IN_MOVED_TO | syscall.IN_DELETE_SELF | syscall.IN_MOVE_SELF | inOnlydir
)

var mslRequest = regexp.MustCompile(`^([0-9a-f]{64})\.json$`)

type mslHold struct {
	req, marks string // CACHE/req (a guest writes it), CACHE/tmp (no guest does)
	watch      int
	closed     bool                        // req cannot be opened, and that is said
	quiet      time.Time                   // no request was seen since
	rest       func(watch int, sum uint64) // waits at rest for more; returns when it cannot
}

func mslHoldMain(args []string) int {
	args, resume := splitResume(args)
	if len(resume) < 2 || !filepath.IsAbs(resume[0]) {
		logf("msl-hold: no resume argv")
		return 2
	}
	why := "--woken"
	key, err := "", os.ErrInvalid
	cache := argStr(args, "--cache") // from its rest: what the record said
	if fd, ok := handoffFD(args); ok && cache == "" {
		var rec map[string]any
		rec, _, err = readHandoff(fd, argStr(args, "--handoff-sha256"), "msl-hold")
		_ = syscall.Close(fd)
		if err == nil {
			cache = rStr(rec, "cache")
		}
	}
	if cache != "" {
		key, err = holdForShader(cache, func(watch int, sum uint64) {
			restAgain(restText(nil, restItem{'x', watch})+restWatch(filepath.Join(cache, "req"), sum, mslLook),
				append([]string{"msl-hold", "--cache", cache, "--"}, resume...), nil, watch)
		})
	}
	if err != nil { // the service then stays in Python and does not come here again
		logf("fallback: msl-hold: %v", err)
		why, key = "--awake", err.Error()
	}
	e := syscall.Exec(resume[0], append(append([]string{}, resume...), why, key), os.Environ())
	logf("cannot return to Python: %v", e)
	return 1
}

// holdForShader waits until a request is this service's to wake for, and names it.
func holdForShader(cache string, rest func(watch int, sum uint64)) (string, error) {
	if !filepath.IsAbs(cache) {
		return "", errors.New("no cache folder")
	}
	h := mslHold{req: filepath.Join(cache, "req"), marks: filepath.Join(cache, "tmp"), watch: -1, quiet: time.Now(), rest: rest}
	defer h.unwatch()
	if rested {
		time.Sleep(mslAwake) // what ended the rest may be a request that somebody awake takes
	}
	for {
		h.arm() // before the look: a request that comes after the look is an event
		sum := statSum(h.req)
		key, next := h.look()
		if key != "" {
			return key, nil
		}
		if next != mslLook {
			h.quiet = time.Now()
		} else if h.watch >= 0 && h.rest != nil && restDue(h.quiet) {
			h.rest(h.watch, sum)
		}
		if h.watch < 0 {
			time.Sleep(min(next, mslPoll))
			continue
		}
		if len(pollIn([]int{h.watch}, int(next/time.Millisecond))) > 0 {
			drainFD(h.watch)
			time.Sleep(mslAwake)
		}
	}
}

// arm puts the watch on the folder that is at the path now. For the folder that has it already this changes nothing.
func (h *mslHold) arm() {
	if h.watch < 0 {
		fd, _, e := syscall.RawSyscall(syscall.SYS_INOTIFY_INIT1, syscall.IN_CLOEXEC|syscall.IN_NONBLOCK, 0, 0)
		if e != 0 {
			return
		}
		h.watch = int(fd)
	}
	if addWatchWd(h.watch, h.req, mslMask) < 0 {
		h.unwatch()
	}
}

func (h *mslHold) unwatch() {
	if h.watch >= 0 {
		_ = syscall.Close(h.watch)
		h.watch = -1
	}
}

// look says which request to wake for, or after how long to look again without an event.
func (h *mslHold) look() (string, time.Duration) {
	fd, err := openGuestFolder(h.req)
	if err != nil {
		if !h.closed {
			logf("msl-hold: no request can be seen, %s: %v", h.req, err)
		}
		h.closed = true
		return "", mslLook
	}
	h.closed = false
	defer func() { _ = syscall.Close(fd) }()
	dup, err := syscall.Dup(fd)
	if err != nil {
		return "", mslOther
	}
	dir := os.NewFile(uintptr(dup), ".")
	defer func() { _ = dir.Close() }()
	next := mslLook
	for {
		names, err := dir.Readdirnames(mslBatch)
		for _, name := range names {
			m := mslRequest.FindStringSubmatch(name)
			if m == nil {
				continue
			}
			if h.mine(m[1]) {
				return m[1], 0
			}
			next = mslOther
		}
		if err != nil {
			return "", next
		}
	}
}

// mine puts down the mark of a request. A mark that is older than mslOther was of no use, and is replaced.
func (h *mslHold) mine(key string) bool {
	mark := filepath.Join(h.marks, "wake-"+key)
	for range 2 {
		fd, err := syscall.Open(mark, syscall.O_WRONLY|syscall.O_CREAT|syscall.O_EXCL|syscall.O_NOFOLLOW|syscall.O_CLOEXEC, 0o600)
		if err == nil {
			_ = syscall.Close(fd)
			return true
		}
		if !errors.Is(err, syscall.EEXIST) {
			return true // no room for a mark: rather two that wake than nobody
		}
		var st syscall.Stat_t
		if syscall.Lstat(mark, &st) == nil {
			if age := time.Since(time.Unix(st.Mtim.Sec, st.Mtim.Nsec)); age >= 0 && age < mslOther {
				return false
			}
		}
		_ = syscall.Unlink(mark)
	}
	return false
}

func drainFD(fd int) {
	var b [4096]byte
	for {
		if n, err := syscall.Read(fd, b[:]); n <= 0 || err != nil {
			return
		}
	}
}

// splitResume parts a personality's own arguments from the argv it goes back to, behind "--".
func splitResume(args []string) (own, resume []string) {
	for i, a := range args {
		if a == "--" {
			return args[:i], args[i+1:]
		}
	}
	return args, nil
}
