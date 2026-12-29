package main

// monitor: the frame monitor of one launch (canon/stack/tools/monitor.py) after its first UI frame, go-device-worker r4
// (DESIGN 9.2). monitor.py parks here once the first UI frame is seen, the launch's own stderr.log is open, no frame files
// are kept and no app fixture is loaded. This loop is monitor.py's loop from that point on, row for row: the /proc scan of
// this launch's processes (same ownership rules), cpu rows, present-record / display.rgba-stat gated frame hashing (the
// whole frame and rows >= 64, streamed: no frame buffer is kept), stderr markers and bootstrap counts, the release file and
// the bound. timeline.jsonl rows are written as json.dumps(sort_keys=True) writes them. The end (bound or release), a
// SIGTERM (when monitor.py has its handler) and a panic exec back into monitor.py with the whole state, which writes
// monitor-end (or exits through its SIGTERM path) exactly as before.

import (
	"bytes"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"math"
	"os"
	"os/signal"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"syscall"
	"unsafe"
)

// monitor.py's cadence constants (SCAN_S ... IDLE_SLEEP_S), in one place. LoopMinS comes from the record: monitor.py's
// LOOP_MIN_S when it has one (#1178), else 0.
const (
	monScanS, monIdleScanS, monFullFrameS, monPresentFallbackS = 1.0, 5.0, 1.0, 2.0
	monCPUIdleS, monCPUFastS, monActiveS, monIdleSleepS        = 5.0, 60.0, 5.0, 1.0
	monFastWaitS, monUnarmedS, monYoungS, monFullRescanS       = 0.08, 0.25, 3.0, 60.0
	monBodyRows                                                = 64   // the status bar draws above them
	monIgnoreDecided                                           = -1.0 // scanner.ignore[pid] is True in monitor.py
	monPresentMagic                                            = 0x52504c46
)

// monCalmMostS bounds what monCalm makes of an idle period.
const monCalmMostS = 30.0

// monCalm: a period of a device that rests, seconds: base at first, then an eighth of the time since the last new frame or
// process, at most monCalmMostS. A device nobody uses lives for hours, and the looks that find nothing were most of what its
// monitor did: a digest of the whole frame every 2 s though neither the present record nor the file's stat had moved, a walk
// of all of /proc and a cpu row for every process every 5 s. A change that is not alone (changed) makes every period base again.
// Only looks that nothing else asks for go through here: a present record or a stat that moved is read in the same pass as before.
func monCalm(base, calm float64) float64 { return min(monCalmMostS, max(base, calm/8)) }

// monLoneS: a change that no other one is near, seconds. It is written down like any other, but the device rests on. The clock of
// the status bar turns once a minute: each time a rest was over, for five seconds the monitor looked every 80 ms, and no period got
// longer than a minute's eighth. A device somebody uses again shows a second change at once.
const (
	monLoneS     = 10.0
	monRestWaitS = 5.0 // the longest wait of the loop
)

// changed takes note of a new frame or process.
func (m *monitorPark) changed(now float64) {
	if now-m.st.LastChange < monLoneS {
		m.busyAt = now
	}
	m.st.LastChange = now
}

// calm is for how long the device has rested, seconds.
func (m *monitorPark) calm(now float64) float64 { return now - m.busyAt }

// waitS is how long the loop waits when nothing wakes it: the display host's log and the run folder do, so on a device that rests
// the pass itself is only for a frame that neither says.
func (m *monitorPark) waitS(now float64) float64 {
	calm := m.calm(now)
	if calm <= monActiveS {
		return monFastWaitS
	}
	return min(monRestWaitS, max(monIdleSleepS, calm/16))
}

type monProc struct {
	Pid     int     `json:"pid"`
	Comm    string  `json:"comm"`
	State   string  `json:"state"`
	Utime   int64   `json:"utime"`
	Stime   int64   `json:"stime"`
	Start   float64 `json:"start"`
	Cmdline string  `json:"cmdline"`
}

type monFrame struct {
	Index int     `json:"index"`
	T     float64 `json:"t"`
	Known *string `json:"known"`
}

// monState is monitor.py's loop state (its module globals and the Scanner), the same names, both ways.
type monState struct {
	T0            float64             `json:"t0"`
	Bound         float64             `json:"bound"`
	Prefix        string              `json:"prefix"`
	Out           string              `json:"out"`
	Seen          []monProc           `json:"seen"`
	CPULast       []monProc           `json:"cpu_last"`
	Ignore        map[string]float64  `json:"ignore"`
	Units         []string            `json:"units"`
	TUnits        float64             `json:"t_units"`
	TFull         float64             `json:"t_full"`
	UniqueFrames  map[string]monFrame `json:"unique_frames"`
	FrameLast     *string             `json:"frame_last"`
	MarkersSeen   []string            `json:"markers_seen"`
	EvalAt        *float64            `json:"eval_at"`
	UIFirst       *float64            `json:"ui_first"`
	UIFirstHash   *string             `json:"ui_first_hash"`
	FirstFrame    *float64            `json:"first_frame"`
	StderrPath    string              `json:"stderr_path"`
	StderrOffset  int64               `json:"stderr_offset"`
	Pending       string              `json:"pending"`       // base64
	CountPending  string              `json:"count_pending"` // base64
	DiagTotal     int64               `json:"diag_total"`
	ReplyTotal    int64               `json:"reply_total"`
	LastCPU       float64             `json:"last_cpu"`
	LastScan      float64             `json:"last_scan"`
	LastFullFrame float64             `json:"last_full_frame"`
	LastChange    float64             `json:"last_change"`
	FrameKey      *string             `json:"frame_key"` // hex of the present record's 16 bytes
	RgbaSig       []int64             `json:"rgba_sig"`  // ino, mtime_ns, size
	FrameSize     [2]int64            `json:"frame_size"`
	Reason        string              `json:"reason"`
}

