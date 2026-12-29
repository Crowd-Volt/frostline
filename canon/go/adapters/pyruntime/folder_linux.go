package pyruntime

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"regexp"
	"strings"
	"syscall"
	"time"

	"golang.org/x/sys/unix"

	"frostline/internal/events"
	"frostline/internal/lockwait"
	"frostline/ports"
)

// The control folder control/<launch>/ is the host-owned folder the runtime keeps the device clock's records in (its requests,
// commands, statuses, replies, step log and frames, and the time page's state). It is pinned once and every name in it opened
// beneath that descriptor without following a link. The runner is the folder's other party; nothing the device writes is read.

const (
	// framePNGMax is the largest frame a copy reads: 4096 x 4096 RGB is 48 MB before compression.
	framePNGMax = 80 << 20
	// frameFrames is the most frames a freeze names (frame k is f%05d.png).
	frameFrames = 100000
)

var (
	frameControlNameRE = regexp.MustCompile(`^\.?[A-Za-z0-9][A-Za-z0-9._-]{0,200}$`)
	errControlFolder   = errors.New("untrusted control folder")
	// launchNameRE is the name the runner gives an app launch's run folder: it picks the control folder and names the time page.
	launchNameRE = regexp.MustCompile(`^[0-9]{8}T[0-9]{6}Z-[0-9a-f]{4}$`)
)

// Folder is a launch's control folder and the facts beside it the clock needs. Names are file names in the folder, never paths.
type Folder interface {
	// HasLaunch says the session names the launch run whose control folder this is.
	HasLaunch() bool
	// HasControl says the control folder is there and private to the host user.
	HasControl() bool
	// DisplayStep says the device's frames folder holds display.step: DisplayHost can freeze and step.
	DisplayStep(ctx context.Context) (bool, error)
	// Read is a small file of the folder; an absent one matches fs.ErrNotExist.
	Read(name string, limit int) ([]byte, error)
	// Exists says a name is in the folder (a link is not followed).
	Exists(name string) bool
	// ModTime is a file's change time in nanoseconds.
	ModTime(name string) (int64, bool)
	// Create writes a new private file; one already there matches fs.ErrExist.
	Create(name string, data []byte) error
	// Link makes the name `to` a second name of `from`; one already there matches fs.ErrExist.
	Link(from, to string) error
	// Rename moves a file over its destination.
	Rename(from, to string) error
	// Remove deletes a file; an absent one matches fs.ErrNotExist.
	Remove(name string) error
	// Lock takes an exclusive lock on a file of the folder (made when absent) until release is called; busy: another holder has it.
	Lock(name string) (release func(), busy bool, err error)
	// Alive says whether the runner lives.
	Alive() ports.Aliveness
	// Hold is the status of the freeze or take that holds the device clock now, as the runner wrote it.
	Hold() (json.RawMessage, bool)
	// PNG is the PNG of frame k in the freeze's frame folder: nil unless a regular file of bounded size with the PNG magic.
	PNG(id string, k int) []byte
	// Changes says when something may have changed in the folder: a file made, moved in or finished, or the runner gone. A wake
	// is a hint to look again; a nil channel never fires (a folder with nothing to watch). stop ends the watch.
	Changes() (wake <-chan struct{}, stop func())
	// Close ends the hold on the device's folders.
	Close()
}

type controlFolder struct {
	run         *os.File
	displayStep func(context.Context) (bool, error)
	ref         ports.ControlRef
}

var _ Folder = (*controlFolder)(nil)

// NewFolder pins the launch's control folder. displayStep says whether the device's frames folder holds display.step (the frames
// folder is the device's: its reading is the caller's, through the guest adapter).
func NewFolder(ref ports.ControlRef, displayStep func(context.Context) (bool, error)) Folder {
	f := &controlFolder{ref: ref, displayStep: displayStep}
	if run, err := openControlRun(ref); err == nil {
		f.run = run
	}
	return f
}

