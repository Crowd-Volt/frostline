// Package sqlite is the box service's one state authority: session snapshots, the operation journal and an
// append-only transition log, in a service-only SQLite database (modernc.org/sqlite, no cgo).
//
// Every compare-and-swap is one IMMEDIATE transaction that reads the current record, checks it against the expected
// value and the domain's replacement policy, writes the replacement and appends the transition. The database uses
// WAL with synchronous=NORMAL: a committed intent survives a service crash, which is the failure the journal guards.
//
// Schema changes are additive migrations. Each migration records the oldest schema version that can still use the
// database, so the previous core keeps working on a database the next core migrated (rollback is kit-level).
package sqlite

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/url"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"frostline/domain/lifecycle"
	"frostline/domain/model"
	"frostline/domain/request"
	"frostline/domain/settle"
	"frostline/internal/sampler"
	"frostline/ports"

	// Registers the pure-Go "sqlite" database/sql driver, whose errors carry SQLite's result code.
	driver "modernc.org/sqlite"
	sqlite3 "modernc.org/sqlite/lib"
)

// Options configure a Store.
type Options struct {
	// BootID reads the host boot identity. The default reads the kernel identifier.
	BootID func(context.Context) (string, error)
	// Now stamps transition rows with wall time. nil means time.Now.
	Now func() time.Time
	// Capacity bounds the live operation records per device generation. 0 means 512.
	Capacity int
	// MaxTombstones bounds the evicted request ids a device generation remembers. 0 means 65536.
	MaxTombstones int
	// RetainTransitions is how many transition log rows to keep. 0 means 20000.
	RetainTransitions int
	// CheckpointCommits and CheckpointEvery pace the core store's checkpointer (checkpoint.go): a checkpoint after that many
	// write transactions (the first run's count, then tuned), and at least that often. 0 means 200 and a minute. The WAL file is cut back to CheckpointWALBytes (0
	// means 64 MiB) each time it starts again from its head.
	CheckpointCommits  int
	CheckpointEvery    time.Duration
	CheckpointWALBytes int64
	// ReadThrough is how long Open may first read the file from front to back (readThrough), 0 not at all. It is time of its own: a
	// reading that needs more of it is given up, and the open goes on. Only for the one open of a process: a second one beside it
	// would drop the first one's locks.
	ReadThrough time.Duration
}

// Store implements ports.StateStore.
type Store struct {
	db      *sql.DB
	read    *sql.DB       // the core store's plain reads (openReader); nil: they share db
	ckpt    *checkpointer // the core store's checkpoints; nil (a token database): SQLite's autocheckpoint
	dsn     string
	load    *sql.Stmt
	chain   func() []migration       // the schema this database is migrated to: the core's, or a member's token database's
	changed map[string]chan struct{} // by session key: closed and replaced when that record changes (SessionsChanged)
	// changedAt is each session record's last change as changes counts them, from when this process opened the store
	// (SessionsChangedSince).
	changedAt map[string]uint64
	// enrollKeyPath is EnrollKeyFile beside the database ("" for a token database: no invites); enrollKey is its key once read.
	enrollKeyPath string
	enrollKey     []byte
	live          liveNames
	opts          Options
	appended      atomic.Int64
	changeMu      sync.Mutex
	enrollMu      sync.Mutex
	changes       uint64
}

const selectSnapshot = `SELECT revision, generation, owner, phase, app_epoch, time_scale FROM sessions WHERE device = ?`

// Open opens or creates the database at path and migrates it.
func Open(ctx context.Context, path string, opts Options) (*Store, error) {
	if opts.ReadThrough > 0 {
		reading, end := context.WithTimeout(ctx, opts.ReadThrough)
		readThrough(reading, path)
		end()
	}
	s, err := openDB(ctx, path, &opts, migrations, writerPragmas(opts.CheckpointWALBytes))
	if err != nil {
		return nil, err
	}
	s.enrollKeyPath = filepath.Join(filepath.Dir(path), EnrollKeyFile)
	if verifyErr := s.verify(ctx); verifyErr != nil {
		return nil, errors.Join(verifyErr, s.db.Close())
	}
	if bootErr := s.reconcileBoot(ctx); bootErr != nil {
		return nil, errors.Join(bootErr, s.db.Close())
	}
	s.keepLaunchesSince(ctx)
	s.emptyWAL(ctx)
	load, err := s.db.PrepareContext(ctx, selectSnapshot)
	if err != nil {
		return nil, errors.Join(fmt.Errorf("sqlite: prepare: %w", err), s.db.Close())
	}
	s.load = load
	if s.read, err = openReader(ctx, s.dsn); err != nil {
		return nil, errors.Join(err, load.Close(), s.db.Close())
	}
	if s.ckpt, err = startCheckpointer(ctx, path, s.dsn, &s.opts); err != nil {
		return nil, errors.Join(err, s.read.Close(), load.Close(), s.db.Close())
	}
	return s, nil
}

// readers is the read pool's size: the `_session` reads of every device's watch loop and each call's owner check.
const readers = 4