type monMarker struct {
	text []byte
	name string
}

type monitorPark struct {
	st          monState
	resume      []string
	keepFds     []int
	logFd       int
	stderrFd    int
	sigtermBack bool
	loopMinS    float64
	clk         float64
	btime       float64
	busyAt      float64 // the last change that was not alone (monLoneS)
	markers     []monMarker
	msRx        *regexp.Regexp
	// decoded state
	seenIdx      map[int]bool
	cpuLast      map[int][2]int64
	ignore       map[int]float64
	markersSeen  map[string]bool
	pending      []byte
	countPending []byte
	presentFd    int
	presentIno   uint64
	presentSize  [2]int64
	watch        *pathWatch
	sigR, sigW   int
	buf          []byte
	live         map[int]bool
}

func monitorMain(args []string) int {
	var resume []string
	for i, a := range args {
		if a == "--" {
			resume = args[i+1:]
			args = args[:i]
			break
		}
	}
	if len(resume) < 2 || !strings.HasPrefix(resume[0], "/") {
		logf("monitor: no resume argv")
		return 2
	}
	fd, okfd := handoffFD(args)
	sum := argStr(args, "--handoff-sha256")
	var rec map[string]any
	var raw []byte
	var err error
	if okfd {
		rec, raw, err = readHandoff(fd, sum, "monitor")
		_ = setCloexec(fd, true)
	} else {
		err = os.ErrInvalid
	}
	if err == nil {
		var m *monitorPark
		if m, err = safeNewMonitor(rec, raw, resume); err == nil {
			settled()
			return m.loop()
		}
	}
	logf("fallback: %v", err)
	// monitor.py's own sealed record goes back untouched: it holds the state it parked with
	back := map[string]any{"kind": "monitor-resume", "v": 1, "event": "stay", "why": err.Error()}
	select { // a SIGTERM that came meanwhile is not lost: monitor.py exits through its handler path
	case <-earlySig:
		back["event"] = "terminate"
	default:
	}
	var keep []int
	if okfd && fd > 2 {
		back["handoff_fd"], back["handoff_sha256"] = fd, sum
		keep = append(keep, fd)
	}
	if rec != nil {
		keep = append(keep, rInts(rec, "keep_fds")...)
	}
	e := execBack(resume, back, keep)
	logf("cannot return to Python: %v", e)
	return 1
}

func safeNewMonitor(rec map[string]any, raw []byte, resume []string) (m *monitorPark, err error) {
	defer func() {
		if r := recover(); r != nil {
			m, err = nil, fmt.Errorf("panic at start: %v", r)
		}
	}()
	if os.Getenv("FROSTLINE_RESIDENT_TEST_PANIC") == "init" {
		panic("test")
	}
	var whole struct {
		State monState `json:"state"`
	}
	if e := json.Unmarshal(raw, &whole); e != nil {
		return nil, fmt.Errorf("state: %v", e)
	}
	m = &monitorPark{st: whole.State, resume: resume, keepFds: rInts(rec, "keep_fds"), logFd: rInt(rec, "log_fd"),
		stderrFd: rInt(rec, "stderr_fd"), sigtermBack: rBool(rec, "sigterm_back"), loopMinS: rNum(rec, "loop_min_s"),
		clk: rNum(rec, "clk"), btime: rNum(rec, "btime"), presentFd: -1, sigR: -1, sigW: -1,
		live: map[int]bool{}}
	st := &m.st
	if m.logFd <= 2 || m.stderrFd <= 2 || m.clk <= 0 || st.UIFirst == nil || st.EvalAt == nil || st.Prefix == "" ||
		st.Out == "" || st.Bound <= 0 {
		return nil, fmt.Errorf("record incomplete")
	}
	for _, f := range []int{m.logFd, m.stderrFd} {
		var s syscall.Stat_t
		if syscall.Fstat(f, &s) != nil || s.Mode&syscall.S_IFMT != syscall.S_IFREG {
			return nil, fmt.Errorf("fd %d is not a regular file", f)
		}
	}
	// A record of the wrong shape panics here, and safeNewMonitor's recover makes that its error.
	for _, x := range rec["markers"].([]any) { //nolint:forcetypeassert // safeNewMonitor recovers a wrong-shaped record
		pair := x.([]any)                          //nolint:forcetypeassert // safeNewMonitor recovers a wrong-shaped record
		b, e := hex.DecodeString(pair[0].(string)) //nolint:forcetypeassert // safeNewMonitor recovers a wrong-shaped record
		if e != nil {
			return nil, fmt.Errorf("marker: %v", e)
		}
		m.markers = append(m.markers, monMarker{b, pair[1].(string)}) //nolint:forcetypeassert // safeNewMonitor recovers a wrong-shaped record
	}
	m.msRx = regexp.MustCompile(rStr(rec, "ms_rx"))
	m.seenIdx = map[int]bool{}
	for _, p := range st.Seen {
		m.seenIdx[p.Pid] = true
	}
	m.cpuLast = map[int][2]int64{}
	for _, p := range st.CPULast {
		m.cpuLast[p.Pid] = [2]int64{p.Utime, p.Stime}
	}
	m.ignore = map[int]float64{}
	for k, v := range st.Ignore {
		if pid, e := strconv.Atoi(k); e == nil {
			m.ignore[pid] = v
		}
	}
	m.markersSeen = map[string]bool{}
	for _, n := range st.MarkersSeen {
		m.markersSeen[n] = true
	}
	if m.pending, err = base64.StdEncoding.DecodeString(st.Pending); err != nil {
		return nil, err
	}
	if m.countPending, err = base64.StdEncoding.DecodeString(st.CountPending); err != nil {
		return nil, err
	}
	if st.UniqueFrames == nil {
		st.UniqueFrames = map[string]monFrame{}
	}
	for _, k := range m.keepFds {
		_ = setCloexec(k, true)
	}
	m.watch = newPathWatch()
	m.watch.add(st.Out, syscall.IN_CREATE|syscall.IN_MOVED_TO)
	m.watch.add(st.StderrPath, syscall.IN_MODIFY)
	m.buf = make([]byte, 256<<10)
	return m, nil
}

