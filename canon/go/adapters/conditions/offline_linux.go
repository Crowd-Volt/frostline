package conditions

import (
	"fmt"

	"frostline/adapters/guest"
)

// offlineMark lies in the device's var/run while the device is offline. The core then finds no way out of the device (series D406), and
// iOS's own network state loses its Wi-Fi (runtime/app-runner/network_state.c), so apps are told, not only refused.
const offlineMark = "frostline-offline"

// markOffline lays the mark, or takes it away.
func markOffline(prefix string, offline bool) error {
	folder, _, err := guest.SocketFolder(prefix)
	if err != nil {
		return err //nolint:wrapcheck // the door's own words
	}
	defer func() { _ = folder.Close() }()
	if err = guest.SetMark(folder, offlineMark, offline); err != nil {
		return fmt.Errorf("tell the device whether it has a network: %w", err)
	}
	return nil
}
