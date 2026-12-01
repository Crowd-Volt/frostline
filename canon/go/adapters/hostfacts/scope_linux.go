package hostfacts

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"slices"
	"time"

	"frostline/domain/model"
	"frostline/domain/status"
	"frostline/ports"
)

// ScopeBook is the store API the scope stage reads sessions through.
type ScopeBook interface {
	SessionBook
	OwnerBook
	ports.RunDocBook
	Sessions(ctx context.Context) (map[string]json.RawMessage, error)
}

// DeviceScope answers service.Sessions from the host's own records.
type DeviceScope struct {
	Book  ScopeBook
	alive func(s *status.Session) bool // tests only; nil reads /proc
	State string
}

// OwnLive is frostline_core.own_live_devices: every device session that has not ended or failed and has a live
// supervisor, whose device account owns. Only account's own records are parsed: one that cannot be read fails this list, another member's never does. The solo session and the pool's unclaimed standby are nobody's.
func (d *DeviceScope) OwnLive(ctx context.Context, account string) ([]string, error) {
	records, err := d.Book.Sessions(ctx)
	if err != nil {
		return nil, fmt.Errorf("read sessions: %w", err)
	}
	var out []string
	for key, raw := range records {
		if key == SoloSessionKey {
			continue
		}
		owner, found, err := d.Book.DeviceOwner(ctx, key)
		if err != nil {
			return nil, fmt.Errorf("owner of device %s: %w", key, err)
		}
		if !found || owner != account {
			continue // another member's record is not read: it cannot fail this member's list
		}
		var record struct {
			Standby *struct {
				ClaimedAt json.RawMessage `json:"claimed_at"`
				Pool      json.RawMessage `json:"pool"`
			} `json:"standby"`
		}
		session, err := status.ParseSession(raw)
		if err != nil || json.Unmarshal(raw, &record) != nil {
			return nil, fmt.Errorf("session %s: %w", key, errStatusSession)
		}
		if record.Standby != nil && pyTrue(record.Standby.Pool) && !pyTrue(record.Standby.ClaimedAt) ||
			session.State == "ended" || session.State == "failed" || !d.supervised(session) {
			continue
		}
		out = append(out, key)
	}
	slices.Sort(out)
	return out, nil
}

func (d *DeviceScope) supervised(s *status.Session) bool {
	if d.alive != nil {
		return d.alive(s)
	}
	return status.SupervisorAlive(s, SupervisorLiveness(s.PID, s.ID), float64(time.Now().UnixNano())/1e9)
}

// pyTrue is Python's truth of a JSON value; an absent member is false.
func pyTrue(raw json.RawMessage) bool {
	switch string(raw) {
	case "", "null", "false", "0", "0.0", `""`, "[]", "{}":
		return false
	}
	return true
}

// Started reports whether the store has a session record for device, in any state.
func (d *DeviceScope) Started(ctx context.Context, device string) (bool, error) {
	_, found, err := d.Book.SessionDoc(ctx, device)
	if err != nil {
		return false, fmt.Errorf("session %s: %w", device, err)
	}
	return found, nil
}

// TimeScale is the time scale in device's session record (the solo record for ""); a record that names none runs at 1.
func (d *DeviceScope) TimeScale(ctx context.Context, device string) (model.TimeScale, error) {
	data, err := sessionRecord(ctx, d.Book, model.DeviceID(device))
	if errors.Is(err, ErrNoControlSession) {
		return 1, nil
	}
	if err != nil {
		return 1, err
	}
	var record struct {
		TimeScale struct {
			N model.TimeScale `json:"n"`
		} `json:"time_scale"`
	}
	if err = json.Unmarshal(data, &record); err != nil {
		return 1, fmt.Errorf("session %s: %w", device, err)
	}
	return max(record.TimeScale.N, 1), nil
}

// RunOwned reports whether device has a session whose run account owns.
func (d *DeviceScope) RunOwned(ctx context.Context, device, account string) (bool, error) {
	if account == "" {
		return false, nil
	}
	reads := &StatusReads{Owners: d.Book, Sessions: d.Book, State: d.State}
	session, err := reads.ReadStatusSession(ctx, device, account)
	switch {
	case err == nil:
		return session.Owner == account, nil
	case errors.Is(err, ErrStatusOwner), errors.Is(err, os.ErrNotExist):
		return false, nil
	}
	return false, err
}