// --- the state, back to Python ------------------------------------------------------------------------------------------

func (m *monitorPark) state() monState {
	st := m.st
	st.Seen = append(make([]monProc, 0, len(st.Seen)), st.Seen...) // never null in the JSON
	st.CPULast = make([]monProc, 0, len(m.cpuLast))
	st.Units = append(make([]string, 0, len(st.Units)), st.Units...)
	pids := make([]int, 0, len(m.cpuLast))
	for p := range m.cpuLast {
		pids = append(pids, p)
	}
	sort.Ints(pids)
	for _, p := range pids {
		c := m.cpuLast[p]
		st.CPULast = append(st.CPULast, monProc{Pid: p, Utime: c[0], Stime: c[1]})
	}
	st.Ignore = map[string]float64{}
	for p, v := range m.ignore {
		st.Ignore[strconv.Itoa(p)] = v
	}
	st.MarkersSeen = make([]string, 0, len(m.markersSeen))
	for n := range m.markersSeen {
		st.MarkersSeen = append(st.MarkersSeen, n)
	}
	sort.Strings(st.MarkersSeen)
	st.Pending = base64.StdEncoding.EncodeToString(m.pending)
	st.CountPending = base64.StdEncoding.EncodeToString(m.countPending)
	return st
}

func (m *monitorPark) back(event, why string) int {
	rec := map[string]any{"kind": "monitor-resume", "v": 1, "event": event, "state": m.state(), "log_fd": m.logFd,
		"stderr_fd": m.stderrFd, "keep_fds": m.keepFds}
	if why != "" {
		rec["why"] = why
	}
	if m.presentFd >= 0 {
		_ = syscall.Close(m.presentFd)
	}
	err := execBack(m.resume, rec, m.keepFds)
	logf("cannot return to Python for %s: %v", event, err)
	return 1
}

// --- rows -----------------------------------------------------------------------------------------------------------------

type kv struct {
	k string
	v any
}

// pyRound is Python's round(x, n) for a float (correctly rounded, half-even on the exact binary value).
func pyRound(x float64, n int) float64 {
	if math.IsNaN(x) || math.IsInf(x, 0) {
		return x
	}
	f, _ := strconv.ParseFloat(strconv.FormatFloat(x, 'f', n, 64), 64)
	return f
}

// pyValue is one JSON value as Python's json.dumps writes it (ensure_ascii, float repr).
func pyValue(v any) string {
	switch x := v.(type) {
	case nil:
		return "null"
	case bool:
		if x {
			return "true"
		}
		return "false"
	case int:
		return strconv.Itoa(x)
	case int64:
		return strconv.FormatInt(x, 10)
	case float64:
		return pyFloat(x)
	case string:
		return jsonString(x)
	case *string:
		if x == nil {
			return "null"
		}
		return jsonString(*x)
	}
	panic(fmt.Sprintf("pyValue %T", v)) //nolint:forbidigo // a type monitor.py never writes is a bug in this file
}

// emit is monitor.py emit(): t and wall added, keys sorted, one line, flushed (the fd is O_APPEND).
func (m *monitorPark) emit(kvs ...kv) {
	kvs = append(kvs, kv{"t", pyRound(wall()-m.st.T0, 3)}, kv{"wall", pyRound(wall(), 4)})
	sort.Slice(kvs, func(i, j int) bool { return kvs[i].k < kvs[j].k })
	var b bytes.Buffer
	b.WriteByte('{')
	for i, x := range kvs {
		if i > 0 {
			b.WriteString(", ")
		}
		b.WriteString(jsonString(x.k))
		b.WriteString(": ")
		b.WriteString(pyValue(x.v))
	}
	b.WriteString("}\n")
	data := b.Bytes()
	for len(data) > 0 {
		n, err := syscall.Write(m.logFd, data)
		if err == syscall.EINTR {
			continue
		}
		if err != nil || n <= 0 {
			return
		}
		data = data[n:]
	}
}

