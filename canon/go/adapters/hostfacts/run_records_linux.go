package hostfacts

import (
	"bytes"
	"cmp"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"strconv"
	"strings"
	"syscall"

	"golang.org/x/sys/unix"

	"frostline/domain/lifecycle"
	"frostline/domain/model"
	"frostline/internal/strictjson"
)

// transcriptRecord is the run's call record, as Python writes it (frostline_core.transcript). run list, run show, report
// and autopsy read it.
const transcriptRecord = "agent-calls.jsonl"

// RunCalls appends calls to the transcript of the run a device's session record names, under the host state folder State,
// whose files the service user UID owns. It is the storage of service/calllog.
type RunCalls struct {
	Sessions SessionBook // the session store the record is read from
	State    string
	// MaxBytes is the most the record grows to before it is rotated (AppendRunFile); 0 is CallLogMaxBytes.
	MaxBytes int64
	UID      uint32
}

// CallLogMaxBytes is the most a run's call record grows to (past it by the rows appended at the same moment at most): past it
// the file is rotated to agent-calls.jsonl.1, so a run keeps at most two of it. A `look` row with its tree is tens of KB; Python's transcript had no bound, and a session that lives for
// days (a prewarm) had kept every device-less call (12-11, lab 5: 1.7 MB of `device list` rows, growing).
const CallLogMaxBytes = 16 << 20

// RecordCall adds one row to the run of device's session record (the solo record for an empty device), in whatever phase
// that session is: like Python's transcript, a call on a relaunching or ended session still belongs to its run. row builds
// the line, without its newline, from the session's time scale. A device with no session record, or a record with no run,
// has no row. The run's folder is opened (pinned) before pin (nil: always) is asked: when it answers false the row is dropped
// (ErrRowLate), and when it answers true the row goes into that folder, whatever the store says by the time it is written.
func (l RunCalls) RecordCall(ctx context.Context, device model.DeviceID, row func(model.TimeScale) []byte, pin func() bool) error {
	data, err := sessionRecord(ctx, l.Sessions, device)
	if errors.Is(err, ErrNoControlSession) {
		return nil
	}
	if err != nil {
		return err
	}
	var session struct {
		Run       string `json:"run"`
		TimeScale struct {
			N model.TimeScale `json:"n"`
		} `json:"time_scale"`
	}
	if err = strictjson.Validate(data); err != nil {
		return fmt.Errorf("validate host session: %w", err)
	}
	if err = json.Unmarshal(data, &session); err != nil {
		return fmt.Errorf("decode host session: %w", err)
	}
	if session.Run == "" {
		return nil
	}
	line := row(session.TimeScale.N)
	if len(line) == 0 {
		return nil
	}
	dir, err := openRunFolder(&ControlSession{Run: session.Run, Endpoint: ControlEndpoint{Root: l.State, UID: l.UID}}, transcriptRecord)
	if err != nil {
		return err
	}
	defer func() { _ = dir.Close() }()
	if pin != nil && !pin() {
		return ErrRowLate
	}
	return appendRunDir(dir, transcriptRecord, line, cmp.Or(l.MaxBytes, CallLogMaxBytes), l.UID)
}

// ErrRowLate is a call-log row whose run was pinned only after its call had let its device go: it is dropped, so it cannot
// land in a run a later call made. The core's journal still has the call (its "served" line).
var ErrRowLate = errors.New("the call let its device go before its run was pinned; its row is dropped")

// errRecordLinked is a run file that has another name besides its own: it is appended to, never rotated (rotating would make
// name.1 one more name of it, and drop the generation before).
var errRecordLinked = errors.New("the run record has more than one name; not rotated")

// errStagedFile is a staged name.new that is not the regular, singly linked file of the owner the rotation just created.
var errStagedFile = errors.New("the staged run record is not the file the rotation created")

// The run record a tap keeps beside its input is the call log's (agent-calls.jsonl): both are host-owned files of the run folder,
// which refFrameDir pins under Endpoint.Root/runs the way the reference frame's folder is. What the core reads back, the
// last-action and held-key records, is in the store (ports.RunDocKind).

