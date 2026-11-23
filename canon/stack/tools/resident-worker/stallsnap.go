package main

// stallsnap: the idle second-by-second wait of canon/stack/tools/stallsnap.py, go-device-worker r4 (DESIGN 9.3).
// stallsnap.py runs as root through sudo for the service user. It parks here after its argument checks, handing over the
// state root's prefix and run directory fds and the pidfd of the run's run.sh. This loop never needs root: before it
// starts, the effective uid/gid become the caller's (setresuid/setresgid on every thread; real and saved stay 0) and every
// file is reached through those directory fds without following links, as stallsnap.py's as_user() reads are. Each second
// it checks what stallsnap.py's main() checks, natively and in the same order:
//   - the deadline and run.sh's pidfd: the helper's loop ends (exit 0, as stallsnap.py's main() returns);
//   - RUN/stallsnap.req (a regular file) while requested snapshots are under their cap;
//   - while automatic snapshots are under their cap: no first UI frame 90 s after launch-start (run/phases.jsonl and
//     run/timeline.jsonl read incrementally, #1192's approach), and a relaunch request taken 35 s ago whose app is not
//     there (verified against the app identity and launch unit or prefix, as in stallsnap.py).
// Any of those execs back into stallsnap.py as root (event "tick"): it runs that iteration (the capture) as before and
// parks again. A panic or a refused record also goes back (event "stay"); stallsnap.py then loops in Python.

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path"
	"regexp"
	"strconv"
	"strings"
	"syscall"
)

const (
	ssAutoCap, ssReqCap = 3, 3
	ssReadCap           = 64 << 20 // run_file's limit
	ssDirFlags          = syscall.O_RDONLY | syscall.O_DIRECTORY | syscall.O_NOFOLLOW | syscall.O_CLOEXEC
	ssFileFlags         = syscall.O_RDONLY | syscall.O_NOFOLLOW | syscall.O_CLOEXEC | syscall.O_NONBLOCK
)

type ssState struct {
	AppMatch       string   `json:"app_match"`
	Auto           int      `json:"auto"`
	Req            int      `json:"req"`
	N              int      `json:"n"`
	SeenFirstUI    bool     `json:"seen_first_ui_check"`
	SeenRelaunch   []string `json:"seen_relaunch"`
	Deadline       float64  `json:"deadline"`
	NextTickMono   float64  `json:"next_tick_mono"`
	Prefix         string   `json:"prefix"`
	Run            string   `json:"run"`
	PrefixFd       int      `json:"pfd"`
	RunFd          int      `json:"rfd"`
	RunshFd        int      `json:"runsh_fd"`
	UID            int      `json:"uid"`
	GID            int      `json:"gid"`
	DropPrivileges bool     `json:"drop"`
}

// tail follows one file of RUN/run incrementally: complete lines once, the unfinished last line on every read.
type tail struct {
	name    string
	ino     uint64
	off     int64
	partial []byte
	fresh   bool // the file was (re)started: callers reset what they derived from it
}

func (t *tail) read(dir int) (lines [][]byte, ok bool) {
	fd, err := syscall.Openat(dir, t.name, ssFileFlags, 0)
	if err != nil {
		return nil, false
	}
	defer syscall.Close(fd)
	var s syscall.Stat_t
	if syscall.Fstat(fd, &s) != nil || s.Mode&syscall.S_IFMT != syscall.S_IFREG {
		return nil, false
	}
	t.fresh = false
	if s.Ino != t.ino || s.Size < t.off {
		t.ino, t.off, t.partial, t.fresh = s.Ino, 0, nil, true
	}
	buf := make([]byte, 64<<10)
	for t.off < ssReadCap {
		want := int64(len(buf))
		if ssReadCap-t.off < want {
			want = ssReadCap - t.off
		}
		n, err := syscall.Pread(fd, buf[:want], t.off)
		if err == syscall.EINTR {
			continue
		}
		if err != nil || n <= 0 {
			break
		}
		t.off += int64(n)
		data := append(t.partial, buf[:n]...)
		for {
			i := bytes.IndexByte(data, '\n')
			if i < 0 {
				break
			}
			lines = append(lines, data[:i+1])
			data = data[i+1:]
		}
		t.partial = append([]byte(nil), data...)
	}
	return lines, true
}