// --- /proc ---------------------------------------------------------------------------------------------------------------

func readSmall(path string) ([]byte, error) { return os.ReadFile(path) }

// latin1 is bytes.decode('latin-1').
func latin1(b []byte) string {
	r := make([]rune, len(b))
	for i, c := range b {
		r[i] = rune(c)
	}
	return string(r)
}

func (m *monitorPark) readStat(pid int) *monProc {
	raw, err := readSmall("/proc/" + strconv.Itoa(pid) + "/stat")
	if err != nil {
		return nil
	}
	s := string(raw)
	i, j := strings.Index(s, "("), strings.LastIndex(s, ")")
	if i < 0 || j < i {
		return nil
	}
	rest := strings.Fields(s[j+1:])
	if len(rest) < 20 {
		return nil
	}
	cmd, err := readSmall("/proc/" + strconv.Itoa(pid) + "/cmdline")
	cmdline := ""
	if err == nil {
		cmd = bytes.ReplaceAll(cmd, []byte{0}, []byte{' '})
		if len(cmd) > 300 {
			cmd = cmd[:300]
		}
		cmdline = latin1(cmd)
	}
	ut, _ := strconv.ParseInt(rest[11], 10, 64)
	stt, _ := strconv.ParseInt(rest[12], 10, 64)
	start, _ := strconv.ParseInt(rest[19], 10, 64)
	return &monProc{Pid: pid, Comm: s[i+1 : j], State: rest[0], Utime: ut, Stime: stt,
		Start: m.btime + float64(start)/m.clk, Cmdline: cmdline}
}

// launchUnits: own, the unit the supervisor named (FROSTLINE_LAUNCH_UNIT), and the observer units launch.stdout names. The device
// can write that file, so it never says which unit is the launch's own.
func launchUnits(out, own string) []string {
	raw, err := readGuestFile(out+"/launch.stdout", launchStdoutMax)
	if err != nil {
		return nil
	}
	text := strings.ToValidUTF8(string(raw), "\uFFFD")
	set := map[string]bool{}
	if own != "" {
		set[own] = true
	}
	for _, line := range pySplitlines(text) {
		f := strings.Fields(line)
		if len(f) >= 2 && (f[0] == "OBSERVER" || f[0] == "OWNED_PORTRAIT_FRAME_OBSERVER") {
			p := "ios-linux-opobs85-"
			if f[0] == "OBSERVER" {
				p = "ios-linux-obs-"
			}
			b := strings.TrimRight(f[1], "/")
			if k := strings.LastIndex(b, "/"); k >= 0 {
				b = b[k+1:]
			}
			set[p+b] = true
		}
	}
	out2 := make([]string, 0, len(set))
	for u := range set {
		out2 = append(out2, u)
	}
	sort.Strings(out2)
	return out2
}

// owned: 1 ours, 0 not ours, -1 undecided (the launch has not named its unit yet)
func (m *monitorPark) owned(pid int, st *monProc) int {
	if strings.Contains(st.Cmdline, m.st.Prefix) {
		return 1
	}
	if len(m.st.Units) == 0 {
		return -1
	}
	cgb, err := readSmall("/proc/" + strconv.Itoa(pid) + "/cgroup")
	if err != nil {
		return 0
	}
	cg := string(cgb)
	trimmed := strings.TrimRightFunc(cg, func(r rune) bool { return r == ' ' || (r >= '\t' && r <= '\r') })
	for _, u := range m.st.Units {
		if strings.Contains(cg, "/"+u+".") || strings.HasSuffix(trimmed, "/"+u) {
			return 1
		}
	}
	return 0
}

var monTrack = map[string]bool{"mldr": true, "darlingserver": true, "DisplayHost": true}

func (m *monitorPark) scan() []*monProc {
	now := monoNow()
	if now-m.st.TFull > monFullRescanS {
		m.ignore = map[int]float64{}
		m.st.TFull = now
	}
	if len(m.st.Units) == 0 && now-m.st.TUnits > 0.5 {
		m.st.TUnits = now
		m.st.Units = launchUnits(m.st.Out, os.Getenv("FROSTLINE_LAUNCH_UNIT"))
	}
	d, err := os.Open("/proc")
	if err != nil {
		return nil
	}
	names, _ := d.Readdirnames(-1) // getdents order, as os.listdir
	_ = d.Close()
	clear(m.live)
	wallNow := wall()
	var found []*monProc
	for _, name := range names {
		pid, e := strconv.Atoi(name)
		if e != nil || name[0] < '0' || name[0] > '9' {
			continue
		}
		m.live[pid] = true
		if m.seenIdx[pid] {
			continue
		}
		if ig, ok := m.ignore[pid]; ok && (ig == monIgnoreDecided || wallNow-ig > monYoungS) {
			continue
		}
		cb, e := readSmall("/proc/" + name + "/comm")
		if e != nil {
			continue
		}
		if !monTrack[strings.TrimSpace(string(cb))] {
			var s syscall.Stat_t
			if syscall.Lstat("/proc/"+name, &s) != nil {
				continue
			}
			ct := float64(s.Ctim.Sec) + float64(s.Ctim.Nsec)/1e9
			if wallNow-ct > monYoungS {
				m.ignore[pid] = monIgnoreDecided
			} else {
				m.ignore[pid] = ct
			}
			continue
		}
		st := m.readStat(pid)
		if st == nil {
			continue
		}
		switch m.owned(pid, st) {
		case 1:
			found = append(found, st)
		case 0:
			m.ignore[pid] = monIgnoreDecided
		}
	}
	for pid := range m.ignore {
		if !m.live[pid] {
			delete(m.ignore, pid)
		}
	}
	return found
}

