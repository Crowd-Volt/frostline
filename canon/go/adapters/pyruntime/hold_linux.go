package pyruntime

import (
	"cmp"
	"encoding/json"
	"errors"
	"io"
	"io/fs"
	"os"
	"regexp"
	"slices"
	"syscall"

	"golang.org/x/sys/unix"

	"frostline/domain/model"
	"frostline/ports"
)

// A frame-step take, or a freeze, holds the device clock: the app's observer polls on device time, so it cannot answer until
// the take steps on. An input verb then only queues its plan for the take's next step. The runner keeps the take's status in
// the host-owned control folder (Python's frostline_frame.frame_step_hold).

const (
	maxFrameStepStatusBytes = 4096
	maxFrameStepStatuses    = 3
)

var (
	frameStepStatusRE = regexp.MustCompile(`^frostline-frame-step-[A-Za-z0-9._-]+\.status$`)
	frameStepIDRE     = regexp.MustCompile(`^[A-Za-z0-9._-]+$`)
)

// ClockReads is ports.ClockReads over the control folders of the launches: what the host reads of the device clock without asking the
// device.
type ClockReads struct{}

var _ ports.ClockReads = ClockReads{}

// Held implements ports.ClockReads.
func (ClockReads) Held(ref ports.ControlRef) (ports.Hold, bool) {
	run, err := openControlRun(ref)
	if err != nil {
		return ports.Hold{}, false // no control folder, no take
	}
	defer func() { _ = run.Close() }()
	step, _, held := frameStepFind(run, ref)
	return step, held
}

// frameStepFind is ClockReads.Held over a pinned control folder; it also gives the status as the runner wrote it.
func frameStepFind(run *os.File, ref ports.ControlRef) (ports.Hold, []byte, bool) {
	_, _ = run.Seek(0, io.SeekStart) // a pinned folder is read many times
	names, err := run.Readdirnames(-1)
	if err != nil {
		return ports.Hold{}, nil, errors.Is(err, fs.ErrPermission)
	}
	type status struct {
		name string
		at   int64
	}
	var found []status
	for _, name := range names {
		var st unix.Stat_t
		if frameStepStatusRE.MatchString(name) && unix.Fstatat(int(run.Fd()), name, &st, unix.AT_SYMLINK_NOFOLLOW) == nil {
			found = append(found, status{name, st.Mtim.Nano()})
		}
	}
	if len(found) == 0 {
		return ports.Hold{}, nil, false
	}
	slices.SortFunc(found, func(a, b status) int { return cmp.Compare(b.at, a.at) }) // newest first
	for _, candidate := range found[:min(len(found), maxFrameStepStatuses)] {
		data, readErr := readControlFile(run, candidate.name, ref.UID, maxFrameStepStatusBytes)
		if readErr != nil {
			continue
		}
		var doc struct {
			State string          `json:"state"`
			ID    json.RawMessage `json:"id"`
			Step  json.RawMessage `json:"step"`
		}
		if json.Unmarshal(data, &doc) != nil {
			continue
		}
		switch doc.State {
		case "warmup", "stepping", "paused", "frozen":
		default:
			continue
		}
		var id string
		if json.Unmarshal(doc.ID, &id) != nil || !frameStepIDRE.MatchString(id) {
			return ports.Hold{State: doc.State, Step: doc.Step}, data, true // an id nothing can check against a time-scale request
		}
		var scaled unix.Stat_t
		if unix.Fstatat(int(run.Fd()), "frostline-time-scale-"+id+".json", &scaled, unix.AT_SYMLINK_NOFOLLOW) == nil {
			continue // a time-scale request took the clock over
		}
		return ports.Hold{ID: id, State: doc.State, Step: doc.Step}, data, runnerAlive(ref) != ports.AliveNo
	}
	return ports.Hold{}, nil, false
}