type stallPark struct {
	st       ssState
	resume   []string
	keepFds  []int
	seen     map[string]bool
	phases   tail
	timeline tail
	ph       phDerived // from phases.jsonl's complete lines
	uiSeen   bool      // "first-ui-frame" in the timeline's complete lines
	appDir   string    // app_run_dir(): "" not found yet
	appDone  bool      // the first stderr-open line was read (appDir may still be "" when it was unusable)
}

func stallsnapMain(args []string) int {
	var resume []string
	for i, a := range args {
		if a == "--" {
			resume = args[i+1:]
			args = args[:i]
			break
		}
	}
	if len(resume) < 2 || !strings.HasPrefix(resume[0], "/") {
		logf("stallsnap: no resume argv")
		return 2
	}
	fd, okfd := argInt(args, "--handoff-fd")
	sum := argStr(args, "--handoff-sha256")
	var rec map[string]any
	var raw []byte
	var err error
	if okfd {
		rec, raw, err = readHandoff(fd, sum, "stallsnap")
		setCloexec(fd, true)
	} else {
		err = os.ErrInvalid
	}
	var p *stallPark
	if err == nil {
		p, err = safeNewStall(rec, raw, resume)
	}
	if err != nil {
		logf("fallback: %v", err)
		back := map[string]any{"kind": "stallsnap-resume", "v": 1, "event": "stay", "why": err.Error()}
		var keep []int
		if okfd && fd > 2 {
			back["handoff_fd"], back["handoff_sha256"] = fd, sum
			keep = append(keep, fd)
		}
		if rec != nil {
			keep = append(keep, rInts(rec, "keep_fds")...)
		}
		regain()
		e := execBack(resume, back, keep)
		logf("cannot return to Python: %v", e)
		return 1
	}
	return p.loop()
}

// regain makes root the effective uid/gid again before an exec back (no-op when the loop never dropped them).
func regain() {
	if syscall.Getuid() == 0 && syscall.Geteuid() != 0 {
		syscall.Setresuid(-1, 0, -1)
		syscall.Setresgid(-1, 0, -1)
	}
}

func isDirFd(fd int) bool {
	var s syscall.Stat_t
	return fd > 2 && syscall.Fstat(fd, &s) == nil && s.Mode&syscall.S_IFMT == syscall.S_IFDIR
}

func safeNewStall(rec map[string]any, raw []byte, resume []string) (p *stallPark, err error) {
	defer func() {
		if r := recover(); r != nil {
			p, err = nil, fmt.Errorf("panic at start: %v", r)
		}
	}()
	if os.Getenv("FROSTLINE_RESIDENT_TEST_PANIC") == "init" {
		panic("test")
	}
	var whole struct {
		State ssState `json:"state"`
	}
	if e := json.Unmarshal(raw, &whole); e != nil {
		return nil, fmt.Errorf("state: %v", e)
	}
	p = &stallPark{st: whole.State, resume: resume, keepFds: rInts(rec, "keep_fds"), seen: map[string]bool{},
		phases: tail{name: "phases.jsonl"}, timeline: tail{name: "timeline.jsonl"}}
	st := &p.st
	if !isDirFd(st.PrefixFd) || !isDirFd(st.RunFd) || st.Deadline <= 0 || st.UID < 0 || st.GID < 0 {
		return nil, fmt.Errorf("record incomplete")
	}
	if st.RunshFd <= 2 {
		return nil, fmt.Errorf("run.sh fd %d must be > 2", st.RunshFd)
	}
	if link, e := os.Readlink(fmt.Sprintf("/proc/self/fd/%d", st.RunshFd)); e != nil || link != "anon_inode:[pidfd]" {
		return nil, fmt.Errorf("run.sh fd %d is not a pidfd", st.RunshFd)
	}
	for _, n := range st.SeenRelaunch {
		p.seen[n] = true
	}
	for _, k := range p.keepFds {
		setCloexec(k, true)
	}
	if syscall.Geteuid() == 0 {
		if !st.DropPrivileges || st.UID <= 0 {
			return nil, fmt.Errorf("root without a caller to act as")
		}
		// gid first (setresgid needs the effective uid 0); real and saved stay root for the way back
		if e := syscall.Setresgid(-1, st.GID, -1); e != nil {
			return nil, fmt.Errorf("setresgid: %v", e)
		}
		if e := syscall.Setresuid(-1, st.UID, -1); e != nil {
			regain()
			return nil, fmt.Errorf("setresuid: %v", e)
		}
	}
	return p, nil
}

