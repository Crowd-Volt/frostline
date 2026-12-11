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

// The store also keeps, per run, where that run's app logs are: the app-run folder its launch got (STATE/demoapp-launch/r/ID)
// and the device it ran on, as a run document of its own kind. The store keeps one session record per device, so without this a
// run can be read by `logs --run` only until its device's next `up` (root ruling 3: the store is the only authority; no run folder
// is asked).
//
// Only ids are kept, never a path. The kind is not one PutRunDoc takes: the transaction that writes a session record is its only
// writer.

const runLaunchDoc = "launch"

type launchRecord struct {
	Folder string `json:"folder"` // the app-run folder's id, never a path
	Device string `json:"device"`
	At     int64  `json:"at"`
}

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
// app-run folder that was another run's is no longer that run's: that run must not read what is in it now.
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
	now := s.opts.Now()
	doc, err := json.Marshal(launchRecord{Folder: launch, Device: device, At: now.UnixNano()})
	if err != nil {
		return fmt.Errorf("sqlite: app run of %s: %w", run, err)
	}
	if _, err := tx.ExecContext(ctx, `DELETE FROM run_docs WHERE kind = ? AND run_id <> ? AND json_extract(doc, '$.folder') = ?`,
		runLaunchDoc, run, launch); err != nil {
		return fmt.Errorf("sqlite: free app run %s: %w", launch, err)
	}
	return putRunDocTx(ctx, tx, run, runLaunchDoc, doc, now)
}

// RunLaunch is what the store says of run's launch: the app-run folder's id, the device, and when it was written down (a folder
// of that id made later is another launch's). found is false when no launch was written down.
func (s *Store) RunLaunch(ctx context.Context, run string) (launch, device string, recorded time.Time, found bool, err error) {
	if verr := ValidBootRun(run); verr != nil {
		return "", "", time.Time{}, false, fmt.Errorf("%w: run id %q", ErrRunDoc, run)
	}
	var text string
	err = s.reads().QueryRowContext(ctx, `SELECT doc FROM run_docs WHERE run_id = ? AND kind = ?`, run, runLaunchDoc).Scan(&text)
	switch {
	case errors.Is(err, sql.ErrNoRows):
		return "", "", time.Time{}, false, nil
	case err != nil:
		return "", "", time.Time{}, false, fmt.Errorf("sqlite: app run of %s: %w", run, err)
	}
	var kept launchRecord
	if json.Unmarshal([]byte(text), &kept) != nil || !launchID(kept.Folder) || kept.Device != soloDevice && !deviceRE.MatchString(kept.Device) || kept.At <= 0 {
		return "", "", time.Time{}, false, corrupt("app run of %s: %q", run, text)
	}
	return kept.Folder, kept.Device, time.Unix(0, kept.At), true, nil
}
