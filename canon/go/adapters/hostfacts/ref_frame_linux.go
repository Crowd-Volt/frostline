package hostfacts

import (
	"bytes"
	"context"
	"crypto/rand"
	"encoding/binary"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"syscall"
	"time"

	"frostline/domain/model"
	"frostline/domain/observe"
	"frostline/internal/strictjson"
)

// MaxRefFrameBytes bounds one saved reference frame for every reader and writer.
const MaxRefFrameBytes = 1 << 20

var (
	// ErrRefLocation means the host session record does not name a trusted frame location.
	ErrRefLocation = errors.New("untrusted reference frame location")
	// ErrInvalidRefFrame means the saved frame is not a well-formed reference frame.
	ErrInvalidRefFrame = errors.New("invalid saved reference frame")
	// ErrRefFrameStale means the saved frame is not the active generation the caller expected.
	ErrRefFrameStale = errors.New("saved reference frame is not the expected active generation")
)

// refFrameDir pins the directory that holds the session's reference frame and
// names the file inside it. The host session record selects the location: its
// run directory, which must sit directly under the host runs directory. A
// caller's ref never supplies a path. The returned directory is owned by the
// host user and not writable by others, and so is every directory above it that
// was opened on the way.
//
// A record with no run (the legacy solo layout) is refused. Python keeps that
// frame in the agent directory (frostline-agent[/devices/D]/rows-ID.json), a
// different place from any path the host record alone can name here, and no
// ready session has one, so a Go path for it would only be a second rule.
func refFrameDir(session *ControlSession) (*os.File, string, error) {
	uid := session.Endpoint.UID
	runs := filepath.Join(session.Endpoint.Root, "runs")
	if session.Run == "" || !filepath.IsAbs(session.Run) || filepath.Clean(session.Run) != session.Run || filepath.Dir(session.Run) != runs {
		return nil, "", ErrRefLocation
	}
	state, err := os.Open(session.Endpoint.Root)
	if err != nil {
		return nil, "", fmt.Errorf("open reference state: %w", err)
	}
	defer func() { _ = state.Close() }()
	runsDir, err := openShotDirectory(state, "runs", uid)
	if err != nil {
		return nil, "", err
	}
	defer func() { _ = runsDir.Close() }()
	run, err := openShotDirectory(runsDir, filepath.Base(session.Run), uid)
	if err != nil {
		return nil, "", err
	}
	return run, "rows.json", nil
}

// LockRefInput takes the device's input lock, which serializes reference
// publication and invalidation with mutating input. The caller closes the
// returned file to release it.
func LockRefInput(ctx context.Context, session *ControlSession, device model.DeviceID) (*os.File, error) {
	uid := session.Endpoint.UID
	dir, err := openDeviceState(session.Endpoint.Root, uid, device)
	if err != nil {
		return nil, err
	}
	defer func() { _ = dir.Close() }()
	fd, err := syscall.Openat(int(dir.Fd()), "input.lock", syscall.O_RDWR|syscall.O_CREAT|syscall.O_NOFOLLOW|syscall.O_NONBLOCK|syscall.O_CLOEXEC, 0o600)
	if err != nil {
		return nil, fmt.Errorf("open reference input lock: %w", err)
	}
	if !ownedRegular(fd, uid) {
		_ = syscall.Close(fd)
		return nil, errShotDirectory
	}
	ticker := time.NewTicker(5 * time.Millisecond)
	defer ticker.Stop()
	for {
		lockErr := syscall.Flock(fd, syscall.LOCK_EX|syscall.LOCK_NB)
		if lockErr == nil {
			return os.NewFile(uintptr(fd), "input.lock"), nil
		}
		if !errors.Is(lockErr, syscall.EWOULDBLOCK) {
			_ = syscall.Close(fd)
			return nil, fmt.Errorf("lock reference input: %w", lockErr)
		}
		select {
		case <-ctx.Done():
			_ = syscall.Close(fd)
			return nil, fmt.Errorf("lock reference input: %w", ctx.Err())
		case <-ticker.C:
		}
	}
}