func (p *stallPark) back(event, why string) int {
	st := p.st
	st.SeenRelaunch = make([]string, 0, len(p.seen))
	for n := range p.seen {
		st.SeenRelaunch = append(st.SeenRelaunch, n)
	}
	rec := map[string]any{"kind": "stallsnap-resume", "v": 1, "event": event, "state": st, "keep_fds": p.keepFds}
	if why != "" {
		rec["why"] = why
	}
	regain()
	err := execBack(p.resume, rec, p.keepFds)
	logf("cannot return to Python for %s: %v", event, err)
	return 1
}

func (p *stallPark) alive() bool {
	return len(pollIn([]int{p.st.RunshFd}, 0)) == 0
}

func (p *stallPark) reqPending() bool {
	fd, err := syscall.Openat(p.st.RunFd, "stallsnap.req", ssFileFlags, 0)
	if err != nil {
		return false
	}
	defer syscall.Close(fd)
	var s syscall.Stat_t
	return syscall.Fstat(fd, &s) == nil && s.Mode&syscall.S_IFMT == syscall.S_IFREG
}

// pyJSONLoads parses one line as json.loads would (surrounding whitespace allowed; NaN/Infinity are Python extensions
// Go refuses: those go back to Python to decide).
func pyJSONLoads(line string) (any, bool) {
	var v any
	if json.Unmarshal([]byte(line), &v) != nil {
		return nil, false
	}
	return v, true
}

// phDerived: the last launch-start's t (lsKind: 0 none or null, 1 a number, 2 not a number) and whether a line that
// json.loads refuses (or that is not an object) was seen: then first_ui_missing() is False.
type phDerived struct {
	lsKind int
	ls     float64
	bad    bool
}

// phaseLine applies one phases.jsonl line (as str.splitlines() pieces) to the derived launch-start time.
func (p *phDerived) phaseLine(text string) (needPython bool) {
	for _, piece := range pySplitlines(text) {
		v, ok := pyJSONLoads(piece)
		obj, isObj := v.(map[string]any)
		if !ok || !isObj {
			if !ok && (strings.Contains(piece, "NaN") || strings.Contains(piece, "Infinity")) {
				return true
			}
			p.bad = true
			continue
		}
		if obj["phase"] == "launch-start" {
			switch t := obj["t"].(type) {
			case nil:
				p.lsKind = 0
			case float64:
				p.lsKind, p.ls = 1, t
			case bool:
				p.lsKind, p.ls = 1, 0
				if t {
					p.ls = 1
				}
			default:
				p.lsKind = 2
			}
		}
	}
	return false
}

func (p *stallPark) runDir() (int, bool) {
	fd, err := syscall.Openat(p.st.RunFd, "run", ssDirFlags, 0)
	return fd, err == nil
}

// follow reads what is new in run/phases.jsonl and run/timeline.jsonl. It reports whether Python must decide this tick.
func (p *stallPark) follow() (phOK, tlOK, needPython bool) {
	dir, ok := p.runDir()
	if !ok {
		return false, false, false
	}
	defer syscall.Close(dir)
	lines, phOK := p.phases.read(dir)
	if p.phases.fresh {
		p.ph = phDerived{}
	}
	for _, l := range lines {
		if p.ph.phaseLine(strings.ToValidUTF8(string(l), "\uFFFD")) {
			needPython = true
		}
	}
	tl, tlOK := p.timeline.read(dir)
	if p.timeline.fresh {
		p.uiSeen, p.appDir, p.appDone = false, "", false
	}
	for _, l := range tl {
		p.timelineLine(l)
	}
	return phOK, tlOK, needPython
}

