package hostfacts

import (
	"encoding/json"
	"path/filepath"
	"regexp"

	"frostline/ports"
)

var launchNameRE = regexp.MustCompile(`^[0-9]{8}T[0-9]{6}Z-[0-9a-f]{4}$`)

// LaunchName is the base name of an app launch's run folder, checked to be one the runner makes. The folder itself is the
// device's to write, so its path is not kept: only the name, which picks the host-owned control folder. The zero value is
// no launch.
type LaunchName struct{ name string }

// NewLaunchName takes the name from a recorded run path. Any other shape is no launch.
func NewLaunchName(run string) LaunchName {
	if name := filepath.Base(run); launchNameRE.MatchString(name) {
		return LaunchName{name: name}
	}
	return LaunchName{}
}

// IsZero says the record names no launch.
func (l LaunchName) IsZero() bool { return l.name == "" }

// UnmarshalJSON reads the session record's run path. A null, another type or another shape is no launch: a session is not
// refused for it.
func (l *LaunchName) UnmarshalJSON(data []byte) error {
	var run string
	if json.Unmarshal(data, &run) != nil {
		run = ""
	}
	*l = NewLaunchName(run)
	return nil
}

// Control is the session's control folder as the runtime adapter names it: uid is the host user, the only owner of anything in it that counts.
func (s *ControlSession) Control(uid uint32) ports.ControlRef {
	return ports.ControlRef{Root: s.Endpoint.Root, Launch: s.Launch.name, UID: uid, TimeScale: s.TimeScale}
}
