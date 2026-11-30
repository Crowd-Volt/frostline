package hostfacts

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

// FrameStepHold says a frame-step take or a freeze holds the session's device clock now: the newest of the three latest status
// records is in a state that holds it, no time-scale request has taken the clock back, and the runner that wrote it lives. It
// is conservative: a record or a runner it cannot read or tell counts as a hold, because the answer only sends the call on
// to the Python verb, which decides again.
func FrameStepHold(session *ControlSession, uid uint32) bool {
	_, held := FrameStepHeld(session, uid)
	return held
}

// FrameStep is the take or freeze that holds the clock, as a queued input's reply names it. Its fields are empty when only
// the hold is known.
type FrameStep struct {
	ID    string          `json:"id"`
	State string          `json:"state"`
	Step  json.RawMessage `json:"step"`
}

// FrameStepHeld is FrameStepHold with the take that holds the clock.
func FrameStepHeld(session *ControlSession, uid uint32) (FrameStep, bool) {
	run, err := openControlRun(session, uid)
	if err != nil {
		return FrameStep{}, false // no control folder, no take
	}
	defer func() { _ = run.Close() }()
	step, _, held := frameStepFind(run, session, uid)
	return step, held
}

// frameStepFind is FrameStepHeld over a pinned control folder; it also gives the status as the runner wrote it.
func frameStepFind(run *os.File, session *ControlSession, uid uint32) (FrameStep, []byte, bool) {
	_, _ = run.Seek(0, io.SeekStart) // a pinned folder is read many times
	names, err := run.Readdirnames(-1)
	if err != nil {
		return FrameStep{}, nil, errors.Is(err, fs.ErrPermission)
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
		return FrameStep{}, nil, false
	}
	slices.SortFunc(found, func(a, b status) int { return cmp.Compare(b.at, a.at) }) // newest first
	for _, candidate := range found[:min(len(found), maxFrameStepStatuses)] {
		data, readErr := readControlFile(run, candidate.name, uid, maxFrameStepStatusBytes)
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
			return FrameStep{State: doc.State, Step: doc.Step}, data, true // an id nothing can check against a time-scale request
		}
		var scaled unix.Stat_t
		if unix.Fstatat(int(run.Fd()), "frostline-time-scale-"+id+".json", &scaled, unix.AT_SYMLINK_NOFOLLOW) == nil {
			continue // a time-scale request took the clock over
		}
		return FrameStep{ID: id, State: doc.State, Step: doc.Step}, data, runnerAlive(session, uid) != aliveNo
	}
	return FrameStep{}, nil, false
}

type aliveness int

const (
	aliveUnknown aliveness = iota
	aliveYes
	aliveNo
)

// runnerAlive is Python's frame_runner_alive: the runner holds an exclusive lock on its device's time page
// (protected/time-pages/<launch>.page) for its whole life, and the kernel drops it however the runner ends. A shared lock that
// is refused means the runner lives; one that is granted (given back at once) or a page that is gone means it does not.
func runnerAlive(session *ControlSession, uid uint32) aliveness {
	name := session.Launch.name
	if name == "" {
		return aliveUnknown
	}
	state, err := os.Open(session.Endpoint.Root)
	if err != nil {
		return aliveUnknown
	}
	defer func() { _ = state.Close() }()
	protected, err := openShotDirectory(state, "protected", uid)
	if err != nil {
		return aliveUnknown
	}
	defer func() { _ = protected.Close() }()
	pages, err := openShotDirectory(protected, "time-pages", uid)
	if err != nil {
		return aliveUnknown
	}
	defer func() { _ = pages.Close() }()
	fd, err := syscall.Openat(int(pages.Fd()), name+".page", syscall.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK|syscall.O_CLOEXEC, 0)
	switch {
	case errors.Is(err, fs.ErrNotExist):
		return aliveNo
	case err != nil:
		return aliveUnknown
	}
	defer func() { _ = syscall.Close(fd) }()
	switch err = syscall.Flock(fd, syscall.LOCK_SH|syscall.LOCK_NB); {
	case errors.Is(err, syscall.EWOULDBLOCK):
		return aliveYes
	case err != nil:
		return aliveUnknown
	}
	_ = syscall.Flock(fd, syscall.LOCK_UN)
	return aliveNo
}
