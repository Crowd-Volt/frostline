// Package hostfacts reads the host's own records for the core: the session store, the run documents and the state folder.
package hostfacts

import (
	"context"
	"errors"
	"fmt"
	"regexp"

	"frostline/ports"
)

var (
	deviceRE = regexp.MustCompile(`^[0-9A-Za-z][0-9A-Za-z-]{0,63}$`)
)

// Host reads facts from the state folder.
type Host struct {
	State string // FROSTLINE_STATE
}

// OwnerBook is the box's one ownership authority: the core's service-only SQLite store (adapters/sqlite). Device code
// can read the state tree, so no record under it (an owner.json) is ever trusted for ownership.
type OwnerBook interface {
	DeviceOwner(ctx context.Context, device string) (owner string, found bool, err error)
	RunOwner(ctx context.Context, run string) (owner string, found bool, err error)
}

// SoloSessionKey is the session store's key of the solo session (adapters/sqlite SoloSession).
const SoloSessionKey = "@solo"

// storeKey is the session store key of device: the solo key for the session started without --device, which callers name ""
// or "solo" (ports.SoloDevice), else the device name.
func storeKey(device string) string {
	if device == "" || device == ports.SoloDevice {
		return SoloSessionKey
	}
	return device
}

// SessionBook is the box's one session authority: the core's SQLite store. A device's session record is never read from a
// file in the state tree (device code can read that tree).
type SessionBook interface {
	SessionDoc(ctx context.Context, key string) (doc []byte, found bool, err error)
}

// RunDocs is one run's documents of the store: the last-action record of its inputs and the keys it holds (service/tap).
type RunDocs struct {
	Book ports.RunDocBook
	Run  string // the run's id
}

func (d RunDocs) doc(ctx context.Context, kind ports.RunDocKind) []byte {
	doc, found, err := d.Book.RunDoc(ctx, d.Run, kind)
	if err != nil || !found {
		return nil
	}
	return doc
}

// LastAction is the run's last-action record, nil when it has none or the store cannot say.
func (d RunDocs) LastAction(ctx context.Context) []byte { return d.doc(ctx, ports.RunLastAction) }

// KeepAction replaces the run's last-action record.
func (d RunDocs) KeepAction(ctx context.Context, record []byte) error {
	return d.keep(ctx, ports.RunLastAction, record)
}

// HeldKeys is the run's held-key record, nil when it has none or the store cannot say.
func (d RunDocs) HeldKeys(ctx context.Context) []byte { return d.doc(ctx, ports.RunHeldKeys) }

// KeepHeldKeys replaces the run's held-key record.
func (d RunDocs) KeepHeldKeys(ctx context.Context, record []byte) error {
	return d.keep(ctx, ports.RunHeldKeys, record)
}

func (d RunDocs) keep(ctx context.Context, kind ports.RunDocKind, record []byte) error {
	if err := d.Book.PutRunDoc(ctx, d.Run, kind, record); err != nil {
		return fmt.Errorf("keep the run's %s: %w", kind, err)
	}
	return nil
}

// StateBook is the ownership, session and run-document authority of the core's store.
type StateBook interface {
	OwnerBook
	SessionBook
	ports.RunDocBook
}

// ErrNoSessionBook means the host has no session authority wired in: a session question is then an error, never "no session".
var ErrNoSessionBook = errors.New("no session store")

// ErrNoOwnerBook means the host has no ownership authority wired in: every owner question is then an error, never
// "no owner".
var ErrNoOwnerBook = errors.New("no ownership store")
