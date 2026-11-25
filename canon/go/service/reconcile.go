package service

import (
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strconv"
	"syscall"
	"time"

	"frostline/internal/statelayout"
)

// Reconcile rebuilds the device picture from the session files (root's ruling 6: W1 reconciles through the existing
// session and mailbox files, not the per-device control socket). It returns how many sessions have a live supervisor, and
// an error when the pass did not finish within limit or the state folder could not be read (the service is then Degraded).
func Reconcile(state string, limit time.Duration) (int, error) {
	end := time.Now().Add(limit)
	agent := statelayout.AgentRoot(state)
	paths, err := filepath.Glob(filepath.Join(agent, "devices", "*", "session.json"))
	if err != nil {
		return 0, fmt.Errorf("reconcile: %w", err)
	}
	paths = append(paths, filepath.Join(agent, "session.json"))
	live := 0
	for _, p := range paths {
		if time.Now().After(end) {
			return live, errors.New("reconcile: deadline passed")
		}
		pid, ok := supervisorPID(p)
		if ok && syscall.Kill(pid, 0) == nil {
			live++
		}
	}
	return live, nil
}

func supervisorPID(path string) (int, bool) {
	f, err := os.OpenFile(path, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0) //nolint:gosec // under the state folder
	if err != nil {
		return 0, false
	}
	defer func() { _ = f.Close() }()
	b, err := io.ReadAll(io.LimitReader(f, 1<<20))
	if err != nil {
		return 0, false
	}
	var s struct {
		State string          `json:"state"`
		PID   json.RawMessage `json:"supervisor_pid"`
	}
	if json.Unmarshal(b, &s) != nil || s.State == "ended" || s.State == "failed" {
		return 0, false
	}
	pid, err := strconv.Atoi(string(s.PID))
	return pid, err == nil && pid > 0
}
