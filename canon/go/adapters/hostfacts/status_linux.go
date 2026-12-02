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
	"frostline/ports"
)

const statusSessionLimit = 1 << 20

var errStatusSession = errors.New("untrusted host status session record")

// StatusSession is the host-owned portion of a legacy session.
type StatusSession = ports.StatusSession

// StatusReads is where a status read finds its records: the state folder and the session store.
type StatusReads struct {
	Sessions SessionBook
	State    string
}

// ReadStatusSession reads a bounded session record from the session store. An absent session wraps os.ErrNotExist.
func (h *StatusReads) ReadStatusSession(ctx context.Context, device string) (StatusSession, error) {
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

	return session, nil
}