// openReader opens the read pool: query-only connections beside the one writer. In WAL mode a reader does not wait for the
// writer, so a write held up by the disk (a commit's write or a checkpoint's fsync, seconds on a saturated lab disk: 10 s on
// 12-07, BUG-session-store-timeout.md) no longer holds every read behind it on the single connection.
func openReader(ctx context.Context, dsn string) (*sql.DB, error) {
	read, err := sql.Open("sqlite", dsn+"&_pragma=query_only(1)")
	if err != nil {
		return nil, fmt.Errorf("sqlite: open reader: %w", err)
	}
	read.SetMaxOpenConns(readers)
	read.SetMaxIdleConns(readers)
	read.SetConnMaxLifetime(0)
	if err := read.PingContext(ctx); err != nil {
		return nil, errors.Join(fmt.Errorf("sqlite: open reader: %w", err), read.Close())
	}
	return read, nil
}

// reads is the pool for a statement that only reads and is not part of a write's transaction.
func (s *Store) reads() *sql.DB {
	if s.read != nil {
		return s.read
	}
	return s.db
}

// openDB opens the database at path in WAL mode and migrates it along chain. pragmas are more DSN parameters of its connections.
func openDB(ctx context.Context, path string, opts *Options, chain func() []migration, pragmas string) (*Store, error) {
	if opts.Capacity <= 0 {
		opts.Capacity = 512
	}
	if opts.MaxTombstones <= 0 {
		opts.MaxTombstones = 1 << 16
	}
	if opts.RetainTransitions <= 0 {
		opts.RetainTransitions = 20000
	}
	if opts.Now == nil {
		opts.Now = time.Now
	}
	// The path is escaped: a `?` or `#` in it must not become a URI parameter (mode=memory would open an empty, unshared store).
	dsn := "file:" + (&url.URL{Path: path}).EscapedPath() + "?_txlock=immediate&_pragma=busy_timeout(" +
		strconv.FormatInt(busyWait.Milliseconds(), 10) + ")&_pragma=journal_mode(WAL)&_pragma=synchronous(NORMAL)" + pragmas
	db, err := sql.Open("sqlite", dsn)
	if err != nil {
		return nil, fmt.Errorf("sqlite: open %s: %w", path, err)
	}
	// One connection serializes writers in process; IMMEDIATE transactions serialize across processes.
	db.SetMaxOpenConns(1)
	db.SetMaxIdleConns(1)
	db.SetConnMaxLifetime(0)
	s := &Store{db: db, dsn: dsn, opts: *opts, chain: chain}
	if connectErr := connect(ctx, db); connectErr != nil {
		return nil, errors.Join(fmt.Errorf("sqlite: open %s: %w", path, connectErr), db.Close())
	}
	if migrateErr := s.migrate(ctx); migrateErr != nil {
		return nil, errors.Join(migrateErr, db.Close())
	}
	if checkErr := s.checkDurability(ctx); checkErr != nil {
		return nil, errors.Join(checkErr, db.Close())
	}
	return s, nil
}

// busyWait is how long a statement waits for a lock another connection holds; openWait is how long an open waits behind the
// other openers, trying again every busyRetry. A new database's switch to WAL, each migration and the core store's boot
// reconcile are done by one process at a time, and on a loaded box that queue is longer than one statement's wait.
const (
	busyWait  = 2 * time.Second
	openWait  = 30 * time.Second
	busyRetry = 5 * time.Millisecond
)

// connect makes the pool's first connection, which applies the DSN's pragmas. Switching a database that is not in WAL mode yet
// (a new one) is the one lock busy_timeout does not cover: the connection holds a read lock while it asks for the exclusive one,
// so SQLite answers SQLITE_BUSY at once instead of calling the busy handler (waiting there could deadlock). Processes that open
// a new database together therefore try again here (whileBusy). The mode is in the file after the first success, so a later
// open does not meet this.
func connect(ctx context.Context, db *sql.DB) error {
	if err := whileBusy(ctx, db.PingContext); err != nil {
		return fmt.Errorf("connect: %w", err)
	}
	return nil
}

// whileBusy runs do again while it answers SQLITE_BUSY, for up to openWait.
func whileBusy(ctx context.Context, do func(context.Context) error) error {
	deadline, cancel := context.WithTimeout(ctx, openWait)
	defer cancel()
	var last error
	err := sampler.Until(deadline, sampler.Retry, busyRetry, func(context.Context) (bool, error) {
		last = do(ctx) // the caller's context: a try that started is not cut short by the retry window
		return !busy(last), nil
	})
	if last != nil && (err == nil || ctx.Err() == nil) {
		return last // its own failure; or the window ran out and the database stayed locked: say so, not "deadline"
	}
	if err != nil {
		return fmt.Errorf("wait for the lock: %w", err)
	}
	return nil
}

// busy reports SQLITE_BUSY, with any extended code.
func busy(err error) bool {
	var coded *driver.Error
	return errors.As(err, &coded) && coded.Code()&0xff == sqlite3.SQLITE_BUSY
}

// ErrNotDurable means the connection did not come up in WAL mode with synchronous=NORMAL.
var ErrNotDurable = errors.New("sqlite: journal is not durable")

// checkDurability requires WAL with synchronous=NORMAL. Commits survive a service crash within the current boot.
func (s *Store) checkDurability(ctx context.Context) error {
	mode, level, err := s.Durability(ctx)
	if err != nil {
		return err
	}
	const normal = 1
	if mode != "wal" || level != normal {
		return fmt.Errorf("%w (journal_mode=%s synchronous=%d)", ErrNotDurable, mode, level)
	}
	return nil
}

