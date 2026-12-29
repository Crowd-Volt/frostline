package hostfacts

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"path/filepath"
	"strings"
	"time"

	"frostline/domain/limits"
	"frostline/domain/model"
	"frostline/ports"
)

// oomReason begins the reason a session takes when the kernel ended its whole device at a memory ceiling (frostline_runs.OOM_REASON,
// which the supervisor and the stop hook write).
const oomReason = "out of memory:"

// MemoryKills implements ports.MemoryKills from the session store's record (never a file the device can write) and the unit's
// memory record its stop hook saved in the session's own controller folder (frostline_runs.unit_record).
type MemoryKills struct {
	Book  SessionBook
	State string
	UID   uint32
}

var _ ports.MemoryKills = MemoryKills{}

// Killed implements ports.MemoryKills. A device with no record has no kill; a record that cannot be read or decoded is an error.
func (k MemoryKills) Killed(ctx context.Context, device model.DeviceID) (ports.MemoryKill, bool, error) {
	data, err := sessionRecord(ctx, k.Book, device)
	if errors.Is(err, ErrNoControlSession) {
		return ports.MemoryKill{}, false, nil
	}
	if err != nil {
		return ports.MemoryKill{}, false, err
	}
	var rec struct { //nolint:govet // read order
		ID      string          `json:"id"`
		State   string          `json:"state"`
		Reason  string          `json:"reason"`
		Ended   json.RawMessage `json:"ended"`
		Unit    string          `json:"unit"`
		Variant json.RawMessage `json:"variant"`
		App     struct {
			Name string `json:"app_name"`
		} `json:"app"`
	}
	if err := json.Unmarshal(data, &rec); err != nil {
		return ports.MemoryKill{}, false, fmt.Errorf("decode host session: %w", err)
	}
	if rec.State != "ended" && rec.State != "failed" || !strings.HasPrefix(rec.Reason, oomReason) {
		return ports.MemoryKill{}, false, nil
	}
	kill := ports.MemoryKill{Session: rec.ID, App: strings.TrimSuffix(rec.App.Name, ".app")}
	_ = json.Unmarshal(rec.Variant, &kill.Variant) // of another shape: the default iOS
	var ended float64
	if json.Unmarshal(rec.Ended, &ended) == nil && ended > 0 && ended < 4e9 {
		whole, fraction := math.Modf(ended)
		kill.Ended = time.Unix(int64(whole), int64(fraction*1e9))
	}
	k.size(ctx, rec.Unit, &kill)
	return kill, true, nil
}

// size fills the kill's peak, limit and count from the unit's saved memory record, when there is one: the `unit-memory` row
// limits.CgroupRows makes of it (the one frostline limits and status read).
func (k MemoryKills) size(ctx context.Context, unit string, kill *ports.MemoryKill) {
	ctl, ok := ownController(k.State, unit)
	if !ok {
		return
	}
	b, err := readDeviceFile(ctx, k.State, k.UID, filepath.Join(ctl, "unit-cgroup.json"), recordLimit)
	if err != nil {
		return
	}
	var rec map[string]json.RawMessage
	if json.Unmarshal(b, &rec) != nil {
		return
	}
	rows := limits.CgroupRows(rec["cgroup"], "unit-cgroup.json")
	for i := range rows {
		row := &rows[i]
		if row.Name != "unit-memory" || row.Action != "killed" {
			continue
		}
		if row.Value != nil && *row.Value > 0 {
			kill.Peak = *row.Value
		}
		if row.Limit != nil && *row.Limit > 0 {
			kill.Limit = *row.Limit
		}
		kill.Kills = row.N
	}
}
