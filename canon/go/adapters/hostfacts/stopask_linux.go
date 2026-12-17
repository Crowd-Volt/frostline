package hostfacts

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"math"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"time"
	"unicode/utf8"

	"frostline/adapters/guest"
	"frostline/adapters/pyruntime"
	"frostline/domain/model"
	"frostline/domain/redact"
	"frostline/internal/lockwait"
	"frostline/internal/statelayout"
	"frostline/ports"

	"golang.org/x/sys/unix"
)

// The stop's request and refusal (frostline_commands.lifecycle.down_step "ask" and "refuse", frostline_core.stop_requester,
// note_stop, stop_execs, app_pid and the deleted _keep_audio), done in the core. The files are the ones the supervisor, the runner
// and the run's readers share with it, in the formats they read: the device's stop-<sid> marker, the run's stop-requests.jsonl, the
// launch's control/<run>/teardown and the run's audio/ copy.

const (
	// stopRequestsMax caps the run's stop-requests.jsonl (STOP_REQUESTS_MAX_BYTES, REVIEW-1286 F7): a retry loop of refused stops
	// cannot fill the state filesystem.
	stopRequestsMax = 256 << 10
	stopRequests    = "stop-requests.jsonl"
	// execGrace is how long an exec's holder has after SIGTERM before SIGKILL, and execKillWait how long its slot then has to
	// be let go (stop_execs).
	execGrace    = 3 * time.Second
	execKillWait = 5 * time.Second
	// audioMax bounds the read of a session's audio: the most a WAV file can hold.
	audioMax = 1 << 32
	// audioSlack is how much longer than its session a capture may be: the device starts it before the session's record.
	audioSlack = 60.0
)