// Durability reports the connection's journal mode and synchronous level (1 is NORMAL).
func (s *Store) Durability(ctx context.Context) (mode string, synchronous int, err error) {
	if err := s.db.QueryRowContext(ctx, `PRAGMA journal_mode`).Scan(&mode); err != nil {
		return "", 0, fmt.Errorf("sqlite: journal mode: %w", err)
	}
	if err := s.db.QueryRowContext(ctx, `PRAGMA synchronous`).Scan(&synchronous); err != nil {
		return "", 0, fmt.Errorf("sqlite: synchronous: %w", err)
	}
	return mode, synchronous, nil
}

// Close closes the database.
func (s *Store) Close() error {
	var load error
	if s.load != nil { // a token database prepares none
		load = s.load.Close()
	}
	var read error
	if s.read != nil {
		read = s.read.Close()
	}
	ckpt := s.ckpt.close() // before the writer, whose close checkpoints what is left
	if err := errors.Join(load, read, ckpt, s.db.Close()); err != nil {
		return fmt.Errorf("sqlite: close: %w", err)
	}
	return nil
}

// Load implements ports.SnapshotStore.
func (s *Store) Load(ctx context.Context, device model.DeviceID) (model.Snapshot, bool, error) {
	return scanSnapshot(s.load.QueryRowContext(ctx, string(device)), device)
}

func scanSnapshot(row *sql.Row, device model.DeviceID) (model.Snapshot, bool, error) {
	var snap model.Snapshot
	var phase string
	err := row.Scan(&snap.Revision, &snap.Session.Generation, &snap.Owner, &phase, &snap.AppEpoch, &snap.TimeScale)
	if errors.Is(err, sql.ErrNoRows) {
		return model.Snapshot{}, false, nil
	}
	if err != nil {
		return model.Snapshot{}, false, fmt.Errorf("sqlite: load %s: %w", device, err)
	}
	snap.Session.DeviceID = device
	var ok bool
	if snap.Phase, ok = parseSessionPhase(phase); !ok {
		return model.Snapshot{}, false, fmt.Errorf("sqlite: stored session phase %q", phase)
	}
	if err := snap.Validate(); err != nil {
		return model.Snapshot{}, false, fmt.Errorf("sqlite: stored snapshot: %w", err)
	}
	return snap, true, nil
}

func parseSessionPhase(name string) (model.SessionPhase, bool) {
	for _, p := range model.SessionPhases() {
		if p.String() == name {
			return p, true
		}
	}
	return 0, false
}

// CompareAndSwap implements ports.SnapshotStore.
func (s *Store) CompareAndSwap(ctx context.Context, expected, replacement *model.Snapshot) (bool, error) {
	if !lifecycle.CanReplace(expected, replacement) {
		return false, nil
	}
	device := replacement.Session.DeviceID
	swapped := false
	err := s.tx(ctx, func(tx *sql.Tx) error {
		current, ok, err := scanSnapshot(tx.QueryRowContext(ctx, selectSnapshot, string(device)), device)
		if err != nil {
			return err
		}
		if (expected == nil && ok) || (expected != nil && (!ok || current != *expected)) {
			return nil
		}
		from := ""
		if ok {
			from = current.Phase.String()
		}
		if err := s.writeSnapshot(ctx, tx, from, replacement); err != nil {
			return err
		}
		swapped = true
		return nil
	})
	return swapped, err
}

// writeSnapshot stores replacement as its device's row and logs the change from the phase from ("" for a new row).
func (s *Store) writeSnapshot(ctx context.Context, tx *sql.Tx, from string, replacement *model.Snapshot) error {
	device := replacement.Session.DeviceID
	if _, err := tx.ExecContext(ctx, `INSERT INTO sessions (device, revision, generation, owner, phase, app_epoch,
		time_scale) VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT (device) DO UPDATE SET revision = excluded.revision,
		generation = excluded.generation, owner = excluded.owner, phase = excluded.phase,
		app_epoch = excluded.app_epoch, time_scale = excluded.time_scale`,
		string(device), int64(replacement.Revision), int64(replacement.Session.Generation),
		string(replacement.Owner), replacement.Phase.String(), int64(replacement.AppEpoch),
		int64(replacement.TimeScale)); err != nil {
		return fmt.Errorf("sqlite: write session %s: %w", device, err)
	}
	return s.appendTransition(ctx, tx, &transition{
		kind: "session", device: device, generation: replacement.Session.Generation, owner: replacement.Owner,
		from: from, to: replacement.Phase.String(), revision: replacement.Revision,
	})
}

// endInput ends the input row of the device at key, in the transaction that ends or replaces its session record: input of a
// session that is over has no authority, and a row left ready reads as a live device. A key with no row, or an ended one,
// is left as it is. Operations are not touched: what a pending one did is not known here, and the journal's reconcile
// settles it.
func (s *Store) endInput(ctx context.Context, tx *sql.Tx, key string) error {
	current, found, err := scanSnapshot(tx.QueryRowContext(ctx, selectSnapshot, key), model.DeviceID(key))
	if err != nil || !found || current.Phase.Terminal() {
		return err
	}
	ended := current
	ended.Revision++
	ended.Phase = model.PhaseEnded
	return s.writeSnapshot(ctx, tx, current.Phase.String(), &ended)
}

