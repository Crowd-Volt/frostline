package main

// supervise: the idle part of frostline.py supervise_tail for a generic installed app. Python parks here after one full
// iteration of the tail. This process keeps the waits (run.sh and app pidfds, the stop file, timers), the frame-log
// follower and the periodic app-data save; every decision that writes the session runs as a one-shot Python step
// (frostline.py _supervise-step SID EVENT); the end of life (stop path, reap, state=ended) runs after an exec back into
// `frostline.py _supervise SID --resume-fd N`, in this same PID.

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"time"
	"unsafe"
)

func wall() float64 { return float64(time.Now().UnixNano()) / 1e9 }

type fileSig struct {
	ok            bool
	dev, ino      uint64
	mtimeNs, size int64
}

func statSig(p string) fileSig {
	var st syscall.Stat_t
	if p == "" || syscall.Stat(p, &st) != nil {
		return fileSig{}
	}
	return fileSig{true, st.Dev, st.Ino, st.Mtim.Nano(), st.Size}
}

func lexists(p string) bool {
	var st syscall.Stat_t
	return p != "" && syscall.Lstat(p, &st) == nil
}

type supervisor struct {
	rec        map[string]any
	sid        string
	stopFile   string
	stateDir   string
	session    string // the session store key
	coreSocket string
	receipt    string
	appStderr  string
	repairReal string
	timeline   string
	device     bool
	stepArgv   []string
	resumeArgv []string
	keepFds    []int
	runsh      int
	runshPfd   int
	inotify    int
	fl         *frameLogs

	appPid      int
	appPfd      int
	appSig      fileSig
	appStepPid  int
	appDone     bool
	appErrSig   fileSig
	appGone     bool
	appVerified bool
	appUnit     string
	ownNumbers  bool   // a walled device: it numbers its own processes, and its receipt says such a number (processOf)
	unitRecord  string // the launch unit's stop record (unit-cgroup.json), written by its ExecStopPost
	unitSeen    bool   // the unit's cgroup was there once: its end may then be read from the journal
	journalRead int    // journal reads for a unit that ended with no record (at most journalReads)
	appTicks    int64

	cur       *stepJob // the one Python step in flight (#1184 review 6: steps never block the stop and run.sh waits)
	queue     []stepReq
	wakeR     int
	wakeW     int
	repinNext float64
	// repairNext is when a repair of the device's name lookups may be asked for again: a live hook keeps repairReal there
	repairNext float64

	tlOff    int64
	tlSeen   map[string]bool
	tlNew    bool
	tlReader *bufio.Reader
	bootNext float64

	appTurned bool    // an app ended or came up, and the record has not been read since, or says `relaunching`
	leftNext  float64 // when what a relaunch left may be asked for again

	sessRev   int64 // the revision of the session record last parsed
	repinOn   bool
	recordAt  float64 // when the record was last read
	repinAsk  float64 // when the record is read again though nothing says that the device was moved
	repinCalm float64 // since when the device was not moved and none of its processes was off its list
	repinAt   float64 // moved_at of the record last parsed
	ownCPUs   cpuMask // the CPUs of this process at the last look: a move takes it along
	appCgroup string  // the app unit's cgroup directory, once found

	execHost  bool
	execIdleS float64
	execBase  float64
	execAct   string
	execSlots string
	execAsked bool

	ps        map[string]any
	psOn      bool
	psPeriod  float64
	psNext    float64
	psPid     int
	psControl string

	ctrl    *ctrlServer // the device control server, while this process supervises (nil when the record asks none)
	ctrlDev *ctrlDevice
}

func superviseMain(args []string) int {
	// argv: [--handoff-fd N --handoff-sha256 HEX] -- RESUME_ARGV... (RESUME_ARGV = python3 -B frostline.py _supervise SID)
	var resume []string
	for i, a := range args {
		if a == "--" {
			resume = args[i+1:]
			args = args[:i]
			break
		}
	}
	if len(resume) < 2 || !filepath.IsAbs(resume[0]) {
		logf("supervise: no resume argv")
		return 2
	}
	fd, okfd := handoffFD(args)
	sum := argStr(args, "--handoff-sha256")
	var rec map[string]any
	var err error
	if okfd {
		rec, _, err = readHandoff(fd, sum, "supervise")
		_ = setCloexec(fd, true)
	} else {
		err = os.ErrInvalid
	}
	sid := resume[len(resume)-1]
	if err == nil && rStr(rec, "sid") != sid {
		err = os.ErrInvalid
	}
	if err != nil {
		logf("fallback: %v", err)
		return stayPython(resume, sid, nil, nil, err.Error())
	}
	adoptChannel(rec) // the core's control channel: close-on-exec before anything can start a child
	s, why := safeNewSupervisor(rec, resume)
	if s == nil {
		return stayPython(resume, sid, rec["session"], rInts(rec, "keep_fds"), why)
	}
	settled()
	return s.loop()
}

// safeNewSupervisor: #1184 review 6, a panic while the record is taken over goes back to the Python loop like a refusal.
func safeNewSupervisor(rec map[string]any, resume []string) (s *supervisor, why string) {
	defer func() {
		if r := recover(); r != nil {
			s, why = nil, fmt.Sprintf("panic at start: %v", r)
		}
	}()
	if os.Getenv("FROSTLINE_RESIDENT_TEST_PANIC") == "init" {
		panic("test")
	}
	s = newSupervisor(rec, resume)
	if s == nil {
		return nil, "record incomplete"
	}
	if doc, ok := rec["session"].(map[string]any); ok {
		lastRecords.LoadOrStore(s.coreSocket+"\x00"+s.session, heldRecord{doc: doc})
	}
	return s, ""
}

// stayPython: go back to the Python supervisor's own loop (this record could not be used).
func stayPython(resume []string, sid string, session any, keep []int, why string) int {
	err := execBack(resume, map[string]any{"kind": "supervise-resume", "v": 1, "event": "stay", "sid": sid, "why": why,
		"session": session}, keep)
	logf("cannot return to Python: %v", err)
	return 1
}

