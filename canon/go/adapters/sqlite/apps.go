package sqlite

import (
	"context"
	"database/sql"
	"errors"
	"fmt"
	"strings"
	"time"

	"frostline/ports"
)

// What the app registry (STATE/apps) knows about an app besides its files: who added a shared app, the identity of the build it
// was added from, and its stored launch recipe. The app's own tree stays on disk; these were three files beside it (NAME.added.json,
// NAME.source.json, NAME.launch.json), which a device or another account could have swapped. One row per registry entry.

// MaxAppDoc bounds one stored app document (a source or launch record is a few hundred bytes).
const MaxAppDoc = 16 << 10

// ErrAppRecord is an entry or a document the table never holds.
var ErrAppRecord = errors.New("sqlite: invalid app record")

// ValidAccount reports whether name is an account name the records keep (the adder of a shared app).
func ValidAccount(name string) bool { return ownerRE.MatchString(name) }

// ValidAppEntry reports whether entry names a registry entry: one name, or an owner's folder and a name.
func ValidAppEntry(entry string) error {
	parts := strings.Split(entry, "/")
	if len(parts) > 2 || entry == "" || len(entry) > 512 || strings.ContainsRune(entry, 0) {
		return fmt.Errorf("%w: entry %q", ErrAppRecord, entry)
	}
	for _, p := range parts {
		if p == "" || strings.HasPrefix(p, ".") {
			return fmt.Errorf("%w: entry %q", ErrAppRecord, entry)
		}
	}
	if len(parts) == 2 && !ownerRE.MatchString(parts[0]) {
		return fmt.Errorf("%w: owner of entry %q", ErrAppRecord, entry)
	}
	return nil
}

func validAppDoc(doc []byte) error {
	if doc == nil {
		return nil
	}
	if len(doc) > MaxAppDoc {
		return fmt.Errorf("%w: document over %d bytes", ErrAppRecord, MaxAppDoc)
	}
	if _, err := objectDoc(doc); err != nil {
		return fmt.Errorf("%w: %w", ErrAppRecord, err)
	}
	return nil
}

func validApp(r *ports.AppRecord) error {
	if err := ValidAppEntry(r.Entry); err != nil {
		return err
	}
	if r.AddedBy != nil && !ownerRE.MatchString(*r.AddedBy) {
		return fmt.Errorf("%w: added by %q", ErrAppRecord, *r.AddedBy)
	}
	if err := validAppDoc(r.Source); err != nil {
		return err
	}
	return validAppDoc(r.Launch)
}

func nullable(doc []byte) any {
	if doc == nil {
		return nil
	}
	return string(doc)
}

// AppRecord returns the records of a registry entry. found is false when it has none.
func (s *Store) AppRecord(ctx context.Context, entry string) (rec ports.AppRecord, found bool, err error) {
	if verr := ValidAppEntry(entry); verr != nil {
		return ports.AppRecord{}, false, verr
	}
	row := s.reads().QueryRowContext(ctx, `SELECT entry, added_by, source, launch, launched, warned FROM app_records WHERE entry = ?`, entry)
	rec, err = scanApp(row)
	switch {
	case errors.Is(err, sql.ErrNoRows):
		return ports.AppRecord{}, false, nil
	case err != nil:
		return ports.AppRecord{}, false, fmt.Errorf("sqlite: app %s: %w", entry, err)
	}
	return rec, true, nil
}

type rowScanner interface{ Scan(dest ...any) error }

func scanApp(row rowScanner) (ports.AppRecord, error) {
	var rec ports.AppRecord
	var by, source, launch sql.NullString
	var launched, warned sql.NullInt64
	if err := row.Scan(&rec.Entry, &by, &source, &launch, &launched, &warned); err != nil {
		return ports.AppRecord{}, err //nolint:wrapcheck // the callers wrap with the entry
	}
	if by.Valid {
		rec.AddedBy = &by.String
	}
	if source.Valid {
		rec.Source = []byte(source.String)
	}
	if launch.Valid {
		rec.Launch = []byte(launch.String)
	}
	if launched.Valid {
		rec.Launched = time.UnixMilli(launched.Int64)
	}
	if warned.Valid {
		rec.Warned = time.UnixMilli(warned.Int64)
	}
	if err := validApp(&rec); err != nil {
		return ports.AppRecord{}, corrupt("app record %s: %v", rec.Entry, err)
	}
	return rec, nil
}