// openDeviceState pins the host's folder for one device under the state root (frostline-agent, or its devices/NAME): the
// place of the device's input and text locks and counters. Every folder on the way is the host user's and not writable
// by others.
func openDeviceState(root string, uid uint32, device model.DeviceID) (*os.File, error) {
	if device != "" && !deviceRE.MatchString(string(device)) {
		return nil, ErrControlPeer
	}
	state, err := os.Open(root) //nolint:gosec // the host state root from the host session record
	if err != nil {
		return nil, fmt.Errorf("open reference state: %w", err)
	}
	defer func() { _ = state.Close() }()
	agent, err := openShotDirectory(state, "frostline-agent", uid)
	if err != nil {
		return nil, err
	}
	if device == "" {
		return agent, nil
	}
	defer func() { _ = agent.Close() }()
	devices, err := openShotDirectory(agent, "devices", uid)
	if err != nil {
		return nil, err
	}
	defer func() { _ = devices.Close() }()
	return openShotDirectory(devices, string(device), uid)
}

func ownedRegular(fd int, uid uint32) bool {
	var st syscall.Stat_t
	return syscall.Fstat(fd, &st) == nil && st.Uid == uid && st.Nlink == 1 &&
		st.Mode&syscall.S_IFMT == syscall.S_IFREG && st.Mode&0o022 == 0
}

// readRefDoc returns the saved bytes. A missing file wraps os.ErrNotExist.
// A file that is not a lone regular file owned by the host user, or that
// exceeds MaxRefFrameBytes, is ErrInvalidRefFrame or errShotDirectory.
func readRefDoc(dir *os.File, name string, uid uint32) ([]byte, error) {
	if !plainName(name) {
		return nil, errShotDirectory
	}
	fd, err := syscall.Openat(int(dir.Fd()), name, syscall.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK|syscall.O_CLOEXEC, 0)
	if err != nil {
		if errors.Is(err, syscall.ENOENT) {
			return nil, fmt.Errorf("open saved reference frame: %w", os.ErrNotExist)
		}
		return nil, fmt.Errorf("open saved reference frame: %w", err)
	}
	file := os.NewFile(uintptr(fd), name)
	defer func() { _ = file.Close() }()
	if !ownedRegular(fd, uid) {
		return nil, errShotDirectory
	}
	body, err := io.ReadAll(io.LimitReader(file, MaxRefFrameBytes+1))
	if err != nil {
		return nil, fmt.Errorf("read saved reference frame: %w", err)
	}
	if len(body) > MaxRefFrameBytes {
		return nil, ErrInvalidRefFrame
	}
	return body, nil
}

func decodeRefFrame(body []byte) (observe.RefFrame, error) {
	var frame observe.RefFrame
	decoder := json.NewDecoder(bytes.NewReader(body))
	decoder.DisallowUnknownFields()
	if strictjson.Validate(body) != nil || decoder.Decode(&frame) != nil || decoder.More() ||
		len(frame.Rows) > observe.MaxRefRows || frame.Generation == 0 || frame.Generation >= 1<<53-1 {
		return observe.RefFrame{}, ErrInvalidRefFrame
	}
	return frame, nil
}

// ReadRefFrame reads the session's saved reference frame with a strict decode.
// A missing frame wraps os.ErrNotExist. It does not lock: a writer replaces
// the file atomically, so a reader sees one whole generation.
func ReadRefFrame(session *ControlSession) (observe.RefFrame, error) {
	dir, name, err := refFrameDir(session)
	if err != nil {
		return observe.RefFrame{}, err
	}
	defer func() { _ = dir.Close() }()
	body, err := readRefDoc(dir, name, session.Endpoint.UID)
	if err != nil {
		return observe.RefFrame{}, err
	}
	return decodeRefFrame(body)
}

