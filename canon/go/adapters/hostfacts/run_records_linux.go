package hostfacts

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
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