// AppendRunFile adds one line to a file of the session's run folder, as Python's transcript does. The file is created when it is
// missing (mode 0644); one that is a link, a FIFO or another user's is refused. The line is written in one call, so concurrent
// verbs cannot interleave their lines. A file the line would take past maxBytes (0: no bound) is rotated first (appendOrRotate).
func AppendRunFile(session *ControlSession, name string, line []byte, maxBytes int64) error {
	dir, err := openRunFolder(session, name)
	if err != nil {
		return err
	}
	defer func() { _ = dir.Close() }()
	return appendRunDir(dir, name, line, maxBytes, session.Endpoint.UID)
}

// appendRunDir is AppendRunFile in the run folder dir, already open.
func appendRunDir(dir *os.File, name string, line []byte, maxBytes int64, uid uint32) error {
	row := append(bytes.Clone(line), '\n')
	for range 3 { // another call rotated the file while this one waited for it: the name is a new file, append to that
		if done, err := appendOrRotate(int(dir.Fd()), name, row, maxBytes, uid); done || err != nil {
			return err
		}
	}
	return errors.New("append run transcript: the file was rotated under every try")
}

// appendOrRotate adds row to the run file name of the folder dirfd. When row would take the file past maxBytes, the file is rotated
// first: it becomes name.1 (replacing the one before) and a new name starts with its first line, then row. The first line is what
// `run show` reads (the run's `up`), so it is kept; a first line over runFirstLineMax is not. The name always names a file: the
// new one is staged as name.new (created, never opened when it exists), the full one is linked to name.1 and the new one renamed
// over it. The rotation takes the full file's flock without waiting: a call that finds it held, by another call's rotation or by
// any process that can open the file, appends to the full file instead (it may land in name.1), so a lock never holds a call up.
// A call that took the lock after another call's rotation finds the name moved on and reports done false: append again. A
// rotation that fails at any step undoes what it did (the record never stays linked twice) and appends row unrotated; the error
// it returns then says so.
func appendOrRotate(dirfd int, name string, row []byte, maxBytes int64, uid uint32) (done bool, err error) {
	fd, err := syscall.Openat(dirfd, name, syscall.O_RDWR|syscall.O_APPEND|syscall.O_CREAT|syscall.O_NOFOLLOW|syscall.O_NONBLOCK|syscall.O_CLOEXEC, 0o644)
	if err != nil {
		return false, fmt.Errorf("open run transcript: %w", err)
	}
	file := os.NewFile(uintptr(fd), name)
	defer func() { _ = file.Close() }()
	var st unix.Stat_t
	if unix.Fstat(fd, &st) != nil || st.Mode&unix.S_IFMT != unix.S_IFREG || st.Uid != uid {
		return false, errShotDirectory
	}
	if maxBytes > 0 && st.Size > 0 && st.Size+int64(len(row)) > maxBytes {
		switch err = unix.Flock(fd, unix.LOCK_EX|unix.LOCK_NB); {
		case err == nil:
			var now unix.Stat_t
			if unix.Fstatat(dirfd, name, &now, unix.AT_SYMLINK_NOFOLLOW) != nil || now.Ino != st.Ino || now.Dev != st.Dev {
				return false, nil
			}
			if err = rotateRunFile(dirfd, name, file, st.Size, row, uid); err == nil {
				return true, nil
			}
			err = fmt.Errorf("rotate run transcript (the row is appended unrotated): %w", err)
		case !errors.Is(err, unix.EWOULDBLOCK):
			err = fmt.Errorf("rotate run transcript (the row is appended unrotated): %w", err)
		default:
			err = nil // another holder: append to the full file, a later call rotates it
		}
	}
	if _, werr := file.Write(row); werr != nil {
		return false, errors.Join(fmt.Errorf("append run transcript: %w", werr), err)
	}
	return true, err
}

