package sqlite

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"path"
	"strings"
	"time"

	"frostline/domain/lifecycle"
)

// A run's owner record also says where that run's app logs are: the app-run folder its launch got (STATE/demoapp-launch/r/ID)
// and the device it ran on. The store keeps one session record per device, so without this a run can be read by `logs --run` only
// until its device's next `up` (root ruling 3: the store is the only authority; no run folder is asked).
//
// Only ids are kept, never a path. The record counts only while the run's owner is the one it was written under: whoever changes
// the owner, this core or an older one after a rollback, voids it.

// soloDevice is the device a run of the solo session ran on, as the verbs name it.
const soloDevice = "solo"

// launchID says id can name an app-run folder: the shape of a run id.
func launchID(id string) bool { return runNameRE.MatchString(id) && !strings.Contains(id, "..") }

// childOf is the name of p when p is a folder directly in dir, "" otherwise.
func childOf(dir, p string) string {
	if p == "" || path.Dir(path.Clean(p)) != dir {
		return ""
	}
	if name := path.Base(path.Clean(p)); launchID(name) {
		return name
	}
	return ""
}

// recordLaunch writes down, in the transaction that writes the session record next of key, the app-run folder a launch got: only
// when this write changes it (cur is the record before it, nil for none), so a later write of the same record never moves it. An
// app-run folder that was another run's is no longer that run's: whoever owns it must not read what is in it now. A run with no
// owner record gets none.
func (s *Store) recordLaunch(ctx context.Context, tx *sql.Tx, key string, cur, next map[string]json.RawMessage, box []lifecycle.BoxState) error {
	if len(box) == 0 || cur != nil && jsonEqual(cur["app_run"], next["app_run"]) && jsonEqual(cur["run"], next["run"]) {
		return nil
	}
	text := func(field string) (v string) {
		if json.Unmarshal(next[field], &v) != nil {
			return ""
		}
		return v
	}
	state := path.Clean(string(box[0]))
	run := childOf(state+"/runs", text("run"))
	launch := childOf(state+"/demoapp-launch/r", text("app_run"))
	if run == "" || launch == "" {
		return nil
	}
	device := key
	if key == SoloSession {
		device = soloDevice
	}
	if _, err := tx.ExecContext(ctx, `UPDATE owners SET launch = '', launch_device = '', launch_owner = '', launched = 0
		WHERE launch = ? AND NOT (kind = 'run' AND name = ?)`, launch, run); err != nil {
		return fmt.Errorf("sqlite: free app run %s: %w", launch, err)
	}
	if _, err := tx.ExecContext(ctx, `UPDATE owners SET launch = ?, launch_device = ?, launch_owner = owner, launched = ?
		WHERE kind = 'run' AND name = ?`, launch, device, s.opts.Now().UnixNano(), run); err != nil {
		return fmt.Errorf("sqlite: record app run of %s: %w", run, err)
	}
	return nil
}

// RunLaunch is what the owner record of run says of its launch: the app-run folder's id, the device, and when it was written down
// (a folder of that id made later is another launch's). found is false when the run has no owner, no launch was written down, or
// its owner is no longer the one it was written under.
func (s *Store) RunLaunch(ctx context.Context, run string) (launch, device string, recorded time.Time, found bool, err error) {
	if verr := ValidOwnerRecord(OwnerRun, run, ""); verr != nil {
		return "", "", time.Time{}, false, verr
	}
	var at int64
	err = s.db.QueryRowContext(ctx, `SELECT launch, launch_device, launched FROM owners
		WHERE kind = 'run' AND name = ? AND launch <> '' AND launch_owner = owner`, run).Scan(&launch, &device, &at)
	switch {
	case errors.Is(err, sql.ErrNoRows):
		return "", "", time.Time{}, false, nil
	case err != nil:
		return "", "", time.Time{}, false, fmt.Errorf("sqlite: app run of %s: %w", run, err)
	case !launchID(launch) || device != soloDevice && !deviceRE.MatchString(device) || at <= 0:
		return "", "", time.Time{}, false, corrupt("app run of %s: %q on %q", run, launch, device)
	}
	return launch, device, time.Unix(0, at), true, nil
}
