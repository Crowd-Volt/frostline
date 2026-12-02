package hostfacts

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"time"

	"frostline/domain/model"
	"frostline/domain/status"
	"frostline/ports"
)

// ScopeBook is the store API the device scope reads sessions through.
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
