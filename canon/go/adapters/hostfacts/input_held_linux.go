package hostfacts

import (
	"context"
	"errors"
	"fmt"
	"io"
	"os"
	"strconv"
	"strings"
	"syscall"

	"frostline/domain/model"
	"frostline/ports"
)

// InputHold is HeldClock for an input: on a frozen device it also says whether the input before is still unplayed. A
// take plays what it holds as it steps on by itself, so only a freeze can pile input up.
func InputHold(ctx context.Context, state string, uid uint32, device model.DeviceID, session *ControlSession) (hold ports.Hold, unplayed, held bool, err error) {
	hold, held = HeldClock(session, uid)
	if !held || hold.State != "frozen" {
		return hold, false, held, nil
	}
	if unplayed, err = UnplayedInput(ctx, state, uid, device, session); err != nil {
		return hold, false, held, fmt.Errorf("look for the frozen device's last input: %w", err)
	}
	return hold, unplayed, held, nil
}

// UnplayedInput says the device's last input plan has no result yet: the injector has not finished playing it. On a
// frozen device its events go out as frames are stepped, so a plan sent behind it would only wait. The plan counter is
// the host's (STATE/plan-SESSION.n, the next number); the result is the injector's file in the frames folder, so a device
// that forges one only lets more of its own input queue.
func UnplayedInput(ctx context.Context, state string, uid uint32, device model.DeviceID, session *ControlSession) (bool, error) {
	counter := "plan-" + string(session.ID) + ".n"
	if !plainName(counter) {
		return false, errShotDirectory
	}
	dir, err := openDeviceState(session.Endpoint.Root, session.Endpoint.UID, device)
	if err != nil {
		return false, err
	}
	defer func() { _ = dir.Close() }()
	body, err := readPlanCounter(dir, counter, session.Endpoint.UID)
	if errors.Is(err, os.ErrNotExist) {
		return false, nil // no plan was ever sent
	}
	if err != nil {
		return false, fmt.Errorf("read the plan counter: %w", err)
	}
	next, err := strconv.Atoi(strings.TrimSpace(string(body)))
	if err != nil || next < 2 {
		return false, nil //nolint:nilerr // an unreadable counter starts again, as the writers' does
	}
	frames, err := OpenFrames(ctx, state, uid, session)
	if err != nil {
		return false, fmt.Errorf("pin the frames folder: %w", err)
	}
	defer func() { _ = frames.Close() }()
	played, err := frames.Exists(ctx, "frostline-plan-result-"+strconv.Itoa(next-1)+".json")
	if err != nil {
		return false, fmt.Errorf("look for the last input's result: %w", err)
	}
	return !played, nil
}

// readPlanCounter reads the plan counter: a regular file of the host user's in the device's state folder. The Python tap
// writes it under the account's umask, so one the group may write is its normal shape (a strict read refused it).
func readPlanCounter(dir *os.File, name string, uid uint32) ([]byte, error) {
	fd, err := syscall.Openat(int(dir.Fd()), name, syscall.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK|syscall.O_CLOEXEC, 0)
	if err != nil {
		return nil, &os.PathError{Op: "open", Path: name, Err: err}
	}
	file := os.NewFile(uintptr(fd), name)
	defer func() { _ = file.Close() }()
	var st syscall.Stat_t
	if err = syscall.Fstat(fd, &st); err != nil || st.Uid != uid || st.Nlink != 1 || st.Mode&syscall.S_IFMT != syscall.S_IFREG || st.Mode&0o002 != 0 {
		return nil, errShotDirectory
	}
	body, err := io.ReadAll(io.LimitReader(file, 32))
	if err != nil {
		return nil, fmt.Errorf("read the plan counter: %w", err)
	}
	return body, nil
}
