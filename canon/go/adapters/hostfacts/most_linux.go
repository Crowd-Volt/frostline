package hostfacts

import (
	"fmt"
	"path/filepath"
	"strings"

	"frostline/domain/load"
)

// MostDevices implements ports.DeviceCounter: the count that this box's memory carries, or the administrator's setting that opens it. Both
// are read at each question, so a change of the setting needs no restart.
func (l *Lifecycle) MostDevices() load.Most {
	file := l.DevicesFile
	if file == "" {
		file = load.DevicesFile
	}
	total := int64(0) // unread: the fewest
	if b, err := readCapped(filepath.Join(l.Roots.Proc, "meminfo"), loadFileLimit); err == nil {
		total = meminfoBytes(string(b), "MemTotal:")
	}
	opened, ignored := devicesOpened(file)
	return load.Most{N: load.MostDevices(total, opened), Opened: opened, Ignored: ignored}
}

// devicesOpened says whether the administrator's setting at path opens the count, and why one that is there does not. It is judged as
// the pool's policy beside it is, and the namespace service reads the same file by the same rule (frostline_nsd.devices_opened).
func devicesOpened(path string) (opened bool, ignored string) {
	text, why := readPoolPolicy(path)
	switch {
	case why != "":
		return false, why
	case text == nil:
		return false, ""
	case strings.TrimSpace(*text) != load.DevicesWord:
		return false, fmt.Sprintf("%s holds another word than %q", path, load.DevicesWord)
	}
	return true, ""
}