// --- frames --------------------------------------------------------------------------------------------------------------

func (m *monitorPark) closePresent() {
	if m.presentFd >= 0 {
		_ = syscall.Close(m.presentFd)
		m.presentFd, m.presentIno = -1, 0
	}
}

// The app writes frames/: each pass pins the folder once (openGuestFolder, -1 when refused) and opens display.present and
// display.rgba beneath it by openRegularAt's rules (no link, never waiting on a FIFO, a regular file of one link, the
// service user's), as monitor.py's first-frame read does (FRU.read_guest_file).
const (
	monPresentName = "display.present"
	monRgbaName    = "display.rgba"
)

func (m *monitorPark) framesDir() int {
	fd, err := openGuestFolder(m.st.Prefix + "/frames")
	if err != nil {
		return -1
	}
	return fd
}

// presentKey: the 16 bytes after the present record's magic and version, hex, or nil. It notes the screen's size, which the
// record says after them.
func (m *monitorPark) presentKey(dfd int) *string {
	var s syscall.Stat_t
	if dfd < 0 || statBeneath(dfd, monPresentName, &s) != nil {
		m.closePresent()
		return nil
	}
	if m.presentFd < 0 || s.Ino != m.presentIno {
		m.closePresent()
		fd, err := openRegularAt(dfd, monPresentName, syscall.O_RDONLY)
		if err != nil {
			return nil
		}
		var fs syscall.Stat_t
		if syscall.Fstat(fd, &fs) != nil {
			_ = syscall.Close(fd)
			return nil
		}
		m.presentFd, m.presentIno = fd, fs.Ino
	}
	b := make([]byte, 56)
	n, err := syscall.Pread(m.presentFd, b, 0)
	if err != nil {
		m.closePresent()
		return nil
	}
	b = b[:n]
	le := func(x []byte) uint32 { return uint32(x[0]) | uint32(x[1])<<8 | uint32(x[2])<<16 | uint32(x[3])<<24 }
	if len(b) < 24 || le(b[0:4]) != monPresentMagic || le(b[4:8]) != 1 {
		return nil
	}
	if len(b) == 56 {
		m.presentSize = [2]int64{int64(le(b[48:52])), int64(le(b[52:56]))}
	}
	h := hex.EncodeToString(b[8:24])
	return &h
}

func rgbaSig(dfd int) []int64 {
	var s syscall.Stat_t
	if dfd < 0 || statBeneath(dfd, monRgbaName, &s) != nil {
		return nil
	}
	return []int64{int64(s.Ino), s.Mtim.Sec*1e9 + s.Mtim.Nsec, s.Size}
}

func sameSig(a, b []int64) bool {
	if (a == nil) != (b == nil) || len(a) != len(b) {
		return false
	}
	for i := range a {
		if a[i] != b[i] {
			return false
		}
	}
	return true
}

func sameKey(a, b *string) bool {
	if a == nil || b == nil {
		return a == nil && b == nil
	}
	return *a == *b
}

// frameSized: display.rgba of SIZE bytes is one frame of the screen as it was, or as the present record says it is now (a phone
// that folds).
func (m *monitorPark) frameSized(size int64) bool {
	for _, s := range [][2]int64{m.st.FrameSize, m.presentSize} {
		w, h := s[0], s[1]
		if w >= 200 && w <= 2000 && h >= 200 && h <= 3000 && w*h*4 == size { // the sizes frostline_devices accepts
			m.st.FrameSize = s
			return true
		}
	}
	return false
}

// hashFrame reads the whole display.rgba and returns (sha256, nothing is drawn below the status bar, ok). ok is false when the
// file is missing, refused or not exactly one frame (no more than one frame and a chunk is read).
func (m *monitorPark) hashFrame(dfd int) (string, bool, bool) {
	if dfd < 0 {
		return "", false, false
	}
	fd, err := openRegularAt(dfd, monRgbaName, syscall.O_RDONLY)
	if err != nil {
		return "", false, false
	}
	defer func() { _ = syscall.Close(fd) }()
	var s syscall.Stat_t
	if syscall.Fstat(fd, &s) != nil || !m.frameSized(s.Size) {
		return "", false, false
	}
	bodyAt, all, blank := monBodyRows*m.st.FrameSize[0]*4, sha256.New(), true
	var off int64
	for {
		n, err := syscall.Read(fd, m.buf)
		if err == syscall.EINTR {
			continue
		}
		if err != nil {
			return "", false, false
		}
		if n <= 0 {
			break
		}
		chunk := m.buf[:n]
		all.Write(chunk)
		if blank && off+int64(n) > bodyAt {
			blank = len(bytes.TrimLeft(chunk[max(0, bodyAt-off):], "\x00")) == 0
		}
		off += int64(n)
		if off > s.Size {
			return "", false, false
		}
	}
	return hex.EncodeToString(all.Sum(nil)), blank, off == s.Size
}

