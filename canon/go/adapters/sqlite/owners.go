package sqlite

import (
	"context"
	"database/sql"
	"errors"
	"fmt"
	"regexp"
	"strings"
)

// OwnerKind names what an ownership record is about.
type OwnerKind string

// The owner kinds.
const (
	OwnerDevice OwnerKind = "device" // a named device (frostline-agent/devices/NAME)
	OwnerRun    OwnerKind = "run"    // a run (runs/ID), recorded by the up that started it
)

// legacyImported is the meta key set once the owner.json files of an older kit are in the table. A file written after
// that is never read: the service, not the device tree, owns ownership.
const legacyImported = "legacy_owners_imported"

var (
	ownerRE   = regexp.MustCompile(`^[A-Za-z0-9_][A-Za-z0-9._-]{0,63}$`) // frostline_users.OWNER_RE
	deviceRE  = regexp.MustCompile(`^[0-9A-Za-z][0-9A-Za-z-]{0,63}$`)
	runNameRE = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$`)
)

// ErrOwnerRecord is a kind, name or owner the table never holds.
var ErrOwnerRecord = errors.New("sqlite: invalid owner record")

// ValidOwnerRecord reports whether kind, name and owner (owner may be empty: a lookup) are well formed.
func ValidOwnerRecord(kind OwnerKind, name, owner string) error {
	switch kind {
	case OwnerDevice:
		if !deviceRE.MatchString(name) {
			return fmt.Errorf("%w: device name %q", ErrOwnerRecord, name)
		}
	case OwnerRun:
		if !runNameRE.MatchString(name) || strings.Contains(name, "..") {
			return fmt.Errorf("%w: run id %q", ErrOwnerRecord, name)
		}
	default:
		return fmt.Errorf("%w: kind %q", ErrOwnerRecord, kind)
	}
	if owner != "" && !ownerRE.MatchString(owner) {
		return fmt.Errorf("%w: owner %q", ErrOwnerRecord, owner)
	}
	return nil
}

// Owner returns the recorded owner of kind/name. found is false when nothing is recorded (the device or run is unowned).
func (s *Store) Owner(ctx context.Context, kind OwnerKind, name string) (owner string, found bool, err error) {
	if verr := ValidOwnerRecord(kind, name, ""); verr != nil {
		return "", false, verr
	}
	err = s.db.QueryRowContext(ctx, `SELECT owner FROM owners WHERE kind = ? AND name = ?`, string(kind), name).Scan(&owner)
	switch {
	case errors.Is(err, sql.ErrNoRows):
		return "", false, nil
	case err != nil:
		return "", false, fmt.Errorf("sqlite: owner of %s %s: %w", kind, name, err)
	case !ownerRE.MatchString(owner):
		return "", false, corrupt("owner of %s %s: %q", kind, name, owner)
	}
	return owner, true, nil
}

// SetOwner records owner for kind/name, replacing any earlier owner. The caller holds the device's lock (an `up`).
func (s *Store) SetOwner(ctx context.Context, kind OwnerKind, name, owner string) error {
	if owner == "" {
		return fmt.Errorf("%w: empty owner", ErrOwnerRecord)
	}
	if err := ValidOwnerRecord(kind, name, owner); err != nil {
		return err
	}
	_, err := s.db.ExecContext(ctx, `INSERT INTO owners (kind, name, owner, updated) VALUES (?, ?, ?, ?)
		ON CONFLICT (kind, name) DO UPDATE SET owner = excluded.owner, updated = excluded.updated,
		launch = '', launch_device = '', launch_owner = '', launched = 0`, // a new claim is a new launch of the name
		string(kind), name, owner, s.opts.Now().UnixMilli())
	if err != nil {
		return fmt.Errorf("sqlite: set owner of %s %s: %w", kind, name, err)
	}
	return nil
}

// ClaimOwner records owner for kind/name only where nothing is recorded or owner already is, in one statement, so no other
// writer can land between a check and the write. claimed is false when another account owns it: nothing changed.
func (s *Store) ClaimOwner(ctx context.Context, kind OwnerKind, name, owner string) (claimed bool, err error) {
	if owner == "" {
		return false, fmt.Errorf("%w: empty owner", ErrOwnerRecord)
	}
	if verr := ValidOwnerRecord(kind, name, owner); verr != nil {
		return false, verr
	}
	res, err := s.db.ExecContext(ctx, `INSERT INTO owners (kind, name, owner, updated) VALUES (?, ?, ?, ?)
		ON CONFLICT (kind, name) DO UPDATE SET updated = excluded.updated WHERE owners.owner = excluded.owner`,
		string(kind), name, owner, s.opts.Now().UnixMilli())
	if err != nil {
		return false, fmt.Errorf("sqlite: claim %s %s: %w", kind, name, err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return false, fmt.Errorf("sqlite: claim %s %s: %w", kind, name, err)
	}
	return n > 0, nil
}

// ClaimDeviceOwner is ClaimOwner for a device (hostfacts.LifecycleBook): owned is true when owner holds the device afterwards.
func (s *Store) ClaimDeviceOwner(ctx context.Context, device, owner string) (owned bool, err error) {
	return s.ClaimOwner(ctx, OwnerDevice, device, owner)
}

// ClearOwner forgets kind/name's owner (a run that was removed).
func (s *Store) ClearOwner(ctx context.Context, kind OwnerKind, name string) error {
	if err := ValidOwnerRecord(kind, name, ""); err != nil {
		return err
	}
	if _, err := s.db.ExecContext(ctx, `DELETE FROM owners WHERE kind = ? AND name = ?`, string(kind), name); err != nil {
		return fmt.Errorf("sqlite: clear owner of %s %s: %w", kind, name, err)
	}
	return nil
}

// Owners returns every recorded owner of one kind, by name.
func (s *Store) Owners(ctx context.Context, kind OwnerKind) (out map[string]string, err error) {
	if kind != OwnerDevice && kind != OwnerRun {
		return nil, fmt.Errorf("%w: kind %q", ErrOwnerRecord, kind)
	}
	rows, err := s.db.QueryContext(ctx, `SELECT name, owner FROM owners WHERE kind = ? ORDER BY name`, string(kind))
	if err != nil {
		return nil, fmt.Errorf("sqlite: list %s owners: %w", kind, err)
	}
	defer func() { err = errors.Join(err, rows.Close()) }()
	out = make(map[string]string)
	for rows.Next() {
		var name, owner string
		if err := rows.Scan(&name, &owner); err != nil {
			return nil, fmt.Errorf("sqlite: scan %s owner: %w", kind, err)
		}
		if !ownerRE.MatchString(owner) {
			return nil, corrupt("owner of %s %s: %q", kind, name, owner)
		}
		out[name] = owner
	}
	if err := rows.Err(); err != nil {
		return nil, fmt.Errorf("sqlite: list %s owners: %w", kind, err)
	}
	return out, nil
}

// OwnerRecord is one ownership row.
type OwnerRecord struct {
	Kind  OwnerKind
	Name  string
	Owner string
}

// LegacyOwnersImported reports whether the one-time import of an older kit's owner.json files has run.
func (s *Store) LegacyOwnersImported(ctx context.Context) (bool, error) {
	var v int
	err := s.db.QueryRowContext(ctx, `SELECT value FROM meta WHERE key = ?`, legacyImported).Scan(&v)
	switch {
	case errors.Is(err, sql.ErrNoRows):
		return false, nil
	case err != nil:
		return false, fmt.Errorf("sqlite: read %s: %w", legacyImported, err)
	}
	return v == 1, nil
}

// ImportLegacyOwners records an older kit's owners and marks the import done, in one transaction. A record already in
// the table wins over the file. It reports false (and writes nothing) when the import already ran.
func (s *Store) ImportLegacyOwners(ctx context.Context, records []OwnerRecord) (bool, error) {
	for _, r := range records {
		if r.Owner == "" {
			return false, fmt.Errorf("%w: empty owner", ErrOwnerRecord)
		}
		if err := ValidOwnerRecord(r.Kind, r.Name, r.Owner); err != nil {
			return false, err
		}
	}
	done := false
	now := s.opts.Now().UnixMilli()
	err := s.tx(ctx, func(tx *sql.Tx) error {
		var v int
		switch err := tx.QueryRowContext(ctx, `SELECT value FROM meta WHERE key = ?`, legacyImported).Scan(&v); {
		case err == nil && v == 1:
			return nil
		case err != nil && !errors.Is(err, sql.ErrNoRows):
			return fmt.Errorf("sqlite: read %s: %w", legacyImported, err)
		}
		for _, r := range records {
			if _, err := tx.ExecContext(ctx, `INSERT INTO owners (kind, name, owner, updated) VALUES (?, ?, ?, ?)
				ON CONFLICT (kind, name) DO NOTHING`, string(r.Kind), r.Name, r.Owner, now); err != nil {
				return fmt.Errorf("sqlite: import owner of %s %s: %w", r.Kind, r.Name, err)
			}
		}
		if _, err := tx.ExecContext(ctx, `INSERT INTO meta (key, value) VALUES (?, 1)
			ON CONFLICT (key) DO UPDATE SET value = 1`, legacyImported); err != nil {
			return fmt.Errorf("sqlite: mark %s: %w", legacyImported, err)
		}
		done = true
		return nil
	})
	if err != nil {
		return false, err
	}
	return done, nil
}

// ReleaseOwners hands every row to publish, then deletes the rows and the import marker, all in one transaction: a
// rollback to a kit that keeps ownership in owner.json files writes them from publish, and the next start of this
// kit imports whatever those files hold then (the rows are gone, so a file wins). A publish error leaves the table as it
// was. It returns how many rows it released.
func (s *Store) ReleaseOwners(ctx context.Context, publish func([]OwnerRecord) error) (int, error) {
	released := 0
	err := s.tx(ctx, func(tx *sql.Tx) error {
		rows, err := tx.QueryContext(ctx, `SELECT kind, name, owner FROM owners ORDER BY kind, name`)
		if err != nil {
			return fmt.Errorf("sqlite: list owners: %w", err)
		}
		var records []OwnerRecord
		for rows.Next() {
			var r OwnerRecord
			var kind string
			if err := rows.Scan(&kind, &r.Name, &r.Owner); err != nil {
				return errors.Join(fmt.Errorf("sqlite: scan owner: %w", err), rows.Close())
			}
			r.Kind = OwnerKind(kind)
			if err := ValidOwnerRecord(r.Kind, r.Name, r.Owner); err != nil {
				return errors.Join(corrupt("owner row %s %s", kind, r.Name), rows.Close())
			}
			records = append(records, r)
		}
		if err := errors.Join(rows.Err(), rows.Close()); err != nil {
			return fmt.Errorf("sqlite: list owners: %w", err)
		}
		if err := publish(records); err != nil {
			return err
		}
		if _, err := tx.ExecContext(ctx, `DELETE FROM owners`); err != nil {
			return fmt.Errorf("sqlite: clear owners: %w", err)
		}
		if _, err := tx.ExecContext(ctx, `DELETE FROM meta WHERE key = ?`, legacyImported); err != nil {
			return fmt.Errorf("sqlite: clear %s: %w", legacyImported, err)
		}
		released = len(records)
		return nil
	})
	return released, err
}

// DeviceOwner is Owner for a device (hostfacts.OwnerBook).
func (s *Store) DeviceOwner(ctx context.Context, device string) (string, bool, error) {
	return s.Owner(ctx, OwnerDevice, device)
}

// RunOwner is Owner for a run (hostfacts.OwnerBook).
func (s *Store) RunOwner(ctx context.Context, run string) (string, bool, error) {
	return s.Owner(ctx, OwnerRun, run)
}

// RunOwners returns the owner of every run that has one, by run id.
func (s *Store) RunOwners(ctx context.Context) (map[string]string, error) {
	return s.Owners(ctx, OwnerRun)
}

// DeviceOwners returns the owner of every device that has one.
func (s *Store) DeviceOwners(ctx context.Context) (map[string]string, error) {
	return s.Owners(ctx, OwnerDevice)
}