func newSupervisor(rec map[string]any, resume []string) *supervisor {
	s := &supervisor{rec: rec, sid: rStr(rec, "sid"), stopFile: rStr(rec, "stop_file"), stateDir: rStr(rec, "state_dir"),
		session: rStr(rec, "session_key"), coreSocket: rStr(rec, "core_socket"), receipt: rStr(rec, "receipt"), appStderr: rStr(rec, "app_stderr"),
		repairReal: rStr(rec, "repair_real"), timeline: rStr(rec, "timeline"), device: rBool(rec, "device"),
		stepArgv: rStrs(rec, "step_argv"), resumeArgv: resume, keepFds: rInts(rec, "keep_fds"), runsh: rInt(rec, "runsh_pid"),
		runshPfd: -1, inotify: -1, appPfd: -1, tlSeen: map[string]bool{}, appUnit: rStr(rec, "app_unit"), ownNumbers: rBool(rec, "own_numbers"),
		unitRecord: rStr(rec, "unit_record")}
	if s.stopFile == "" || s.stateDir == "" || s.runsh <= 1 || len(s.stepArgv) < 2 || !filepath.IsAbs(s.stepArgv[0]) {
		return nil
	}
	for _, k := range s.keepFds {
		_ = setCloexec(k, true) // our children never get the device's locks; execBack clears it again
	}
	s.fl = newFrameLogsFromRecord(rMap(rec, "framelogs"), wall)
	s.fl.Next = wall() + s.fl.Period
	if ex := rMap(rec, "exec_host"); ex != nil {
		s.execHost = true
		s.execIdleS, s.execBase = rNum(ex, "idle_s"), rNum(ex, "base")
		s.execAct, s.execSlots = rStr(ex, "activity"), rStr(ex, "slots")
	}
	if ps := rMap(rec, "psave"); ps != nil && rBool(ps, "on") {
		s.ps, s.psOn = ps, true
		s.psPeriod, s.psNext, s.psControl = rNum(ps, "period"), rNum(ps, "next"), rStr(ps, "control")
	}
	if pfd, err := pidfdOpen(s.runsh); err == nil {
		s.runshPfd = pfd
	}
	if in, _, e := syscall.RawSyscall(syscall.SYS_INOTIFY_INIT1, syscall.IN_CLOEXEC|syscall.IN_NONBLOCK, 0, 0); e == 0 {
		s.inotify = int(in)
		addWatch(s.inotify, s.stateDir, syscall.IN_CREATE|syscall.IN_MOVED_TO)
		if s.receipt != "" {
			addWatch(s.inotify, s.receipt, syscall.IN_MODIFY)
		}
	}
	var p [2]int
	if syscall.Pipe2(p[:], syscall.O_CLOEXEC|syscall.O_NONBLOCK) == nil {
		s.wakeR, s.wakeW = p[0], p[1]
	} else {
		s.wakeR, s.wakeW = -1, -1
	}
	s.adoptApp(rMap(rec, "app"))
	// #1184 review 4: start at the timeline offset Python's last boot check had read (backed off to that line's start), so a
	// milestone written during the handoff still asks for a boot step; the session is parsed at once (sessSig zero).
	s.tlOff = int64(rNum(rec, "timeline_offset"))
	s.tlBackToLineStart()
	s.tlScan(true)
	s.bootNext = wall()
	s.repinNext, s.repinCalm = wall(), wall()
	s.startCtrl(rMap(rec, "ctrl"))
	return s
}

// startCtrl serves the core's control channel (adopted at start) for the device the ctrl record names. A failure, or a
// supervisor no core step started (no channel), leaves the device without it: the core then uses the file route, as for a
// supervisor that does not park. The channel itself stays this process's either way and goes back to Python (execBack).
func (s *supervisor) startCtrl(rec map[string]any) {
	if rec == nil || ctrlChannel < 0 {
		return
	}
	dev, err := newCtrlDevice(rec)
	if err != nil {
		logf("control socket unavailable: %v", err)
		return
	}
	srv, err := startCtrlServer(ctrlChannel, rStr(rec, "key"), dev.dispatch, dev.sample, dev.tickWatch)
	if err != nil {
		dev.close()
		logf("control socket unavailable: %v", err)
		return
	}
	s.ctrl, s.ctrlDev = srv, dev
}

// stopCtrl drains the control server (before any exec back to Python); the channel itself stays open for Python.
func (s *supervisor) stopCtrl() {
	if s.ctrl != nil {
		s.ctrl.close()
		s.ctrl = nil
	}
	if s.ctrlDev != nil {
		s.ctrlDev.close()
		s.ctrlDev = nil
	}
}

// adoptApp takes over the app pidfd Python had bound and verified (#1184 review 5): its death is evidence even when the
// receipt has already moved on. The fd must be a pidfd of that PID (or of an exited one) with the recorded start ticks.
func (s *supervisor) adoptApp(a map[string]any) {
	if a == nil {
		return
	}
	fd, pid, ticks := rInt(a, "fd"), rInt(a, "pid"), int64(rNum(a, "ticks"))
	if fd <= 2 || pid <= 1 {
		return
	}
	_ = setCloexec(fd, true)
	b, err := os.ReadFile("/proc/self/fdinfo/" + strconv.Itoa(fd))
	fdPid := -2
	for _, line := range strings.Split(string(b), "\n") {
		if v, ok := strings.CutPrefix(line, "Pid:"); ok {
			fdPid, _ = strconv.Atoi(strings.TrimSpace(v))
		}
	}
	here := pid // a walled device's own number: the process behind the fd says that it is called so
	if names := pidNames(fdPid); s.ownNumbers && len(names) > 0 && names[len(names)-1] == pid {
		here = fdPid
	}
	if err != nil || (fdPid != here && fdPid != -1) || (fdPid == here && startTicks(here) >= 0 && startTicks(here) != ticks) {
		_ = syscall.Close(fd)
		return
	}
	sig := rInts(a, "sig")
	if len(sig) == 4 {
		s.appSig = fileSig{true, uint64(sig[0]), uint64(sig[1]), int64(sig[2]), int64(sig[3])}
	}
	s.appPid, s.appPfd, s.appTicks, s.appVerified = pid, fd, ticks, true
}

// tlBackToLineStart moves tlOff back to the start of the line that contains it.
func (s *supervisor) tlBackToLineStart() {
	if s.tlOff <= 0 || s.timeline == "" {
		s.tlOff = 0
		return
	}
	f, err := openRunFile(s.timeline)
	if err != nil {
		s.tlOff = 0
		return
	}
	defer func() { _ = f.Close() }()
	from := s.tlOff - 4096
	if from < 0 {
		from = 0
	}
	buf := make([]byte, s.tlOff-from)
	n, _ := f.ReadAt(buf, from)
	if i := bytes.LastIndexByte(buf[:n], '\n'); i >= 0 && from+int64(i)+1 <= s.tlOff {
		s.tlOff = from + int64(i) + 1
	} else {
		s.tlOff = from
	}
}

func addWatch(fd int, path string, mask uint32) {
	addWatchWd(fd, path, mask)
}

// addWatchWd adds an inotify watch and returns its descriptor, or -1.
func addWatchWd(fd int, path string, mask uint32) int {
	p, err := syscall.BytePtrFromString(path)
	if err != nil {
		return -1
	}
	wd, _, e := syscall.Syscall(syscall.SYS_INOTIFY_ADD_WATCH, uintptr(fd), uintptr(unsafe.Pointer(p)), uintptr(mask))
	if e != 0 {
		return -1
	}
	return int(wd)
}

