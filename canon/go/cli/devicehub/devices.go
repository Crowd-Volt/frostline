package devicehub

import (
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"sync"
	"time"
)

// device is one row of the hub's list: a named device of the caller's that the hub may show.
type device struct {
	ID      string // a UUID made from the name: stable across the sessions of one name
	Name    string
	Type    string // the device type's name, shown where serve-sim shows the runtime
	Width   int    // points
	Height  int
	Scale   float64
	Running bool
}

// deviceRow is the part of a `device list` row the hub reads.
type deviceRow struct {
	Device     *string `json:"device"`
	DeviceType *struct {
		Name   string  `json:"name"`
		Points []int   `json:"points"`
		Scale  float64 `json:"scale"`
	} `json:"device_type"`
	State    string `json:"state"`
	Internal bool   `json:"internal"`
	Orphaned bool   `json:"orphaned"`
}

// deviceUUID is the hub's id for a device name: the first 16 bytes of a SHA-256, formatted as a UUID of version 8 (RFC
// 9562's custom version), so T3 Code, which keys devices by a simulator UDID, can keep one.
func deviceUUID(name string) string {
	sum := sha256.Sum256([]byte("frostline device-hub device\x00" + name))
	b := sum[:16]
	b[6] = b[6]&0x0f | 0x80
	b[8] = b[8]&0x3f | 0x80
	return fmt.Sprintf("%x-%x-%x-%x-%x", b[0:4], b[4:6], b[6:8], b[8:10], b[10:16])
}

// parseDevices reads a `device list` reply into the hub's rows: named, not internal, not orphaned; only names when only
// is set. A device whose session ended is not listed: the hub starts no device (v1).
func parseDevices(reply []byte, only string) ([]device, error) {
	var list struct {
		Devices []deviceRow `json:"devices"`
	}
	if err := json.Unmarshal(reply, &list); err != nil {
		return nil, fmt.Errorf("read the device list: %w", err)
	}
	var out []device
	for _, row := range list.Devices {
		if row.Device == nil || *row.Device == "" || row.Internal || row.Orphaned || (only != "" && *row.Device != only) {
			continue
		}
		switch row.State {
		case "ended", "failed", "orphaned":
			continue
		}
		d := device{ID: deviceUUID(*row.Device), Name: *row.Device, Type: "iOS", Width: 402, Height: 874, Scale: 3, Running: true}
		if t := row.DeviceType; t != nil {
			if t.Name != "" {
				d.Type = t.Name
			}
			if len(t.Points) == 2 && t.Points[0] > 0 && t.Points[1] > 0 {
				d.Width, d.Height = t.Points[0], t.Points[1]
			}
			if t.Scale > 0 {
				d.Scale = t.Scale
			}
		}
		out = append(out, d)
	}
	return out, nil
}

// errNoDevice is an id or name the list does not hold.
var errNoDevice = errors.New("no such device: it is not running or this caller cannot see it")

// deviceList caches the list for a moment: a viewer's routes each look a device up, and one `device list` serves them all.
// The call runs without the lock and within timeout, and every route that needs the list meanwhile waits for that one
// call (or its own end), so a core or serve that stops answering fails the routes instead of holding them all.
type deviceList struct {
	at      time.Time
	read    func(ctx context.Context) ([]byte, error)
	now     func() time.Time
	pending *listCall // the call in flight; nil when none is
	only    string
	rows    []device
	timeout time.Duration
	mu      sync.Mutex
}

// listCall is one `device list` in flight; done closes when rows and err are set.
type listCall struct {
	done chan struct{}
	err  error
	rows []device
}

const listFresh = 2 * time.Second

func (l *deviceList) list(ctx context.Context, fresh bool) ([]device, error) {
	l.mu.Lock()
	if !fresh && !l.at.IsZero() && l.now().Sub(l.at) < listFresh {
		rows := l.rows
		l.mu.Unlock()
		return rows, nil
	}
	c := l.pending
	if c == nil {
		c = &listCall{done: make(chan struct{})}
		l.pending = c
		l.mu.Unlock()
		go l.fill(ctx, c)
	} else {
		l.mu.Unlock()
	}
	select {
	case <-c.done:
		return c.rows, c.err
	case <-ctx.Done():
		return nil, ctx.Err()
	}
}

// fill runs c: within l.timeout, and not cut short when the route that started it ends, since others may wait for it.
func (l *deviceList) fill(ctx context.Context, c *listCall) {
	ctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), l.timeout)
	defer cancel()
	reply, err := l.read(ctx)
	if err == nil {
		c.rows, err = parseDevices(reply, l.only)
	}
	if err != nil && ctx.Err() != nil {
		err = fmt.Errorf("device list did not answer in %s: %w", l.timeout, err)
	}
	c.err = err
	l.mu.Lock()
	if err == nil {
		l.rows, l.at = c.rows, l.now()
	}
	l.pending = nil
	l.mu.Unlock()
	close(c.done)
}

// find looks a device up by its id or its name; a value is only ever compared with the list, never used as a path.
func (l *deviceList) find(ctx context.Context, key string) (device, error) {
	for _, fresh := range []bool{false, true} {
		rows, err := l.list(ctx, fresh)
		if err != nil {
			return device{}, err
		}
		for _, d := range rows {
			if d.ID == key || d.Name == key {
				return d, nil
			}
		}
	}
	return device{}, errNoDevice
}
