package main

// runner: the idle wait of an installed device's runner (runtime/app-runner/run.py _generations), go-device-worker r2.
// run.py parks here once its generation is idle (guest policy checked, snapshots taken, no request in flight). This process
// never reads the DeviceHost channel and never reaps a child: it only waits for the generation's end (the channel is readable,
// or without a DeviceHost the pidfd of the app run.py started itself), a relaunch request in the host-owned control folder or the
// core's word that one is about to follow (event wake), the darlingserver's exit, the --seconds bound, or (r3) the wake
// time of a sleeping base-layer check run.py handed over (event deferred-check), a request to the live time page (event
// time-page: run.py is its only writer) or a change in the device caches run.py saves (event caches), and keeps the
// live shader counters (frames/shader-counters.json) current. Every one of those events execs back into run.py with the
// state file named in the record; run.py goes on in the same iteration of its loop. SIGTERM keeps its default action.
// The teardown marker (control/teardown) is an event only in a park of the unrequested-exit grace wait (r4), as in
// run.py: its idle wait does not read it (run.sh's down then signals the runner's processes).

import (
	"encoding/json"
	"fmt"
	"os"
	"os/signal"
	"path/filepath"
	"strings"
	"syscall"
	"time"
	"unsafe"
)

type runnerPark struct {
	rec        map[string]any
	resume     []string
	keepFds    []int
	generation int // readable once the generation has ended: the DeviceHost channel, or the app's pidfd without a DeviceHost
	serverPfd  int
	inotify    int
	control    string
	deadline   float64
	wake       float64 // r3: when a handed-over base-layer check is due (0 = none)
	stateFile  string
	stateSHA   string
	shader     *shaderGate
	handoffFd  int
	handoffSum string
	serverPid  int    // #1212 review 3: polled through /proc when no pidfd could be opened
	watchIno   uint64 // the control folder the watch is on (dev, ino); a replaced folder is watched again
	watchDev   uint64
	armed      bool    // the inotify watch is on the current control folder
	nextScan   float64 // the next fallback scan of the control folder
	intr       chan os.Signal
	// r4: a park in the unrequested-exit grace wait (the generation already ended) also wakes for the teardown mark
	// run.sh writes into the control folder, as run.py's grace loop does
	teardownWakes bool
	timePage      bool        // a frostline-time-scale-*.req wakes run.py, whose TimePage answers it
	caches        *cacheWatch // the device caches run.py saves when they change; nil without any
}

// #1212 review 3: like frostline_watch.PathWatch, a lost watch (folder deleted, moved or replaced, queue overflow) is set
// up again, and the folder is also scanned without an event: every 0.25 s while no watch is armed, else every 5 s.
const (
	inIgnored    = 0x00008000
	inUnmount    = 0x00002000
	inOnlydir    = 0x01000000
	scanUnarmedS = 0.25
	scanArmedS   = 5.0
	watchMask    = syscall.IN_CREATE | syscall.IN_MOVED_TO | syscall.IN_DELETE_SELF | syscall.IN_MOVE_SELF | inOnlydir
)

func monoNow() float64 {
	var ts syscall.Timespec
	clockMonotonic(&ts)
	return float64(ts.Sec) + float64(ts.Nsec)/1e9
}

func runnerMain(args []string) int {
	var resume []string
	for i, a := range args {
		if a == "--" {
			resume = args[i+1:]
			args = args[:i]
			break
		}
	}
	if len(resume) < 2 || !filepath.IsAbs(resume[0]) {
		logf("runner: no resume argv")
		return 2
	}
	fd, okfd := handoffFD(args)
	sum := argStr(args, "--handoff-sha256")
	var rec map[string]any
	var err error
	if okfd {
		rec, _, err = readHandoff(fd, sum, "runner")
		_ = setCloexec(fd, true)
	} else {
		err = os.ErrInvalid
	}
	if err == nil {
		var p *runnerPark
		if p, err = safeNewRunner(rec, resume, fd, sum); err == nil {
			settled()
			return p.loop()
		}
	}
	logf("fallback: %v", err)
	// as dnssd-hold (#1184 review 1): run.py's own sealed record goes back untouched; it names the state file
	back := map[string]any{"kind": "runner-resume", "v": 1, "event": "stay", "why": err.Error()}
	var keep []int
	if okfd && fd > 2 {
		back["handoff_fd"], back["handoff_sha256"] = fd, sum
		keep = append(keep, fd)
	}
	if rec != nil {
		keep = append(keep, rInts(rec, "keep_fds")...)
	}
	if rec != nil {
		back["run_dir"] = rStr(rec, "run_dir")
	}
	holdSignals(nil, syscall.SIGINT, syscall.SIGTERM)
	e := execBack(resume, back, keep)
	logf("cannot return to Python: %v", e)
	return 1
}