var (
	ssFirstUI     = []byte("first-ui-frame")
	ssStderrOpen  = []byte(`"stderr-open"`)
	ssRelaunchPre = "frostline-relaunch-"
)

func (p *stallPark) timelineLine(l []byte) {
	if !p.uiSeen && bytes.Contains(l, ssFirstUI) {
		p.uiSeen = true
	}
	if !p.appDone {
		p.appDir, p.appDone = stderrOpenDir(l)
	}
}

// stderrOpenDir: for the first str.splitlines() piece of L naming "stderr-open", the parent of its path ("" when
// json.loads, ['path'] or Path() would raise: app_run_dir() is None), and whether there was such a piece.
func stderrOpenDir(l []byte) (string, bool) {
	if !bytes.Contains(l, ssStderrOpen) {
		return "", false
	}
	for _, piece := range pySplitlines(strings.ToValidUTF8(string(l), "\uFFFD")) {
		if !strings.Contains(piece, `"stderr-open"`) {
			continue
		}
		if v, ok := pyJSONLoads(piece); ok {
			if obj, isObj := v.(map[string]any); isObj {
				if s, isStr := obj["path"].(string); isStr {
					return pyParent(s), true
				}
			}
		}
		return "", true
	}
	return "", false
}

// pyParent is str(Path(s).parent) for the paths the monitor writes ("" when Python's answer would be ".").
func pyParent(s string) string {
	abs := strings.HasPrefix(s, "/")
	var parts []string
	for _, x := range strings.Split(s, "/") {
		if x != "" && x != "." {
			parts = append(parts, x)
		}
	}
	if len(parts) > 0 {
		parts = parts[:len(parts)-1]
	}
	if abs {
		return "/" + strings.Join(parts, "/")
	}
	return strings.Join(parts, "/")
}

// firstUIMissing is stallsnap.py first_ui_missing() over what follow() derived (2 = Python must decide).
func (p *stallPark) firstUIMissing(phOK bool, needPython bool) int {
	if needPython {
		return 2
	}
	if !phOK || p.ph.bad {
		return 0
	}
	// the unfinished last line is a line to str.splitlines() too (this second only)
	ph := p.ph
	if len(p.phases.partial) > 0 && ph.phaseLine(strings.ToValidUTF8(string(p.phases.partial), "\uFFFD")) {
		return 2
	}
	if ph.bad {
		return 0
	}
	lsKind, ls := ph.lsKind, ph.ls
	switch lsKind {
	case 0:
		return 0
	case 2:
		return 2 // time.time() - ls raises in stallsnap.py: let it
	}
	if wall()-ls < 90 {
		return 0
	}
	if p.uiSeen || bytes.Contains(p.timeline.partial, ssFirstUI) {
		return 0
	}
	return 1
}

func (p *stallPark) appRunDir() string {
	if p.appDone {
		return p.appDir
	}
	d, _ := stderrOpenDir(p.timeline.partial) // the unfinished last line, as Python would see it this second
	return d
}