// Changes is the folder's inotify watch: the runner and the host both publish by rename, link or write-and-close. The runner's
// end is not told this way (no event without its pid; its lock on the time page cannot be waited on and then abandoned), so a
// wait that depends on the runner also looks at it every frameLook.
func (f *controlFolder) Changes() (<-chan struct{}, func()) {
	if f.run == nil {
		return nil, func() {}
	}
	watch, err := events.WatchOpen(f.run, events.FilesMade)
	if err != nil {
		return nil, func() {}
	}
	return watch.Changes(), watch.Close
}

func (f *controlFolder) HasLaunch() bool { return f.ref.Launch != "" }

func (f *controlFolder) HasControl() bool { return f.run != nil }

func (f *controlFolder) Close() {
	if f.run != nil {
		_ = f.run.Close()
		f.run = nil
	}
}

func (f *controlFolder) DisplayStep(ctx context.Context) (bool, error) { return f.displayStep(ctx) }

func (f *controlFolder) check(name string) error {
	if f.run == nil {
		return fs.ErrNotExist
	}
	if !frameControlNameRE.MatchString(name) {
		return errControlFolder
	}
	return nil
}

func (f *controlFolder) Read(name string, limit int) ([]byte, error) {
	if err := f.check(name); err != nil {
		return nil, err
	}
	data, err := readControlFile(f.run, name, f.ref.UID, limit)
	if err != nil {
		var pe *fs.PathError
		if errors.As(err, &pe) && errors.Is(pe.Err, fs.ErrNotExist) || errors.Is(err, fs.ErrNotExist) {
			return nil, fs.ErrNotExist
		}
		return nil, err
	}
	return data, nil
}

func (f *controlFolder) Exists(name string) bool {
	if f.check(name) != nil {
		return false
	}
	var st unix.Stat_t
	return unix.Fstatat(int(f.run.Fd()), name, &st, unix.AT_SYMLINK_NOFOLLOW) == nil
}

func (f *controlFolder) ModTime(name string) (int64, bool) {
	if f.check(name) != nil {
		return 0, false
	}
	var st unix.Stat_t
	if unix.Fstatat(int(f.run.Fd()), name, &st, unix.AT_SYMLINK_NOFOLLOW) != nil {
		return 0, false
	}
	return st.Mtim.Nano(), true
}

func (f *controlFolder) Create(name string, data []byte) error {
	if err := f.check(name); err != nil {
		return err
	}
	fd, err := unix.Openat(int(f.run.Fd()), name, unix.O_WRONLY|unix.O_CREAT|unix.O_EXCL|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0o600)
	if err != nil {
		return fmt.Errorf("create %s: %w", name, err)
	}
	file := os.NewFile(uintptr(fd), name)
	_, werr := io.Copy(file, bytes.NewReader(data))
	cerr := file.Close()
	if werr != nil || cerr != nil {
		_ = unix.Unlinkat(int(f.run.Fd()), name, 0)
		return fmt.Errorf("write %s: %w", name, errors.Join(werr, cerr))
	}
	return nil
}

func (f *controlFolder) Link(from, to string) error {
	if err := errors.Join(f.check(from), f.check(to)); err != nil {
		return err
	}
	if err := unix.Linkat(int(f.run.Fd()), from, int(f.run.Fd()), to, 0); err != nil {
		return fmt.Errorf("link %s: %w", to, err)
	}
	return nil
}

func (f *controlFolder) Rename(from, to string) error {
	if err := errors.Join(f.check(from), f.check(to)); err != nil {
		return err
	}
	if err := unix.Renameat(int(f.run.Fd()), from, int(f.run.Fd()), to); err != nil {
		return fmt.Errorf("rename %s: %w", from, err)
	}
	return nil
}

func (f *controlFolder) Remove(name string) error {
	if err := f.check(name); err != nil {
		return err
	}
	if err := unix.Unlinkat(int(f.run.Fd()), name, 0); err != nil {
		return fmt.Errorf("remove %s: %w", name, err)
	}
	return nil
}

