package sqlite

import (
	"context"
	"database/sql"
	"errors"
	"fmt"
)

// migration moves the schema to version. Statements must be additive (CREATE TABLE, CREATE INDEX, ALTER TABLE ...
// ADD COLUMN) so an older core can keep using the database. compatFloor is the oldest version that can.
type migration struct {
	statements  []string
	version     int
	compatFloor int
}

// migrations returns the full schema history, oldest first. Never edit a shipped entry; append a new one.
func migrations() []migration {
	return []migration{
		{
			version:     1,
			compatFloor: 1,
			statements: []string{
				`CREATE TABLE meta (key TEXT PRIMARY KEY, value INTEGER NOT NULL) WITHOUT ROWID`,
				`CREATE TABLE sessions (
				device TEXT PRIMARY KEY,
				revision INTEGER NOT NULL CHECK (revision >= 0),
				generation INTEGER NOT NULL CHECK (generation >= 0),
				owner TEXT NOT NULL CHECK (owner <> ''),
				phase TEXT NOT NULL CHECK (phase IN ('claimed', 'booting', 'ready', 'stopping', 'failed', 'cleaning',
					'ended', 'cleaned', 'resetting')),
				app_epoch INTEGER NOT NULL CHECK (app_epoch >= 0),
				time_scale INTEGER NOT NULL CHECK (time_scale BETWEEN 1 AND 1000)
			) WITHOUT ROWID`,
				`CREATE TABLE operations (
				device TEXT NOT NULL,
				generation INTEGER NOT NULL,
				owner TEXT NOT NULL,
				request_id TEXT NOT NULL,
				phase TEXT NOT NULL CHECK (phase IN ('intent_recorded', 'injected', 'queued', 'delivered', 'rejected',
					'outcome_unknown', 'evicted')),
				payload TEXT NOT NULL,
				touched INTEGER NOT NULL,
				PRIMARY KEY (device, generation, owner, request_id)
			) WITHOUT ROWID`,
				`CREATE INDEX operations_pending ON operations (phase) WHERE phase IN ('intent_recorded', 'injected')`,
				`CREATE INDEX operations_age ON operations (device, generation, touched)`,
				`CREATE TABLE transitions (
				seq INTEGER PRIMARY KEY AUTOINCREMENT,
				wall_ns INTEGER NOT NULL,
				kind TEXT NOT NULL,
				device TEXT NOT NULL,
				generation INTEGER NOT NULL,
				owner TEXT NOT NULL,
				request_id TEXT NOT NULL,
				from_phase TEXT NOT NULL,
				to_phase TEXT NOT NULL,
				revision INTEGER NOT NULL
			)`,
				`CREATE INDEX transitions_device ON transitions (device, seq)`,
			},
		},
		{
			version:     2,
			compatFloor: 2,
			statements: []string{
				`CREATE TABLE host_boot (
					singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
					boot_id TEXT NOT NULL CHECK (boot_id <> '')
				) WITHOUT ROWID`,
			},
		},
		{
			version:     3,
			compatFloor: 3,
			statements:  []string{`CREATE INDEX operations_receipt ON operations (owner, request_id, device)`},
		},
		{
			// The owner of each device and each run: the only ownership authority (REVIEW-1660 finding 4; root ruling
			// 11-26 "one state store"). A core on schema 3 never reads it, so the floor stays 3.
			version:     4,
			compatFloor: 3,
			statements: []string{
				`CREATE TABLE owners (
					kind TEXT NOT NULL CHECK (kind IN ('device', 'run')),
					name TEXT NOT NULL CHECK (name <> ''),
					owner TEXT NOT NULL CHECK (owner <> ''),
					updated INTEGER NOT NULL,
					PRIMARY KEY (kind, name)
				) WITHOUT ROWID`,
			},
		},
		{
			// One-time invites for a member's own serve (design W2-serve §4): only the sha256 of a code is kept, against the
			// member's uid. A core on schema 4 never reads it, so the floor stays 3.
			version:     5,
			compatFloor: 3,
			statements: []string{
				`CREATE TABLE enroll_codes (
					digest TEXT NOT NULL PRIMARY KEY CHECK (length(digest) = 64),
					uid INTEGER NOT NULL,
					expires INTEGER NOT NULL
				) WITHOUT ROWID`,
				`CREATE INDEX enroll_codes_uid ON enroll_codes (uid, expires)`,
			},
		},
		{
			// The device session record (the legacy session.json) and the run's boot record: the only authority for
			// "is a session live, in which state" (W2-lifecycle design 2.1). A core on schema 5 never reads them, so the
			// floor stays 3; an older kit that still writes session.json is refused while sessions are live (install.sh).
			version:     6,
			compatFloor: 3,
			statements: []string{
				`CREATE TABLE session_docs (
					device TEXT NOT NULL PRIMARY KEY CHECK (device <> ''),
					session_id TEXT NOT NULL,
					doc TEXT NOT NULL,
					doc_rev INTEGER NOT NULL CHECK (doc_rev >= 1),
					updated INTEGER NOT NULL
				) WITHOUT ROWID`,
				`CREATE TABLE boot_records (
					run_id TEXT NOT NULL PRIMARY KEY CHECK (run_id <> ''),
					doc TEXT NOT NULL,
					updated INTEGER NOT NULL
				) WITHOUT ROWID`,
			},
		},
		{
			// The core's stale-write fence gets its own document field, `fence`; `generation` is the app's frame count and
			// the CLI's. Only the core's reconcile wrote app_epoch, and it wrote its fence into both, so a row with app_epoch
			// holds the fence in `generation`.
			version:     7,
			compatFloor: 3,
			statements: []string{
				`UPDATE session_docs SET doc = json_remove(json_set(doc, '$.fence', json_object(
					'generation', COALESCE(json_extract(doc, '$.generation'), 1), 'app_epoch', json_extract(doc, '$.app_epoch'))),
					'$.generation', '$.app_epoch') WHERE json_type(doc, '$.app_epoch') = 'integer'`,
			},
		},
		{
			// The digest of a gesture plan's steps (swipe, key). It is a column, not a payload field, because every core
			// decodes every payload strictly when it opens the store: an older core must still read these rows after a
			// rollback. It reads them as taps at 0,0 and never selects this column, so the floor stays 3.
			version:     8,
			compatFloor: 3,
			statements:  []string{`ALTER TABLE operations ADD COLUMN gesture TEXT NOT NULL DEFAULT ''`},
		},
		{
			// Where a run's app logs are, beside its owner (runlaunch.go). An older core names the owners columns it reads and
			// writes, and the new ones have defaults, so the floor stays 3. launch_owner is the owner the record was written
			// under: an older core that gives the run another owner voids it without knowing of it.
			version:     9,
			compatFloor: 3,
			statements: []string{
				`ALTER TABLE owners ADD COLUMN launch TEXT NOT NULL DEFAULT ''`,
				`ALTER TABLE owners ADD COLUMN launch_device TEXT NOT NULL DEFAULT ''`,
				`ALTER TABLE owners ADD COLUMN launch_owner TEXT NOT NULL DEFAULT ''`,
				`ALTER TABLE owners ADD COLUMN launched INTEGER NOT NULL DEFAULT 0`,
				`CREATE INDEX owners_launch ON owners (launch) WHERE launch <> ''`,
			},
		},
	}
}

