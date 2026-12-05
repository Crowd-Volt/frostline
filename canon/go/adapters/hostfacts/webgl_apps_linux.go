package hostfacts

import (
	"context"
	"errors"
	"fmt"
	"regexp"
	"syscall"
)

// bundleName is a bundle id that is one plain file name.
var bundleName = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._-]{0,200}$`)

// WebGLApps files the apps that asked for WebGL under the box's state folder, one empty file per bundle id in
// frostline-agent/webgl-apps, which `up` reads (frostline_core._webgl_learned). Every folder on the way is pinned and
// no link is followed.
type WebGLApps struct {
	State string
	UID   uint32
}

// AskedForWebGL files bundleID; filing it again changes nothing.
func (a WebGLApps) AskedForWebGL(_ context.Context, bundleID string) error {
	if !bundleName.MatchString(bundleID) {
		return fmt.Errorf("bundle id %q is no file name", bundleID)
	}
	agent, err := openDeviceState(a.State, a.UID, "")
	if err != nil {
		return fmt.Errorf("pin the agent folder: %w", err)
	}
	defer func() { _ = agent.Close() }()
	if err = syscall.Mkdirat(int(agent.Fd()), "webgl-apps", 0o755); err != nil && !errors.Is(err, syscall.EEXIST) {
		return fmt.Errorf("make the WebGL apps folder: %w", err)
	}
	folder, err := openShotDirectory(agent, "webgl-apps", a.UID)
	if err != nil {
		return fmt.Errorf("pin the WebGL apps folder: %w", err)
	}
	defer func() { _ = folder.Close() }()
	flags := syscall.O_CREAT | syscall.O_WRONLY | syscall.O_NOFOLLOW | syscall.O_NONBLOCK | syscall.O_CLOEXEC
	fd, err := syscall.Openat(int(folder.Fd()), bundleID, flags, 0o644)
	if err != nil {
		return fmt.Errorf("file %s: %w", bundleID, err)
	}
	return syscall.Close(fd) //nolint:wrapcheck // nothing was written
}