// --- stderr --------------------------------------------------------------------------------------------------------------

// monStderrPassMax and monLineMax are monitor.py's STDERR_PASS_MAX and LINE_MAX: one pass reads at most that much of the
// guest's stderr.log, and an unended line is counted by its first bytes, so a sparse or flooded file never grows the worker.
const monStderrPassMax, monLineMax = 8 << 20, 64 << 10

func (m *monitorPark) readStderr() []byte {
	var out []byte
	for len(out) < monStderrPassMax {
		n, err := syscall.Pread(m.stderrFd, m.buf[:min(len(m.buf), monStderrPassMax-len(out))], m.st.StderrOffset+int64(len(out)))
		if err == syscall.EINTR {
			continue
		}
		if err != nil || n <= 0 {
			break
		}
		out = append(out, m.buf[:n]...)
	}
	return out
}

var (
	bsReply = []byte("bootstrap-reply ")
	bsDiag  = []byte("service=com.apple.diagnosticd ")
)

func (m *monitorPark) takeStderr(chunk []byte) {
	m.st.StderrOffset += int64(len(chunk))        // not activity: see monitor.py's last_change
	countData := append(m.countPending, chunk...) //nolint:gocritic // appendAssign: countPending is replaced by a copy below
	lines := bytes.Split(countData, []byte{'\n'})
	last := lines[len(lines)-1]
	m.countPending = append([]byte(nil), last[:min(len(last), monLineMax)]...)
	for _, line := range lines[:len(lines)-1] {
		if bytes.Contains(line, bsReply) {
			m.st.ReplyTotal++
			if bytes.Contains(line, bsDiag) {
				m.st.DiagTotal++
			}
		}
	}
	m.emit(kv{"event", "bootstrap-count"}, kv{"diagnosticd", m.st.DiagTotal}, kv{"replies", m.st.ReplyTotal},
		kv{"stderr_bytes", m.st.StderrOffset})
	data := append(append([]byte(nil), m.pending...), chunk...)
	type markerAt struct {
		offset int
		name   string
	}
	var found []markerAt
	for _, mk := range m.markers {
		if offset := bytes.Index(data, mk.text); offset >= 0 && !m.markersSeen[mk.name] {
			found = append(found, markerAt{offset, mk.name})
		}
	}
	for _, g := range m.msRx.FindAllSubmatchIndex(data, -1) {
		found = append(found, markerAt{g[0], "ms:" + string(data[g[2]:g[3]])})
	}
	sort.SliceStable(found, func(i, j int) bool { return found[i].offset < found[j].offset })
	for _, mk := range found {
		if !m.markersSeen[mk.name] {
			m.markersSeen[mk.name] = true
			m.emit(kv{"event", "marker"}, kv{"marker", mk.name})
		}
	}
	if len(data) > 4096 {
		data = data[len(data)-4096:]
	}
	m.pending = append(m.pending[:0], data...)
}

// --- the loop ------------------------------------------------------------------------------------------------------------

