package hostfacts

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path/filepath"

	"frostline/adapters/guest"
	"frostline/domain/model"
	"frostline/domain/observe"
)

// URLRoutes is what the running app advertises to a caller: the custom URL
// schemes in its Info.plist, and the session's fixture routes that use one of
// them. Anything that cannot be read gives empty lists, never an error, as the
// Python look does: the answer is advice, not evidence.
func (s *ObservationSession) URLRoutes(ctx context.Context) (schemes, fixture []string) {
	schemes = []string{}
	if data, err := readAppPlist(ctx, &s.session); err == nil {
		schemes = observe.URLSchemes(data)
	}
	var routes []string
	if s.session.FixtureRoutes != "" && json.Unmarshal([]byte(s.session.FixtureRoutes), &routes) != nil {
		routes = nil
	}
	return schemes, observe.FixtureRoutes(routes, schemes)
}

// readAppPlist reads the installed bundle's Info.plist through adapters/guest (ruling 36: its bytes are a member's
// upload, whatever folder holds them). The bundle folder comes from the host session record and must be a direct
// child of the state's frostline-apps; it, expanded and the .app folder are pinned without links, owned by the host
// user and writable by no one else; the plist is a lone regular file of the host user that neither its group nor anyone
// else may write, read within one budget: two
// folder levels, one file, at most observe.MaxPlistBytes.
func readAppPlist(ctx context.Context, session *ControlSession) ([]byte, error) {
	name := session.AppName
	if name == "." || !filepath.IsLocal(name) || filepath.Base(name) != name {
		return nil, ErrRefLocation
	}
	uid := session.Endpoint.UID
	stateDir := model.NewHostPath(session.Endpoint.Root)
	fd, err := openControlDirectory(ctx, stateDir)
	if err != nil {
		return nil, err
	}
	state := os.NewFile(uintptr(fd), "state")
	defer func() { _ = state.Close() }()
	app, err := guest.OpenPathIn(ctx, state, stateDir, "frostline-apps", session.AppDir, uid)
	if err != nil {
		return nil, fmt.Errorf("pin app bundle: %w", err)
	}
	defer func() { _ = app.Close() }()
	b := &guest.Budget{Bytes: observe.MaxPlistBytes, Depth: 2, Files: 1}
	dir := app
	for _, part := range []string{"expanded", name} {
		next, subErr := dir.Sub(ctx, b, part)
		if dir != app {
			_ = dir.Close() // the parent is no longer needed once the child is pinned
		}
		if subErr != nil {
			return nil, fmt.Errorf("pin app bundle: %w", subErr)
		}
		if !next.Exclusive() {
			_ = next.Close()
			return nil, ErrRefLocation
		}
		dir = next
	}
	defer func() { _ = dir.Close() }()
	snap, err := dir.ReadFileIn(ctx, b, "Info.plist", observe.MaxPlistBytes)
	if err != nil {
		return nil, fmt.Errorf("read Info.plist: %w", err)
	}
	if snap.Source().Mode&0o022 != 0 { // a plist its group or anyone could have written (REVIEW-1614)
		return nil, ErrRefLocation
	}
	data, err := io.ReadAll(snap.Reader())
	if err != nil {
		return nil, fmt.Errorf("copy Info.plist: %w", err)
	}
	return data, nil
}
