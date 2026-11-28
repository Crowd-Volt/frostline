package hostfacts

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"

	"frostline/internal/strictjson"
)

const statusSessionLimit = 1 << 20

var errStatusSession = errors.New("untrusted host status session record")

// ErrStatusOwner means the named caller does not own the selected run.
var ErrStatusOwner = errors.New("device status is private to its owner")

// StatusSession is the host-owned portion of a legacy session. The run owner
// is read from the matching run's owner record, never a field in session.json.
type StatusSession struct {
	ID      string `json:"id"`
	Run     string `json:"run"`
	Device  string `json:"device"`
	State   string `json:"state"`
	BootID  string `json:"boot_id"`
	Variant string `json:"variant"`
	Owner   string `json:"-"`
	Raw     []byte `json:"-"` // the record as read, for the status domain's own decoding
	PID     int    `json:"supervisor_pid"`
}

// StatusReads is where a status read finds its records: the state folder, the ownership store and the session store.
type StatusReads struct {
	Owners   OwnerBook
	Sessions SessionBook
	State    string
}

// ReadStatusSession reads a bounded session record from the session store and the corresponding run owner.
// An absent session wraps os.ErrNotExist. A named team caller must match the run owner before any fields are returned.
func (h *StatusReads) ReadStatusSession(ctx context.Context, device, account string) (StatusSession, error) {
	if !deviceRE.MatchString(device) {
		return StatusSession{}, errStatusSession
	}
	if !filepath.IsAbs(h.State) || filepath.Clean(h.State) != h.State || h.State == "/" {
		return StatusSession{}, errStatusSession
	}
	if h.Sessions == nil {
		return StatusSession{}, ErrNoSessionBook
	}
	key := device
	if device == "solo" {
		key = SoloSessionKey
	}
	raw, found, err := h.Sessions.SessionDoc(ctx, key)
	if err != nil {
		return StatusSession{}, fmt.Errorf("read host status session: %w", err)
	}
	if !found {
		return StatusSession{}, fmt.Errorf("host status session %s: %w", device, os.ErrNotExist)
	}
	var session StatusSession
	if int64(len(raw)) > statusSessionLimit || strictjson.Validate(raw) != nil || json.Unmarshal(raw, &session) != nil {
		return StatusSession{}, errStatusSession
	}
	session.Raw = raw
	if session.ID == "" || session.State == "" || session.PID < 0 || session.Device != device && (device != "solo" || session.Device != "") ||
		session.ID == "." || session.ID == ".." || strings.ContainsAny(session.ID, "/\x00") ||
		session.Run != filepath.Join(h.State, "runs", session.ID) {
		return StatusSession{}, errStatusSession
	}

	if h.Owners == nil {
		return StatusSession{}, ErrNoOwnerBook
	}
	owner, found, err := h.Owners.RunOwner(ctx, session.ID)
	if err != nil {
		return StatusSession{}, fmt.Errorf("owner of run %s: %w", session.ID, err)
	}
	if !found {
		if account != "" {
			return StatusSession{}, ErrStatusOwner
		}
		return session, nil // Single-user runs have no owner.
	}
	if account != "" && owner != account {
		return StatusSession{}, ErrStatusOwner
	}
	session.Owner = owner
	return session, nil
}