func (s *supervisor) drain() {
	if s.inotify < 0 {
		return
	}
	buf := make([]byte, 4096)
	for {
		n, err := syscall.Read(s.inotify, buf)
		if n <= 0 || err != nil {
			return
		}
	}
}

// Python steps (#1184 review 6). One runs at a time, in its own process group, while the loop keeps watching the stop file
// and run.sh; a step that outlives 120 s, the end of life or a panic is killed with its group and reaped.
type stepReq struct {
	event string
	done  func(map[string]any)
}

type stepJob struct {
	stepReq
	cmd     *exec.Cmd
	out     bytes.Buffer
	exited  chan error
	started time.Time
	err     error
}

// request queues a step unless the same event is already queued. A rescan event (boot, repin) asked while the same
// event is in flight queues one follow-up: the running step may have read its inputs before the new evidence arrived
// (#1184 re-review). Other events are not asked again while their own step runs.
func (s *supervisor) request(event string, done func(map[string]any)) {
	if s.cur != nil && s.cur.event == event && event != "boot" && event != "repin" {
		return
	}
	for _, q := range s.queue {
		if q.event == event {
			return
		}
	}
	s.queue = append(s.queue, stepReq{event, done})
}

func (s *supervisor) startStep() {
	if s.cur != nil || len(s.queue) == 0 {
		return
	}
	req := s.queue[0]
	s.queue = s.queue[1:]
	j := &stepJob{stepReq: req, exited: make(chan error, 1), started: time.Now()}
	argv := append(append([]string{}, s.stepArgv...), req.event)
	j.cmd = exec.Command(argv[0], argv[1:]...) //nolint:noctx // a step outlives the request that queued it; the supervisor ends it itself
	j.cmd.Stdout = &j.out
	j.cmd.Stderr = os.Stderr
	j.cmd.Env = os.Environ()
	j.cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	j.cmd.WaitDelay = 2 * time.Second // a grandchild holding stdout never blocks the reap
	if err := j.cmd.Start(); err != nil {
		logf("step %s: %v", req.event, err)
		return
	}
	s.cur = j
	w := s.wakeW
	go func() {
		j.exited <- j.cmd.Wait()
		if w >= 0 {
			_, _ = syscall.Write(w, []byte{1})
		}
	}()
}

// pollStep finishes the step in flight when it has exited, or kills it after 120 s.
func (s *supervisor) pollStep() {
	j := s.cur
	if j == nil {
		return
	}
	select {
	case j.err = <-j.exited:
	default:
		if time.Since(j.started) > 120*time.Second {
			logf("step %s: killed after 120 s", j.event)
			s.killStep(10 * time.Second)
		}
		return
	}
	s.cur = nil
	var reply map[string]any
	lines := strings.Split(strings.TrimSpace(j.out.String()), "\n")
	if len(lines) > 0 {
		_ = json.Unmarshal([]byte(lines[len(lines)-1]), &reply)
	}
	if rBool(reply, "retry") { // the core stayed down for the step's whole wait: ask again, the evidence is still there
		s.request(j.event, j.done)
		return
	}
	if j.done != nil {
		j.done(reply)
	}
}

// killStep ends the step in flight and its process group and reaps it (bounded); the reply is dropped.
func (s *supervisor) killStep(bound time.Duration) {
	j := s.cur
	if j == nil {
		return
	}
	s.cur = nil
	if j.cmd.Process != nil {
		_ = syscall.Kill(-j.cmd.Process.Pid, syscall.SIGKILL)
	}
	select {
	case <-j.exited:
	case <-time.After(bound):
		logf("step %s: not reaped %v after SIGKILL", j.event, bound)
	}
}

// endSteps: the end of life waits briefly for a step in flight (its session write), then kills it; queued steps are dropped.
func (s *supervisor) endSteps(grace time.Duration) {
	s.queue = nil
	if j := s.cur; j != nil {
		select {
		case j.err = <-j.exited:
			s.cur = nil
			return
		case <-time.After(grace):
		}
		s.killStep(5 * time.Second)
	}
}

func (s *supervisor) stepPid() int {
	if s.cur != nil && s.cur.cmd.Process != nil {
		return s.cur.cmd.Process.Pid
	}
	return 0
}

func (s *supervisor) runshExited() bool {
	if s.runshPfd >= 0 {
		return len(pollIn([]int{s.runshPfd}, 0)) > 0
	}
	st := procState(s.runsh)
	return st == "" || st == "Z" || st == "X"
}

// unitOOM is frostline_runs.unit_oom: device units have OOMPolicy=kill (DESIGN-team-mem), so a memory kill ends the whole
// unit while run.sh still waits on its bound and this supervisor (outside the unit) would keep the session ready. The unit's
// ExecStopPost record then says oom-kill.
func (s *supervisor) unitOOM() bool {
	// the kernel's own count while the unit's cgroup is there (the app's pidfd wakes this at the kill): systemd's OOM handling
	// can SIGKILL the stop hook that writes the record, when a group kill's late count reaches it in stop-post (lab, 12-10)
	if s.appUnit != "" {
		uid := os.Getuid()
		mgr := filepath.Join(cgroupFS, "user.slice", fmt.Sprintf("user-%d.slice", uid), fmt.Sprintf("user@%d.service", uid))
		// in app.slice/app-frostline.slice (devicecg.Slice) since the kit launched devices there; directly in app.slice before
		dir := filepath.Join(mgr, "app.slice", "app-frostline.slice", s.appUnit+".service")
		if _, err := os.Stat(dir); err != nil {
			dir = filepath.Join(mgr, "app.slice", s.appUnit+".service")
		}
		b, err := os.ReadFile(filepath.Join(dir, "memory.events"))
		switch {
		case err == nil:
			s.unitSeen = true
			if oomKills(string(b)) > 0 {
				if s.unitRecord != "" && !recordExists(s.unitRecord) {
					saveUnitCounters(s.unitRecord, s.appUnit+".service", dir)
				}
				return true
			}
		// lab 12-10 (g3, g5): a unit-level kill removes the cgroup about 50 ms after it, before this wakes, and the kernel
		// kills the stop hook in the over-limit cgroup. The user manager's own unit-result entry still says oom-kill.
		case os.IsNotExist(err) && s.unitSeen && s.journalRead < journalReads && s.unitRecord != "" && !recordExists(s.unitRecord):
			s.journalRead++
			if journalOOM(s.appUnit+".service", uid, managerPID(mgr)) {
				// the hook's own shape for a killed unit whose counters cannot be read (frostline_cgroup.write_stop_post)
				writeRecord(s.unitRecord, map[string]any{"service_result": "oom-kill", "cgroup_error": killedUnavailable, "note": journalNote})
				return true
			}
		}
	}
	if !recordExists(s.unitRecord) {
		return false
	}
	b, err := readRecord(s.unitRecord, 64<<10)
	var rec struct {
		Cgroup struct {
			Files map[string]any `json:"files"`
		} `json:"cgroup"`
		ServiceResult string `json:"service_result"`
	}
	if err != nil || json.Unmarshal(b, &rec) != nil {
		return false
	}
	events, _ := rec.Cgroup.Files["memory.events"].(string)
	return rec.ServiceResult == "oom-kill" || oomKills(events) > 0
}