// runnerAlive is Python's frame_runner_alive: the runner holds an exclusive lock on its device's time page
// (protected/time-pages/<launch>.page) for its whole life, and the kernel drops it however the runner ends. A shared lock that
// is refused means the runner lives; one that is granted (given back at once) or a page that is gone means it does not.
func runnerAlive(ref ports.ControlRef) ports.Aliveness {
	name := ref.Launch
	if !launchNameRE.MatchString(name) {
		return ports.AliveUnknown
	}
	state, err := os.Open(ref.Root)
	if err != nil {
		return ports.AliveUnknown
	}
	defer func() { _ = state.Close() }()
	protected, err := pinDir(state, "protected", ref.UID)
	if err != nil {
		return ports.AliveUnknown
	}
	defer func() { _ = protected.Close() }()
	pages, err := pinDir(protected, "time-pages", ref.UID)
	if err != nil {
		return ports.AliveUnknown
	}
	defer func() { _ = pages.Close() }()
	fd, err := syscall.Openat(int(pages.Fd()), name+".page", syscall.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK|syscall.O_CLOEXEC, 0)
	switch {
	case errors.Is(err, fs.ErrNotExist):
		return ports.AliveNo
	case err != nil:
		return ports.AliveUnknown
	}
	defer func() { _ = syscall.Close(fd) }()
	switch err = syscall.Flock(fd, syscall.LOCK_SH|syscall.LOCK_NB); {
	case errors.Is(err, syscall.EWOULDBLOCK):
		return ports.AliveYes
	case err != nil:
		return ports.AliveUnknown
	}
	_ = syscall.Flock(fd, syscall.LOCK_UN)
	return ports.AliveNo
}

const (
	deviceClockFile     = "frostline-time-page.state.json"
	maxDeviceClockBytes = 4096
	maxDeviceClockRate  = 1000
)

// Map implements ports.ClockReads: how this launch's device clock maps onto the host's now. With no record (a device whose clock
// nothing has moved) a real-time device's clock is the host's; a device started at a fixed time scale has no segment and cannot be
// mapped. Nothing maps either while a freeze or take holds the clock, when the runner says it cannot tell, or when the record is
// there but cannot be read, trusted or understood: no offset is ever assumed.
func (ClockReads) Map(ref ports.ControlRef) ports.DeviceClock {
	launch := ports.HostClock()
	if ref.TimeScale > 1 {
		launch = ports.DeviceClock{}
	}
	data, err := readDeviceClockRecord(ref)
	switch {
	case errors.Is(err, fs.ErrNotExist):
		return launch
	case err != nil:
		return ports.DeviceClock{}
	}
	var record struct {
		Clock string      `json:"clock"`
		N     json.Number `json:"n"`
		Host  json.Number `json:"host_mono_ns"`
		App   json.Number `json:"app_mono_ns"`
	}
	if json.Unmarshal(data, &record) != nil {
		return ports.DeviceClock{}
	}
	n, errN := record.N.Int64()
	host, errHost := record.Host.Int64()
	app, errApp := record.App.Int64()
	// "held" stands still at one device time, so no host time follows from another device time.
	if record.Clock != "live" || errN != nil || errHost != nil || errApp != nil || n < 1 || n > maxDeviceClockRate || host <= 0 || app <= 0 {
		return ports.DeviceClock{}
	}
	if n == 1 && host == app {
		return launch
	}
	return ports.SegmentClock(n, model.MonotonicNS(host), model.MonotonicNS(app))
}

// readDeviceClockRecord reads the segment record under the pinned control folder, which only the host user writes. The error
// matches fs.ErrNotExist when there is no such folder or record.
func readDeviceClockRecord(ref ports.ControlRef) ([]byte, error) {
	run, err := openControlRun(ref)
	if err != nil {
		return nil, err
	}
	defer func() { _ = run.Close() }()
	return readControlFile(run, deviceClockFile, ref.UID, maxDeviceClockBytes)
}
