package hostfacts

import (
	"crypto/rand"
	"encoding/hex"
	"fmt"
	"os"
	"path/filepath"
	"time"

	"golang.org/x/sys/unix"

	"frostline/internal/statelayout"
)

// SettleHolder is what the server calls when a device's input leaves its settle watch running after the reply. The Python CLI
// serves verbs the core's server never sees (ocr, motion, frame, stats, appearance, ...), and those must not read or change a
// screen that is still moving, so the watch holds a lock on a file in the device's folder for as long as it runs: the file says
// when the watch ends at the latest, and the kernel drops the lock if the core dies. A verb that waits for the screen takes the
// lock shared (frostline_core.await_settle). A device the host has no folder for gets no file: nothing else can see it.
func SettleHolder(state string) func(device string, until time.Time) (release func()) {
	return func(device string, until time.Time) func() {
		folder := statelayout.DeviceRoot(state, device)
		if info, err := os.Stat(folder); err != nil || !info.IsDir() {
			return func() {}
		}
		var id [6]byte
		if _, err := rand.Read(id[:]); err != nil {
			return func() {}
		}
		path := filepath.Join(folder, statelayout.SettleHoldPrefix+hex.EncodeToString(id[:]))
		file, err := os.OpenFile(path, os.O_RDWR|os.O_CREATE|os.O_EXCL|unix.O_NOFOLLOW, 0o600) //nolint:gosec // a name the core made, in a device folder it owns
		if err != nil {
			return func() {}
		}
		if err := unix.Flock(int(file.Fd()), unix.LOCK_EX|unix.LOCK_NB); err != nil { //nolint:gosec // a file descriptor
			_ = file.Close()
			_ = os.Remove(path)
			return func() {}
		}
		_, _ = fmt.Fprintf(file, "%d\n", until.UnixMilli())
		return func() {
			_ = os.Remove(path)
			_ = file.Close() // closing drops the lock
		}
	}
}
