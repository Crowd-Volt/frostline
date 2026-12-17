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
			// Where a run's app logs were, as columns beside its owner. Unused since the launch became a run document (runlaunch.go);
			// kept because a schema only grows and an older core names these columns. They have defaults, so the floor stays 3.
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
		{
			// What the core keeps about a run and reads back (rundocs.go): the last-action and held-key records of the taps.
			// Older cores never read the table, so the floor stays 3.
			version:     10,
			compatFloor: 3,
			statements: []string{
				`CREATE TABLE run_docs (
					run_id TEXT NOT NULL CHECK (run_id <> ''),
					kind TEXT NOT NULL CHECK (kind <> ''),
					doc TEXT NOT NULL,
					updated INTEGER NOT NULL,
					PRIMARY KEY (run_id, kind)
				) WITHOUT ROWID`,
				`CREATE INDEX run_docs_updated ON run_docs (updated)`,
			},
		},
		{
			// The app registry's records (apps.go): who added a shared app, the build it was copied from and its launch recipe,
			// replacing the three sidecar files beside each app. Older cores never read the table, so the floor stays 3.
			version:     11,
			compatFloor: 3,
			statements: []string{
				`CREATE TABLE app_records (
					entry TEXT NOT NULL PRIMARY KEY CHECK (entry <> ''),
					added_by TEXT,
					source TEXT,
					launch TEXT,
					updated INTEGER NOT NULL
				) WITHOUT ROWID`,
			},
		},
		{
			// When an `up` last started each registry app and when its owner was last told it is unused (apps.go PutAppLaunched,
			// PutAppWarned): an add removes an account's app unused for 14 days a week after the warning. Older cores never read
			// the columns and their upserts leave them alone, so the floor stays 3.
			version:     12,
			compatFloor: 3,
			statements: []string{
				`ALTER TABLE app_records ADD COLUMN launched INTEGER`,
				`ALTER TABLE app_records ADD COLUMN warned INTEGER`,
			},
		},
		{
			// Short invite codes (8 Crockford symbols, p-invite-short): the id an admin withdraws a code by is drawn at random and
			// kept here, because one derived from a 40-bit code would give the code back. For the same reason the digest is
			// now an HMAC under EnrollKeyFile beside the database, not a plain sha256 (same 64 hex digits). A core on schema 12
			// inserts rows without an id and never reads it, so the floor stays 3.
			version:     13,
			compatFloor: 3,
			statements: []string{
				`ALTER TABLE enroll_codes ADD COLUMN id TEXT`,
				`CREATE INDEX enroll_codes_id ON enroll_codes (id)`,
			},
		},
		{
			// The per-app cost model (DESIGN-density-6-admission PR 2): one row per app build and cache state, the EWMAs as
			// JSON (domain/load Figures). A core on schema 13 never reads it, so the floor stays 3.
			version:     14,
			compatFloor: 3,
			statements: []string{
				`CREATE TABLE app_cost (
					bundle TEXT NOT NULL CHECK (bundle <> ''),
					build TEXT NOT NULL CHECK (build <> ''),
					uncached INTEGER NOT NULL CHECK (uncached IN (0, 1)),
					figures TEXT NOT NULL,
					updated INTEGER NOT NULL,
					PRIMARY KEY (bundle, build, uncached)
				) WITHOUT ROWID`,
			},
		},
		{
			// The flow runs `up --state RUN:STATE` starts from (flowruns.go): each `test flow` keeps its flow's folder (a tar) and
			// what it declares, the newest MaxFlowRuns of them. A core on schema 14 never reads it, so the floor stays 3.
			version:     15,
			compatFloor: 3,
			statements: []string{
				`CREATE TABLE flow_runs (
					id TEXT NOT NULL PRIMARY KEY CHECK (id <> ''),
					doc TEXT NOT NULL,
					tree BLOB NOT NULL,
					created INTEGER NOT NULL
				) WITHOUT ROWID`,
				`CREATE INDEX flow_runs_created ON flow_runs (created)`,
			},
		},
	}
}

// serveMigrations is the schema of a member's token database (OpenServeTokens): a chain of its own with one table. A member's
// serve is a process of its own with its own file (cli/serve), not a second copy of the core's store.
func serveMigrations() []migration {
	return []migration{{
		version:     1,
		compatFloor: 1,
		statements: []string{
			`CREATE TABLE meta (key TEXT PRIMARY KEY, value INTEGER NOT NULL) WITHOUT ROWID`,
			`CREATE TABLE serve_tokens (
				digest TEXT NOT NULL PRIMARY KEY CHECK (length(digest) = 64),
				name TEXT NOT NULL UNIQUE CHECK (name <> ''),
				scopes TEXT NOT NULL,
				devices TEXT NOT NULL,
				created INTEGER NOT NULL,
				expires INTEGER NOT NULL CHECK (expires > created)
			) WITHOUT ROWID`,
		},
	}}
}

// SchemaVersion is the newest schema this core writes.
func SchemaVersion() int { return newest(migrations()) }

func newest(chain []migration) int { return chain[len(chain)-1].version }

// ErrIncompatibleSchema means the database was migrated past what this core can use.
var ErrIncompatibleSchema = errors.New("sqlite: database schema is newer than this core can use")

func (s *Store) migrate(ctx context.Context) error {
	var version int
	if err := s.db.QueryRowContext(ctx, `PRAGMA user_version`).Scan(&version); err != nil {
		return fmt.Errorf("sqlite: read schema version: %w", err)
	}
	chain := s.chain()
	latest := newest(chain)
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
	for _, m := range chain {
		if m.version <= version {
			continue
		}
		apply := func(tx *sql.Tx) error {
			// Another process that opened the same database may have applied it since the version was read above: the
			// transaction holds the write lock, so this read is the truth.
			var current int
			if err := tx.QueryRowContext(ctx, `PRAGMA user_version`).Scan(&current); err != nil {
				return fmt.Errorf("sqlite: migration %d: %w", m.version, err)
			}
			if current >= m.version {
				return nil
			}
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
		}
		if err := whileBusy(ctx, func(ctx context.Context) error { return s.tx(ctx, apply) }); err != nil {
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
