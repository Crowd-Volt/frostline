package serve

import (
	"os"
	"path/filepath"
	"strconv"
)

// The two brokers listen in the member's own runtime directory, where systemd's user manager made the socket (0600, the member's):
// $XDG_RUNTIME_DIR/frostline/mcp.sock and forward.sock. Nobody else's process can reach a directory of /run/user/UID.

// RuntimeDir is the account's runtime directory: $XDG_RUNTIME_DIR, else /run/user/UID.
func RuntimeDir() string {
	if dir := os.Getenv("XDG_RUNTIME_DIR"); dir != "" {
		return filepath.Clean(dir)
	}
	return "/run/user/" + strconv.Itoa(os.Getuid())
}

// MCPSocket is the member's MCP broker socket under runtime.
func MCPSocket(runtime string) string { return filepath.Join(runtime, "frostline", "mcp.sock") }

// ForwardSocket is the member's forward broker socket under runtime.
func ForwardSocket(runtime string) string { return filepath.Join(runtime, "frostline", "forward.sock") }