func (m *monitorPark) loop() (code int) {
	defer func() {
		if r := recover(); r != nil {
			logf("panic: %v; the monitor goes back to Python", r)
			code = m.back("stay", fmt.Sprintf("panic: %v", r))
		}
	}()
	if m.sigtermBack { // monitor.py's SIGTERM handler: sys.exit(0) (its atexit keeps the viewer's frame)
		var p [2]int
		if syscall.Pipe2(p[:], syscall.O_CLOEXEC|syscall.O_NONBLOCK) == nil {
			m.sigR, m.sigW = p[0], p[1]
			go func() {
				<-earlySig
				_, _ = syscall.Write(m.sigW, []byte{1})
			}()
		}
	} else { // no handler in monitor.py: SIGTERM keeps its default action (one that came already is taken now)
		signal.Reset(syscall.SIGTERM)
		select {
		case <-earlySig:
			_ = syscall.Kill(syscall.Getpid(), syscall.SIGTERM)
		default:
		}
	}
	st := &m.st
	m.busyAt = st.LastChange
	// monitor.py parked where it would wait: wait first, as it would have. A stderr write or the release file between its
	// last pass and this watch's arming is not an inotify event here, so it ends the wait at once instead.
	if wall()-st.T0 < st.Bound {
		waitS := m.waitS(monoNow())
		var s syscall.Stat_t
		if !lexists2(st.Out+"/release") && (syscall.Fstat(m.stderrFd, &s) != nil || s.Size <= st.StderrOffset) {
			if m.watch.wait(m.sigR, waitS, math.Min(waitS, monUnarmedS)) {
				return m.back("terminate", "")
			}
		}
	}
	for wall()-st.T0 < st.Bound {
		if m.sigR >= 0 && len(pollIn([]int{m.sigR}, 0)) > 0 {
			return m.back("terminate", "")
		}
		if os.Getenv("FROSTLINE_RESIDENT_TEST_PANIC") == "loop" {
			panic("test")
		}
		m.watch.drain()
		now := monoNow()
		idle := m.calm(now) > monActiveS
		scanEvery := monScanS
		if idle {
			scanEvery = monCalm(monIdleScanS, m.calm(now))
		}
		if now-st.LastScan >= scanEvery {
			st.LastScan = now
			for _, p := range m.scan() {
				st.Seen = append(st.Seen, *p)
				m.seenIdx[p.Pid] = true
				m.changed(now)
				m.emit(kv{"event", "proc"}, kv{"pid", p.Pid}, kv{"comm", p.Comm}, kv{"started_epoch", pyRound(p.Start, 3)},
					kv{"since_monitor_s", pyRound(p.Start-st.T0, 3)}, kv{"cmdline", p.Cmdline})
			}
		}
		cpuEvery := 1.0
		if wall()-*st.UIFirst > monCPUFastS {
			cpuEvery = monCalm(monCPUIdleS, m.calm(now))
		}
		if now-st.LastCPU >= cpuEvery {
			st.LastCPU = now
			for _, s := range st.Seen {
				cur := m.readStat(s.Pid)
				if cur == nil {
					continue
				}
				if prev, ok := m.cpuLast[s.Pid]; ok {
					m.emit(kv{"event", "cpu"}, kv{"pid", s.Pid}, kv{"comm", cur.Comm},
						kv{"user", pyRound(float64(cur.Utime-prev[0])/m.clk, 3)},
						kv{"sys", pyRound(float64(cur.Stime-prev[1])/m.clk, 3)}, kv{"state", cur.State})
				}
				m.cpuLast[s.Pid] = [2]int64{cur.Utime, cur.Stime}
			}
		}
		m.framePass(now, lexists2(st.Out+"/release"))
		if lexists2(st.Out + "/release") {
			st.Reason = "explicit-keepalive-release"
			return m.back("end", "")
		}
		if supervisorGone(os.Getenv("FROSTLINE_SUPERVISOR")) {
			st.Reason = "supervisor-gone"
			return m.back("end", "")
		}
		if chunk := m.readStderr(); len(chunk) > 0 {
			m.takeStderr(chunk)
		}
		deadline := monoNow() + m.waitS(now)
		if m.loopMinS > 0 { // #1178's wake floor, when monitor.py has it
			if rest := m.loopMinS - (monoNow() - now); rest > 0 {
				pollIn(nil, int(math.Ceil(rest*1000)))
			}
		}
		left := math.Max(0, deadline-monoNow())
		if m.watch.wait(m.sigR, left, math.Min(left, monUnarmedS)) {
			return m.back("terminate", "")
		}
	}
	st.Reason = "bound"
	return m.back("end", "")
}

// framePass hashes display.rgba when the present record or the file's stat changed, at a release, or at the fallback period.
func (m *monitorPark) framePass(now float64, releasing bool) {
	st := &m.st
	dfd := m.framesDir()
	if dfd >= 0 {
		defer func() { _ = syscall.Close(dfd) }()
	}
	key := m.presentKey(dfd)
	curSig := rgbaSig(dfd)
	fallback := monFullFrameS
	if key != nil {
		fallback = monCalm(monPresentFallbackS, m.calm(now))
	}
	if key == nil || !sameKey(key, st.FrameKey) || !sameSig(curSig, st.RgbaSig) || releasing ||
		now-st.LastFullFrame >= fallback {
		st.FrameKey, st.RgbaSig, st.LastFullFrame = key, curSig, now
		if digest, blank, ok := m.hashFrame(dfd); ok {
			m.frame(digest, blank, now)
		}
	}
}

// supervisorGone is monitor.py's supervisor_gone: the process that started this run ("PID INODE") was killed. A run nobody
// supervises, and a kernel that cannot tell two processes of one number apart (inode 0), are never judged.
func supervisorGone(named string) bool {
	number, inode, _ := strings.Cut(named, " ")
	pid, perr := strconv.Atoi(number)
	ino, ierr := strconv.ParseUint(inode, 10, 64)
	return perr == nil && ierr == nil && pid > 0 && ino > 0 && !taskRuns(pid, ino)
}

func lexists2(p string) bool { // Path.exists(): follows links
	var s syscall.Stat_t
	return syscall.Stat(p, &s) == nil
}

func (m *monitorPark) frame(digest string, blank bool, now float64) {
	st := &m.st
	if st.FrameLast != nil && *st.FrameLast == digest {
		return
	}
	d := digest
	st.FrameLast = &d
	m.changed(now)
	var known *string
	if blank {
		name := "blank"
		known = &name
	}
	if _, ok := st.UniqueFrames[digest]; !ok && len(st.UniqueFrames) < 200 {
		idx := len(st.UniqueFrames)
		st.UniqueFrames[digest] = monFrame{Index: idx, T: pyRound(wall()-st.T0, 3), Known: known}
		m.emit(kv{"event", "frame"}, kv{"index", idx}, kv{"sha256", digest}, kv{"known", known},
			kv{"bytes", st.FrameSize[0] * st.FrameSize[1] * 4}, kv{"after_eval", st.EvalAt != nil})
	} else {
		m.emit(kv{"event", "frame-repeat"}, kv{"sha256", digest}, kv{"known", known})
	}
	if st.FirstFrame == nil && known == nil {
		w := wall()
		st.FirstFrame = &w
		m.emit(kv{"event", "first-frame"}, kv{"sha256", digest})
	}
}

// --- frostline_watch.PathWatch, for the monitor's two targets ------------------------------------------------------------

type pwTarget struct {
	path     string
	mask     uint32
	wd       int
	dev, ino uint64
	has      bool
}