// evictedPhase marks a tombstone: the request id had a settled record that was evicted. It is a store-level phase,
// never a domain state, and its payload is empty.
const evictedPhase = "evicted"

// Operation implements ports.OperationStore.
func (s *Store) Operation(ctx context.Context, key ports.OperationKey) (request.State, bool, error) {
	state, found, err := readOperation(ctx, s.db, key)
	if errors.Is(err, ports.ErrReceiptEvicted) {
		return nil, false, err
	}
	if err != nil {
		return nil, false, fmt.Errorf("%w: %w", ports.ErrJournalUnavailable, err)
	}
	return state, found, nil
}

// FindOperation implements ports.OperationStore.
func (s *Store) FindOperation(ctx context.Context, owner model.Owner, id model.RequestID, device model.DeviceID) (
	request.State, bool, error) {
	query := `SELECT device, generation, phase, payload, gesture FROM operations WHERE owner = ? AND request_id = ?`
	args := []any{owner, id}
	if device != "" {
		query += ` AND device = ?`
		args = append(args, device)
	}
	rows, err := s.db.QueryContext(ctx, query+` LIMIT 2`, args...)
	if err != nil {
		return nil, false, fmt.Errorf("sqlite: find receipt: %w", err)
	}
	defer func() { _ = rows.Close() }()
	key := ports.OperationKey{Owner: owner, RequestID: id}
	var phase, payload, gesture string
	found := rows.Next()
	if found {
		if scanErr := rows.Scan(&key.Session.DeviceID, &key.Session.Generation, &phase, &payload, &gesture); scanErr != nil {
			return nil, false, fmt.Errorf("sqlite: scan receipt: %w", scanErr)
		}
		if rows.Next() {
			return nil, false, ports.ErrReceiptAmbiguous
		}
	}
	if readErr := rows.Err(); readErr != nil {
		return nil, false, fmt.Errorf("sqlite: read receipt: %w", readErr)
	}
	if !found {
		return nil, false, nil
	}
	if phase == evictedPhase {
		return nil, false, ports.ErrReceiptEvicted
	}
	state, err := decodeOperation(key, phase, payload, gesture)
	if err != nil {
		return nil, false, fmt.Errorf("sqlite: decode receipt: %w", err)
	}
	return state, true, nil
}

type querier interface {
	QueryRowContext(ctx context.Context, query string, args ...any) *sql.Row
}

func readOperation(ctx context.Context, q querier, key ports.OperationKey) (request.State, bool, error) {
	var phase, payload, gesture string
	err := q.QueryRowContext(ctx, `SELECT phase, payload, gesture FROM operations
		WHERE device = ? AND generation = ? AND owner = ? AND request_id = ?`,
		string(key.Session.DeviceID), int64(key.Session.Generation), string(key.Owner),
		string(key.RequestID)).Scan(&phase, &payload, &gesture)
	if errors.Is(err, sql.ErrNoRows) {
		return nil, false, nil
	}
	if err != nil {
		return nil, false, fmt.Errorf("sqlite: read operation: %w", err)
	}
	if phase == evictedPhase {
		if payload != "" {
			return nil, false, &ports.DamagedRecord{Key: key, Err: corrupt("tombstone with a payload")}
		}
		return nil, false, ports.ErrReceiptEvicted
	}
	state, err := decodeOperation(key, phase, payload, gesture)
	if err != nil {
		return nil, false, err
	}
	return state, true, nil
}

// CompareAndSwapOperation implements ports.OperationStore.
func (s *Store) CompareAndSwapOperation(ctx context.Context, expected, replacement request.State) (bool, error) {
	if !request.CanReplace(expected, replacement) {
		return false, nil
	}
	op := request.OperationOf(replacement)
	key := ports.KeyOf(&op)
	payload, encodeErr := encodeOperation(replacement)
	if encodeErr != nil {
		return false, encodeErr
	}
	swapped := false
	txErr := s.tx(ctx, func(tx *sql.Tx) error {
		current, _, readErr := readOperation(ctx, tx, key)
		if errors.Is(readErr, ports.ErrReceiptEvicted) {
			return nil
		}
		if readErr != nil {
			return readErr
		}
		if current != expected {
			return nil
		}
		if request.Fenced(expected, replacement) {
			live, ok, err := scanSnapshot(tx.QueryRowContext(ctx, selectSnapshot, string(key.Session.DeviceID)),
				key.Session.DeviceID)
			if err != nil {
				return err
			}
			if !ok || !request.Live(&live, &op) {
				return ports.ErrStaleGeneration
			}
		}
		if expected == nil {
			if err := s.makeRoom(ctx, tx, key.Session); err != nil {
				return err
			}
		}
		if _, err := tx.ExecContext(ctx, writeOperation,
			string(key.Session.DeviceID), int64(key.Session.Generation), string(key.Owner), string(key.RequestID),
			replacement.Phase().String(), payload, op.Plan.Gesture); err != nil {
			return fmt.Errorf("sqlite: write operation: %w", err)
		}
		from := ""
		if expected != nil {
			from = expected.Phase().String()
		}
		if err := s.appendTransition(ctx, tx, &transition{
			kind: "operation", device: key.Session.DeviceID, generation: key.Session.Generation, owner: key.Owner,
			requestID: key.RequestID, from: from, to: replacement.Phase().String(),
		}); err != nil {
			return err
		}
		swapped = true
		return nil
	})
	switch {
	case errors.Is(txErr, ports.ErrJournalFull), errors.Is(txErr, ports.ErrStaleGeneration):
		return false, txErr
	case txErr != nil:
		return false, fmt.Errorf("%w: %w", ports.ErrJournalUnavailable, txErr)
	}
	return swapped, nil
}