// relaunchToCheck finds an old enough request whose app cannot be verified as live.
func (p *stallPark) relaunchToCheck() string {
	d := p.appRunDir()
	if d == "" {
		return ""
	}
	abs := strings.HasPrefix(d, "/")
	var parts []string
	for _, x := range strings.Split(d, "/") {
		if x != "" {
			parts = append(parts, x)
		}
	}
	if len(parts) < 3 {
		return ""
	}
	base := strings.Join(parts[:len(parts)-3], "/")
	if abs {
		base = "/" + base
	} else if base == "" {
		base = "."
	}
	ctl := path.Join(base, "control", parts[len(parts)-1])
	fd, err := syscall.Open(ctl, syscall.O_RDONLY|syscall.O_DIRECTORY|syscall.O_NONBLOCK|syscall.O_CLOEXEC, 0)
	if err != nil {
		return ""
	}
	f := os.NewFile(uintptr(fd), ctl)
	names, err := f.Readdirnames(-1) // scandir order, as glob
	f.Close()
	if err != nil {
		return ""
	}
	newest, newestM := "", 0.0
	for _, n := range names {
		if !strings.HasPrefix(n, ssRelaunchPre) || !strings.HasSuffix(n, ".taken") || len(n) < len(ssRelaunchPre)+len(".taken") {
			continue
		}
		var s syscall.Stat_t
		if syscall.Lstat(ctl+"/"+n, &s) != nil {
			return "" // stallsnap.py: OSError -> None
		}
		m := float64(s.Mtim.Sec) + float64(s.Mtim.Nsec)/1e9
		if newest == "" || m > newestM {
			newest, newestM = n, m
		}
	}
	if newest == "" || wall()-newestM < 35 {
		return ""
	}
	if p.appThere() {
		return ""
	}
	return newest
}

var (
	stallUnitRx   = regexp.MustCompile(`"unit"\s*:\s*"(ios-linux-app-h85-[A-Za-z0-9_.@:-]+)"`)
	stallParentRx = regexp.MustCompile(`(?m)^PPid:[ 	]*([1-9][0-9]*)$`)
	stallLiveRx   = regexp.MustCompile(`(?m)^State:\s+[^ZX\s]`)
)

func stallFile(dir int, name string, limit int64) string {
	fd, err := syscall.Openat(dir, name, ssFileFlags, 0)
	if err != nil {
		return ""
	}
	f := os.NewFile(uintptr(fd), name)
	defer f.Close()
	var st syscall.Stat_t
	if syscall.Fstat(fd, &st) != nil || st.Mode&syscall.S_IFMT != syscall.S_IFREG {
		return ""
	}
	data, err := io.ReadAll(io.LimitReader(f, limit))
	if err != nil {
		return ""
	}
	return strings.ToValidUTF8(string(data), "\uFFFD")
}

func (p *stallPark) procDir(pid string) int {
	if n, err := strconv.Atoi(pid); err != nil || n <= 0 {
		return -1
	}
	fd, err := syscall.Open("/proc/"+pid, ssDirFlags, 0)
	if err != nil {
		return -1
	}
	if !p.idsOK(fd) {
		syscall.Close(fd)
		return -1
	}
	return fd
}

func (p *stallPark) providerApp(status string) string {
	parent := stallParentRx.FindStringSubmatch(status)
	if parent == nil {
		return ""
	}
	fd := p.procDir(parent[1])
	if fd < 0 {
		return ""
	}
	defer syscall.Close(fd)
	comm := strings.TrimSpace(stallFile(fd, "comm", 64))
	argv := strings.SplitN(stallFile(fd, "cmdline", 8192), "\x00", 7)
	if (comm == "mldr" || comm == "mldr32") && len(argv) >= 6 &&
		path.Base(argv[1]) == "DisplayHost" && argv[5] == p.st.Prefix && p.idsOK(fd) {
		return argv[3]
	}
	return ""
}

