// Package devicecg tells whether a process belongs to a device: every process of a device tree runs in a launch unit whose cgroup
// path has a component that starts with Prefix (the runner's frostline_cgroup.UNIT_PREFIX). The core's admission refuses such a
// process, and its private staging is held to what such a process can see.
package devicecg

import (
	"os"
	"path/filepath"
	"strconv"
	"strings"
)

// Prefix names the cgroup of every device launch unit.
const Prefix = "ios-linux-app-"

// KeeperPrefix names the unit of a device's conditions keeper (adapters/conditions). It runs outside the device, so that a cap on the
// device does not slow it, and it dials the servers the device asks for.
const KeeperPrefix = "frostline-conditions-"

// ActsForDevice reports whether a connection made in this cgroup (a path, or a /proc/PID/cgroup text) may be a device's doing: made
// under a device launch unit, or by a conditions keeper. What keeps devices out asks this; what lists a device's processes asks InPath.
func ActsForDevice(cgroup string) bool {
	return InPath(cgroup) || strings.Contains(cgroup, "/"+KeeperPrefix)
}

// InText reports whether a /proc/PID/cgroup text places the process under a device launch unit: any path component of any
// hierarchy that starts with Prefix.
func InText(text string) bool {
	for _, line := range strings.Split(text, "\n") {
		_, path, ok := strings.Cut(line, "::")
		if !ok {
			parts := strings.SplitN(line, ":", 3)
			if len(parts) != 3 {
				continue
			}
			path = parts[2]
		}
		if InPath(path) {
			return true
		}
	}
	return false
}

// InPath reports whether a cgroup path (as /proc/PID/cgroup or a folder under /sys/fs/cgroup names it) lies under a device launch
// unit: any of its components starts with Prefix.
func InPath(path string) bool {
	for _, part := range strings.Split(path, "/") {
		if strings.HasPrefix(part, Prefix) {
			return true
		}
	}
	return false
}

// Slice is the account's user-manager slice every device launch unit and launch helper scope runs in: cgroup
// app.slice/app-frostline.slice under user@UID.service (runner/launch.py, frostline_unit.in_helper_scope). One slice holds every
// device of the account, so a box can bound them all at once (MemoryMax, CPUQuota in a drop-in for it, canon/docs/DEV-BOX.md)
// and a device or store spike ends devices, never the account's other work. It has no bound of its own.
const Slice = "app-frostline.slice"

// UnitDir is the cgroup folder of the account's launch unit NAME (a unit or scope name, with its suffix) under its user
// manager's folder MANAGER (…/user.slice/user-UID.slice/user@UID.service): in Slice when it is there, else directly in
// app.slice, where a kit before Slice launched it (a device still up across an upgrade). Neither there: the Slice folder.
func UnitDir(manager, name string) string {
	in := filepath.Join(manager, "app.slice", Slice, name)
	if _, err := os.Stat(in); err == nil {
		return in
	}
	legacy := filepath.Join(manager, "app.slice", name)
	if _, err := os.Stat(legacy); err == nil {
		return legacy
	}
	return in
}

// ManagerDir is the cgroup folder of UID's user manager under the cgroup root ROOT.
func ManagerDir(root string, uid uint64) string {
	id := strconv.FormatUint(uid, 10)
	return filepath.Join(root, "user.slice", "user-"+id+".slice", "user@"+id+".service")
}