// writeOperation gives the record the highest touched of its own generation. Only makeRoom reads that number, to order one
// generation's records, so no write looks at the records of other devices and earlier launches, which are kept.
const writeOperation = `INSERT INTO operations (device, generation, owner, request_id, phase, payload, gesture, touched)
	VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7,
		(SELECT COALESCE(MAX(touched), 0) + 1 FROM operations WHERE device = ?1 AND generation = ?2))
	ON CONFLICT (device, generation, owner, request_id)
	DO UPDATE SET phase = excluded.phase, payload = excluded.payload, gesture = excluded.gesture, touched = excluded.touched`

// makeRoom keeps a generation within Capacity live records by turning its least recently written settled record into
// a tombstone, which keeps the request id and nothing else, so what the record says is not read. With nothing settled, or
// with MaxTombstones tombstones already, it returns ErrJournalFull.
func (s *Store) makeRoom(ctx context.Context, tx *sql.Tx, session model.SessionKey) error {
	var live, tombs int
	if err := tx.QueryRowContext(ctx, `SELECT COUNT(*) FILTER (WHERE phase <> ?), COUNT(*) FILTER (WHERE phase = ?)
		FROM operations WHERE device = ? AND generation = ?`, evictedPhase, evictedPhase, string(session.DeviceID),
		int64(session.Generation)).Scan(&live, &tombs); err != nil {
		return fmt.Errorf("sqlite: count operations: %w", err)
	}
	if live < s.opts.Capacity {
		return nil
	}
	if tombs >= s.opts.MaxTombstones {
		return ports.ErrJournalFull
	}
	var key ports.OperationKey // the owner and the request of the one that goes
	var phase string
	err := tx.QueryRowContext(ctx, `SELECT owner, request_id, phase FROM operations
		WHERE device = ? AND generation = ? AND phase IN (?, ?, ?) ORDER BY touched LIMIT 1`,
		string(session.DeviceID), int64(session.Generation), request.Delivered.String(), request.Rejected.String(),
		request.OutcomeUnknown.String()).Scan(&key.Owner, &key.RequestID, &phase)
	if errors.Is(err, sql.ErrNoRows) {
		return ports.ErrJournalFull
	}
	if err != nil {
		return fmt.Errorf("sqlite: pick eviction: %w", err)
	}
	if _, err := tx.ExecContext(ctx, `UPDATE operations SET phase = ?, payload = '' WHERE device = ? AND generation = ?
		AND owner = ? AND request_id = ?`, evictedPhase, string(session.DeviceID), int64(session.Generation),
		string(key.Owner), string(key.RequestID)); err != nil {
		return fmt.Errorf("sqlite: evict: %w", err)
	}
	return s.appendTransition(ctx, tx, &transition{kind: "operation", device: session.DeviceID,
		generation: session.Generation, owner: key.Owner, requestID: key.RequestID, from: phase, to: evictedPhase})
}

// PendingOperations implements ports.OperationStore.
func (s *Store) PendingOperations(ctx context.Context) ([]request.State, error) {
	var pending []request.State
	err := eachOperation(ctx, s.db, pendingOperations, nil, func(_ ports.OperationKey, state request.State) error {
		pending = append(pending, state)
		return nil
	})
	if err != nil {
		return nil, fmt.Errorf("%w: %w", ports.ErrJournalUnavailable, err)
	}
	return pending, nil
}

type rowsQuerier interface {
	QueryContext(ctx context.Context, query string, args ...any) (*sql.Rows, error)
}

const (
	selectOperations = `SELECT device, generation, owner, request_id, phase, payload, gesture FROM operations WHERE `
	inOrder          = ` ORDER BY device, generation, owner, request_id`
	// pendingPhases are the words of the index operations_pending: SQLite takes a partial index only for a condition that names
	// the same phases.
	pendingPhases = `phase IN ('intent_recorded', 'injected')`
	// pendingOperations selects what a restart has to settle. It reads none of the settled records, which are kept.
	pendingOperations = selectOperations + pendingPhases + inOrder
	deviceOperations  = selectOperations + `device = ?` + inOrder
)