// unitEnded: the launch unit's stop record is there (it stopped for any reason). Python's frostline_runs.unit_ended ends a
// session that is ready or relaunches before its bound on it, so the device does not list as ready with nothing left to serve.
func (s *supervisor) unitEnded() bool {
	return s.unitRecord != "" && recordExists(s.unitRecord)
}

// cgroupFiles is frostline_cgroup.CGROUP_FILES: the counters a stop record keeps.
var cgroupFiles = []string{"memory.events", "memory.peak", "memory.max", "pids.events", "pids.peak", "pids.max", "cpu.stat", "cpu.pressure"}

// savedNote is frostline_runs.SAVED_NOTE.
const savedNote = "counters saved by the supervisor at the memory kill: the stop hook wrote no record"

// saveUnitCounters is frostline_runs._save_record (root 12-10): the stop hook wrote no record, so the unit's counters are kept
// in its place, and run show keeps its unit-memory row. Created, never replaced or reached through a link: a record the hook
// writes after it still replaces this one.
func saveUnitCounters(record, unit, dir string) {
	files := map[string]string{}
	for _, name := range cgroupFiles {
		if b, err := readCapped(filepath.Join(dir, name), 4096); err == nil {
			files[name] = string(b)
		}
	}
	writeRecord(record, map[string]any{"cgroup": map[string]any{"unit": unit, "files": files}, "note": savedNote})
}

// writeRecord creates RECORD with REC in it: never over a record the hook wrote, nor through a link or into a FIFO, and only in
// the launch's own controller folder (controllerFolder).
func writeRecord(record string, rec map[string]any) {
	out, err := json.MarshalIndent(rec, "", "  ")
	if err != nil {
		return
	}
	dfd, name := controllerFolder(record)
	if dfd < 0 {
		return
	}
	defer func() { _ = syscall.Close(dfd) }()
	fd, err := syscall.Openat(dfd, name, syscall.O_WRONLY|syscall.O_CREAT|syscall.O_EXCL|syscall.O_NOFOLLOW|syscall.O_CLOEXEC, 0o600)
	if err != nil {
		return
	}
	f := os.NewFile(uintptr(fd), record)
	defer func() { _ = f.Close() }()
	_, _ = f.Write(append(out, '\n'))
}

// controllerFolder opens the folder of a launch's controller record, STATE/controller-runs/CTL/NAME (frostline_runs.unit_record,
// fixed at park), one folder at a time from descriptors, as frostline_launch._controller_fd does: controller-runs
// and CTL are opened O_DIRECTORY|O_NOFOLLOW from the folder above them, each must be this account's (guestUID), controller-runs
// 0700 and CTL writable by nobody else (launch.py's rule). STATE is followed: it is the account's own setting. A folder swapped
// for a link, or one of another owner, gives -1, never a read or a write elsewhere.
func controllerFolder(record string) (int, string) {
	ctl, name := filepath.Split(record)
	ctl = strings.TrimSuffix(ctl, "/")
	runs := filepath.Dir(ctl)
	if !filepath.IsAbs(record) || filepath.Clean(record) != record || filepath.Base(runs) != "controller-runs" || name == "" {
		return -1, ""
	}
	sfd, err := syscall.Open(filepath.Dir(runs), syscall.O_RDONLY|syscall.O_DIRECTORY|syscall.O_CLOEXEC, 0)
	if err != nil {
		return -1, ""
	}
	defer func() { _ = syscall.Close(sfd) }()
	rfd := ownFolderAt(sfd, "controller-runs", true)
	if rfd < 0 {
		return -1, ""
	}
	defer func() { _ = syscall.Close(rfd) }()
	cfd := ownFolderAt(rfd, filepath.Base(ctl), false)
	if cfd < 0 {
		return -1, ""
	}
	return cfd, name
}

// ownFolderAt opens the folder NAME below DFD, never through a link: this account's, 0700 when private is set, else writable by
// nobody else. -1 when it is not.
func ownFolderAt(dfd int, name string, private bool) int {
	fd, err := syscall.Openat(dfd, name, syscall.O_RDONLY|syscall.O_DIRECTORY|syscall.O_NOFOLLOW|syscall.O_CLOEXEC, 0)
	if err != nil {
		return -1
	}
	var st syscall.Stat_t
	perm := uint32(0o7777)
	if syscall.Fstat(fd, &st) == nil {
		perm = st.Mode & 0o7777
	}
	if int(st.Uid) != guestUID() || private && perm != 0o700 || !private && perm&0o022 != 0 {
		_ = syscall.Close(fd)
		return -1
	}
	return fd
}

// recordExists is lexists of a controller record, in its pinned folder: a link there counts, as a file there.
func recordExists(record string) bool {
	dfd, name := controllerFolder(record)
	if dfd < 0 {
		return false
	}
	defer func() { _ = syscall.Close(dfd) }()
	fd, err := syscall.Openat(dfd, name, oPath|syscall.O_NOFOLLOW|syscall.O_CLOEXEC, 0)
	if err != nil {
		return false
	}
	_ = syscall.Close(fd)
	return true
}

// readRecord is readCapped of a controller record, in its pinned folder (openRegularAt: a regular file of this account's).
func readRecord(record string, limit int) ([]byte, error) {
	dfd, name := controllerFolder(record)
	if dfd < 0 {
		return nil, errors.New("no controller folder of this account's")
	}
	defer func() { _ = syscall.Close(dfd) }()
	fd, err := openRegularAt(dfd, name, syscall.O_RDONLY)
	if err != nil {
		return nil, err
	}
	defer func() { _ = syscall.Close(fd) }()
	buf := make([]byte, limit+1)
	n, err := preadFull(fd, buf, 0)
	if err != nil || n > limit {
		return nil, errors.New("unreadable or too large")
	}
	return buf[:n], nil
}

// cgroupFS is where the unit cgroups are (a test points it at a folder of its own).
var cgroupFS = "/sys/fs/cgroup"

// journalctl reads the user journal (a test points it at a script of its own).
var journalctl = "journalctl"