// AppRecords returns every entry's records, by entry.
func (s *Store) AppRecords(ctx context.Context) (out map[string]ports.AppRecord, err error) {
	rows, err := s.reads().QueryContext(ctx, `SELECT entry, added_by, source, launch, launched, warned FROM app_records`)
	if err != nil {
		return nil, fmt.Errorf("sqlite: list app records: %w", err)
	}
	defer func() { err = errors.Join(err, rows.Close()) }()
	out = map[string]ports.AppRecord{}
	for rows.Next() {
		rec, serr := scanApp(rows)
		if serr != nil {
			return nil, fmt.Errorf("sqlite: list app records: %w", serr)
		}
		out[rec.Entry] = rec
	}
	if err = rows.Err(); err != nil {
		return nil, fmt.Errorf("sqlite: list app records: %w", err)
	}
	return out, nil
}

// PutAppAdded records what `add` knows of the entry: who added it (nil clears the adder) and the identity of the build it was
// copied from (nil clears it). A stored launch recipe stays.
func (s *Store) PutAppAdded(ctx context.Context, entry string, addedBy *string, source []byte) error {
	rec := ports.AppRecord{Entry: entry, AddedBy: addedBy, Source: source}
	if err := validApp(&rec); err != nil {
		return err
	}
	var by any
	if addedBy != nil {
		by = *addedBy
	}
	if _, err := s.db.ExecContext(ctx, `INSERT INTO app_records (entry, added_by, source, updated) VALUES (?, ?, ?, ?)
		ON CONFLICT (entry) DO UPDATE SET added_by = excluded.added_by, source = excluded.source, updated = excluded.updated`,
		entry, by, nullable(source), s.opts.Now().UnixMilli()); err != nil {
		return fmt.Errorf("sqlite: put app %s: %w", entry, err)
	}
	return nil
}

// PutAppSource replaces the build identity of an entry that has a row (the upload mark of a repeated add): it never makes one.
func (s *Store) PutAppSource(ctx context.Context, entry string, source []byte) error {
	rec := ports.AppRecord{Entry: entry, Source: source}
	if err := validApp(&rec); err != nil {
		return err
	}
	if _, err := s.db.ExecContext(ctx, `UPDATE app_records SET source = ?, updated = ? WHERE entry = ?`,
		nullable(source), s.opts.Now().UnixMilli(), entry); err != nil {
		return fmt.Errorf("sqlite: put app source %s: %w", entry, err)
	}
	return nil
}

// PutAppLaunch replaces the stored launch record of an entry (nil clears it).
func (s *Store) PutAppLaunch(ctx context.Context, entry string, launch []byte) error {
	rec := ports.AppRecord{Entry: entry, Launch: launch}
	if err := validApp(&rec); err != nil {
		return err
	}
	if _, err := s.db.ExecContext(ctx, `INSERT INTO app_records (entry, launch, updated) VALUES (?, ?, ?)
		ON CONFLICT (entry) DO UPDATE SET launch = excluded.launch, updated = excluded.updated`,
		entry, nullable(launch), s.opts.Now().UnixMilli()); err != nil {
		return fmt.Errorf("sqlite: put app launch %s: %w", entry, err)
	}
	return nil
}

// PutAppLaunched records that an `up` started the entry's app at at (ports.AppSeen).
func (s *Store) PutAppLaunched(ctx context.Context, entry string, at time.Time) error {
	if err := ValidAppEntry(entry); err != nil {
		return err
	}
	if _, err := s.db.ExecContext(ctx, `INSERT INTO app_records (entry, launched, updated) VALUES (?, ?, ?)
		ON CONFLICT (entry) DO UPDATE SET launched = excluded.launched, updated = excluded.updated`,
		entry, at.UnixMilli(), s.opts.Now().UnixMilli()); err != nil {
		return fmt.Errorf("sqlite: put app launched %s: %w", entry, err)
	}
	return nil
}

// AppLaunched is when an `up` last started the entry's app (ports.AppSeen); zero when never or there is no row.
func (s *Store) AppLaunched(ctx context.Context, entry string) (time.Time, error) {
	rec, _, err := s.AppRecord(ctx, entry)
	if err != nil {
		return time.Time{}, err
	}
	return rec.Launched, nil
}

// PutAppWarned records that the owner of each entry's app was told at at that it is unused (ports.AppSeen), in one transaction.
func (s *Store) PutAppWarned(ctx context.Context, entries []string, at time.Time) error {
	for _, entry := range entries {
		if err := ValidAppEntry(entry); err != nil {
			return err
		}
	}
	if len(entries) == 0 {
		return nil
	}
	now := s.opts.Now().UnixMilli()
	return s.tx(ctx, func(tx *sql.Tx) error {
		for _, entry := range entries {
			if _, err := tx.ExecContext(ctx, `INSERT INTO app_records (entry, warned, updated) VALUES (?, ?, ?)
				ON CONFLICT (entry) DO UPDATE SET warned = excluded.warned, updated = excluded.updated`,
				entry, at.UnixMilli(), now); err != nil {
				return fmt.Errorf("sqlite: put app warned %s: %w", entry, err)
			}
		}
		return nil
	})
}

