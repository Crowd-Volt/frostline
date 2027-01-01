package callerio

import (
	"strings"

	"frostline/api/wire"
)

// SoloServedByFront names the route when the front answers it itself, which cannot carry --solo to the core or Python.
func SoloServedByFront(tokens []string) (string, bool) {
	if len(tokens) == 0 {
		return "", false
	}
	switch tokens[0] {
	case "mcp", "serve", "team", "compare", "agent-device", "_device-hub", "appium", "simctl", "view", "version", "--version":
		return tokens[0], true
	case "net":
		if len(tokens) > 1 && tokens[1] == "forward" {
			return "net forward", true
		}
	case "_forward-agent":
		return "_forward-agent", true
	}
	return "", false
}

// TakeDevice removes the first --device (before "--" or "exec"), or answers the environment's.
func TakeDevice(argv []string, environmentDevice string) ([]string, wire.DeviceID) {
	result := make([]string, 0, len(argv))
	var explicit string
	found := false
	for i := 0; i < len(argv); i++ {
		token := argv[i]
		if token == "--" || token == "exec" {
			result = append(result, argv[i:]...)
			break
		}
		switch {
		case !found && token == "--device" && i+1 < len(argv):
			i++
			explicit, found = argv[i], true
		case !found && strings.HasPrefix(token, "--device="):
			explicit, found = strings.TrimPrefix(token, "--device="), true
		default:
			result = append(result, token)
		}
	}
	if explicit == "" {
		explicit = environmentDevice
	}
	return result, wire.DeviceID(explicit)
}