const (
	journalReads      = 3                                  // one per wake: journald may not have the entry at the first
	unitResultMsg     = "d9b373ed55a64feb8242e02dbe79a49c" // SD_MESSAGE_UNIT_RESULT: a unit failed, with UNIT_RESULT
	killedUnavailable = "unit-killed-counters-unavailable" // frostline_cgroup.KILLED_UNAVAILABLE_ERROR
	journalNote       = "oom-kill (counters lost): the unit's cgroup was gone at the memory kill and the stop hook wrote no record; the user manager's journal entry says oom-kill"
)

// managerPID is the user manager's PID (the one process in its init.scope), or 0.
func managerPID(mgr string) int {
	b, err := readCapped(filepath.Join(mgr, "init.scope", "cgroup.procs"), 256)
	if err != nil {
		return 0
	}
	f := strings.Fields(string(b))
	if len(f) != 1 {
		return 0
	}
	pid, _ := strconv.Atoi(f[0])
	return pid
}

// journalOOM: the user journal has the user manager's unit-result entry for UNIT, and it says oom-kill. The match fields and
// UNIT_RESULT are the sender's own, and a device process runs as this user, so only journald's trusted fields decide who sent
// it (root 12-10): _UID is this user and _PID the user manager; with no manager PID, _COMM systemd in the manager's own
// init.scope (a process can rename itself, but not leave its cgroup for the manager's).
func journalOOM(unit string, uid, mgr int) bool {
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	out := &cappedBuf{max: 1 << 20}
	cmd := exec.CommandContext(ctx, journalctl, "--user", "--quiet", "--no-pager", "--output=json", "--lines=16",
		"USER_UNIT="+unit, "MESSAGE_ID="+unitResultMsg)
	cmd.Stdout = out
	if cmd.Run() != nil && out.Len() == 0 {
		return false
	}
	scope := fmt.Sprintf("/user.slice/user-%d.slice/user@%d.service/init.scope", uid, uid)
	for _, line := range strings.Split(out.String(), "\n") {
		var e map[string]any
		if json.Unmarshal([]byte(line), &e) != nil {
			continue
		}
		field := func(k string) string { v, _ := e[k].(string); return v }
		trusted := field("_UID") == strconv.Itoa(uid) &&
			(mgr > 0 && field("_PID") == strconv.Itoa(mgr) || mgr == 0 && field("_COMM") == "systemd" && field("_SYSTEMD_CGROUP") == scope)
		if trusted && field("USER_UNIT") == unit && field("MESSAGE_ID") == unitResultMsg && field("UNIT_RESULT") == "oom-kill" {
			return true
		}
	}
	return false
}

// cappedBuf keeps the first max bytes written to it and drops the rest (the writer never blocks on it).
type cappedBuf struct {
	bytes.Buffer
	max int
}

func (c *cappedBuf) Write(p []byte) (int, error) {
	if room := c.max - c.Len(); room > 0 {
		c.Buffer.Write(p[:min(len(p), room)])
	}
	return len(p), nil
}

// oomKills is the oom_kill count in a memory.events text: under OOMPolicy=kill any kernel OOM kill in the unit
// ends it whole, even when systemd records the group kill as `signal`.
func oomKills(events string) int {
	for _, line := range strings.Split(events, "\n") {
		if n, ok := strings.CutPrefix(line, "oom_kill "); ok {
			v, _ := strconv.Atoi(strings.TrimSpace(n))
			return v
		}
	}
	return 0
}

// belowSession is frostline_runs.below_session for a live PID: inside the launch's systemd unit (installed kits), or
// below run.sh. The receipt is device-written; only a verified PID's pidfd decides an exit here.
func (s *supervisor) belowSession(pid int) bool {
	if s.appUnit != "" {
		b, err := os.ReadFile("/proc/" + strconv.Itoa(pid) + "/cgroup")
		if err != nil {
			return false
		}
		for _, line := range strings.Split(strings.TrimSpace(string(b)), "\n") {
			if i := strings.LastIndexByte(line, '/'); i >= 0 && line[i+1:] == s.appUnit+".service" {
				return true
			}
		}
		return false
	}
	for p, hops := pid, 0; p > 1 && hops < 32; hops++ {
		b, err := os.ReadFile("/proc/" + strconv.Itoa(p) + "/stat")
		if err != nil {
			return false
		}
		x := string(b)
		i := strings.LastIndexByte(x, ')')
		f := strings.Fields(x[i+1:])
		if len(f) < 2 {
			return false
		}
		p, _ = strconv.Atoi(f[1])
		if p == s.runsh {
			return true
		}
	}
	return false
}

// processOf is frostline_runs.process_of for a live PID: this machine's number of the process that the device calls pid, 0 when its launch
// has none. A walled device (up --own-localhost) numbers its own processes: the last number of a process's NSpid line is the device's.
func (s *supervisor) processOf(pid int) int {
	if !s.ownNumbers {
		if s.belowSession(pid) {
			return pid
		}
		return 0
	}
	unit, dir, ok := unitProcs(s.appUnit, s.appCgroup)
	if !ok {
		return 0
	}
	s.appCgroup = dir
	same := 0
	for _, candidate := range unit {
		switch names := pidNames(candidate); {
		case len(names) == 0 || names[len(names)-1] != pid:
		case len(names) > 1:
			return candidate
		default:
			same = candidate // a process of the launch outside the device, or of a device that numbers none
		}
	}
	return same
}

// pidNames is what process pid is called, this machine's number first (frostline_unit.numbers).
func pidNames(pid int) []int {
	b, err := os.ReadFile("/proc/" + strconv.Itoa(pid) + "/status")
	if err != nil {
		return nil
	}
	var names []int
	for _, line := range strings.Split(string(b), "\n") {
		if rest, ok := strings.CutPrefix(line, "NSpid:"); ok {
			for _, f := range strings.Fields(rest) {
				if n, err := strconv.Atoi(f); err == nil {
					names = append(names, n)
				}
			}
		}
	}
	return names
}

