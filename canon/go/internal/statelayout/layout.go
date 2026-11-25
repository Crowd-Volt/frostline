// Package statelayout names directories shared with the installed legacy service.
package statelayout

import "path/filepath"

// AgentRoot returns the device and session registry under state. An empty
// state returns the relative path for callers using a pinned state directory.
func AgentRoot(state string) string {
	return filepath.Join(state, "frostline-agent")
}