// rotateRunFile replaces the full run file name (open as full, size bytes, flock held) with a new one that holds its first line
// and row, keeping the full one as name.1. On a failure it leaves name as it was, linked once, and no name.new. A full file with
// another name is not rotated, and nothing is touched (errRecordLinked); the one second name it repairs is name.1 itself, which
// a rotation stopped between its link and its rename (the core killed) leaves.
func rotateRunFile(dirfd int, name string, full *os.File, size int64, row []byte, uid uint32) error {
	staged, kept := name+".new", name+".1"
	var st unix.Stat_t
	if err := unix.Fstat(int(full.Fd()), &st); err != nil {
		return fmt.Errorf("stat %s: %w", name, err)
	}
	if st.Nlink != 1 {
		var one unix.Stat_t
		if st.Nlink != 2 || unix.Fstatat(dirfd, kept, &one, unix.AT_SYMLINK_NOFOLLOW) != nil || one.Ino != st.Ino || one.Dev != st.Dev {
			return errRecordLinked
		}
		if err := unix.Unlinkat(dirfd, kept, 0); err != nil {
			return fmt.Errorf("drop the stopped rotation's %s: %w", kept, err)
		}
	}
	head := make([]byte, min(size, runFirstLineMax))
	n, _ := full.ReadAt(head, 0)
	first, _, found := bytes.Cut(head[:n], []byte("\n"))
	if !found {
		first = nil
	} else {
		first = append(first, '\n')
	}
	if err := unix.Unlinkat(dirfd, staged, 0); err != nil && !errors.Is(err, unix.ENOENT) { // a crash's leftover, or a planted name
		return fmt.Errorf("clear %s: %w", staged, err)
	}
	nfd, err := unix.Openat(dirfd, staged, unix.O_WRONLY|unix.O_CREAT|unix.O_EXCL|unix.O_NOFOLLOW|unix.O_NONBLOCK|unix.O_CLOEXEC, 0o644)
	if err != nil {
		return fmt.Errorf("stage %s: %w", staged, err)
	}
	fresh := os.NewFile(uintptr(nfd), staged)
	defer func() { _ = fresh.Close() }()
	switch {
	case unix.Fstat(nfd, &st) != nil || st.Mode&unix.S_IFMT != unix.S_IFREG || st.Uid != uid || st.Nlink != 1:
		err = errStagedFile
	default:
		_, err = fresh.Write(append(first, row...))
	}
	if err == nil {
		err = unix.Unlinkat(dirfd, kept, 0)
		if errors.Is(err, unix.ENOENT) {
			err = nil
		}
	}
	if err == nil {
		err = unix.Linkat(dirfd, name, dirfd, kept, 0)
		if err == nil {
			if err = unix.Renameat(dirfd, staged, dirfd, name); err != nil {
				_ = unix.Unlinkat(dirfd, kept, 0)
			}
		}
	}
	if err != nil {
		_ = unix.Unlinkat(dirfd, staged, 0)
		return fmt.Errorf("replace %s: %w", name, err)
	}
	return nil
}

// runFirstLineMax is the most of a rotated file's first line the new file keeps.
const runFirstLineMax = 256 << 10

func openRunFolder(session *ControlSession, name string) (*os.File, error) {
	if !plainName(name) {
		return nil, errShotDirectory
	}
	dir, _, err := refFrameDir(session)
	return dir, err
}

// AppExit says the app of a session that is still up has exited, with the supervisor's record of it when that is of the same
// process. Record is empty when only the process's absence is known.
type AppExit struct {
	Record string
	PID    int64
}

const maxClientPIDBytes = 32

// ReadAppExit is Python's dead_app_pid for a session that is up: the app's process (frames/client-pid.txt, which the device
// writes, so it only names a candidate) is gone and the supervisor verified its exit, or is a process the kernel places inside this
// session's launch and that runs no more (hasStopped). It reads two small files and /proc, and never the accessibility tree. ok is false while the
// app runs and when the evidence is missing or unreadable: not proof that it is alive, but never a refusal.
func ReadAppExit(ctx context.Context, session *ControlSession) (exit AppExit, ok bool) {
	exit, state := readAppExit(ctx, session)
	return exit, state == appGone
}

// appState is what the evidence says of the app on the screen.
type appState int

const (
	appUnknown appState = iota // the evidence is missing or unreadable: an empty receipt, or frames/ that a relaunch moved just now
	appRuns
	appGone
)

// readAppExit is ReadAppExit that also tells an app that runs from one nobody can name.
func readAppExit(ctx context.Context, session *ControlSession) (AppExit, appState) {
	pid, here, ok := appProcessOf(ctx, session)
	if !ok {
		return AppExit{}, appUnknown
	}
	record := recordOf(session.AppExit, pid)
	stat, err := os.ReadFile("/proc/" + strconv.FormatInt(here, 10) + "/stat")
	switch {
	case errors.Is(err, os.ErrNotExist):
		if record.verified {
			return AppExit{PID: pid, Record: record.raw}, appGone
		}
		return AppExit{}, appUnknown
	case err != nil:
		return AppExit{}, appUnknown
	}
	status, _ := os.ReadFile("/proc/" + strconv.FormatInt(here, 10) + "/status") // unread is no sign of anything
	switch _, _, found := statFields(stat); {
	case found && !hasStopped(stat, status):
		return AppExit{}, appRuns
	case !found || !belowSession(session, here):
		return AppExit{}, appUnknown
	}
	return AppExit{PID: pid, Record: record.raw}, appGone
}

