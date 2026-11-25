package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"syscall"

	"golang.org/x/sys/unix"

	"frostline/api/wire"
	"frostline/internal/statelayout"
	"frostline/internal/strictjson"
)

var errRecordSession = errors.New("recording source session changed or is unavailable")
var recordDeviceName = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$`)

type recordScope struct {
	SessionID  string `json:"session_id"`
	BootID     string `json:"boot_id"`
	Generation uint64 `json:"gen"`
}

type recordSession struct {
	ID    string `json:"id"`
	State string `json:"state"`
	Boot  string `json:"boot_id"`
}

func recordBootID() (string, error) {
	contents, err := os.ReadFile("/proc/sys/kernel/random/boot_id")
	if err != nil {
		return "", fmt.Errorf("read host boot: %w", err)
	}
	id := strings.TrimSpace(string(contents))
	if len(id) != 36 {
		return "", errRecordSession
	}
	return id, nil
}

func recordDeviceSession(ctx context.Context, state string, device wire.DeviceID) (recordSession, error) {
	if err := ctx.Err(); err != nil {
		return recordSession{}, fmt.Errorf("read recording session: %w", err)
	}
	if !recordDeviceName.MatchString(string(device)) {
		return recordSession{}, errRecordSession
	}
	root, err := unix.Open(state, unix.O_PATH|unix.O_DIRECTORY|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0)
	if err != nil {
		return recordSession{}, fmt.Errorf("pin recording state: %w", err)
	}
	defer func() { _ = unix.Close(root) }()
	name := filepath.Join(statelayout.AgentRoot(""), "devices", string(device), "session.json")
	if device == "solo" {
		name = filepath.Join(statelayout.AgentRoot(""), "session.json")
	}
	how := unix.OpenHow{
		Flags:   unix.O_RDONLY | unix.O_NONBLOCK | unix.O_CLOEXEC,
		Resolve: unix.RESOLVE_BENEATH | unix.RESOLVE_NO_SYMLINKS | unix.RESOLVE_NO_MAGICLINKS,
	}
	fd, err := unix.Openat2(root, name, &how)
	if err != nil {
		return recordSession{}, fmt.Errorf("%w: %w", errRecordSession, err)
	}
	file := os.NewFile(uintptr(fd), "recording-source-session") //nolint:gosec // descriptor from successful openat2
	if file == nil {
		_ = unix.Close(fd)
		return recordSession{}, errRecordSession
	}
	defer func() { _ = file.Close() }()
	info, err := file.Stat()
	if err != nil || !info.Mode().IsRegular() || info.Mode().Perm()&0o022 != 0 {
		return recordSession{}, errRecordSession
	}
	st, ok := info.Sys().(*syscall.Stat_t)
	if !ok || int(st.Uid) != os.Geteuid() || st.Nlink != 1 {
		return recordSession{}, errRecordSession
	}
	const limit = 1 << 20
	body, err := io.ReadAll(io.LimitReader(file, limit+1))
	if err != nil || len(body) > limit {
		return recordSession{}, errRecordSession
	}
	var session recordSession
	if strictjson.Validate(body) != nil || json.Unmarshal(body, &session) != nil || session.ID == "" || len(session.ID) > 256 || session.State == "" {
		return recordSession{}, errRecordSession
	}
	return session, nil
}

func readRecordScope(ctx context.Context, state string, device wire.DeviceID, generation uint64, starting bool) (recordScope, error) {
	boot, err := recordBootID()
	if err != nil {
		return recordScope{}, err
	}
	s, err := recordDeviceSession(ctx, state, device)
	if err != nil {
		return recordScope{}, err
	}
	if s.Boot != boot || (starting && s.State != "ready") {
		return recordScope{}, errRecordSession
	}
	return recordScope{SessionID: s.ID, BootID: boot, Generation: generation}, nil
}
