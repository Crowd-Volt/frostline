package hostfacts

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
	"syscall"

	"golang.org/x/sys/unix"

	"frostline/domain/model"
	"frostline/ports"
)

// frame is a device's frame-step control as `frostline frame` uses it: the host-owned control folder control/<launch>/ pinned
// once, and every name in it opened beneath that descriptor without following a link. The runner is the folder's other party;
// nothing the device writes is read here.

const (
	// framePNGMax is the largest frame a copy reads: 4096 x 4096 RGB is 48 MB before compression.
	framePNGMax = 80 << 20
	// frameFrames is the most frames a freeze names (frame k is f%05d.png).
	frameFrames = 100000
)

var frameControlNameRE = regexp.MustCompile(`^\.?[A-Za-z0-9][A-Za-z0-9._-]{0,200}$`)

type frame struct {
	run     *os.File
	state   string
	session ControlSession
	uid     uint32
}

// OpenFrame opens the frame control of a device. It reads the session record and pins the control folder; it does not ask the
// device's observer, which cannot answer while a freeze holds the clock.
func OpenFrame(state string, uid uint32, owners StateBook) ports.FrameOpener {
	return func(ctx context.Context, device model.DeviceID) (ports.Frame, error) {
		session, err := ReadControlSession(ctx, state, uid, device, owners)
		if err != nil {
			return nil, ClassifyRead(err)
		}
		f := &frame{session: session, state: state, uid: uid}
		if run, rerr := openControlRun(&f.session, uid); rerr == nil {
			f.run = run
		}
		return f, nil
	}
}

func (f *frame) Owner() model.Owner { return f.session.Owner }

func (f *frame) HasLaunch() bool { return f.session.Launch.name != "" }

func (f *frame) HasControl() bool { return f.run != nil }

func (f *frame) Close() {
	if f.run != nil {
		_ = f.run.Close()
		f.run = nil
	}
}

func (f *frame) DisplayStep(ctx context.Context) (bool, error) {
	dir, err := OpenFrames(ctx, f.state, f.uid, &f.session)
	if err != nil {
		return false, fmt.Errorf("pin the frames folder: %w", err)
	}
	defer func() { _ = dir.Close() }()
	ok, err := dir.Exists(ctx, "display.step")
	if err != nil {
		return false, fmt.Errorf("look for display.step: %w", err)
	}
	return ok, nil
}

func (f *frame) check(name string) error {
	if f.run == nil {
		return fs.ErrNotExist
	}
	if !frameControlNameRE.MatchString(name) {
		return errShotDirectory
	}
	return nil
}

func (f *frame) Read(name string, limit int) ([]byte, error) {
	if err := f.check(name); err != nil {
		return nil, err
	}
	data, err := readControlFile(f.run, name, f.uid, limit)
	if err != nil {
		var pe *fs.PathError
		if errors.As(err, &pe) && errors.Is(pe.Err, fs.ErrNotExist) || errors.Is(err, fs.ErrNotExist) {
			return nil, fs.ErrNotExist
		}
		return nil, err
	}
	return data, nil
}

func (f *frame) Exists(name string) bool {
	if f.check(name) != nil {
		return false
	}
	var st unix.Stat_t
	return unix.Fstatat(int(f.run.Fd()), name, &st, unix.AT_SYMLINK_NOFOLLOW) == nil
}

func (f *frame) ModTime(name string) (int64, bool) {
	if f.check(name) != nil {
		return 0, false
	}
	var st unix.Stat_t
	if unix.Fstatat(int(f.run.Fd()), name, &st, unix.AT_SYMLINK_NOFOLLOW) != nil {
		return 0, false
	}
	return st.Mtim.Nano(), true
}

func (f *frame) Create(name string, data []byte) error {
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

func (f *frame) Link(from, to string) error {
	if err := errors.Join(f.check(from), f.check(to)); err != nil {
		return err
	}
	if err := unix.Linkat(int(f.run.Fd()), from, int(f.run.Fd()), to, 0); err != nil {
		return fmt.Errorf("link %s: %w", to, err)
	}
	return nil
}

func (f *frame) Rename(from, to string) error {
	if err := errors.Join(f.check(from), f.check(to)); err != nil {
		return err
	}
	if err := unix.Renameat(int(f.run.Fd()), from, int(f.run.Fd()), to); err != nil {
		return fmt.Errorf("rename %s: %w", from, err)
	}
	return nil
}

func (f *frame) Remove(name string) error {
	if err := f.check(name); err != nil {
		return err
	}
	if err := unix.Unlinkat(int(f.run.Fd()), name, 0); err != nil {
		return fmt.Errorf("remove %s: %w", name, err)
	}
	return nil
}

func (f *frame) Lock(name string) (func(), bool, error) {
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

func (f *frame) Alive() ports.Aliveness {
	switch runnerAlive(&f.session, f.uid) {
	case aliveYes:
		return ports.AliveYes
	case aliveNo:
		return ports.AliveNo
	case aliveUnknown:
	}
	return ports.AliveUnknown
}

func (f *frame) Hold() (json.RawMessage, bool) {
	if f.run == nil {
		return nil, false
	}
	_, doc, held := frameStepFind(f.run, &f.session, f.uid)
	return doc, held && doc != nil
}

// PNG is frame k of a freeze: the folder and the file are named here, never by a reply, opened without following links, and a
// regular file of the host user whose size is bounded and which starts with the PNG magic.
func (f *frame) PNG(id string, k int) []byte {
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
	if syscall.Fstat(fd, &st) != nil || st.Mode&syscall.S_IFMT != syscall.S_IFREG || st.Uid != f.uid || st.Size > framePNGMax {
		return nil
	}
	data, err := io.ReadAll(io.LimitReader(file, framePNGMax+1))
	if err != nil || len(data) > framePNGMax || !bytes.HasPrefix(data, []byte("\x89PNG")) {
		return nil
	}
	return data
}
