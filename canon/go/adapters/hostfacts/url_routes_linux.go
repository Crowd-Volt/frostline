package hostfacts

import (
	"encoding/json"
	"io"
	"os"
	"path/filepath"
	"syscall"

	"frostline/domain/observe"
)

// URLRoutes is what the running app advertises to a caller: the custom URL
// schemes in its Info.plist, and the session's fixture routes that use one of
// them. Anything that cannot be read gives empty lists, never an error, as the
// Python look does: the answer is advice, not evidence.
func (s *ObservationSession) URLRoutes() (schemes, fixture []string) {
	schemes = []string{}
	if data, err := readAppPlist(&s.session); err == nil {
		schemes = observe.URLSchemes(data)
	}
	var routes []string
	if s.session.FixtureRoutes != "" && json.Unmarshal([]byte(s.session.FixtureRoutes), &routes) != nil {
		routes = nil
	}
	return schemes, observe.FixtureRoutes(routes, schemes)
}

// readAppPlist reads the installed bundle's Info.plist. The directory comes from the host session
// record and must be a direct child of the host's frostline-apps directory; every directory on the
// way is pinned without following links, and the file must be a lone regular file of the host user.
func readAppPlist(session *ControlSession) ([]byte, error) {
	apps := filepath.Join(session.Endpoint.Root, "frostline-apps")
	name := session.AppName
	if !filepath.IsAbs(session.AppDir) || filepath.Clean(session.AppDir) != session.AppDir || filepath.Dir(session.AppDir) != apps ||
		name == "." || !filepath.IsLocal(name) || filepath.Base(name) != name {
		return nil, ErrRefLocation
	}
	uid := session.Endpoint.UID
	state, err := os.Open(session.Endpoint.Root) //nolint:gosec // the host state root named by the service configuration
	if err != nil {
		return nil, err //nolint:wrapcheck // the caller drops the cause
	}
	defer func() { _ = state.Close() }()
	dir := state
	for _, part := range []string{"frostline-apps", filepath.Base(session.AppDir), "expanded", name} {
		next, openErr := openShotDirectory(dir, part, uid)
		if dir != state {
			_ = dir.Close() // the parent is no longer needed once the child is pinned
		}
		if openErr != nil {
			return nil, openErr
		}
		dir = next
	}
	defer func() { _ = dir.Close() }()
	fd, err := syscall.Openat(int(dir.Fd()), "Info.plist", syscall.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK|syscall.O_CLOEXEC, 0)
	if err != nil {
		return nil, err //nolint:wrapcheck // the caller drops the cause
	}
	file := os.NewFile(uintptr(fd), "Info.plist")
	defer func() { _ = file.Close() }()
	if !ownedRegular(fd, uid) {
		return nil, errShotDirectory
	}
	data, err := io.ReadAll(io.LimitReader(file, observe.MaxPlistBytes+1))
	if err != nil || len(data) > observe.MaxPlistBytes {
		return nil, ErrInvalidRefFrame
	}
	return data, nil
}