// eachOperation decodes every operation row that query (pendingOperations, deviceOperations) selects and calls fn with its key
// and state; a tombstone has a nil state. A row that does not decode stops the scan with a ports.DamagedRecord.
func eachOperation(ctx context.Context, q rowsQuerier, query string, args []any,
	fn func(ports.OperationKey, request.State) error) (err error) {
	rows, err := q.QueryContext(ctx, query, args...)
	if err != nil {
		return fmt.Errorf("sqlite: list operations: %w", err)
	}
	defer func() { err = errors.Join(err, rows.Close()) }()
	type row struct {
		phase, payload, gesture string
		key                     ports.OperationKey
	}
	var all []row
	for rows.Next() {
		var r row
		if scanErr := rows.Scan(&r.key.Session.DeviceID, &r.key.Session.Generation, &r.key.Owner, &r.key.RequestID,
			&r.phase, &r.payload, &r.gesture); scanErr != nil {
			return fmt.Errorf("sqlite: scan operation: %w", scanErr)
		}
		all = append(all, r)
	}
	if rowsErr := rows.Err(); rowsErr != nil {
		return fmt.Errorf("sqlite: list operations: %w", rowsErr)
	}
	for _, r := range all {
		var state request.State
		if r.phase == evictedPhase {
			if r.payload != "" {
				return &ports.DamagedRecord{Key: r.key, Err: corrupt("tombstone with a payload")}
			}
		} else if state, err = decodeOperation(r.key, r.phase, r.payload, r.gesture); err != nil {
			return err
		}
		if err := fn(r.key, state); err != nil {
			return err
		}
	}
	return nil
}

// PruneOperations implements ports.OperationStore. It reads the live generation in its own transaction, so a caller
// can never name a generation the store has not published.
func (s *Store) PruneOperations(ctx context.Context, device model.DeviceID) (int, error) {
	pruned := 0
	err := s.tx(ctx, func(tx *sql.Tx) error {
		live, ok, err := scanSnapshot(tx.QueryRowContext(ctx, selectSnapshot, string(device)), device)
		if err != nil || !ok {
			return err
		}
		var doomed []ports.OperationKey
		err = eachOperation(ctx, tx, deviceOperations, []any{string(device)}, func(key ports.OperationKey, state request.State) error {
			if key.Session.Generation >= live.Session.Generation {
				return nil
			}
			if state == nil || state.Phase().Settled() || state.Phase() == request.Queued {
				doomed = append(doomed, key)
			}
			return nil
		})
		if err != nil {
			return err
		}
		for _, key := range doomed {
			if _, err := tx.ExecContext(ctx, `DELETE FROM operations WHERE device = ? AND generation = ? AND owner = ?
				AND request_id = ?`, string(key.Session.DeviceID), int64(key.Session.Generation), string(key.Owner),
				string(key.RequestID)); err != nil {
				return fmt.Errorf("sqlite: prune: %w", err)
			}
		}
		pruned = len(doomed)
		return nil
	})
	if err != nil {
		return 0, fmt.Errorf("%w: prune: %w", ports.ErrJournalUnavailable, err)
	}
	return pruned, nil
}

// verify decodes every stored session and every operation that is still pending: what the core acts on when it starts. Open runs
// it before the store admits a call, and there corruption is fatal, never skipped. A settled operation is decoded when it is
// asked for: one that is damaged costs its own receipt, not every device's core.
func (s *Store) verify(ctx context.Context) (err error) {
	rows, err := s.db.QueryContext(ctx, `SELECT device FROM sessions ORDER BY device`)
	if err != nil {
		return fmt.Errorf("sqlite: list sessions: %w", err)
	}
	var devices []model.DeviceID
	for rows.Next() {
		var device model.DeviceID
		if err := rows.Scan(&device); err != nil {
			return errors.Join(fmt.Errorf("sqlite: scan session: %w", err), rows.Close())
		}
		devices = append(devices, device)
	}
	if err := errors.Join(rows.Err(), rows.Close()); err != nil {
		return fmt.Errorf("sqlite: list sessions: %w", err)
	}
	for _, device := range devices {
		if _, _, err := scanSnapshot(s.db.QueryRowContext(ctx, selectSnapshot, string(device)), device); err != nil {
			return corrupt("session %s: %v", device, err)
		}
	}
	return eachOperation(ctx, s.db, pendingOperations, nil, func(ports.OperationKey, request.State) error { return nil })
}

// Transition is one row of the append-only transition log.
type Transition struct {
	Wall       time.Time
	Kind       string
	Device     model.DeviceID
	Owner      model.Owner
	RequestID  model.RequestID
	From, To   string
	Seq        int64
	Generation model.Generation
	Revision   model.Revision
}

// Transitions returns up to limit of the device's most recent log rows, newest first.
func (s *Store) Transitions(ctx context.Context, device model.DeviceID, limit int) (out []Transition, err error) {
	rows, err := s.db.QueryContext(ctx, `SELECT seq, wall_ns, kind, device, generation, owner, request_id, from_phase,
		to_phase, revision FROM transitions WHERE device = ? ORDER BY seq DESC LIMIT ?`, string(device), limit)
	if err != nil {
		return nil, fmt.Errorf("sqlite: transitions: %w", err)
	}
	defer func() { err = errors.Join(err, rows.Close()) }()
	for rows.Next() {
		var t Transition
		var wall int64
		if err := rows.Scan(&t.Seq, &wall, &t.Kind, &t.Device, &t.Generation, &t.Owner, &t.RequestID, &t.From, &t.To,
			&t.Revision); err != nil {
			return nil, fmt.Errorf("sqlite: scan transition: %w", err)
		}
		t.Wall = time.Unix(0, wall)
		out = append(out, t)
	}
	if err := rows.Err(); err != nil {
		return nil, fmt.Errorf("sqlite: transitions: %w", err)
	}
	return out, nil
}