// appCheck: the receipt names the app PID; a verified PID's pidfd reports its death at once (before the generation's
// teardown moves frames/), and the step records it for that PID. An unverified receipt falls back to Python's own
// reading of the receipt (FRU.dead_app_pid) when the PID is gone. Binding follows _bind_app_pfd (#1184 review 5): a changed
// receipt rebinds unless it names the same PID with the same start ticks, and the membership check is repeated after the
// pidfd is open.
func (s *supervisor) appCheck() {
	if s.receipt == "" {
		return
	}
	errSig := statSig(s.appStderr)
	if s.appPfd >= 0 && len(pollIn([]int{s.appPfd}, 0)) > 0 {
		_ = syscall.Close(s.appPfd)
		s.appPfd = -1
		s.appGone = true
		s.appTurned = true
	}
	if s.appGone && (s.appStepPid != s.appPid || (!s.appDone && errSig != s.appErrSig)) {
		pid := s.appPid
		s.appStepPid, s.appErrSig, s.appDone = pid, errSig, false
		s.request("app-exit:"+strconv.Itoa(pid), func(reply map[string]any) {
			if s.appStepPid == pid {
				s.appDone = reply != nil && rBool(reply, "done")
			}
		})
	}
	sig := statSig(s.receipt)
	if sig != s.appSig {
		if sig.ok && (!s.appSig.ok || sig.ino != s.appSig.ino) && s.inotify >= 0 {
			addWatch(s.inotify, s.receipt, syscall.IN_MODIFY) // a new receipt file: its next write wakes the loop
		}
		s.appSig = sig
		if sig.ok {
			s.bindApp() // a dead PID's step is already asked for above; the new receipt is the next app
		}
	}
	if s.appVerified || s.appPid < 1 || s.appGone {
		return
	}
	here := s.appPid
	if s.ownNumbers {
		here = s.processOf(s.appPid) // 0, which has no state: it is gone
	}
	st := procState(here)
	if st != "" && st != "Z" && st != "X" {
		return
	}
	if s.appStepPid == s.appPid && (s.appDone || errSig == s.appErrSig) {
		return // reported; only new evidence in the app's stderr.log (the exit receipt) asks again
	}
	pid := s.appPid
	s.appStepPid, s.appErrSig, s.appDone = pid, errSig, false
	s.request("app-exit", func(reply map[string]any) {
		if s.appStepPid == pid {
			s.appDone = reply != nil && rBool(reply, "done")
		}
	})
}

// receiptPidMax bounds the client pid file: a pid and a newline.
const receiptPidMax = 64

// bindApp is _bind_app_pfd for the current receipt.
func (s *supervisor) bindApp() {
	pid := 0
	if b, err := readGuestFile(s.receipt, receiptPidMax); err == nil {
		pid, _ = strconv.Atoi(strings.TrimSpace(string(b)))
	}
	unbind := func() {
		if s.appPfd >= 0 {
			_ = syscall.Close(s.appPfd)
			s.appPfd = -1
		}
		s.appVerified = false
	}
	here := 0 // this machine's number of the app; pid is the device's, which every record and log keeps
	if pid > 1 {
		here = s.processOf(pid)
	}
	if here == 0 {
		unbind()
		if pid > 1 && pid != s.appPid {
			s.appPid, s.appDone, s.appGone, s.appTicks = pid, false, false, -1
		}
		return
	}
	t := startTicks(here)
	if t < 0 {
		unbind()
		return
	}
	if s.appPfd >= 0 && s.appPid == pid && s.appTicks == t {
		return
	}
	unbind()
	s.appPid, s.appDone, s.appGone, s.appTicks = pid, false, false, t
	s.appTurned = true
	pfd, err := pidfdOpen(here)
	if err != nil {
		return
	}
	if startTicks(here) != t || s.processOf(pid) != here {
		_ = syscall.Close(pfd)
		return
	}
	s.appPfd, s.appVerified = pfd, true
}

// tlScan follows timeline.jsonl from where it was; a new first-ui-frame or ms: milestone asks for a boot step.
func (s *supervisor) tlScan(mark bool) {
	if s.timeline == "" {
		return
	}
	f, err := openRunFile(s.timeline)
	if err != nil {
		return
	}
	defer func() { _ = f.Close() }()
	st, err := f.Stat()
	if err != nil {
		return
	}
	if st.Size() < s.tlOff {
		s.tlOff = 0
	}
	if st.Size() == s.tlOff {
		return
	}
	if _, err := f.Seek(s.tlOff, 0); err != nil {
		return
	}
	if s.tlReader == nil {
		s.tlReader = bufio.NewReaderSize(f, 16<<10)
	} else {
		s.tlReader.Reset(f)
	}
	r := s.tlReader
	for {
		line, err := r.ReadBytes('\n')
		if err != nil {
			break // a partial last line is read again next time
		}
		s.tlOff += int64(len(line))
		if !bytes.Contains(line, []byte(`"event"`)) {
			continue
		}
		var row struct {
			Event  string `json:"event"`
			Marker any    `json:"marker"`
		}
		if json.Unmarshal(line, &row) != nil {
			continue
		}
		key := ""
		switch row.Event {
		case "first-ui-frame":
			key = row.Event
		case "marker":
			if m, ok := row.Marker.(string); ok && strings.HasPrefix(m, "ms:") {
				key = "marker:" + m
			}
		}
		if key != "" && !s.tlSeen[key] {
			s.tlSeen[key] = true
			if mark {
				s.tlNew = true
			}
		}
	}
}

// recordCheck reads the session's record for what a change of it asks of the supervisor: rarely on a device that rests (repinEvery).
func (s *supervisor) recordCheck() {
	s.recordSoon()
	now := wall()
	if now < s.repinNext {
		return
	}
	s.repinNext = now + min(repinLookMostS, repinEvery(now-s.repinCalm))
	defer s.recordSoon()
	if own, ok := affinity(os.Getpid()); ok && own != s.ownCPUs {
		s.ownCPUs, s.repinCalm, s.repinAsk = own, now, now
	}
	if now < s.repinAsk {
		return
	}
	s.recordAt = now
	doc, rev, found, err := readStoredSession(s.coreSocket, s.session, s.sid)
	if err == nil {
		s.repinAsk = now + repinEvery(now-s.repinCalm)
	}
	if err != nil || !found {
		return
	}
	s.relaunchCheck(doc)
	if s.device {
		s.repinCheck(doc, rev, now)
	}
}

// recordSoon has the record read 2 s after the last time, as ever, while an app has just ended or come up or a relaunch runs: a relaunch
// whose command is gone is settled from there, and look and tap are refused until then.
func (s *supervisor) recordSoon() {
	if s.appTurned {
		s.repinNext, s.repinAsk = min(s.repinNext, s.recordAt+2), min(s.repinAsk, s.recordAt+2)
	}
}

// relaunchCheck has a relaunch settled whose command is gone (lifecycle.relaunch_left). The runner goes on with a request that it
// took, so the new app comes up all the same; the record said `relaunching` for as long as it ran, and look and tap were refused.
func (s *supervisor) relaunchCheck(doc map[string]any) {
	if rStr(doc, "state") != "relaunching" {
		s.appTurned = false
		return
	}
	by, left, t0 := rMap(doc, "relaunch_by"), rMap(doc, "relaunch_abandoned"), rNum(doc, "relaunch_t0")
	if left != nil && rNum(left, "t0") == t0 { // settled as far as it could be: the new app is what is missing
		if !s.appVerified || s.appPid == rInt(by, "from_pid") {
			return
		}
	} else if ino := uint64(rNum(by, "ino")); ino == 0 || rNum(by, "t0") != t0 || taskRuns(rInt(by, "pid"), ino) {
		return // or nobody is named: a command of an older version leaves the one before it there
	}
	if wall() >= s.leftNext {
		s.leftNext = wall() + 5
		s.request("relaunch-left", nil)
	}
}

