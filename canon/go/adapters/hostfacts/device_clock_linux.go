package hostfacts

import (
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"math"
	"os"
	"path/filepath"
	"regexp"
	"syscall"

	"frostline/domain/model"
)

// A device's clock is not the host's once a freeze, a frame-step take or a live time-scale switch has moved it: it runs behind
// by the time it was held. The times DisplayHost stamps on the present and activity records are device CLOCK_MONOTONIC, so a
// host tool maps them before it compares them with its own clock. The runner publishes the segment in force in the app run's
// host-owned control folder (Python's frostline_frame.device_clock).

// DeviceClock maps a device CLOCK_MONOTONIC time onto the host's. The zero value cannot map: nothing may be concluded from
// comparing a device time with a host time.
type DeviceClock struct {
	rate      int64
	host, app int64
}

// HostClock is the mapping of a device whose clock is the host's.
func HostClock() DeviceClock { return DeviceClock{rate: 1} }

// SegmentClock is the mapping device = app + (host time - host) / rate.
func SegmentClock(rate int64, host, app model.MonotonicNS) DeviceClock {
	return DeviceClock{rate: rate, host: int64(host), app: int64(app)}
}

// Rate is how many host nanoseconds one device nanosecond takes: 0 when the mapping is unknown.
func (c DeviceClock) Rate() int64 { return c.rate }

// HostTime maps a device time. ok is false when the mapping is unknown or the result is not a time.
func (c DeviceClock) HostTime(at model.MonotonicNS) (model.MonotonicNS, bool) {
	if c.rate < 1 || at < 0 {
		return 0, false
	}
	delta := int64(at) - c.app // both are non-negative, so this cannot overflow
	if delta > math.MaxInt64/c.rate || delta < -math.MaxInt64/c.rate {
		return 0, false
	}
	delta *= c.rate
	if delta > 0 && c.host > math.MaxInt64-delta || c.host+delta < 0 {
		return 0, false
	}
	return model.MonotonicNS(c.host + delta), true
}

const (
	deviceClockFile     = "frostline-time-page.state.json"
	maxDeviceClockBytes = 4096
	maxDeviceClockRate  = 1000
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

// ReadDeviceClock reads how this session's device clock maps onto the host's now. With no record (a device whose clock
// nothing has moved) a real-time device's clock is the host's; a device started at a fixed time scale has no segment and
// cannot be mapped. Nothing maps either while a freeze or take holds the clock, when the runner says it cannot tell, or when
// the record is there but cannot be read, trusted or understood: no offset is ever assumed.
func ReadDeviceClock(session *ControlSession, uid uint32) DeviceClock {
	launch := HostClock()
	if session.TimeScale > 1 {
		launch = DeviceClock{}
	}
	data, err := readDeviceClockRecord(session, uid)
	switch {
	case errors.Is(err, fs.ErrNotExist):
		return launch
	case err != nil:
		return DeviceClock{}
	}
	var record struct {
		Clock string      `json:"clock"`
		N     json.Number `json:"n"`
		Host  json.Number `json:"host_mono_ns"`
		App   json.Number `json:"app_mono_ns"`
	}
	if json.Unmarshal(data, &record) != nil {
		return DeviceClock{}
	}
	n, errN := record.N.Int64()
	host, errHost := record.Host.Int64()
	app, errApp := record.App.Int64()
	// "held" stands still at one device time, so no host time follows from another device time.
	if record.Clock != "live" || errN != nil || errHost != nil || errApp != nil || n < 1 || n > maxDeviceClockRate || host <= 0 || app <= 0 {
		return DeviceClock{}
	}
	if n == 1 && host == app {
		return launch
	}
	return SegmentClock(n, model.MonotonicNS(host), model.MonotonicNS(app))
}

// readDeviceClockRecord reads the segment record under the pinned state folder: control/<app run>/, which only the host user
// writes. The error matches fs.ErrNotExist when there is no such folder or record.
func readDeviceClockRecord(session *ControlSession, uid uint32) ([]byte, error) {
	run, err := openControlRun(session, uid)
	if err != nil {
		return nil, err
	}
	defer func() { _ = run.Close() }()
	return readControlFile(run, deviceClockFile, uid, maxDeviceClockBytes)
}

// openControlRun pins the session's host-owned control folder, control/<app run>/, which keeps the runner's time-scale and
// frame-step records. The error matches fs.ErrNotExist when the session has no launch or the folder is not there.
func openControlRun(session *ControlSession, uid uint32) (*os.File, error) {
	name := session.Launch.name
	if name == "" {
		return nil, fs.ErrNotExist
	}
	state, err := os.Open(session.Endpoint.Root)
	if err != nil {
		return nil, fmt.Errorf("open device clock state: %w", err)
	}
	defer func() { _ = state.Close() }()
	control, err := openShotDirectory(state, "control", uid)
	if err != nil {
		return nil, err
	}
	defer func() { _ = control.Close() }()
	run, err := openShotDirectory(control, name, uid)
	if err != nil {
		return nil, err
	}
	var folder syscall.Stat_t
	if syscall.Fstat(int(run.Fd()), &folder) != nil || folder.Mode&0o7777 != 0o700 {
		_ = run.Close()
		return nil, errShotDirectory
	}
	return run, nil
}

// readControlFile reads one small file of a control folder: never through a link, and only a regular file of the host user.
func readControlFile(run *os.File, name string, uid uint32, limit int) ([]byte, error) {
	fd, err := syscall.Openat(int(run.Fd()), name, syscall.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK|syscall.O_CLOEXEC, 0)
	if err != nil {
		return nil, fmt.Errorf("open control record: %w", err)
	}
	file := os.NewFile(uintptr(fd), name)
	defer func() { _ = file.Close() }()
	var st syscall.Stat_t
	if syscall.Fstat(fd, &st) != nil || st.Mode&syscall.S_IFMT != syscall.S_IFREG || st.Uid != uid {
		return nil, errShotDirectory
	}
	data, err := io.ReadAll(io.LimitReader(file, int64(limit)+1))
	if err != nil || len(data) > limit {
		return nil, errShotDirectory
	}
	return data, nil
}
