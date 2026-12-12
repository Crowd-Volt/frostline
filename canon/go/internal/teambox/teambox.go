// Package teambox tells a team box from a box of one account, wherever the caller runs (frostline_config.team_box).
package teambox

import (
	"encoding/json"
	"errors"
	"io/fs"
	"os"
)

const (
	// File is where a team box keeps its membership record (written by its arbiter alone); a box without it is one account's.
	File = "/etc/frostline/team.json"
	// NamespaceRecord is the namespace service's record of the account. The core runs in the account's namespace, whose
	// /etc/frostline holds no team.json: there the record's `team` says which box this is.
	NamespaceRecord = "/etc/frostline/userns.json"
)

// Is is frostline_config.team_box: the namespace record (record) when there is one, else the membership record on the host
// (team). A record that is there and cannot be read, or is not an object, says "team"; so does a `team` that is not a boolean
// (the service writes one; Python's truth would read 0 as not a team, this fails closed).
func Is(record, team string) bool {
	data, err := os.ReadFile(record) //nolint:gosec // G304: the namespace service's fixed record (or a test's), never a caller's path
	if err == nil {
		var rec map[string]json.RawMessage
		if json.Unmarshal(data, &rec) != nil || rec == nil {
			return true
		}
		raw, ok := rec["team"]
		if !ok {
			return false
		}
		var is bool
		return json.Unmarshal(raw, &is) != nil || is
	}
	if !errors.Is(err, fs.ErrNotExist) {
		return true
	}
	_, err = os.Lstat(team)
	return !errors.Is(err, fs.ErrNotExist)
}