// taskRuns says whether process pid is the task whose pidfs inode is ino and has not exited (frostline_sessions.runs).
func taskRuns(pid int, ino uint64) bool {
	pfd, err := pidfdOpen(pid)
	if err != nil {
		return false
	}
	defer func() { _ = syscall.Close(pfd) }()
	is, ok := pidfsInode(pfd)
	return ok && is == ino && len(pollIn([]int{pfd}, 0)) == 0
}

func (s *supervisor) repinCheck(doc map[string]any, rev int64, now float64) {
	if rev == s.sessRev && !s.repinOn {
		return
	}
	s.sessRev = rev
	cur := struct {
		ID        string
		Cpus      json.RawMessage
		CPUBudget struct{ MovedAt float64 }
	}{ID: rStr(doc, "id")}
	if v, ok := doc["cpus"]; ok {
		cur.Cpus, _ = json.Marshal(v)
	}
	if b, ok := doc["cpu_budget"].(map[string]any); ok {
		cur.CPUBudget.MovedAt = rNum(b, "moved_at")
	}
	hasCpus := len(cur.Cpus) > 0 && string(cur.Cpus) != "null" && string(cur.Cpus) != "[]"
	moved := cur.CPUBudget.MovedAt
	if moved != s.repinAt {
		s.repinAt, s.repinCalm = moved, now
	}
	s.repinOn = cur.ID == s.sid && hasCpus && moved > 0 && now-moved <= 600
	if s.repinOn {
		var cpus []int
		if json.Unmarshal(cur.Cpus, &cpus) != nil || (s.cur == nil && s.repinNeeded(cpus)) {
			s.repinCalm = now
			s.request("repin", nil)
		}
	}
	s.repinAsk = now + repinEvery(now-s.repinCalm)
	s.repinNext = min(s.repinNext, s.repinAsk)
}

func execBusy(dir string) bool {
	ents, err := os.ReadDir(dir)
	if err != nil {
		return false
	}
	for _, e := range ents {
		if !strings.HasSuffix(e.Name(), ".lock") {
			continue
		}
		fd, err := syscall.Open(filepath.Join(dir, e.Name()), syscall.O_RDONLY|syscall.O_CLOEXEC, 0)
		if err != nil {
			continue
		}
		busy := syscall.Flock(fd, syscall.LOCK_SH|syscall.LOCK_NB) != nil
		if !busy {
			_ = syscall.Flock(fd, syscall.LOCK_UN)
		}
		_ = syscall.Close(fd)
		if busy {
			return true
		}
	}
	return false
}

func (s *supervisor) execIdleCheck() {
	if !s.execHost || s.execAsked || lexists(s.stopFile) || execBusy(s.execSlots) {
		return
	}
	last := s.execBase
	if st := statSig(s.execAct); st.ok && float64(st.mtimeNs)/1e9 > last {
		last = float64(st.mtimeNs) / 1e9
	}
	if s.execIdleS-(wall()-last) <= 0 {
		s.request("exec-idle", func(map[string]any) { s.execAsked = lexists(s.stopFile) })
	}
}

func (s *supervisor) psaveRunning() bool {
	if s.psPid <= 0 {
		return false
	}
	var ws syscall.WaitStatus
	if p, err := syscall.Wait4(s.psPid, &ws, syscall.WNOHANG, nil); err == nil && p == s.psPid {
		s.psPid = 0
		return false
	}
	return true
}

func (s *supervisor) psaveTick() {
	if !s.psOn || wall() < s.psNext || s.psaveRunning() {
		return
	}
	s.psNext = wall() + s.psPeriod
	if !lexists(rStr(s.ps, "marker")) {
		return
	}
	if s.psControl == "" {
		s.request("psave-control", func(reply map[string]any) {
			if reply != nil && rStr(reply, "control") != "" {
				s.psControl = rStr(reply, "control")
				s.psNext = wall() // the save this tick wanted starts now
			}
		})
		return
	}
	argv := append(append([]string{}, rStrs(s.ps, "argv")...), s.psControl)
	prog := lookPath(argv[0], os.Getenv("PATH"))
	if prog == "" {
		return
	}
	out, err := os.OpenFile(rStr(s.ps, "out"), os.O_WRONLY|os.O_CREATE|os.O_TRUNC|syscall.O_CLOEXEC, 0o666)
	if err != nil {
		return
	}
	devnull, _ := os.Open(os.DevNull)
	p, err := os.StartProcess(prog, argv, &os.ProcAttr{Env: os.Environ(), Files: []*os.File{devnull, out, out}})
	_ = out.Close()
	if devnull != nil {
		_ = devnull.Close()
	}
	if err == nil {
		s.psPid = p.Pid
		_ = p.Release() // reaped by psaveRunning (wait4 on this PID only)
	}
}

// openRunFile opens a file of the session's run folder (timeline.jsonl) by openRegular's rules: the folder is host-owned, but
// the same door costs nothing and keeps a link, a FIFO or a second link at the name from being followed or waited on.
func openRunFile(path string) (*os.File, error) {
	fd, err := openRegular(path, syscall.O_RDONLY)
	if err != nil {
		return nil, err
	}
	return os.NewFile(uintptr(fd), path), nil
}

// signalMonitor sends SIGTERM to the frame monitor RUNDIR/monitor.id names (pid + pidfs inode, written by monitor.py), through
// a pidfd whose inode is that one: no /proc listing, which hidepid=invisible empties of the non-dumpable monitor.
func signalMonitor(runDir string) bool {
	if runDir == "" {
		return false
	}
	raw, err := readGuestFile(filepath.Join(runDir, "monitor.id"), 4096)
	if err != nil {
		return false
	}
	var id struct {
		PID int    `json:"pid"`
		Ino uint64 `json:"ino"`
	}
	if json.Unmarshal(raw, &id) != nil || id.PID <= 1 || id.Ino == 0 {
		return false
	}
	pfd, err := pidfdOpen(id.PID)
	if err != nil {
		return false
	}
	defer func() { _ = syscall.Close(pfd) }()
	if ino, ok := pidfsInode(pfd); !ok || ino != id.Ino {
		return false // the pid is another task's now
	}
	_, _, e := syscall.Syscall6(sysPidfdSendSignal, uintptr(pfd), uintptr(syscall.SIGTERM), 0, 0, 0, 0)
	return e == 0
}