func safeNewRunner(rec map[string]any, resume []string, fd int, sum string) (p *runnerPark, err error) {
	defer func() {
		if r := recover(); r != nil {
			p, err = nil, fmt.Errorf("panic at start: %v", r)
		}
	}()
	if os.Getenv("FROSTLINE_RESIDENT_TEST_PANIC") == "init" {
		panic("test")
	}
	p = &runnerPark{rec: rec, resume: resume, keepFds: rInts(rec, "keep_fds"),
		serverPfd: -1, inotify: -1, control: rStr(rec, "control"), deadline: rNum(rec, "deadline_monotonic"), wake: rNum(rec, "wake_monotonic"),
		stateFile: rStr(rec, "state_file"), stateSHA: rStr(rec, "state_sha256"), handoffFd: fd, handoffSum: sum,
		teardownWakes: rBool(rec, "teardown_wakes"), timePage: rBool(rec, "time_page"), caches: newCacheWatch(rMap(rec, "caches"))}
	if p.control == "" || p.stateFile == "" || len(p.stateSHA) != 64 || p.deadline <= 0 {
		return nil, fmt.Errorf("record incomplete")
	}
	if p.generation, err = generationFd(rec); err != nil {
		return nil, err
	}
	for _, k := range p.keepFds {
		_ = setCloexec(k, true) // nothing is started here, but no fd leaks if something ever is; execBack clears it
	}
	if pid := rInt(rec, "kept_server_pid"); pid > 1 {
		p.serverPid = pid
		if os.Getenv("FROSTLINE_RESIDENT_TEST_NO_PIDFD") == "" {
			if pfd, e := pidfdOpen(pid); e == nil {
				p.serverPfd = pfd
			}
		}
	}
	p.arm()
	p.shader = newShaderGate(rMap(rec, "shader"))
	return p, nil
}

// generationFd is the fd of the record that tells the generation's end, checked to be what run.py named: the DeviceHost channel
// (an AF_UNIX socket, never read here), or without a DeviceHost a pidfd that pins the app run.py started.
func generationFd(rec map[string]any) (int, error) {
	if fd := rInt(rec, "channel_fd"); fd > 2 {
		if link, e := os.Readlink(fmt.Sprintf("/proc/self/fd/%d", fd)); e != nil || !strings.HasPrefix(link, "socket:") {
			return 0, fmt.Errorf("channel fd %d is not a socket", fd)
		}
		return fd, nil
	}
	fd, pid := rInt(rec, "generation_pidfd"), rInt(rec, "generation_pid")
	if fd <= 2 || pid <= 1 {
		return 0, fmt.Errorf("record incomplete: no fd for the generation's end")
	}
	info, e := os.ReadFile(fmt.Sprintf("/proc/self/fdinfo/%d", fd))
	if e != nil || !strings.Contains(string(info), fmt.Sprintf("\nPid:\t%d\n", pid)) {
		return 0, fmt.Errorf("fd %d is no pidfd of the app %d", fd, pid)
	}
	return fd, nil
}

// arm (re)creates the inotify watch on the control folder; armed reports whether it is on the folder now at that path.
func (p *runnerPark) arm() {
	if p.inotify >= 0 {
		_ = syscall.Close(p.inotify)
		p.inotify = -1
	}
	p.armed = false
	var st syscall.Stat_t
	if syscall.Stat(p.control, &st) != nil {
		return
	}
	in, _, e := syscall.RawSyscall(syscall.SYS_INOTIFY_INIT1, syscall.IN_CLOEXEC|syscall.IN_NONBLOCK, 0, 0)
	if e != 0 {
		return
	}
	p.inotify = int(in)
	if os.Getenv("FROSTLINE_RESIDENT_TEST_NO_WATCH") != "" || addWatchWd(p.inotify, p.control, watchMask) < 0 {
		_ = syscall.Close(p.inotify)
		p.inotify = -1
		return
	}
	p.armed, p.watchDev, p.watchIno = true, uint64(st.Dev), uint64(st.Ino)
}

