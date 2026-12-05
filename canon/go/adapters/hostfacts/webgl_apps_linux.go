package hostfacts

import (
	"bytes"
	"context"
	"crypto/rand"
	"errors"
	"fmt"
	"io"
	"os"
	"regexp"
	"syscall"

	"frostline/domain/lifecycle"
)

// bundleName is a bundle id that is one plain file name.
var bundleName = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._-]{0,200}$`)

// webGLRows is the folder of the rows, in the agent folder; frostline_core._webgl_saved reads them at `up`.
const webGLRows = "webgl-apps"

// The word a row holds: none for an app that asked for WebGL, or the setting a caller gave `up`.
const (
	webGLSetOn  = "on"
	webGLSetOff = "off"
)

// WebGLApps keeps each app's saved WebGL setting under the box's state folder, one file per bundle id in
// frostline-agent/webgl-apps. Every folder on the way is pinned and no link is followed.
type WebGLApps struct {
	State string
	UID   uint32
}

// AskedForWebGL files that bundleID asked for WebGL. A row it already has stays as it is; takes is false when that row
// is a caller's off, so no later up takes WebGL.
func (a WebGLApps) AskedForWebGL(_ context.Context, bundleID string) (takes bool, err error) {
	folder, err := a.rows(bundleID, true)
	if err != nil {
		return false, err
	}
	defer func() { _ = folder.Close() }()
	flags := syscall.O_CREAT | syscall.O_EXCL | syscall.O_WRONLY | syscall.O_NOFOLLOW | syscall.O_CLOEXEC
	fd, err := syscall.Openat(int(folder.Fd()), bundleID, flags, 0o644)
	if errors.Is(err, syscall.EEXIST) {
		word, readErr := a.word(folder, bundleID)
		if readErr != nil {
			return false, fmt.Errorf("file %s: %w", bundleID, readErr)
		}
		return word != webGLSetOff, nil
	}
	if err != nil {
		return false, fmt.Errorf("file %s: %w", bundleID, err)
	}
	return true, syscall.Close(fd) //nolint:wrapcheck // nothing was written
}

// SetWebGL saves the setting a caller gave `up`, over whatever the app's row held. The row is replaced in one rename.
func (a WebGLApps) SetWebGL(bundleID string, on bool) error {
	folder, err := a.rows(bundleID, true)
	if err != nil {
		return err
	}
	defer func() { _ = folder.Close() }()
	word := webGLSetOff
	if on {
		word = webGLSetOn
	}
	dir, stage := int(folder.Fd()), ".set-"+rand.Text() // a bundle id never starts with a dot
	fd, err := syscall.Openat(dir, stage, syscall.O_CREAT|syscall.O_EXCL|syscall.O_WRONLY|syscall.O_NOFOLLOW|syscall.O_CLOEXEC, 0o644)
	if err != nil {
		return fmt.Errorf("save the WebGL setting of %s: %w", bundleID, err)
	}
	file := os.NewFile(uintptr(fd), stage)
	_, err = file.WriteString(word)
	if err = errors.Join(err, file.Close()); err == nil {
		err = syscall.Renameat(dir, stage, dir, bundleID)
	}
	if err != nil {
		_ = syscall.Unlinkat(dir, stage)
		return fmt.Errorf("save the WebGL setting of %s: %w", bundleID, err)
	}
	return nil
}

// WebGLSetting is bundleID's saved setting. An app with none, and a row that cannot be read as one, has found false.
func (a WebGLApps) WebGLSetting(bundleID string) (setting lifecycle.WebGLSetting, found bool) {
	folder, err := a.rows(bundleID, false)
	if err != nil {
		return setting, false
	}
	defer func() { _ = folder.Close() }()
	word, err := a.word(folder, bundleID)
	if err != nil {
		return setting, false
	}
	switch word {
	case "":
		return lifecycle.WebGLSetting{On: true, By: lifecycle.WebGLLearned}, true
	case webGLSetOn:
		return lifecycle.WebGLSetting{On: true, By: lifecycle.WebGLSet}, true
	case webGLSetOff:
		return lifecycle.WebGLSetting{By: lifecycle.WebGLSet}, true
	}
	return setting, false
}

// The runner's line for a launch with WebGL on (launch.py webgl_decision), and how much of its stdout is read for it:
// it is printed before the app starts.
const (
	webGLLaunchLine = "webgl: WKWebView WebGL on"
	webGLLaunchHead = 1 << 20
)

// LaunchWebGL reads the launcher's stdout of the run (run/launch.stdout), pinned as every run record. The file is in
// the run folder, so a forged line does no more than word the app's own status.
func (a WebGLApps) LaunchWebGL(run string) (on, known bool) {
	folder, _, err := refFrameDir(&ControlSession{Run: run, Endpoint: ControlEndpoint{Root: a.State, UID: a.UID}})
	if err != nil {
		return false, false
	}
	defer func() { _ = folder.Close() }()
	records, err := openShotDirectory(folder, "run", a.UID)
	if err != nil {
		return false, false
	}
	defer func() { _ = records.Close() }()
	fd, err := syscall.Openat(int(records.Fd()), "launch.stdout", syscall.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK|syscall.O_CLOEXEC, 0)
	if err != nil {
		return false, false
	}
	file := os.NewFile(uintptr(fd), "launch.stdout")
	defer func() { _ = file.Close() }()
	var st syscall.Stat_t
	if syscall.Fstat(fd, &st) != nil || st.Mode&syscall.S_IFMT != syscall.S_IFREG || st.Uid != a.UID {
		return false, false
	}
	head, err := io.ReadAll(io.LimitReader(file, webGLLaunchHead))
	if err != nil {
		return false, false
	}
	return bytes.HasPrefix(head, []byte(webGLLaunchLine)) || bytes.Contains(head, []byte("\n"+webGLLaunchLine)), true
}

// rows pins the folder of the rows for bundleID, making it first when made is true.
func (a WebGLApps) rows(bundleID string, made bool) (*os.File, error) {
	if !bundleName.MatchString(bundleID) {
		return nil, fmt.Errorf("bundle id %q is no file name", bundleID)
	}
	agent, err := openDeviceState(a.State, a.UID, "")
	if err != nil {
		return nil, fmt.Errorf("pin the agent folder: %w", err)
	}
	defer func() { _ = agent.Close() }()
	if made {
		if err = syscall.Mkdirat(int(agent.Fd()), webGLRows, 0o755); err != nil && !errors.Is(err, syscall.EEXIST) {
			return nil, fmt.Errorf("make the WebGL apps folder: %w", err)
		}
	}
	folder, err := openShotDirectory(agent, webGLRows, a.UID)
	if err != nil {
		return nil, fmt.Errorf("pin the WebGL apps folder: %w", err)
	}
	return folder, nil
}

// word reads a row: a lone regular file of the host user's, of a few bytes.
func (a WebGLApps) word(folder *os.File, bundleID string) (string, error) {
	fd, err := syscall.Openat(int(folder.Fd()), bundleID, syscall.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK|syscall.O_CLOEXEC, 0)
	if err != nil {
		return "", fmt.Errorf("open the row: %w", err)
	}
	file := os.NewFile(uintptr(fd), bundleID)
	defer func() { _ = file.Close() }()
	if !ownedRegular(fd, a.UID) {
		return "", errors.New("the row is not a lone file of the host user's")
	}
	raw, err := io.ReadAll(io.LimitReader(file, 8))
	if err != nil {
		return "", fmt.Errorf("read the row: %w", err)
	}
	return string(raw), nil
}