func (p *stallPark) appThere() bool {
	frames, err := syscall.Openat(p.st.PrefixFd, "frames", ssDirFlags, 0)
	if err != nil {
		return false
	}
	pid := strings.TrimSpace(stallFile(frames, "client-pid.txt", 64))
	syscall.Close(frames)
	fd := p.procDir(pid)
	if fd < 0 {
		return false
	}
	defer syscall.Close(fd)
	status := stallFile(fd, "status", 8192)
	if !stallLiveRx.MatchString(status) {
		return false
	}
	argv := strings.SplitN(stallFile(fd, "cmdline", 8192), "\x00", 3)
	argv = argv[:min(2, len(argv))]
	comm := strings.TrimSpace(stallFile(fd, "comm", 64))
	name := path.Base(p.st.AppMatch)
	name = name[:min(15, len(name))]
	loader := comm == "mldr" || comm == "mldr32"
	matches := false
	for _, arg := range argv {
		if p.st.AppMatch != "" && (loader || comm == name) &&
			(arg == p.st.AppMatch || strings.HasSuffix(arg, "/"+p.st.AppMatch)) {
			matches = true
			break
		}
	}
	if !matches && loader {
		parentApp := p.providerApp(status)
		for _, arg := range argv {
			if parentApp != "" && arg == parentApp {
				matches = true
				break
			}
		}
	}
	if !matches || !p.idsOK(fd) {
		return false
	}
	if run, ok := p.runDir(); ok {
		units := stallUnitRx.FindAllStringSubmatch(stallFile(run, "launch.stdout", 64<<10), -1)
		syscall.Close(run)
		if len(units) > 0 {
			unit := units[len(units)-1][1] + ".service"
			for _, line := range strings.Split(stallFile(fd, "cgroup", 8192), "\n") {
				fields := strings.SplitN(line, ":", 3)
				for _, component := range strings.Split(fields[len(fields)-1], "/") {
					if component == unit {
						return true
					}
				}
			}
			return false
		}
	}
	for _, entry := range strings.Split(stallFile(fd, "environ", 64<<10), "\x00") {
		if entry == "__mldr_vchroot="+p.st.Prefix {
			return true
		}
	}
	cwd, err := os.Readlink(fmt.Sprintf("/proc/self/fd/%d/cwd", fd))
	return err == nil && (cwd == p.st.Prefix || strings.HasPrefix(cwd, p.st.Prefix+"/"))
}

// idsOK is stallsnap.py ids_ok(): Uid and Gid (real, effective, saved, fs) all the caller's and the /proc directory the
// caller's, read through the same directory fd.
func (p *stallPark) idsOK(pfd int) bool {
	fd, err := syscall.Openat(pfd, "status", syscall.O_RDONLY|syscall.O_CLOEXEC, 0)
	if err != nil {
		return false
	}
	b := make([]byte, 8192)
	n, err := syscall.Read(fd, b)
	syscall.Close(fd)
	if err != nil || n <= 0 {
		return false
	}
	want := func(v string, id int) bool {
		f := strings.Fields(v)
		if len(f) != 4 {
			return false
		}
		for _, x := range f {
			if x != strconv.Itoa(id) {
				return false
			}
		}
		return true
	}
	uidOK, gidOK := false, false
	for _, line := range pySplitlines(strings.ToValidUTF8(string(b[:n]), "\uFFFD")) {
		k, v, _ := strings.Cut(line, ":")
		switch k {
		case "Uid":
			uidOK = want(v, p.st.UID)
		case "Gid":
			gidOK = want(v, p.st.GID)
		}
	}
	var s syscall.Stat_t
	return uidOK && gidOK && syscall.Fstat(pfd, &s) == nil && int(s.Uid) == p.st.UID
}

func (p *stallPark) loop() (code int) {
	defer func() {
		if r := recover(); r != nil {
			logf("panic: %v; stallsnap goes back to Python", r)
			code = p.back("stay", fmt.Sprintf("panic: %v", r))
		}
	}()
	st := &p.st
	sleepUntil := func(t float64) {
		for {
			d := t - monoNow()
			if d <= 0 {
				return
			}
			pollIn(nil, int(d*1000)+1)
		}
	}
	sleepUntil(st.NextTickMono)
	for wall() < st.Deadline && p.alive() {
		if os.Getenv("FROSTLINE_RESIDENT_TEST_PANIC") == "loop" {
			panic("test")
		}
		if st.Req < ssReqCap && p.reqPending() {
			return p.back("tick", "stallsnap.req")
		}
		if st.Auto < ssAutoCap {
			phOK, _, need := p.follow()
			if !st.SeenFirstUI {
				switch p.firstUIMissing(phOK, need) {
				case 1:
					return p.back("tick", "no-first-ui-90s")
				case 2:
					return p.back("tick", "phases.jsonl needs Python")
				}
			}
			if name := p.relaunchToCheck(); name != "" && !p.seen[name] {
				return p.back("tick", "relaunch-no-app-35s")
			}
		}
		sleepUntil(monoNow() + 1.0)
	}
	return 0
}