type transition struct {
	kind, from, to string
	device         model.DeviceID
	owner          model.Owner
	requestID      model.RequestID
	generation     model.Generation
	revision       model.Revision
}

// pruneEvery is how many appends pass between retention sweeps.
const pruneEvery = 256

func (s *Store) appendTransition(ctx context.Context, tx *sql.Tx, t *transition) error {
	result, err := tx.ExecContext(ctx, `INSERT INTO transitions (wall_ns, kind, device, generation, owner, request_id,
		from_phase, to_phase, revision) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)`, s.opts.Now().UnixNano(), t.kind,
		string(t.device), int64(t.generation), string(t.owner), string(t.requestID), t.from, t.to, int64(t.revision))
	if err != nil {
		return fmt.Errorf("sqlite: append transition: %w", err)
	}
	if s.appended.Add(1)%pruneEvery != 0 {
		return nil
	}
	seq, err := result.LastInsertId()
	if err != nil {
		return fmt.Errorf("sqlite: append transition: %w", err)
	}
	if _, err := tx.ExecContext(ctx, `DELETE FROM transitions WHERE seq <= ?`,
		seq-int64(s.opts.RetainTransitions)); err != nil {
		return fmt.Errorf("sqlite: transition retention: %w", err)
	}
	return nil
}

func (s *Store) tx(ctx context.Context, fn func(*sql.Tx) error) error {
	tx, err := s.db.BeginTx(ctx, nil)
	if err != nil {
		return fmt.Errorf("sqlite: begin: %w", err)
	}
	if err := fn(tx); err != nil {
		return errors.Join(err, rollback(tx))
	}
	if err := tx.Commit(); err != nil {
		return fmt.Errorf("sqlite: commit: %w", err)
	}
	s.ckpt.committed()
	return nil
}

func rollback(tx *sql.Tx) error {
	if err := tx.Rollback(); err != nil && !errors.Is(err, sql.ErrTxDone) {
		return fmt.Errorf("sqlite: rollback: %w", err)
	}
	return nil
}

// payload is the stored form of an operation. Identity (owner, device, generation, request id) is in the key columns.
type payload struct {
	ReceiptAt          *int64              `json:"receipt_at,omitempty"`
	Route              string              `json:"route"`
	Wait               string              `json:"wait"`
	ReceiverEpoch      model.ReceiverEpoch `json:"receiver_epoch,omitempty"`
	Expectations       []string            `json:"expectations"`
	Error              []string            `json:"error,omitempty"`
	X                  float64             `json:"x"`
	Y                  float64             `json:"y"`
	Epoch              int64               `json:"epoch"`
	Hold               int64               `json:"hold"`
	InjectorPlan       int64               `json:"injector_plan,omitempty"`
	ReceiverGeneration model.Generation    `json:"receiver_generation,omitempty"`
	Settlement         settle.Phase        `json:"settlement,omitempty"`
}

func encodeOperation(state request.State) (string, error) {
	op := request.OperationOf(state)
	plan := op.Plan
	p := payload{
		ReceiverEpoch: op.Receiver.Epoch, ReceiverGeneration: op.Receiver.Generation,
		Epoch: int64(plan.AppEpoch), X: plan.Point.X, Y: plan.Point.Y, Hold: int64(plan.Hold),
		Route: plan.Route.String(), Wait: plan.Wait.String(), Expectations: []string{},
	}
	for _, r := range plan.Expectation.Requirements() {
		p.Expectations = append(p.Expectations, r.String())
	}
	var receipt *model.Receipt
	switch state := state.(type) {
	case request.QueuedState:
		receipt = &state.Receipt.Receipt
	case request.DeliveredState:
		receipt = &state.Receipt.Receipt
		p.Settlement = state.Settlement
	case request.RejectedState:
		e := state.Error
		p.Error = []string{e.Code.String(), e.Phase.String(), e.Effect.String(), e.Reason}
	case request.AdmittedState:
		return "", &model.InvalidValue{Field: "admitted requests have no durable record"}
	case request.IntentRecordedState, request.InjectedState, request.OutcomeUnknownState:
	}
	if receipt != nil {
		at := int64(receipt.At)
		p.ReceiptAt, p.InjectorPlan = &at, int64(receipt.InjectorPlan)
	}
	raw, err := json.Marshal(p)
	if err != nil {
		return "", fmt.Errorf("sqlite: encode operation: %w", err)
	}
	return string(raw), nil
}

// ErrCorruptRecord means a stored record does not decode to a valid domain value.
var ErrCorruptRecord = errors.New("sqlite: corrupt stored record")

func corrupt(format string, args ...any) error {
	return fmt.Errorf("%w: "+format, append([]any{ErrCorruptRecord}, args...)...)
}

// decodeOperation is the state a row holds. A row that holds none is a ports.DamagedRecord, which names it.
func decodeOperation(key ports.OperationKey, phase, raw, gesture string) (request.State, error) {
	state, err := decodeState(key, phase, raw, gesture)
	if err != nil {
		return nil, &ports.DamagedRecord{Key: key, Err: err}
	}
	return state, nil
}

