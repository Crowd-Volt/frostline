package main

import (
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"syscall"
	"unicode/utf8"

	"frostline/api/wire"
)

const invalidSession = "FROSTLINE_SESSION is a session id: letters, digits and hyphens, at most 14 characters (frostline session start makes one)"

func namedDevice(value string, limit int) bool {
	if len(value) == 0 || len(value) > limit {
		return false
	}
	for index, char := range value {
		if char >= 'a' && char <= 'z' || char >= 'A' && char <= 'Z' || char >= '0' && char <= '9' || index > 0 && char == '-' {
			continue
		}
		return false
	}
	return true
}

func deviceProblem(device wire.DeviceID, command string) string {
	switch {
	case device == "auto" && command == "add":
		return "--device auto is for up; name the device"
	case device != "" && !namedDevice(string(device), 16):
		return fmt.Sprintf("device must match [0-9A-Za-z][0-9A-Za-z-]{0,15}: at most 16 characters (got %d), starting with an ASCII letter or digit; the rest may also include hyphens", utf8.RuneCountInString(string(device)))
	default:
		return ""
	}
}

func sessionDevice(id string) wire.DeviceID {
	base := os.Getenv("XDG_STATE_HOME")
	if base == "" {
		home, _ := os.UserHomeDir()
		if home == "" {
			return wire.DeviceID("a-" + id)
		}
		base = filepath.Join(home, ".local", "state")
	}
	path := filepath.Join(base, "frostline", "sessions", id+".json")
	if value := sessionRecordDevice(path, id); value != "" {
		return wire.DeviceID(value)
	}
	return wire.DeviceID("a-" + id)
}

func sessionRecordDevice(path, id string) string {
	file, err := os.OpenFile(path, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0) // #nosec G304 -- caller-owned state
	if err != nil {
		return ""
	}
	defer func() { _ = file.Close() }()
	info, err := file.Stat()
	if err != nil || info == nil || !info.Mode().IsRegular() {
		return ""
	}
	stat, ok := info.Sys().(*syscall.Stat_t)
	if !ok || int(stat.Uid) != os.Getuid() {
		return ""
	}
	var record struct {
		ID     string `json:"id"`
		Device string `json:"device"`
	}
	if err := json.NewDecoder(io.LimitReader(file, 64<<10)).Decode(&record); err != nil || record.ID != id {
		return ""
	}
	if record.Device != "auto" && namedDevice(record.Device, 16) {
		return record.Device
	}
	return ""
}
