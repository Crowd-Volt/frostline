package hostfacts

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"slices"
	"sync/atomic"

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
	// parsed is the last LiveDevices' parse of each record, by key. An entry is reused only for a record whose bytes are equal
	// to the ones it was parsed from, so a record that changed, appeared or went away is never answered from it. The map is
	// never written after it is published: each LiveDevices builds a new one.
	parsed atomic.Pointer[map[string]parsedRecord]
}

// parsedRecord is one record's bytes and what status.ParseSession made of them (nil: they do not parse). The session is shared
// by every LiveDevices that reuses it and is only read.
type parsedRecord struct {
	session *status.Session
	raw     []byte
}

// parse is status.ParseSession(raw), reused from last when the record's bytes are the same as the ones last parsed.
func parse(last map[string]parsedRecord, key string, raw json.RawMessage) parsedRecord {
	if was, ok := last[key]; ok && bytes.Equal(was.raw, raw) {
		return was
	}
	session, err := status.ParseSession(raw)
	if err != nil {
		session = nil
	}
	return parsedRecord{session: session, raw: bytes.Clone(raw)}
}

func (d *DeviceScope) supervised(s *status.Session) bool {
	if d.alive != nil {
		return d.alive(s)
	}
	return status.SupervisorAlive(s, SupervisorLiveness(s.PID, s.Ino))
}

// pyTrue is Python's truth of a JSON value; an absent member is false.
func pyTrue(raw json.RawMessage) bool {
	switch string(raw) {
	case "", "null", "false", "0", "0.0", `""`, "[]", "{}":
		return false
	}
	return true
}

// LiveDevices is how many session records, the runtime's background devices apart, have a live supervisor.
func (d *DeviceScope) LiveDevices(ctx context.Context) (int, error) {
	records, err := d.Book.Sessions(ctx)
	if err != nil {
		return 0, fmt.Errorf("list the sessions: %w", err)
	}
	var last map[string]parsedRecord
	if p := d.parsed.Load(); p != nil {
		last = *p
	}
	next := make(map[string]parsedRecord, len(records))
	up := 0
	for key, raw := range records {
		rec := parse(last, key, raw)
		next[key] = rec
		session := rec.session
		if session == nil || slices.Contains(internalDevices, key) || session.State == "ended" || session.State == "failed" {
			continue
		}
		if d.supervised(session) {
			up++
		}
	}
	d.parsed.Store(&next)
	return up, nil
}

// internalDevices are the runtime's own chores, never a device of the caller's.
var internalDevices = []string{"bgcache", "bgls"} //nolint:gochecknoglobals // a fixed list

// Current is the run device runs now: its session record's id, and whether it is live (not ended or failed, its supervisor up).
// A device with no record, or one that cannot be read, runs nothing.
func (d *DeviceScope) Current(ctx context.Context, device string) (string, bool) {
	if device == "" {
		return "", false
	}
	data, err := sessionRecord(ctx, d.Book, model.DeviceID(device))
	if err != nil {
		return "", false
	}
	s, err := status.ParseSession(data)
	if err != nil {
		return "", false
	}
	return s.ID, s.State != "ended" && s.State != "failed" && d.supervised(s)
}

// PlainDevice is where a call that names no device acts when the solo session is not live: the live device a plain `up` moved to
// because only tool devices were up (L4-0232 c; its record says plain_moved), the newest by t_up when there are several. "" is
// the solo session, as before.
func (d *DeviceScope) PlainDevice(ctx context.Context) (string, error) {
	records, err := d.Book.Sessions(ctx)
	if err != nil {
		return "", fmt.Errorf("list the sessions: %w", err)
	}
	live := func(raw json.RawMessage) *status.Session {
		s, err := status.ParseSession(raw)
		if err != nil || s.State == "ended" || s.State == "failed" || !d.supervised(s) {
			return nil
		}
		return s
	}
	if raw, ok := records[SoloSessionKey]; ok && live(raw) != nil {
		return "", nil
	}
	best, bestUp := "", 0.0
	for key, raw := range records {
		if key == SoloSessionKey || slices.Contains(internalDevices, key) || live(raw) == nil {
			continue
		}
		var mark struct {
			Moved json.RawMessage `json:"plain_moved"`
			Up    float64         `json:"t_up"`
		}
		if json.Unmarshal(raw, &mark) != nil || !pyTrue(mark.Moved) {
			continue
		}
		if best == "" || mark.Up > bestUp || mark.Up == bestUp && key > best {
			best, bestUp = key, mark.Up
		}
	}
	return best, nil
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
