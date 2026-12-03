package main

import (
	"fmt"
	"os"
	"unicode/utf8"

	"frostline/api/wire"
	"frostline/session"
)

const invalidSession = "FROSTLINE_SESSION is a session id: letters, digits and hyphens, at most 14 characters (`frostline mcp` makes one)"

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

func deviceProblem(device wire.DeviceID, verb string) string {
	switch {
	case device == "auto" && verb == "app add":
		return "--device auto is for up; name the device"
	case device != "" && !namedDevice(string(device), 16):
		return fmt.Sprintf("device must match [0-9A-Za-z][0-9A-Za-z-]{0,15}: at most 16 characters (got %d), starting with an ASCII letter or digit; the rest may also include hyphens", utf8.RuneCountInString(string(device)))
	default:
		return ""
	}
}

func sessionDevice(id string) wire.DeviceID {
	if store, err := session.Open(os.Getenv); err == nil {
		if record := store.Read(session.ID(id)); record != nil && record.Device != "auto" && namedDevice(record.Device, 16) {
			return wire.DeviceID(record.Device)
		}
	}
	return wire.DeviceID("a-" + id)
}