// watchStale: the watch was lost, or the path now names another folder (replaced after the watch was set).
func (p *runnerPark) watchStale() bool {
	if !p.armed {
		return true
	}
	var st syscall.Stat_t
	if syscall.Stat(p.control, &st) != nil {
		return true
	}
	return uint64(st.Dev) != p.watchDev || uint64(st.Ino) != p.watchIno
}

// serverGone: the kept server has exited (only used when no pidfd could be opened; it is our unreaped child, so its PID
// stays its own as a zombie until run.py reaps it).
func (p *runnerPark) serverGone() bool {
	if p.serverPfd >= 0 || p.serverPid <= 1 {
		return false
	}
	st := procState(p.serverPid)
	return st == "" || st == "Z" || st == "X"
}

// request is the event a file of this name in the control folder asks for, "" for none: a relaunch (run.py's relaunch_take
// reads the same names), the word that one is about to follow (the core's, before it starts the relaunch step: run.py is up again
// by the time the request comes) or something of the live time page (TimePage.poll).
func (p *runnerPark) request(name string) string {
	switch {
	case !strings.HasSuffix(name, ".req"):
	case strings.HasPrefix(name, "frostline-relaunch-"):
		return "relaunch"
	case strings.HasPrefix(name, "frostline-wake-"):
		return "wake"
	case p.timePage && strings.HasPrefix(name, "frostline-time-scale-"):
		return "time-page"
	}
	return ""
}

// requestPending is the event a request in the control folder asks for; a relaunch comes before the rest.
func (p *runnerPark) requestPending() string {
	ents, err := os.ReadDir(p.control)
	if err != nil {
		return ""
	}
	event := ""
	for _, e := range ents {
		if ev := p.request(e.Name()); ev == "relaunch" {
			return ev
		} else if ev != "" {
			event = ev
		}
	}
	return event
}

func (p *runnerPark) teardownMarked() bool {
	return p.teardownWakes && lexists2(p.control+"/teardown")
}

// drainInotify reads every queued event and reports whether one named a request (or, in a grace park, the
// teardown mark); a lost watch disarms it.
func (p *runnerPark) drainInotify() bool {
	if p.inotify < 0 {
		return false
	}
	found := false
	buf := make([]byte, 8192)
	for {
		n, err := syscall.Read(p.inotify, buf)
		if n <= 0 || err != nil {
			return found
		}
		for off := 0; off+syscall.SizeofInotifyEvent <= n; {
			ev := (*syscall.InotifyEvent)(unsafe.Pointer(&buf[off]))
			nameLen := int(ev.Len)
			end := off + syscall.SizeofInotifyEvent + nameLen
			if end > n {
				break
			}
			name := strings.TrimRight(string(buf[off+syscall.SizeofInotifyEvent:end]), "\x00")
			if p.request(name) != "" || ev.Mask&syscall.IN_Q_OVERFLOW != 0 || (p.teardownWakes && name == "teardown") {
				found = true
			}
			if ev.Mask&(syscall.IN_Q_OVERFLOW|inIgnored|inUnmount|syscall.IN_DELETE_SELF|syscall.IN_MOVE_SELF) != 0 {
				p.armed = false
				found = true
			}
			off = end
		}
	}
}

func (p *runnerPark) back(event, why string) int {
	rec := map[string]any{"kind": "runner-resume", "v": 1, "event": event, "state_file": p.stateFile,
		"state_sha256": p.stateSHA, "run_dir": rStr(p.rec, "run_dir"), "state_bytes": rInt(p.rec, "state_bytes")}
	if why != "" {
		rec["why"] = why
	}
	holdSignals(p.intr, syscall.SIGINT, syscall.SIGTERM) // run.py end_on_term unblocks SIGTERM once its handler is set
	err := execBack(p.resume, rec, p.keepFds)
	logf("cannot return to Python for %s: %v", event, err)
	return 1
}