// SchemaVersion is the newest schema this core writes.
func SchemaVersion() int {
	all := migrations()
	return all[len(all)-1].version
}

// ErrIncompatibleSchema means the database was migrated past what this core can use.
var ErrIncompatibleSchema = errors.New("sqlite: database schema is newer than this core can use")

func (s *Store) migrate(ctx context.Context) error {
	var version int
	if err := s.db.QueryRowContext(ctx, `PRAGMA user_version`).Scan(&version); err != nil {
		return fmt.Errorf("sqlite: read schema version: %w", err)
	}
	latest := SchemaVersion()
	if version > latest {
		var floor int
		if err := s.db.QueryRowContext(ctx, `SELECT value FROM meta WHERE key = 'compat_floor'`).Scan(&floor); err != nil {
			return fmt.Errorf("sqlite: schema %d has no compatibility floor: %w", version, err)
		}
		if floor > latest {
			return fmt.Errorf("%w (schema %d needs core schema %d, have %d)", ErrIncompatibleSchema, version, floor,
				latest)
		}
		return nil
	}
	for _, m := range migrations() {
		if m.version <= version {
			continue
		}
		err := s.tx(ctx, func(tx *sql.Tx) error {
			for _, stmt := range m.statements {
				if _, err := tx.ExecContext(ctx, stmt); err != nil {
					return fmt.Errorf("sqlite: migration %d: %w", m.version, err)
				}
			}
			if _, err := tx.ExecContext(ctx, `INSERT INTO meta (key, value) VALUES ('compat_floor', ?)
				ON CONFLICT (key) DO UPDATE SET value = excluded.value`, m.compatFloor); err != nil {
				return fmt.Errorf("sqlite: migration %d: %w", m.version, err)
			}
			if _, err := tx.ExecContext(ctx, fmt.Sprintf(`PRAGMA user_version = %d`, m.version)); err != nil {
				return fmt.Errorf("sqlite: migration %d: %w", m.version, err)
			}
			return nil
		})
		if err != nil {
			return err
		}
	}
	return nil
}

// MigrationStatements lists every statement of every migration, for the additive-only check.
func MigrationStatements() []string {
	var all []string
	for _, m := range migrations() {
		all = append(all, m.statements...)
	}
	return all
}