func (f *controlFolder) Lock(name string) (func(), bool, error) {
	if err := f.check(name); err != nil {
		return nil, false, err
	}
	fd, err := unix.Openat(int(f.run.Fd()), name, unix.O_RDWR|unix.O_CREAT|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0o600)
	if err != nil {
		return nil, false, fmt.Errorf("open %s: %w", name, err)
	}
	if err := unix.Flock(fd, unix.LOCK_EX|unix.LOCK_NB); err != nil {
		_ = unix.Close(fd)
		if errors.Is(err, unix.EWOULDBLOCK) {
			return nil, true, nil
		}
		return nil, false, fmt.Errorf("lock %s: %w", name, err)
	}
	return func() { _ = unix.Close(fd) }, false, nil
}

func (f *controlFolder) Alive() ports.Aliveness { return runnerAlive(f.ref) }

func (f *controlFolder) Hold() (json.RawMessage, bool) {
	if f.run == nil {
		return nil, false
	}
	_, doc, held := frameStepFind(f.run, f.ref)
	return doc, held && doc != nil
}

// PNG is frame k of a freeze: the folder and the file are named here, never by a reply, opened without following links, and a
// regular file of the host user whose size is bounded and which starts with the PNG magic.
func (f *controlFolder) PNG(id string, k int) []byte {
	if f.run == nil || !frameStepIDRE.MatchString(id) || k < 0 || k >= frameFrames {
		return nil
	}
	dfd, err := unix.Openat(int(f.run.Fd()), "frame-step-"+id, unix.O_RDONLY|unix.O_DIRECTORY|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0)
	if err != nil {
		return nil
	}
	defer func() { _ = unix.Close(dfd) }()
	fd, err := unix.Openat(dfd, fmt.Sprintf("f%05d.png", k), unix.O_RDONLY|unix.O_NOFOLLOW|unix.O_NONBLOCK|unix.O_CLOEXEC, 0)
	if err != nil {
		return nil
	}
	file := os.NewFile(uintptr(fd), "frame")
	defer func() { _ = file.Close() }()
	var st syscall.Stat_t
	if syscall.Fstat(fd, &st) != nil || st.Mode&syscall.S_IFMT != syscall.S_IFREG || st.Uid != f.ref.UID || st.Size > framePNGMax {
		return nil
	}
	data, err := io.ReadAll(io.LimitReader(file, framePNGMax+1))
	if err != nil || len(data) > framePNGMax || !bytes.HasPrefix(data, []byte("\x89PNG")) {
		return nil
	}
	return data
}

// openControlRun pins the launch's host-owned control folder, control/<launch>/. The error matches fs.ErrNotExist when the session
// has no launch or the folder is not there.
func openControlRun(ref ports.ControlRef) (*os.File, error) {
	if ref.Launch == "" {
		return nil, fs.ErrNotExist
	}
	if !launchNameRE.MatchString(ref.Launch) {
		return nil, errControlFolder
	}
	state, err := os.Open(ref.Root)
	if err != nil {
		return nil, fmt.Errorf("open device clock state: %w", err)
	}
	defer func() { _ = state.Close() }()
	control, err := pinDir(state, "control", ref.UID)
	if err != nil {
		return nil, err
	}
	defer func() { _ = control.Close() }()
	run, err := pinDir(control, ref.Launch, ref.UID)
	if err != nil {
		return nil, err
	}
	var folder syscall.Stat_t
	if syscall.Fstat(int(run.Fd()), &folder) != nil || folder.Mode&0o7777 != 0o700 {
		_ = run.Close()
		return nil, errControlFolder
	}
	return run, nil
}