func (s *supervisor) resumeEnd(event string) int {
	s.stopCtrl()
	s.endSteps(2 * time.Second)
	if s.fl.On {
		s.fl.sync(true) // tails on disk: the Python follower restores from them for its last copy
	}
	saving := s.psaveRunning()
	rec := map[string]any{"kind": "supervise-resume", "v": 1, "event": event, "sid": s.sid, "framelogs": s.fl.state(),
		"psave_pid": s.psPid, "psave_next": s.psNext, "psave_control": s.psControl, "session": lastSession(s.coreSocket, s.session)}
	// r4 (9.6): on a stop, stop_run's first step is a SIGTERM to the run's frame monitor (exact argv elements). Sent here,
	// after the last log copy above, it no longer waits for frostline.py to load (MEASURED +0.37 s on every parked down).
	// Not while a periodic save runs: Python waits for it first, as before.
	if event == "stop" && !saving && signalMonitor(rStr(s.rec, "stop_monitor")) {
		rec["monitor_signalled"] = true
	}
	if s.appPfd >= 0 {
		_ = syscall.Close(s.appPfd)
	}
	err := execBack(s.resumeArgv, rec, s.keepFds)
	logf("cannot return to Python for %s: %v", event, err)
	return 1
}

// recoverToPython: a panic in the loop (#1184 review 6). The step in flight is killed and reaped, a running periodic save is
// given Python's own 30 s to finish (then handed over), and the Python loop takes the session back ('stay').
func (s *supervisor) recoverToPython(why string) int {
	logf("panic: %s; the supervisor goes back to Python", why)
	func() {
		defer func() { _ = recover() }()
		s.stopCtrl()
	}()
	s.queue = nil
	s.killStep(5 * time.Second)
	for end := time.Now().Add(30 * time.Second); s.psaveRunning() && time.Now().Before(end); {
		time.Sleep(100 * time.Millisecond)
	}
	rec := map[string]any{"kind": "supervise-resume", "v": 1, "event": "stay", "sid": s.sid, "why": "panic: " + why,
		"psave_pid": s.psPid, "psave_next": s.psNext, "psave_control": s.psControl, "session": lastSession(s.coreSocket, s.session)}
	func() {
		defer func() { _ = recover() }()
		if s.fl.On {
			s.fl.sync(true)
		}
		rec["framelogs"] = s.fl.state()
	}()
	if s.appPfd >= 0 {
		_ = syscall.Close(s.appPfd)
	}
	err := execBack(s.resumeArgv, rec, s.keepFds)
	logf("cannot return to Python: %v", err)
	return 1
}

func (s *supervisor) loop() int {
	for {
		if code, done := s.safeIter(); done {
			return code
		}
	}
}

func (s *supervisor) safeIter() (code int, done bool) {
	defer func() {
		if r := recover(); r != nil {
			code, done = s.recoverToPython(fmt.Sprint(r)), true
		}
	}()
	return s.iter()
}

func (s *supervisor) claimBoundWait(now, wait float64) (float64, bool) {
	deadline := rNum(s.rec, "claim_bound_end")
	if deadline == 0 {
		return wait, false
	}
	remaining := deadline - now
	return max(0, min(wait, remaining)), remaining <= 0
}

func (s *supervisor) iter() (int, bool) {
	s.drain()
	s.pollStep()
	if s.runshExited() {
		return s.resumeEnd("runsh-exited"), true
	}
	if lexists(s.stopFile) {
		return s.resumeEnd("stop"), true
	}
	if s.unitOOM() {
		return s.resumeEnd("unit-oom"), true
	}
	if s.unitEnded() {
		return s.resumeEnd("unit-ended"), true
	}
	// the test of a panic with a step in flight names a file its step writes once it and its own child are running
	if os.Getenv("FROSTLINE_RESIDENT_TEST_PANIC") == "step" && s.cur != nil && lexists(os.Getenv("FROSTLINE_RESIDENT_TEST_PANIC_AFTER")) {
		panic("test: a step is in flight")
	}
	now := wall()
	if _, expired := s.claimBoundWait(now, 0); expired {
		return s.resumeEnd("claim-bound"), true
	}
	s.appCheck()
	if now >= s.repairNext && lexists(s.repairReal) {
		s.repairNext = now + 5
		s.request("repair", nil)
	}
	if s.device || s.appTurned {
		s.recordCheck()
	}
	s.tlScan(true)
	if s.tlNew && now >= s.bootNext {
		s.tlNew = false
		s.bootNext = now + 5
		s.request("boot", nil)
	}
	s.execIdleCheck()
	s.psaveTick()
	s.startStep()
	if s.fl.On && wall() >= s.fl.Next {
		s.fl.tick()
	}
	s.reapOthers()
	if lexists(s.stopFile) || s.runshExited() {
		return 0, false
	}
	wait := 5.0
	if s.fl.On {
		if d := s.fl.Next - wall(); d < wait {
			wait = d
		}
	}
	if s.psOn && s.psPid == 0 {
		if d := s.psNext - wall(); d < wait {
			wait = d
		}
	}
	if s.tlNew {
		if d := s.bootNext - wall(); d < wait {
			wait = d
		}
	}
	if s.device || s.appTurned {
		if d := s.repinNext - wall(); d < wait {
			wait = d
		}
	}
	if s.cur != nil && wait > 1 {
		wait = 1 // the 120 s step bound is checked at least every second
	}
	wait, expired := s.claimBoundWait(wall(), max(wait, 0.05))
	if expired {
		return 0, false
	}
	fds := []int{}
	if s.inotify >= 0 {
		fds = append(fds, s.inotify)
	}
	if s.runshPfd >= 0 {
		fds = append(fds, s.runshPfd)
	}
	if s.appPfd >= 0 {
		fds = append(fds, s.appPfd)
	}
	if s.wakeR >= 0 {
		fds = append(fds, s.wakeR)
	}
	if len(pollIn(fds, int(wait*1000))) > 0 && s.wakeR >= 0 {
		var b [64]byte
		_, _ = syscall.Read(s.wakeR, b[:])
	}
	return 0, false
}

// reapOthers reaps exited children that are not run.sh, the periodic save or the step in flight (their owners reap them).
func (s *supervisor) reapOthers() {
	keep := map[int]bool{s.runsh: true, s.psPid: true}
	if p := s.stepPid(); p > 0 {
		keep[p] = true
	}
	reapExcept(keep)
}

const (
	sysPidfdSendSignal = 424        // pidfd_send_signal, the same number on every Linux architecture
	pidfsMagic         = 0x50494446 // PID_FS_MAGIC: a pidfd of this kernel has an inode of its own
)

// pidfsInode is the inode of pidfd pfd, false on a kernel whose pidfds are anonymous inodes (one for every task).
func pidfsInode(pfd int) (uint64, bool) {
	var fs syscall.Statfs_t
	var st syscall.Stat_t
	if syscall.Fstatfs(pfd, &fs) != nil || fs.Type != pidfsMagic || syscall.Fstat(pfd, &st) != nil {
		return 0, false
	}
	return st.Ino, true
}
