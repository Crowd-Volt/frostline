// Package devicecg tells whether a process belongs to a device: every process of a device tree runs in a launch unit whose cgroup
// path has a component that starts with Prefix (the runner's frostline_cgroup.UNIT_PREFIX). The core's admission refuses such a
// process, and its private staging is held to what such a process can see.
package devicecg

import "strings"

// Prefix names the cgroup of every device launch unit.
const Prefix = "ios-linux-app-"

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