// pinDir opens a directory below parent without following a link: owned by the host user, never writable by others, and writable by
// a group only when that is the process's own group.
func pinDir(parent *os.File, name string, uid uint32) (*os.File, error) {
	if name == "" || name == "." || name == ".." || strings.ContainsAny(name, "/\x00") {
		return nil, errControlFolder
	}
	fd, err := syscall.Openat(int(parent.Fd()), name, syscall.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_DIRECTORY|syscall.O_CLOEXEC, 0)
	if err != nil {
		return nil, fmt.Errorf("pin control directory: %w", err)
	}
	var st syscall.Stat_t
	if syscall.Fstat(fd, &st) != nil || st.Uid != uid || st.Mode&0o002 != 0 || st.Mode&0o020 != 0 && int64(st.Gid) != int64(os.Getegid()) {
		_ = syscall.Close(fd)
		return nil, errControlFolder
	}
	return os.NewFile(uintptr(fd), name), nil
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
		return nil, errControlFolder
	}
	data, err := io.ReadAll(io.LimitReader(file, int64(limit)+1))
	if err != nil || len(data) > limit {
		return nil, errControlFolder
	}
	return data, nil
}

// runnerPark is the runner's note in the control folder of how it waits (run.py runner_park_note): `parked` while its Python part is
// put away and the small worker waits in its place. wakeRunner is the request that brings it back (resident-worker/runner.go).
const (
	runnerPark      = "runner-park.json"
	runnerParkLimit = 16 << 10
	wakeRunner      = "frostline-wake-relaunch.req"
)

// WakeRunner tells a runner that is parked that a request is about to follow, so that it is back by the time the request comes. It
// says whether it did: a runner that waits in Python already, or a launch without a control folder, is left alone.
func WakeRunner(ctx context.Context, ref ports.ControlRef) (bool, error) {
	run, err := openControlRun(ref)
	if errors.Is(err, fs.ErrNotExist) {
		return false, nil
	}
	if err != nil {
		return false, err
	}
	defer func() { _ = run.Close() }()
	body, err := readControlFile(run, runnerPark, ref.UID, runnerParkLimit)
	if errors.Is(err, fs.ErrNotExist) {
		return false, nil
	}
	if err != nil {
		return false, err
	}
	var note struct {
		Parked bool `json:"parked"`
	}
	if json.Unmarshal(body, &note) != nil || !note.Parked {
		return false, nil
	}
	if err := PublishControl(ctx, ref, wakeRunner, []byte("{}")); err != nil {
		return false, err
	}
	return true, nil
}

// controlLockWait is how long PublishControl waits for the control folder's lock (run.sh holds it for one write).
const controlLockWait = 2 * time.Second

// PublishControl writes name into the launch's control folder the way the runner and the host publish there
// (frostline_core.control_write; run.sh's teardown): under the folder's own lock, through a private temporary file renamed into
// place, following no link. A launch with no control folder, or one that is not private to the host user, is refused.
func PublishControl(ctx context.Context, ref ports.ControlRef, name string, body []byte) error {
	if !frameControlNameRE.MatchString(name) || strings.HasPrefix(name, ".") {
		return errControlFolder
	}
	run, err := openControlRun(ref)
	if err != nil {
		return err
	}
	defer func() { _ = run.Close() }() // the last descriptor of the folder: its lock ends with it
	dir := int(run.Fd())
	bounded, cancel := context.WithTimeout(ctx, controlLockWait)
	defer cancel()
	if lockErr := lockwait.Lock(bounded, dir, unix.LOCK_EX); lockErr != nil {
		return fmt.Errorf("lock the control folder: %w", lockErr)
	}
	tmp := "." + name + ".tmp"
	if rmErr := unix.Unlinkat(dir, tmp, 0); rmErr != nil && !errors.Is(rmErr, unix.ENOENT) {
		return fmt.Errorf("clear %s: %w", tmp, rmErr)
	}
	fd, err := unix.Openat(dir, tmp, unix.O_WRONLY|unix.O_CREAT|unix.O_EXCL|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0o600)
	if err != nil {
		return fmt.Errorf("create %s: %w", tmp, err)
	}
	file := os.NewFile(uintptr(fd), tmp)
	_, werr := file.Write(body)
	if cerr := file.Close(); werr != nil || cerr != nil {
		_ = unix.Unlinkat(dir, tmp, 0)
		return fmt.Errorf("write %s: %w", tmp, errors.Join(werr, cerr))
	}
	if err := unix.Renameat(dir, tmp, dir, name); err != nil {
		return fmt.Errorf("publish %s: %w", name, err)
	}
	return nil
}