func (p *runnerPark) loop() (code int) {
	defer func() {
		if r := recover(); r != nil {
			logf("panic: %v; the runner goes back to Python", r)
			code = p.back("stay", fmt.Sprintf("panic: %v", r))
		}
	}()
	// SIGINT is KeyboardInterrupt in run.py, whose end-of-life block still runs: go back for it
	intr := earlySig // subscribed in init (r4)
	p.intr = intr
	go p.endOnTerm()
	if event := p.requestPending(); event != "" {
		return p.back(event, "")
	}
	if p.teardownMarked() {
		return p.back("teardown", "")
	}
	p.shader.tick(true)
	for {
		select {
		case <-intr:
			return p.back("interrupt", "")
		default:
		}
		if os.Getenv("FROSTLINE_RESIDENT_TEST_PANIC") == "loop" {
			panic("test")
		}
		now := monoNow()
		if now >= p.deadline {
			return p.back("bound", "")
		}
		if p.wake > 0 && now >= p.wake {
			return p.back("deferred-check", "") // run.py re-arms the check; it walks in Python, then parks again
		}
		if p.serverGone() {
			return p.back("server-died", "")
		}
		if p.teardownMarked() { // r4 grace park; checked every wake, so a lost watch cannot hide it (#1212 review 3)
			return p.back("teardown", "")
		}
		if p.watchStale() {
			p.arm()
			p.nextScan = 0
		}
		if now >= p.nextScan {
			if event := p.requestPending(); event != "" {
				return p.back(event, "")
			}
			if p.armed {
				p.nextScan = now + scanArmedS
			} else {
				p.nextScan = now + scanUnarmedS
			}
		}
		if p.caches.changed(now) {
			return p.back("caches", "") // run.py saves them as it parks again
		}
		wait := p.deadline - now
		if p.wake > 0 && p.wake-now < wait {
			wait = p.wake - now
		}
		if d := p.shader.next - now; d < wait {
			wait = d
		}
		if wait > 1 {
			wait = 1 // SIGINT is noticed within a second (the poll is not interrupted by a handled signal)
		}
		if d := p.nextScan - now; d < wait {
			wait = d
		}
		if p.serverPfd < 0 && p.serverPid > 1 && wait > scanUnarmedS {
			wait = scanUnarmedS
		}
		if wait < 0.01 {
			wait = 0.01
		}
		fds := []int{p.generation}
		if p.serverPfd >= 0 {
			fds = append(fds, p.serverPfd)
		}
		if p.inotify >= 0 {
			fds = append(fds, p.inotify)
		}
		ready := pollIn(fds, int(wait*1000))
		for _, f := range ready {
			switch f {
			case p.generation:
				return p.back("generation", "")
			case p.serverPfd:
				return p.back("server-died", "")
			case p.inotify:
				if p.drainInotify() {
					p.nextScan = 0 // scanned at the top of the loop, after the watch is set up again if it was lost
				}
			}
		}
		p.shader.tick(false)
	}
}

// endOnTerm (root 12-13): run.sh's SIGTERM before the unit's kill. The parked runner writes CONTROL/ended as run.py's
// end_on_term does and dies of the signal. Advisory: a hard kill writes none, and every reader handles that.
func (p *runnerPark) endOnTerm() {
	<-termSig
	writeEnded(p.control)
	signal.Reset(syscall.SIGTERM)
	_ = syscall.Kill(os.Getpid(), syscall.SIGTERM)
	select {}
}

func writeEnded(control string) {
	status, reason := "terminated", "sigterm"
	if b, err := os.ReadFile(filepath.Join(control, "ending")); err == nil && len(strings.TrimSpace(string(b))) > 0 {
		status, reason = strings.TrimSpace(string(b[:min(len(b), 32)])), "runner-end"
	}
	body, err := json.Marshal(map[string]string{"status": status, "reason": reason, "utc": time.Now().UTC().Format("2006-01-02T15:04:05Z")})
	tmp := filepath.Join(control, ".ended.tmp")
	if err == nil && os.WriteFile(tmp, body, 0o600) == nil {
		_ = os.Rename(tmp, filepath.Join(control, "ended"))
	}
}