func decodeState(key ports.OperationKey, phaseName, raw, gesture string) (request.State, error) {
	phase, ok := request.ParsePhase(phaseName)
	if !ok {
		return nil, corrupt("phase %q", phaseName)
	}
	var p payload
	dec := json.NewDecoder(strings.NewReader(raw))
	dec.DisallowUnknownFields()
	if err := dec.Decode(&p); err != nil {
		return nil, corrupt("payload: %v", err)
	}
	if _, err := dec.Token(); !errors.Is(err, io.EOF) {
		return nil, corrupt("payload has trailing data")
	}
	if err := consistent(phase, &p); err != nil {
		return nil, err
	}
	hold, err := model.NewAppMilliseconds(p.Hold)
	if err != nil {
		return nil, corrupt("hold: %v", err)
	}
	plan := model.InputPlan{
		Session: key.Session, AppEpoch: model.AppEpoch(p.Epoch),
		Point: model.Point{X: p.X, Y: p.Y, Space: model.SpaceDisplay}, Hold: hold, Gesture: gesture,
	}
	if plan.Route, ok = parseRoute(p.Route); !ok {
		return nil, corrupt("route %q", p.Route)
	}
	if plan.Wait, ok = parseWait(p.Wait); !ok {
		return nil, corrupt("wait %q", p.Wait)
	}
	for _, name := range p.Expectations {
		r, ok := parseExpectation(name)
		if !ok {
			return nil, corrupt("expectation %q", name)
		}
		plan.Expectation |= model.Expect(r)
	}
	op := request.Operation{
		Owner: key.Owner, RequestID: key.RequestID, Plan: plan,
		Receiver: model.ReceiverIdentity{Epoch: p.ReceiverEpoch, Generation: p.ReceiverGeneration},
	}
	state, err := stateOf(phase, &op, &p)
	if err != nil {
		return nil, err
	}
	if err := request.ValidateState(state); err != nil {
		return nil, corrupt("%v", err)
	}
	return state, nil
}

// consistent refuses a payload whose fields contradict its phase: receipt fields belong to Queued and Delivered, an
// error to Rejected, and an injector plan number to a receipt.
func consistent(phase request.Phase, p *payload) error {
	hasReceipt := phase == request.Queued || phase == request.Delivered
	switch {
	case (p.ReceiptAt != nil) != hasReceipt:
		return corrupt("receipt fields do not match phase %s", phase)
	case p.Settlement != 0 && phase != request.Delivered:
		return corrupt("settlement without a delivered receipt")
	case p.InjectorPlan != 0 && !hasReceipt:
		return corrupt("injector plan without a receipt")
	case (p.Error != nil) != (phase == request.Rejected):
		return corrupt("error fields do not match phase %s", phase)
	}
	return nil
}

func stateOf(phase request.Phase, op *request.Operation, p *payload) (request.State, error) {
	receipt := func() (model.Receipt, error) {
		if p.ReceiptAt == nil {
			return model.Receipt{}, corrupt("receipt time missing")
		}
		return model.Receipt{Session: op.Plan.Session, AppEpoch: op.Plan.AppEpoch, RequestID: op.RequestID,
			At: model.MonotonicNS(*p.ReceiptAt), InjectorPlan: model.PlanID(p.InjectorPlan)}, nil
	}
	switch phase {
	case request.IntentRecorded:
		return request.IntentRecordedState{Op: *op}, nil
	case request.Injected:
		return request.InjectedState{Op: *op}, nil
	case request.OutcomeUnknown:
		return request.OutcomeUnknownState{Op: *op}, nil
	case request.Queued:
		r, err := receipt()
		return request.QueuedState{Op: *op, Receipt: model.QueuedReceipt{Receipt: r}}, err
	case request.Delivered:
		r, err := receipt()
		return request.DeliveredState{Op: *op, Receipt: model.DeliveredReceipt{Receipt: r}, Settlement: p.Settlement}, err
	case request.Rejected:
		e, err := decodeError(p.Error)
		return request.RejectedState{Op: *op, Error: e}, err
	case request.Admitted:
	}
	return nil, corrupt("admitted requests have no durable record")
}

func decodeError(fields []string) (model.CommandError, error) {
	if len(fields) != 4 {
		return model.CommandError{}, corrupt("rejection")
	}
	code, okCode := model.ParseErrorCode(fields[0])
	phase, okPhase := model.ParseErrorPhase(fields[1])
	effect, okEffect := model.ParseEffectStatus(fields[2])
	if !okCode || !okPhase || !okEffect || effect != model.EffectNone || fields[3] == "" {
		return model.CommandError{}, corrupt("rejection")
	}
	return model.Fail(code, phase, effect, fields[3]), nil
}

func parseRoute(name string) (model.Route, bool) {
	for _, r := range []model.Route{model.RouteControl, model.RouteMailbox} {
		if r.String() == name {
			return r, true
		}
	}
	return 0, false
}

func parseWait(name string) (model.WaitMode, bool) {
	for _, w := range []model.WaitMode{model.WaitSettle, model.WaitImmediate} {
		if w.String() == name {
			return w, true
		}
	}
	return 0, false
}

func parseExpectation(name string) (model.Expectation, bool) {
	for _, e := range model.Expectations() {
		if e.String() == name {
			return e, true
		}
	}
	return 0, false
}