// ExpireRefFrame invalidates the active frame before a mutating action, under
// the device input lock and keeping the generation counter. It returns the
// frame as it was, for stale-ref diagnostics. A zero generation accepts any
// generation and treats a missing or inactive frame as already expired; a
// non-zero generation requires that exact active frame (ErrRefFrameStale).
// A session with no run directory has no frame to expire (and ReadRefFrame and
// publication refuse it).
func ExpireRefFrame(ctx context.Context, session *ControlSession, device model.DeviceID, generation uint64) (observe.RefFrame, error) {
	if session.Run == "" {
		if generation != 0 {
			return observe.RefFrame{}, ErrRefLocation
		}
		return observe.RefFrame{}, nil
	}
	lock, err := LockRefInput(ctx, session, device)
	if err != nil {
		return observe.RefFrame{}, err
	}
	defer func() { _ = lock.Close() }()
	dir, name, err := refFrameDir(session)
	if err != nil {
		return observe.RefFrame{}, err
	}
	defer func() { _ = dir.Close() }()
	body, err := readRefDoc(dir, name, session.Endpoint.UID)
	if errors.Is(err, os.ErrNotExist) && generation == 0 {
		return observe.RefFrame{}, nil
	}
	if errors.Is(err, os.ErrNotExist) {
		return observe.RefFrame{}, ErrRefFrameStale
	}
	if err != nil {
		return observe.RefFrame{}, err
	}
	frame, err := decodeRefFrame(body)
	if err != nil {
		return observe.RefFrame{}, err
	}
	if generation != 0 && (!frame.Active || frame.Generation != generation) {
		return observe.RefFrame{}, ErrRefFrameStale
	}
	if !frame.Active {
		return frame, nil
	}
	doc := make(map[string]json.RawMessage)
	if decodeErr := json.Unmarshal(body, &doc); decodeErr != nil || doc == nil {
		return observe.RefFrame{}, errors.Join(ErrInvalidRefFrame, decodeErr)
	}
	doc["active"] = json.RawMessage("false")
	if writeErr := writeRefDoc(dir, name, doc); writeErr != nil {
		return observe.RefFrame{}, writeErr
	}
	return frame, nil
}

// nextRefGeneration continues the saved counter. A missing, oversized or
// unreadable frame starts a new random counter so independent sessions never
// restart at e1~s1. A frame with the wrong owner, mode or link count is refused.
func nextRefGeneration(dir *os.File, name string, uid uint32) (uint64, error) {
	if !plainName(name) {
		return 0, errShotDirectory
	}
	body, err := readRefDoc(dir, name, uid)
	switch {
	case err == nil:
		var doc struct {
			Gen uint64 `json:"gen"`
		}
		if strictjson.Validate(body) == nil && json.Unmarshal(body, &doc) == nil && doc.Gen > 0 && doc.Gen < 1<<53-1 {
			return doc.Gen + 1, nil
		}
	case errors.Is(err, os.ErrNotExist), errors.Is(err, ErrInvalidRefFrame):
	default:
		return 0, err
	}
	var random [8]byte
	if _, randErr := rand.Read(random[:]); randErr != nil {
		return 0, fmt.Errorf("initialize reference generation: %w", randErr)
	}
	return binary.BigEndian.Uint64(random[:])>>16 + 1, nil
}

// writeRefDoc replaces the frame whole: a private staging file in the same
// directory is renamed over the frame, and is removed on any failure.
func writeRefDoc(dir *os.File, name string, doc any) error {
	body, err := json.Marshal(doc)
	if err != nil {
		return fmt.Errorf("encode reference frame: %w", err)
	}
	if len(body) > MaxRefFrameBytes {
		return ErrInvalidRefFrame
	}
	fd := int(dir.Fd())
	stage := ".rows-" + rand.Text()
	staged, err := syscall.Openat(fd, stage, syscall.O_WRONLY|syscall.O_CREAT|syscall.O_EXCL|syscall.O_NOFOLLOW|syscall.O_CLOEXEC, 0o600)
	if err != nil {
		return fmt.Errorf("stage reference frame: %w", err)
	}
	defer func() { _ = syscall.Unlinkat(fd, stage) }()
	file := os.NewFile(uintptr(staged), stage)
	_, writeErr := file.Write(append(body, '\n'))
	if err = errors.Join(writeErr, file.Close()); err != nil {
		return fmt.Errorf("stage reference frame: %w", err)
	}
	if err = syscall.Renameat(fd, stage, fd, name); err != nil {
		return fmt.Errorf("publish reference frame: %w", err)
	}
	return nil
}