// sessionIDRE is a session id that is a plain file name (lifecycle._stopped_record's rule).
var sessionIDRE = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$`)

// Refuse implements ports.Stopper (down_step "refuse"): a stop meant for another session is noted in the run folder of the
// session the device runs, and nothing else changes.
func (s *Stopper) Refuse(ctx context.Context, as ports.RunAs, w ports.StopSpec, message string) error {
	doc, _, err := s.record(ctx, as.Device)
	if err != nil || doc == nil {
		return err
	}
	by := s.requester(w)
	s.noteStop(doc, append(by, kv{k: "action", v: "refused"}, kv{k: "session", v: doc["id"]}, kv{k: "message", v: message}))
	return nil
}

// Ask implements ports.Stopper (down_step "ask"): the session's execs end, its audio is kept, its standby is told to tear down,
// and the stop file its supervisor waits for is written and noted. A device that no longer runs session sid is answered as
// changed, and nothing is done.
func (s *Stopper) Ask(ctx context.Context, as ports.RunAs, w ports.StopSpec, sid string) (ports.StopAsk, error) {
	doc, raw, err := s.record(ctx, as.Device)
	if err != nil {
		return ports.StopAsk{}, err
	}
	if id, _ := doc["id"].(string); doc == nil || id != sid {
		return ports.StopAsk{Changed: true, Current: id}, nil
	}
	if !sessionIDRE.MatchString(sid) || strings.Contains(sid, "..") {
		return ports.StopAsk{}, fmt.Errorf("the session id %q is not a plain name", sid)
	}
	by := s.requester(w) // before the execs' wait, as Python's step named it on entry
	session := s.session(raw)
	execs := s.stopExecs(ctx, as.Device, sid)
	alive := s.appAlive(ctx, &session.ControlSession)
	audio := s.keepAudio(ctx, &session)
	if truthy(doc["standby"]) && !session.Launch.IsZero() {
		body := []byte(`{"t": ` + pyFloat(epochS(s.now())) + `}`)
		_ = pyruntime.PublishControl(ctx, session.Control(s.uid()), "teardown", body) // run.sh also publishes it when the supervisor stops it
	}
	// A call cancelled while the execs and the audio were waited on (the caller hung up, a cancel frame) asks no stop: Python's
	// step was interrupted before its last write, and a stop asked now would lose the audio it did not copy.
	if err := ctx.Err(); err != nil {
		return ports.StopAsk{}, fmt.Errorf("the stop was cancelled before it was asked: %w", err)
	}
	stopFile := filepath.Join(stopDir(s.State, as.Device, doc), "stop-"+sid)
	again := s.stopBegan(ctx, as.Device, sid, stopFile) // after the app was looked for
	if err := writeStopFile(stopFile, by.encode(", ", ": ")); err != nil {
		return ports.StopAsk{}, err
	}
	s.noteStop(doc, append(slices.Clone(by), kv{k: "action", v: "stop"}, kv{k: "session", v: sid}))
	out := ports.StopAsk{By: by.encode(",", ":"), AliveAtDown: alive, Again: again, ExecsStopped: execs.encode(), Audio: json.RawMessage("null")}
	if audio != nil {
		out.Audio = audio.encode(",", ":")
	}
	return out, nil
}

// stopSession is what the stop reads of the session record: its run, frames, runner and launch, and how long it has run.
type stopSession struct {
	ControlSession
	// Seconds is the time since the session's up (12 hours when the record has none).
	Seconds float64
}

// session is the stop's view of the session record raw.
func (s *Stopper) session(raw []byte) stopSession {
	var rec struct {
		Frames   model.GuestPath `json:"frames"`
		Run      string          `json:"run"`
		Unit     string          `json:"unit"` // the launch's own unit: belowSession finds the app in it (it runs in no child of run.sh)
		Launch   LaunchName      `json:"app_run"`
		RunShPID json.RawMessage `json:"runsh_pid"`
		Up       json.RawMessage `json:"t_up"`
	}
	_ = json.Unmarshal(raw, &rec) // a field of another type is none
	var runSh int64
	if json.Unmarshal(rec.RunShPID, &runSh) != nil {
		runSh = 0
	}
	seconds := 12 * 3600.0
	var up float64
	if json.Unmarshal(rec.Up, &up) == nil && up > 0 {
		seconds = max(0, epochS(s.now())-up)
	}
	return stopSession{Seconds: seconds, ControlSession: ControlSession{Frames: rec.Frames, Run: rec.Run, Launch: rec.Launch,
		RunShPID: runSh, Unit: rec.Unit, Endpoint: ControlEndpoint{Root: s.State, UID: s.uid()}}}
}

// stopBegan says session sid's end has begun before this stop: an earlier stop's file is there or, once its supervisor has removed
// that, the record is no longer a running session's. The supervisor writes the record before it removes the file.
func (s *Stopper) stopBegan(ctx context.Context, device, sid, stopFile string) bool {
	if _, err := os.Lstat(stopFile); err == nil {
		return true
	}
	doc, _, err := s.record(ctx, device)
	if err != nil {
		return false
	}
	return doc["id"] != sid || slices.Contains([]any{"stopping", "ended", "failed"}, doc["state"])
}

// writeStopFile writes the device's stop marker for the session (the supervisor ends at it), never through a link.
func writeStopFile(path string, by []byte) error {
	f, err := os.OpenFile(path, os.O_WRONLY|os.O_CREATE|os.O_TRUNC|syscall.O_NOFOLLOW, 0o644) //nolint:gosec // the device's own state folder; read by the supervisor
	if err != nil {
		return fmt.Errorf("write the stop file: %w", err)
	}
	_, werr := f.Write(append(by, '\n'))
	if cerr := f.Close(); werr != nil || cerr != nil {
		return fmt.Errorf("write the stop file: %w", errors.Join(werr, cerr))
	}
	return nil
}

// uid is the host user, the account the core runs as: the owner of the run folders, frames and control folders a stop writes in.
func (s *Stopper) uid() uint32 { return uint32(os.Getuid()) } //nolint:gosec // a uid

// requester is who asks for the stop (stop_requester, REVIEW-1286 F4: no command lines, which carry tokens and signed URLs): the
// calling process and its account as the kernel named them when it connected (SO_PEERCRED), the verb, why in the caller's words
// and which session the stop addressed. Its command name and its parent's are read from /proc now, and only while that process
// still runs as the caller's account, real or effective (a caller that went away may have left its pid to another account):
// else "frostline" and
// null. A stop with no calling process names the core.
func (s *Stopper) requester(w ports.StopSpec) obj {
	pid, uid := int(w.Caller.PID), w.Caller.UID
	if pid <= 0 {
		pid, uid = os.Getpid(), s.uid()
	}
	command, parent := any("frostline"), any(nil)
	if ppid, owners, ok := procParentUID(pid); ok && (owners[0] == uid || owners[1] == uid) {
		if name := procComm(pid); name != nil {
			command = name
		}
		if ppid > 0 {
			parent = procComm(ppid)
		}
	}
	t := math.Round(epochS(s.now())*1000) / 1000
	return obj{{k: "t", v: json.RawMessage(pyFloat(t))}, {k: "why", v: whyText(w.Why)}, {k: "pid", v: pid}, {k: "uid", v: uid},
		{k: "command", v: command}, {k: "verb", v: "down"}, {k: "parent", v: parent}, {k: "addressed", v: addressed(w)}}
}

// addressed is the session the stop names (lifecycle._addressed): by id, by its start, as the unclaimed standby, or the device.
func addressed(w ports.StopSpec) obj {
	var out obj
	if w.Session != "" {
		out = append(out, kv{k: "session", v: w.Session})
	}
	if w.StartedBefore != nil {
		out = append(out, kv{k: "started_before", v: *w.StartedBefore})
	}
	if w.Unclaimed {
		out = append(out, kv{k: "unclaimed", v: true})
	}
	if out == nil {
		out = obj{{k: "device", v: "default"}}
	}
	return out
}

// whyText is --why in a stop record (_why_text): one capped line, secret shapes scrubbed; nil when empty.
func whyText(why string) any {
	text := truncRunes(strings.Join(strings.Fields(why), " "), 160)
	text = truncRunes(string(redact.Scrub([]byte(text), nil, true)), 160)
	if text == "" {
		return nil
	}
	return text
}

func truncRunes(s string, n int) string {
	if utf8.RuneCountInString(s) <= n {
		return s
	}
	return string([]rune(s)[:n])
}

var commRE = regexp.MustCompile(`[^\p{L}\p{N}_.+-]`)

// procComm is a process's command name with anything but word characters and .+- shown as ? (_proc_comm); nil when unknown.
func procComm(pid int) any {
	b, err := os.ReadFile("/proc/" + strconv.Itoa(pid) + "/comm")
	if err != nil {
		return nil
	}
	name := truncRunes(commRE.ReplaceAllString(strings.TrimSpace(string(b)), "?"), 16)
	if name == "" {
		return nil
	}
	return name
}

// procParentUID is a process's parent and its real and effective uids (/proc/PID/status, _proc_ppid_uid).
func procParentUID(pid int) (ppid int, uids [2]uint32, ok bool) {
	b, err := os.ReadFile("/proc/" + strconv.Itoa(pid) + "/status")
	if err != nil {
		return 0, uids, false
	}
	var seen int
	for line := range strings.SplitSeq(string(b), "\n") {
		key, value, _ := strings.Cut(line, ":")
		fields := strings.Fields(value)
		if len(fields) == 0 {
			continue
		}
		switch key {
		case "PPid":
			ppid, err = strconv.Atoi(fields[0])
		case "Uid":
			for k := 0; k < 2 && k < len(fields) && err == nil; k++ {
				var u uint64
				u, err = strconv.ParseUint(fields[k], 10, 32)
				uids[k] = uint32(u)
			}
		default:
			continue
		}
		if err != nil {
			return 0, uids, false
		}
		seen++
	}
	return ppid, uids, seen == 2
}

func parentPID(pid int) int {
	stat, err := os.ReadFile("/proc/" + strconv.Itoa(pid) + "/stat")
	if err != nil {
		return 0
	}
	_, ppid, found := statFields(stat)
	if !found {
		return 0
	}
	return int(ppid)
}

// openRunUnder pins the run folder run, which must be a direct child of the runs folder (STATE/runs, or the lab's own, under its
// tree). The runs folder is the host's configured path, opened without following a link at its last name; it and the run folder are
// the host user's and not writable by others, as refFrameDir demands of STATE/runs. That keeps other accounts out, not the guest:
// the guest runs as the same uid and only its sandbox keeps it from the tree, so the note is advisory and may be forged or full.
func openRunUnder(runs, run string, uid uint32) (*os.File, error) {
	runs = filepath.Clean(runs)
	if run == "" || !filepath.IsAbs(run) || filepath.Clean(run) != run || filepath.Dir(run) != filepath.Clean(runs) {
		return nil, ErrRefLocation
	}
	parent, err := os.Open(filepath.Dir(runs)) //nolint:gosec // the host's configured runs folder
	if err != nil {
		return nil, fmt.Errorf("open the runs folder's parent: %w", err)
	}
	defer func() { _ = parent.Close() }()
	runsDir, err := openShotDirectory(parent, filepath.Base(runs), uid)
	if err != nil {
		return nil, err
	}
	defer func() { _ = runsDir.Close() }()
	return openShotDirectory(runsDir, filepath.Base(run), uid)
}

// noteStop appends one stop request to the session's run folder (note_stop): advisory, never failing the stop. The file is 0600,
// never a link (symbolic or hard) or anything but a regular file, and is capped at stopRequestsMax.
func (s *Stopper) noteStop(doc map[string]any, entry obj) {
	run, _ := doc["run"].(string)
	if run == "" {
		return
	}
	dir, err := openRunUnder(s.runs(), run, s.uid())
	if err != nil {
		return
	}
	defer func() { _ = dir.Close() }()
	line := append(entry.encode(",", ":"), '\n')
	fd, err := syscall.Openat(int(dir.Fd()), stopRequests, syscall.O_WRONLY|syscall.O_CREAT|syscall.O_APPEND|syscall.O_NOFOLLOW|syscall.O_NONBLOCK|syscall.O_CLOEXEC, 0o600)
	if err != nil {
		return
	}
	file := os.NewFile(uintptr(fd), stopRequests)
	defer func() { _ = file.Close() }()
	var st syscall.Stat_t
	if syscall.Fstat(fd, &st) != nil || st.Mode&syscall.S_IFMT != syscall.S_IFREG || st.Nlink != 1 || st.Size+int64(len(line)) > stopRequestsMax {
		return
	}
	_, _ = file.Write(line)
}

// rows is a list of objects, as the answer carries the execs a stop ended.
type rows []obj

func (r rows) encode() json.RawMessage {
	var buf bytes.Buffer
	buf.WriteByte('[')
	for i, o := range r {
		if i > 0 {
			buf.WriteByte(',')
		}
		buf.Write(o.encode(",", ":"))
	}
	buf.WriteByte(']')
	return buf.Bytes()
}

// stopExecs ends every `frostline exec` that holds one of the device's slots for session sid (stop_execs, lab 4 t86, REVIEW-1286
// F6). The holder is the process its slot's record names, trusted only while its start time matches; it and its descendants get
// SIGTERM, then SIGKILL, exact processes only. A slot recorded for another session is left alone, and so is one
// with no session while the device runs another.
func (s *Stopper) stopExecs(ctx context.Context, device, sid string) rows {
	dir := filepath.Join(statelayout.DeviceRoot(s.State, device), "exec-slots")
	entries, err := os.ReadDir(dir)
	if err != nil {
		return rows{}
	}
	out := rows{}
	for _, e := range entries {
		slot, isLock := strings.CutSuffix(e.Name(), ".lock")
		lock := filepath.Join(dir, e.Name())
		if !isLock || !slotHeld(lock) {
			continue
		}
		row := obj{{k: "slot", v: slot}}
		rec := readJSON(filepath.Join(dir, slot+".json"))
		pid, start, ok := slotHolder(rec)
		if !ok {
			out = append(out, append(row, kv{k: "error", v: "holder-unknown"}))
			continue
		}
		row = append(row, kv{k: "pid", v: pid}, kv{k: "program", v: rec["program"]})
		if other := rec["session"]; !s.slotIsSessions(ctx, device, other, sid) {
			out = append(out, append(row, kv{k: "left_alone", v: true}, kv{k: "session", v: other}))
			continue
		}
		victims, ok := pinVictims(pid, start, descendants(pid))
		if !ok {
			out = append(out, append(row, kv{k: "error", v: "holder-changed"}))
			continue
		}
		s.endHolder(ctx, lock, victims)
		killed := make([]int, len(victims))
		for i, v := range victims {
			killed[i] = v.pid
			_ = unix.Close(v.fd)
		}
		out = append(out, append(row, kv{k: "killed", v: killed}, kv{k: "released", v: !slotHeld(lock)}))
	}
	return out
}

// slotIsSessions says an exec slot belongs to the session sid: its record names sid, or it names none (a slot from before the
// tagging) and the device runs sid now. The device's record is read again for each such slot, as Python's did: an untagged slot is
// never ended once the device runs another session, however long the stop has waited on the slots before it. A record that
// cannot be read is not the session's.
func (s *Stopper) slotIsSessions(ctx context.Context, device string, tag any, sid string) bool {
	if truthy(tag) {
		return tag == sid
	}
	doc, _, err := s.record(ctx, device)
	if err != nil || doc == nil {
		return false
	}
	id, _ := doc["id"].(string)
	return id == sid
}

// victim is a process a stop ends, pinned by a pidfd: a signal through it never reaches a later process that reuses the pid.
type victim struct {
	pid, fd int
}

// pinVictims pins the slot's holder, while it is still the process its slot named (its start time), and the descendants listed
// for it, each while its parent is still one of them (a listed pid may have been reused since). ok is false when the holder is
// not the one the slot named.
func pinVictims(pid int, start *int64, listed []int) ([]victim, bool) {
	if start == nil {
		return nil, false
	}
	fd, err := unix.PidfdOpen(pid, 0)
	if err != nil {
		return nil, false
	}
	if startTicks(pid) != *start { // checked after the pin: the pidfd is of the process that has this start
		_ = unix.Close(fd)
		return nil, false
	}
	out := []victim{{pid: pid, fd: fd}}
	pinned := map[int]bool{pid: true}
	for _, d := range listed {
		if pinned[d] {
			continue
		}
		dfd, err := unix.PidfdOpen(d, 0)
		if err != nil {
			continue
		}
		if !pinned[parentPID(d)] { // reused since it was listed: not one of the holder's
			_ = unix.Close(dfd)
			continue
		}
		pinned[d] = true
		out = append(out, victim{pid: d, fd: dfd})
	}
	return out, true
}

// endHolder signals the holder and its descendants through their pidfds, SIGTERM and then SIGKILL, until the slot is let go.
func (s *Stopper) endHolder(ctx context.Context, lock string, victims []victim) {
	grace, kill := s.execGrace, s.execKillWait
	if grace <= 0 {
		grace = execGrace
	}
	if kill <= 0 {
		kill = execKillWait
	}
	for _, step := range []struct {
		sig  unix.Signal
		wait time.Duration
	}{{unix.SIGTERM, grace}, {unix.SIGKILL, kill}} {
		for _, v := range victims {
			_ = unix.PidfdSendSignal(v.fd, step.sig, nil, 0)
		}
		if slotFreed(ctx, lock, step.wait) {
			return
		}
	}
}

// slotFreed waits up to within for the slot's holder to let it go: woken by the kernel when it does, never polled.
func slotFreed(ctx context.Context, lock string, within time.Duration) bool {
	f, err := os.Open(lock) //nolint:gosec // host: the device's own exec slot
	if err != nil {
		return true
	}
	defer func() { _ = f.Close() }() // the shared lock it won ends with it
	return lockwait.Within(ctx, f, syscall.LOCK_SH, within) == nil
}

// slotHolder is the process an exec slot's record names and its start time (nil when the record has none).
func slotHolder(rec map[string]any) (pid int, start *int64, ok bool) {
	if rec == nil {
		return 0, nil, false
	}
	n, isNum := rec["pid"].(json.Number)
	if !isNum {
		return 0, nil, false
	}
	p, err := n.Int64()
	if err != nil || p <= 0 || p > math.MaxInt32 {
		return 0, nil, false
	}
	if v, isNum := rec["start"].(json.Number); isNum {
		if t, err := v.Int64(); err == nil {
			start = &t
		} else {
			bad := int64(-1) // a start that is not a whole number matches no process
			start = &bad
		}
	} else if rec["start"] != nil {
		bad := int64(-1)
		start = &bad
	}
	return int(p), start, true
}

// slotHeld says an exec holds the slot: its lock cannot be shared now.
func slotHeld(lock string) bool {
	fd, err := syscall.Open(lock, syscall.O_RDONLY|syscall.O_CLOEXEC, 0)
	if err != nil {
		return false
	}
	defer func() { _ = syscall.Close(fd) }()
	if syscall.Flock(fd, syscall.LOCK_SH|syscall.LOCK_NB) != nil {
		return true
	}
	_ = syscall.Flock(fd, syscall.LOCK_UN)
	return false
}

// startTicks is a process's start time in clock ticks since boot (/proc/PID/stat field 22), -2 when unknown.
func startTicks(pid int) int64 {
	stat, err := os.ReadFile("/proc/" + strconv.Itoa(pid) + "/stat")
	if err != nil {
		return -2
	}
	end := bytes.LastIndexByte(stat, ')')
	if end < 0 {
		return -2
	}
	fields := strings.Fields(string(stat[end+1:]))
	if len(fields) < 20 {
		return -2
	}
	t, err := strconv.ParseInt(fields[19], 10, 64)
	if err != nil {
		return -2
	}
	return t
}

// descendants is root and every process below it (_descendants), from the parents /proc names.
func descendants(root int) []int {
	kids := map[int][]int{}
	entries, _ := os.ReadDir("/proc")
	for _, e := range entries {
		p, err := strconv.Atoi(e.Name())
		if err != nil {
			continue
		}
		if ppid := parentPID(p); ppid > 0 {
			kids[ppid] = append(kids[ppid], p)
		}
	}
	var out []int
	todo := []int{root}
	for len(todo) > 0 {
		x := todo[len(todo)-1]
		todo = todo[:len(todo)-1]
		if slices.Contains(out, x) {
			continue
		}
		out = append(out, x)
		todo = append(todo, kids[x]...)
	}
	return out
}

// appAlive says the session's app runs (app_pid): the process frames/client-pid.txt names (the device writes it, so it only
// names a candidate) is there and the kernel places it inside this session's launch.
func (s *Stopper) appAlive(ctx context.Context, session *ControlSession) bool {
	if session.Frames.IsZero() {
		return false
	}
	dir, err := OpenFrames(ctx, s.State, s.uid(), session)
	if err != nil {
		return false
	}
	defer func() { _ = dir.Close() }()
	snapshot, err := dir.ReadFile(ctx, "client-pid.txt", maxClientPIDBytes)
	if err != nil {
		return false
	}
	text, err := io.ReadAll(snapshot.Reader())
	if err != nil {
		return false
	}
	pid, err := strconv.ParseInt(strings.TrimSpace(string(text)), 10, 64)
	if err != nil || pid <= 0 {
		return false
	}
	if _, err := os.Stat("/proc/" + strconv.FormatInt(pid, 10)); err != nil {
		return false
	}
	return belowSession(session, pid)
}

// keepAudio copies the device's audio capture (frames/audio, removed with the device's frames at teardown) to RUN/audio before the
// stop (the deleted frostline_core._keep_audio, lab 2 C109; testdata/stop_audio_golden.json): device.wav with its header rewritten
// for the bytes on disk, and device.json. nil when the device captured none; a failure is reported in the answer and never fails
// the stop.
func (s *Stopper) keepAudio(ctx context.Context, session *stopSession) obj {
	if session.Frames.IsZero() || session.Run == "" {
		return nil
	}
	frames, err := OpenFrames(ctx, s.State, s.uid(), &session.ControlSession)
	if err != nil {
		return nil
	}
	defer func() { _ = frames.Close() }()
	budget := &guest.Budget{Bytes: audioMax + 64<<10, Depth: 1, Logs: 1, Files: 1}
	src, err := frames.Sub(ctx, budget, "audio")
	if err != nil {
		return nil
	}
	defer func() { _ = src.Close() }()
	wav, err := src.OpenLog(ctx, budget, "device.wav")
	if err != nil {
		return nil // no capture: a regular file of the device's own, or nothing
	}
	defer func() { _ = wav.Close() }()
	meta := audioMeta(ctx, src)
	dst, err := s.audioDir(&session.ControlSession)
	if err != nil {
		return audioFailure(err)
	}
	defer func() { _ = dst.Close() }()
	size, err := pyruntime.KeepAudio(dst, wav, wav.Size(), meta, session.Seconds+audioSlack)
	if err != nil {
		return audioFailure(err)
	}
	return obj{{k: "dir", v: filepath.Join(session.Run, "audio")}, {k: "bytes", v: size}}
}

func audioFailure(err error) obj {
	return obj{{k: "error", v: truncRunes(err.Error(), 200)}}
}

// audioMeta is the capture's device.json as written, nil when it has none that reads.
func audioMeta(ctx context.Context, src *guest.Directory) []byte {
	snapshot, err := src.ReadFile(ctx, "device.json", 64<<10)
	if err != nil {
		return nil
	}
	b, err := io.ReadAll(snapshot.Reader())
	if err != nil {
		return nil
	}
	return b
}

// audioDir is the run's audio folder, made when missing: a folder of the host user's, never through a link. The run folder is
// pinned the way the stop note's is, under the configured runs folder (STATE/runs, or the lab's own).
func (s *Stopper) audioDir(session *ControlSession) (*os.File, error) {
	run, err := openRunUnder(s.runs(), session.Run, s.uid())
	if err != nil {
		return nil, err
	}
	defer func() { _ = run.Close() }()
	if err := syscall.Mkdirat(int(run.Fd()), "audio", 0o777); err != nil && !errors.Is(err, syscall.EEXIST) {
		return nil, fmt.Errorf("make the run's audio folder: %w", err)
	}
	return openShotDirectory(run, "audio", s.uid())
}

// kv is one key of an object written in the order Python's dict keeps.
type kv struct {
	v any
	k string
}

// obj is a JSON object whose keys keep their order, encoded as Python's json.dumps writes it (ASCII only, no HTML escaping).
type obj []kv

func (o obj) encode(comma, colon string) []byte {
	var buf bytes.Buffer
	buf.WriteByte('{')
	for i, f := range o {
		if i > 0 {
			buf.WriteString(comma)
		}
		buf.Write(plainJSON(f.k))
		buf.WriteString(colon)
		switch v := f.v.(type) {
		case obj:
			buf.Write(v.encode(comma, colon))
		default:
			buf.Write(plainJSON(v))
		}
	}
	buf.WriteByte('}')
	return asciiOnly(buf.Bytes())
}

func plainJSON(v any) []byte {
	var buf bytes.Buffer
	enc := json.NewEncoder(&buf)
	enc.SetEscapeHTML(false)
	if enc.Encode(v) != nil {
		return []byte("null")
	}
	return bytes.TrimSuffix(buf.Bytes(), []byte("\n"))
}

// stopDir is the folder the session's supervisor watches for its stop file: the device's own folder, or, for a session a swap
// moved to this device (bet2 prepared devices), the folder of the device it started on, which its record names (`stop_dir`).
// Only a device folder of this state is taken from the record.
func stopDir(state, device string, doc map[string]any) string {
	own := statelayout.DeviceRoot(state, device)
	dir, _ := doc["stop_dir"].(string)
	if dir == "" || dir == own {
		return own
	}
	if name := filepath.Base(dir); deviceRE.MatchString(name) && dir == statelayout.DeviceRoot(state, name) {
		return dir
	}
	return own
}
