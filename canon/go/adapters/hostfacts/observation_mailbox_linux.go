package hostfacts

import (
	"context"
	"crypto/rand"
	"errors"
	"fmt"
	"os"
	"strconv"
	"strings"
	"syscall"

	"frostline/adapters/ax"
	"frostline/domain/lifecycle"
	"frostline/domain/model"
	"frostline/internal/lockwait"
)

// textSequence is the device's text command numbering on the host's own state folder: the lock and the counter the CLI and
// the resident worker share, so a command is numbered once however many write.
type textSequence struct {
	dir     *os.File
	counter string
	uid     uint32
}

func openTextSequence(session *ControlSession, device model.DeviceID) (*textSequence, error) {
	counter := "text-" + string(session.ID) + ".n"
	if !plainName(counter) {
		return nil, errShotDirectory
	}
	dir, err := openDeviceState(session.Endpoint.Root, session.Endpoint.UID, device)
	if err != nil {
		return nil, err
	}
	return &textSequence{dir: dir, uid: session.Endpoint.UID, counter: counter}, nil
}

func (t *textSequence) close() { _ = t.dir.Close() }

// Hold takes text.lock, waiting for its holder without polling and without outliving ctx.
func (t *textSequence) Hold(ctx context.Context) (func(), error) {
	fd, err := syscall.Openat(int(t.dir.Fd()), "text.lock", syscall.O_RDWR|syscall.O_CREAT|syscall.O_NOFOLLOW|syscall.O_CLOEXEC, 0o600)
	if err != nil {
		return nil, fmt.Errorf("open the text lock: %w", err)
	}
	if !ownedRegular(fd, t.uid) {
		_ = syscall.Close(fd)
		return nil, errShotDirectory
	}
	if err := lockwait.Lock(ctx, fd, syscall.LOCK_EX); err != nil {
		_ = syscall.Close(fd) // an abandoned wait gives the lock back when the file's last descriptor closes
		return nil, fmt.Errorf("take the text lock: %w", err)
	}
	return func() { _ = syscall.Close(fd) }, nil
}

// Counter is the saved number, or 1 when there is none or it is not a number (as the legacy writer treats it).
func (t *textSequence) Counter() (int, error) {
	body, err := readRefDoc(t.dir, t.counter, t.uid)
	if errors.Is(err, os.ErrNotExist) {
		return 1, nil
	}
	if err != nil {
		return 0, err
	}
	n, parseErr := strconv.Atoi(strings.TrimSpace(string(body)))
	if parseErr != nil || n < 1 || n > 2147483646 {
		return 1, nil //nolint:nilerr // an unreadable counter starts again, as the legacy writer's does
	}
	return n, nil
}

// SetCounter replaces the saved number whole.
func (t *textSequence) SetCounter(n int) error { return writeCounter(t.dir, t.counter, int64(n)) }

// writeCounter replaces one counter file of the device's state folder whole, through a staged file, so a reader sees the old
// number or the new one.
func writeCounter(dir *os.File, name string, v int64) error {
	if !plainName(name) {
		return errShotDirectory
	}
	fd := int(dir.Fd())
	stage := ".counter-" + rand.Text()
	staged, err := syscall.Openat(fd, stage, syscall.O_WRONLY|syscall.O_CREAT|syscall.O_EXCL|syscall.O_NOFOLLOW|syscall.O_CLOEXEC, 0o600)
	if err != nil {
		return fmt.Errorf("stage the counter %s: %w", name, err)
	}
	defer func() { _ = syscall.Unlinkat(fd, stage) }()
	file := os.NewFile(uintptr(staged), stage)
	_, writeErr := file.WriteString(strconv.FormatInt(v, 10))
	if err = errors.Join(writeErr, file.Close()); err != nil {
		return fmt.Errorf("stage the counter %s: %w", name, err)
	}
	if err = syscall.Renameat(fd, stage, fd, name); err != nil {
		return fmt.Errorf("publish the counter %s: %w", name, err)
	}
	return nil
}

// openMailbox pins the session's frames folder and its text numbering. The caller closes both with the returned func.
func (s *ObservationSession) openMailbox(ctx context.Context) (*ax.Mailbox, func(), error) {
	dir, err := OpenFrames(ctx, s.state, s.uid, &s.session)
	if err != nil {
		return nil, nil, err
	}
	sequence, err := openTextSequence(&s.session, s.device)
	if err != nil {
		_ = dir.Close()
		return nil, nil, err
	}
	return &ax.Mailbox{Dir: dir, Seq: sequence, Alive: s.hostedAlive}, func() { sequence.close(); _ = dir.Close() }, nil
}

// hostedAlive says whether the process that the device calls pid is running.
func (s *ObservationSession) hostedAlive(pid int) bool {
	if lifecycle.OwnLocalhost(s.session.Variant) {
		return processOf(&s.session, int64(pid)) != 0
	}
	return processAlive(pid)
}

// processAlive says whether pid is running: signal 0 finds it, and a process of another account (EPERM) is running too.
func processAlive(pid int) bool {
	err := syscall.Kill(pid, 0)
	return err == nil || errors.Is(err, syscall.EPERM)
}