type pathWatch struct {
	fd int
	t  []*pwTarget
}

func newPathWatch() *pathWatch {
	w := &pathWatch{fd: -1}
	w.open()
	return w
}

func (w *pathWatch) open() {
	if w.fd >= 0 {
		return
	}
	if fd, _, e := syscall.RawSyscall(syscall.SYS_INOTIFY_INIT1, syscall.IN_CLOEXEC|syscall.IN_NONBLOCK, 0, 0); e == 0 {
		w.fd = int(fd)
	}
}

func (w *pathWatch) add(path string, mask uint32) {
	t := &pwTarget{path: path, mask: mask, wd: -1}
	w.t = append(w.t, t)
	w.arm1(t)
}

func devIno(path string) (uint64, uint64, bool) {
	var s syscall.Stat_t
	if syscall.Stat(path, &s) != nil {
		return 0, 0, false
	}
	return uint64(s.Dev), s.Ino, true
}

func (w *pathWatch) rm(t *pwTarget) {
	if w.fd >= 0 && t.wd >= 0 {
		_, _, _ = syscall.RawSyscall(syscall.SYS_INOTIFY_RM_WATCH, uintptr(w.fd), uintptr(t.wd), 0)
	}
	t.wd, t.has = -1, false
}

func (w *pathWatch) arm1(t *pwTarget) bool {
	if w.fd < 0 {
		w.open()
	}
	if w.fd < 0 {
		t.wd, t.has = -1, false
		return false
	}
	dev, ino, ok := devIno(t.path)
	if !ok {
		if t.wd >= 0 {
			w.rm(t)
		}
		return false
	}
	if t.wd >= 0 && t.has && t.dev == dev && t.ino == ino {
		return true
	}
	if t.wd >= 0 {
		w.rm(t)
	}
	p, err := syscall.BytePtrFromString(t.path)
	if err != nil {
		return false
	}
	wd, _, e := syscall.Syscall(syscall.SYS_INOTIFY_ADD_WATCH, uintptr(w.fd), uintptr(unsafe.Pointer(p)),
		uintptr(t.mask|syscall.IN_DELETE_SELF|syscall.IN_MOVE_SELF))
	if e != 0 {
		return false
	}
	t.wd, t.dev, t.ino, t.has = int(wd), dev, ino, true
	return true
}

func (w *pathWatch) arm() bool {
	ok := w.fd >= 0 && len(w.t) > 0
	for _, t := range w.t {
		if t.path == "" {
			continue
		}
		if !w.arm1(t) {
			ok = false
		}
	}
	return ok
}

func (w *pathWatch) drain() {
	if w.fd < 0 {
		return
	}
	buf := make([]byte, 8192)
	overflow := false
	lost := map[int]bool{}
	for {
		n, err := syscall.Read(w.fd, buf)
		if err == syscall.EAGAIN || n == 0 {
			break
		}
		if err != nil {
			_ = syscall.Close(w.fd)
			w.fd = -1
			for _, t := range w.t {
				t.wd, t.has = -1, false
			}
			w.open()
			w.arm()
			return
		}
		for off := 0; off+syscall.SizeofInotifyEvent <= n; {
			ev := (*syscall.InotifyEvent)(unsafe.Pointer(&buf[off]))
			off += syscall.SizeofInotifyEvent + int(ev.Len)
			if ev.Mask&syscall.IN_Q_OVERFLOW != 0 {
				overflow = true
			}
			if ev.Mask&(syscall.IN_IGNORED|syscall.IN_MOVE_SELF|syscall.IN_DELETE_SELF|syscall.IN_UNMOUNT) != 0 {
				lost[int(ev.Wd)] = true
			}
		}
	}
	if overflow {
		for _, t := range w.t {
			if t.wd >= 0 {
				w.rm(t)
			}
		}
		w.arm()
	} else if len(lost) > 0 {
		for _, t := range w.t {
			if t.wd >= 0 && lost[t.wd] {
				w.rm(t)
				w.arm1(t)
			}
		}
	}
}

// wait is PathWatch.wait: it returns at once when a target was just (re)armed, else polls the inotify fd (and sigR) for
// the armed or unarmed timeout. It reports whether sigR became readable.
func (w *pathWatch) wait(sigR int, armedS, unarmedS float64) bool {
	type snap struct {
		wd       int
		dev, ino uint64
		has      bool
	}
	prev := make([]snap, len(w.t))
	for i, t := range w.t {
		prev[i] = snap{t.wd, t.dev, t.ino, t.has}
	}
	armed := w.arm()
	for i, t := range w.t {
		c := snap{t.wd, t.dev, t.ino, t.has}
		if c.wd >= 0 && c != prev[i] {
			return false
		}
	}
	timeout := armedS
	if !armed {
		timeout = math.Min(armedS, unarmedS)
	}
	var fds []int
	if sigR >= 0 {
		fds = append(fds, sigR)
	}
	if w.fd >= 0 {
		fds = append(fds, w.fd)
	}
	ready := pollIn(fds, int(math.Ceil(timeout*1000)))
	sig := false
	for _, f := range ready {
		if f == w.fd {
			w.drain()
		}
		if f == sigR && sigR >= 0 {
			sig = true
		}
	}
	return sig
}
