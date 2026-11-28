package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"regexp"
	"strings"

	"frostline/adapters/hostfacts"
	"frostline/api/wire"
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

func recordDeviceSession(ctx context.Context, sessions hostfacts.SessionBook, device wire.DeviceID) (recordSession, error) {
	if err := ctx.Err(); err != nil {
		return recordSession{}, fmt.Errorf("read recording session: %w", err)
	}
	if !recordDeviceName.MatchString(string(device)) || sessions == nil {
		return recordSession{}, errRecordSession
	}
	key := string(device)
	if device == "solo" {
		key = hostfacts.SoloSessionKey
	}
	body, found, err := sessions.SessionDoc(ctx, key)
	if err != nil {
		return recordSession{}, fmt.Errorf("%w: %w", errRecordSession, err)
	}
	if !found {
		return recordSession{}, fmt.Errorf("%w: %w", errRecordSession, os.ErrNotExist)
	}
	var session recordSession
	if len(body) > 1<<20 || strictjson.Validate(body) != nil || json.Unmarshal(body, &session) != nil || session.ID == "" || len(session.ID) > 256 || session.State == "" {
		return recordSession{}, errRecordSession
	}
	return session, nil
}

func readRecordScope(ctx context.Context, sessions hostfacts.SessionBook, device wire.DeviceID, generation uint64, starting bool) (recordScope, error) {
	boot, err := recordBootID()
	if err != nil {
		return recordScope{}, err
	}
	s, err := recordDeviceSession(ctx, sessions, device)
	if err != nil {
		return recordScope{}, err
	}
	if s.Boot != boot || (starting && s.State != "ready") {
		return recordScope{}, errRecordSession
	}
	return recordScope{SessionID: s.ID, BootID: boot, Generation: generation}, nil
}
