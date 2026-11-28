package hostfacts

import (
	"bytes"
	"context"
	"crypto/rand"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"regexp"
	"strconv"
	"strings"
	"syscall"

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
	UID      uint32
}

// RecordCall adds one row to the run of device's session record (the solo record for an empty device), in whatever phase
// that session is: like Python's transcript, a call on a relaunching or ended session still belongs to its run. row builds
// the line, without its newline, from the session's time scale. A device with no session record, or a record with no run,
// has no row.
func (l RunCalls) RecordCall(ctx context.Context, device model.DeviceID, row func(model.TimeScale) []byte) error {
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
	return AppendRunFile(&ControlSession{Run: session.Run, Endpoint: ControlEndpoint{Root: l.State, UID: l.UID}}, transcriptRecord, line)
}

// The run records a tap keeps beside its input (Python's last-action.json and agent-calls.jsonl): both are host-owned files of
// the run folder, which refFrameDir pins under Endpoint.Root/runs the way the reference frame's folder is.

// HeldKeysRecord is the name of a run's held-key record, as Python wrote it; `report` collects it.
const HeldKeysRecord = "held-keys.json"

// ReadRunFile reads one file of the session's run folder: bounded, never through a link, and only a regular file of the service
// user. A file that is not there matches os.ErrNotExist.
func ReadRunFile(session *ControlSession, name string) ([]byte, error) {
	if !plainName(name) {
		return nil, errShotDirectory
	}
	return readRunRecord(session, name, session.Endpoint.UID)
}

// WriteRunFile replaces one file of the session's run folder whole, as Python's remember_action does: a private staging file
// (mode 0600) in the same folder is renamed over it, and is removed on any failure.
func WriteRunFile(session *ControlSession, name string, body []byte) error {
	dir, err := openRunFolder(session, name)
	if err != nil {
		return err
	}
	defer func() { _ = dir.Close() }()
	fd := int(dir.Fd())
	stage := "." + name + "-" + rand.Text()
	staged, err := syscall.Openat(fd, stage, syscall.O_WRONLY|syscall.O_CREAT|syscall.O_EXCL|syscall.O_NOFOLLOW|syscall.O_CLOEXEC, 0o600)
	if err != nil {
		return fmt.Errorf("stage run record: %w", err)
	}
	defer func() { _ = syscall.Unlinkat(fd, stage) }()
	file := os.NewFile(uintptr(staged), stage)
	_, writeErr := file.Write(body)
	if err = errors.Join(writeErr, file.Close()); err != nil {
		return fmt.Errorf("stage run record: %w", err)
	}
	if err = syscall.Renameat(fd, stage, fd, name); err != nil {
		return fmt.Errorf("publish run record: %w", err)
	}
	return nil
}

// AppendRunFile adds one line to a file of the session's run folder, as Python's transcript does. The file is created when it is
// missing (mode 0644); one that is a link, a FIFO or another user's is refused. The line is written in one call, so concurrent
// verbs cannot interleave their lines.
func AppendRunFile(session *ControlSession, name string, line []byte) error {
	dir, err := openRunFolder(session, name)
	if err != nil {
		return err
	}
	defer func() { _ = dir.Close() }()
	fd, err := syscall.Openat(int(dir.Fd()), name, syscall.O_WRONLY|syscall.O_APPEND|syscall.O_CREAT|syscall.O_NOFOLLOW|syscall.O_NONBLOCK|syscall.O_CLOEXEC, 0o644)
	if err != nil {
		return fmt.Errorf("open run transcript: %w", err)
	}
	file := os.NewFile(uintptr(fd), name)
	defer func() { _ = file.Close() }()
	var st syscall.Stat_t
	if syscall.Fstat(fd, &st) != nil || st.Mode&syscall.S_IFMT != syscall.S_IFREG || st.Uid != session.Endpoint.UID {
		return errShotDirectory
	}
	if _, err = file.Write(append(bytes.Clone(line), '\n')); err != nil {
		return fmt.Errorf("append run transcript: %w", err)
	}
	return nil
}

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
// writes, so it only names a candidate) is gone and the supervisor verified its exit, or is a zombie or dead process the kernel
// places inside this session's launch. It reads two small files and /proc, and never the accessibility tree. ok is false while the
// app runs and when the evidence is missing or unreadable: not proof that it is alive, but never a refusal.
func ReadAppExit(ctx context.Context, session *ControlSession) (exit AppExit, ok bool) {
	dir, err := OpenFrames(ctx, session.Endpoint.Root, session.Endpoint.UID, session)
	if err != nil {
		return AppExit{}, false
	}
	defer func() { _ = dir.Close() }()
	snapshot, err := dir.ReadFile(ctx, "client-pid.txt", maxClientPIDBytes)
	if err != nil {
		return AppExit{}, false
	}
	text, err := io.ReadAll(snapshot.Reader())
	if err != nil {
		return AppExit{}, false
	}
	pid, err := strconv.ParseInt(strings.TrimSpace(string(text)), 10, 64)
	if err != nil || pid <= 1 {
		return AppExit{}, false
	}
	record := recordOf(session.AppExit, pid)
	stat, err := os.ReadFile("/proc/" + strconv.FormatInt(pid, 10) + "/stat")
	switch {
	case errors.Is(err, os.ErrNotExist):
		if record.verified {
			return AppExit{PID: pid, Record: record.raw}, true
		}
		return AppExit{}, false
	case err != nil:
		return AppExit{}, false
	}
	state, _, found := statFields(stat)
	if !found || state != "Z" && state != "X" || !belowSession(session, pid) {
		return AppExit{}, false
	}
	return AppExit{PID: pid, Record: record.raw}, true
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

var launchUnitRE = regexp.MustCompile(`"unit": "([A-Za-z0-9_.@:-]+)"`)

// belowSession is Python's below_session: whether the kernel places pid inside this session's launch. An installed kit's launch
// runs in its own systemd unit, and the process's cgroup must be that unit's. Otherwise the process must be below the session's
// runner.
func belowSession(session *ControlSession, pid int64) bool {
	if launch, err := readRunRecord(session, "run/launch.stdout", session.Endpoint.UID); err == nil {
		if units := launchUnitRE.FindAllSubmatch(launch, -1); len(units) > 0 {
			unit := string(units[len(units)-1][1]) + ".service"
			groups, readErr := os.ReadFile("/proc/" + strconv.FormatInt(pid, 10) + "/cgroup")
			if readErr != nil {
				return false
			}
			for line := range strings.SplitSeq(string(groups), "\n") {
				if line[strings.LastIndex(line, "/")+1:] == unit {
					return true
				}
			}
			return false
		}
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