// DeleteApp forgets every record of an entry (the app was removed).
func (s *Store) DeleteApp(ctx context.Context, entry string) error {
	if err := ValidAppEntry(entry); err != nil {
		return err
	}
	if _, err := s.db.ExecContext(ctx, `DELETE FROM app_records WHERE entry = ?`, entry); err != nil {
		return fmt.Errorf("sqlite: delete app %s: %w", entry, err)
	}
	return nil
}

// ImportApps records what an older kit's sidecar files held: for each entry, every field that is set replaces the row's (the
// file was written by a kit that never saw the row, so it is the newer truth), and a field that is not set leaves it. One
// transaction, which also marks the import done (an install.sh rollback clears the mark when it writes the files back out).
func (s *Store) ImportApps(ctx context.Context, records []ports.AppRecord) error {
	for i := range records {
		if err := validApp(&records[i]); err != nil {
			return err
		}
	}
	now := s.opts.Now().UnixMilli()
	return s.tx(ctx, func(tx *sql.Tx) error {
		for i := range records {
			r := &records[i]
			if _, err := tx.ExecContext(ctx, `INSERT INTO app_records (entry, added_by, source, launch, updated) VALUES (?, ?, ?, ?, ?)
				ON CONFLICT (entry) DO UPDATE SET added_by = COALESCE(excluded.added_by, added_by),
				source = COALESCE(excluded.source, source), launch = COALESCE(excluded.launch, launch), updated = excluded.updated`,
				r.Entry, ptr(r.AddedBy), nullable(r.Source), nullable(r.Launch), now); err != nil {
				return fmt.Errorf("sqlite: import app %s: %w", r.Entry, err)
			}
		}
		if _, err := tx.ExecContext(ctx, `INSERT INTO meta (key, value) VALUES (?, 1) ON CONFLICT (key) DO UPDATE SET value = 1`, legacyAppsImported); err != nil {
			return fmt.Errorf("sqlite: mark %s: %w", legacyAppsImported, err)
		}
		return nil
	})
}

// legacyAppsImported is the meta key set once the sidecar files of an older kit are in the table.
const legacyAppsImported = "legacy_apps_imported"

// LegacyAppsImported reports whether the one-time import of an older kit's app sidecar files has run.
func (s *Store) LegacyAppsImported(ctx context.Context) (bool, error) {
	var v int
	err := s.db.QueryRowContext(ctx, `SELECT value FROM meta WHERE key = ?`, legacyAppsImported).Scan(&v)
	switch {
	case errors.Is(err, sql.ErrNoRows):
		return false, nil
	case err != nil:
		return false, fmt.Errorf("sqlite: read %s: %w", legacyAppsImported, err)
	}
	return v == 1, nil
}

func ptr(s *string) any {
	if s == nil {
		return nil
	}
	return *s
}

// appLaunchesSince is the meta key that holds when this store began keeping app launches (ms): the first open by a core that keeps
// them. A core before alpha-4.38.34 kept none, so an app's missing launch record says nothing about the time before then.
const appLaunchesSince = "app_launches_since"

// keepLaunchesSince records, once, that launches are kept from now on (appLaunchesSince). A store that cannot record it still
// opens: AppLaunchesSince then answers zero, and no app is called unused.
func (s *Store) keepLaunchesSince(ctx context.Context) {
	if since, err := s.AppLaunchesSince(ctx); err != nil || !since.IsZero() {
		return
	}
	_ = whileBusy(ctx, func(ctx context.Context) error { //nolint:errcheck // not recorded: see above
		if _, err := s.db.ExecContext(ctx, `INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT (key) DO NOTHING`,
			appLaunchesSince, s.opts.Now().UnixMilli()); err != nil {
			return fmt.Errorf("sqlite: record %s: %w", appLaunchesSince, err)
		}
		return nil
	})
}

// AppLaunchesSince is when this store began keeping app launches (ports.AppBook); zero when it does not say.
func (s *Store) AppLaunchesSince(ctx context.Context) (time.Time, error) {
	var ms int64
	err := s.db.QueryRowContext(ctx, `SELECT value FROM meta WHERE key = ?`, appLaunchesSince).Scan(&ms)
	switch {
	case errors.Is(err, sql.ErrNoRows):
		return time.Time{}, nil
	case err != nil:
		return time.Time{}, fmt.Errorf("sqlite: read %s: %w", appLaunchesSince, err)
	case ms <= 0:
		return time.Time{}, nil
	}
	return time.UnixMilli(ms), nil
}