// hasStopped says of a process, by its /proc stat and status, that it runs no more: a zombie, a dead one, or one whose core is being
// written. A crash stops every thread first and the core comes after it: where a program collects cores that took 100 ms (MEASURED
// 2026-12-25, a small app), and a tap that crashed the app was answered in that time as if all were well.
func hasStopped(stat, status []byte) bool {
	state, _, found := statFields(stat)
	return found && (state == "Z" || state == "X" || bytes.Contains(status, []byte("\nCoreDumping:\t1\n")))
}

// appProcessOf is the app's process: pid as the device wrote it (frames/client-pid.txt), a candidate and no proof, which is also what the
// records call it; and here, what this machine calls it, which /proc and a pidfd want. The two differ for a walled device, which numbers
// its own processes; here is 0, which no process has, when such a device has none of that number.
func appProcessOf(ctx context.Context, session *ControlSession) (pid, here int64, ok bool) {
	dir, err := OpenFrames(ctx, session.Endpoint.Root, session.Endpoint.UID, session)
	if err != nil {
		return 0, 0, false
	}
	defer func() { _ = dir.Close() }()
	snapshot, err := dir.ReadFile(ctx, "client-pid.txt", maxClientPIDBytes)
	if err != nil {
		return 0, 0, false
	}
	text, err := io.ReadAll(snapshot.Reader())
	if err != nil {
		return 0, 0, false
	}
	pid, err = strconv.ParseInt(strings.TrimSpace(string(text)), 10, 64)
	if err != nil || pid <= 1 {
		return 0, 0, false
	}
	if lifecycle.OwnLocalhost(session.Variant) {
		return pid, processOf(session, pid), true
	}
	return pid, pid, true
}

// exitRecord is the supervisor's account of an exit, kept when it names the process in question.
type exitRecord struct {
	raw      string
	verified bool
}

// recordOf is the session's app_exit when it is of process pid.
func recordOf(raw string, pid int64) exitRecord {
	var record struct {
		PID      int64 `json:"pid"`
		Verified bool  `json:"verified"`
	}
	if raw == "" || json.Unmarshal([]byte(raw), &record) != nil || record.PID != pid {
		return exitRecord{}
	}
	return exitRecord{raw: raw, verified: record.Verified}
}

// statFields splits /proc/PID/stat after the command's closing parenthesis, as Python does: the process state and the parent.
func statFields(stat []byte) (state string, parent int64, found bool) {
	end := bytes.LastIndexByte(stat, ')')
	if end < 0 {
		return "", 0, false
	}
	fields := strings.Fields(string(stat[end+1:]))
	if len(fields) < 2 {
		return "", 0, false
	}
	ppid, err := strconv.ParseInt(fields[1], 10, 64)
	if err != nil {
		return "", 0, false
	}
	return fields[0], ppid, true
}

// belowSession is Python's below_session: whether the kernel places pid inside this session's launch. An installed kit's launch
// runs in its own systemd unit (the session record's, once launch.py made its controller: ownLaunchUnit, never run/launch.stdout),
// and the process's cgroup must be that unit's. Otherwise the process must be below the session's runner.
func belowSession(session *ControlSession, pid int64) bool {
	if unit, ok := ownLaunchUnit(session); ok {
		groups, err := os.ReadFile("/proc/" + strconv.FormatInt(pid, 10) + "/cgroup")
		if err != nil {
			return false
		}
		for line := range strings.SplitSeq(string(groups), "\n") {
			if line[strings.LastIndex(line, "/")+1:] == unit {
				return true
			}
		}
		return false
	}
	root := session.RunShPID
	if root <= 0 {
		return false
	}
	for cur, hops := pid, 0; hops < 32; hops++ {
		stat, err := os.ReadFile("/proc/" + strconv.FormatInt(cur, 10) + "/stat")
		if err != nil {
			return false
		}
		_, parent, found := statFields(stat)
		if !found {
			return false
		}
		if parent == root {
			return true
		}
		if parent <= 1 {
			return false
		}
		cur = parent
	}
	return false
}
