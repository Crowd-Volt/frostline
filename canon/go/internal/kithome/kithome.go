// Package kithome says which kit a front belongs to. No environment variable names it: the front a person runs is the kit's own.
package kithome

import (
	"os"
	"path/filepath"
	"strings"
)

const (
	// File is the prefix the installer recorded (root's).
	File = "/etc/frostline/home"
	// frontSuffix is where the kit installs the front: the kit is what the front's own path says it is.
	frontSuffix   = "/libexec/frostline-client/frostline-linux-arm64"
	defaultPrefix = "/opt/frostline"
)

// RestartCore is the command a person is told when their core has to start again. The reload belongs to it: the unit names the kit's own
// folder, and after an update by another account of the machine this account's manager still knows the unit of the kit before. The
// namespace service refuses that kit, and after five tries no core is left (MEASURED 12-23).
const RestartCore = "systemctl --user daemon-reload && systemctl --user restart frostline-core.service"

// Dir is the folder the front's own executable sits in, else the prefix the installer recorded in file, else the installer's
// default prefix. On a box installed elsewhere a fixed path would name a folder the installer never checked; a recorded prefix
// that is not absolute and clean is not taken.
func Dir(executable, file string) string {
	if kit, found := strings.CutSuffix(executable, frontSuffix); found && filepath.IsAbs(kit) {
		return kit
	}
	if data, err := os.ReadFile(file); err == nil { //nolint:gosec // G304: the installer's fixed record (or a test's), never a caller's path
		if home := strings.TrimSpace(string(data)); filepath.IsAbs(home) && filepath.Clean(home) == home {
			return home
		}
	}
	return defaultPrefix
}
