package sqlite

import (
	"bytes"
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"maps"
	"reflect"
	"regexp"
	"strings"

	"frostline/domain/lifecycle"
	"frostline/domain/model"
)

// SoloSession is the key of the solo session (the one started without --device). It is not a valid device name.
const SoloSession = "@solo"

// MaxSessionDoc bounds one stored document (a session record is a few KiB).
const MaxSessionDoc = 256 << 10

// legacySessionsImported is the meta key set once the session.json and boot.json files of an older kit are in the tables.
const legacySessionsImported = "legacy_sessions_imported"

var (
	// ErrSessionRecord is a key or document the tables never hold.
	ErrSessionRecord = errors.New("sqlite: invalid session record")
	bootRunRE        = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$`)
)

// ValidSessionKey reports whether key names a session slot: a device name, or SoloSession.
func ValidSessionKey(key string) error {
	if key == SoloSession || deviceRE.MatchString(key) {
		return nil
	}
	return fmt.Errorf("%w: session key %q", ErrSessionRecord, key)
}

// ValidBootRun reports whether run is a run id a boot record can name.
func ValidBootRun(run string) error {
	if !bootRunRE.MatchString(run) || strings.Contains(run, "..") {
		return fmt.Errorf("%w: run id %q", ErrSessionRecord, run)
	}
	return nil
}

// objectDoc parses doc as one JSON object, bounded.
func objectDoc(doc []byte) (map[string]json.RawMessage, error) {
	if len(doc) > MaxSessionDoc {
		return nil, fmt.Errorf("%w: document over %d bytes", ErrSessionRecord, MaxSessionDoc)
	}
	var m map[string]json.RawMessage
	if err := json.Unmarshal(doc, &m); err != nil || m == nil {
		return nil, fmt.Errorf("%w: not a JSON object", ErrSessionRecord)
	}
	return m, nil
}

// sessionID is the document's "id" (a string), or "".
func sessionID(m map[string]json.RawMessage) string {
	var id string
	if json.Unmarshal(m["id"], &id) != nil {
		return ""
	}
	return id
}

// jsonEqual compares two JSON values the way Python's == compares the loaded values; a missing value is null.
func jsonEqual(a, b json.RawMessage) bool {
	decode := func(raw json.RawMessage) (v any) {
		if len(raw) == 0 {
			return nil
		}
		if err := json.Unmarshal(raw, &v); err != nil {
			return raw
		}
		return v
	}
	return reflect.DeepEqual(decode(a), decode(b))
}

func isNull(raw json.RawMessage) bool {
	t := bytes.TrimSpace(raw)
	return len(t) == 0 || string(t) == "null"
}

// IsRecordError reports a refusal of a malformed session key, run id or document.
func (s *Store) IsRecordError(err error) bool { return errors.Is(err, ErrSessionRecord) }

// ValidRun is ValidBootRun (the handler's projection checks the run id it writes under).
func (s *Store) ValidRun(run string) error { return ValidBootRun(run) }

// Session returns the document stored for key, its revision, and whether there is one.
func (s *Store) Session(ctx context.Context, key string) (doc []byte, rev int64, found bool, err error) {
	if verr := ValidSessionKey(key); verr != nil {
		return nil, 0, false, verr
	}
	var text string
	err = s.db.QueryRowContext(ctx, `SELECT doc, doc_rev FROM session_docs WHERE device = ?`, key).Scan(&text, &rev)
	switch {
	case errors.Is(err, sql.ErrNoRows):
		return nil, 0, false, nil
	case err != nil:
		return nil, 0, false, fmt.Errorf("sqlite: session %s: %w", key, err)
	}
	return []byte(text), rev, true, nil
}

// SessionDoc is Session without the revision (hostfacts.SessionBook).
func (s *Store) SessionDoc(ctx context.Context, key string) ([]byte, bool, error) {
	doc, _, found, err := s.Session(ctx, key)
	return doc, found, err
}

// docFacts reads the fields of a stored document that the lifecycle judges. A document without a string state has "".
func docFacts(key string, m map[string]json.RawMessage, rev int64) *lifecycle.LegacyFacts {
	f := &lifecycle.LegacyFacts{Device: model.DeviceID(key), Revision: model.Revision(rev)}
	if json.Unmarshal(m["state"], &f.State) != nil {
		f.State = ""
	}
	var pid int
	f.HasSupervisor = json.Unmarshal(m["supervisor_pid"], &pid) == nil && pid > 0
	var fence lifecycle.Fence
	if json.Unmarshal(m["fence"], &fence) == nil {
		f.Generation, f.AppEpoch = fence.Generation, fence.AppEpoch
	}
	return f
}

// docState is the document's `state`, and whether it is a string.
func docState(m map[string]json.RawMessage) (string, bool) {
	var state string
	if isNull(m["state"]) || json.Unmarshal(m["state"], &state) != nil {
		return "", false
	}
	return state, true
}

// follow is the one gate on a change of `state` within a session: next, the whole record after the write, must be a state
// domain/lifecycle lets cur move to. A supervisor named by the same write counts.
func follow(key string, cur, next map[string]json.RawMessage, rev int64) error {
	if jsonEqual(cur["state"], next["state"]) {
		return nil
	}
	facts := docFacts(key, cur, rev)
	facts.HasSupervisor = facts.HasSupervisor || docFacts(key, next, rev).HasSupervisor
	to, ok := docState(next)
	if !ok {
		return &lifecycle.TransitionError{From: facts.State}
	}
	if _, err := lifecycle.Follow(facts, to); err != nil {
		return fmt.Errorf("sqlite: session %s: %w", key, err)
	}
	return nil
}

// PutSession replaces the document for key (a new `up`) and returns the new revision. The same session id may only move
// as domain/lifecycle allows. A new id starts a new record, over an empty slot or a session that is over: failed, ended,
// or one gone says is dead (nil: none is). Anything else is a *lifecycle.TransitionError and nothing is written. With box, the
// write is the box's own, and an app-run folder it names for the first time is recorded beside the run's owner (runlaunch.go).
func (s *Store) PutSession(ctx context.Context, key string, doc []byte, gone func(stored []byte) bool, box ...lifecycle.BoxState) (int64, error) {
	if err := ValidSessionKey(key); err != nil {
		return 0, err
	}
	m, err := objectDoc(doc)
	if err != nil {
		return 0, err
	}
	var rev int64
	err = s.tx(ctx, func(tx *sql.Tx) error {
		var text string
		var was int64
		var cur map[string]json.RawMessage
		switch e := tx.QueryRowContext(ctx, `SELECT doc, doc_rev FROM session_docs WHERE device = ?`, key).Scan(&text, &was); {
		case errors.Is(e, sql.ErrNoRows):
		case e != nil:
			return fmt.Errorf("sqlite: session %s: %w", key, e)
		default:
			if cur, e = objectDoc([]byte(text)); e != nil {
				return corrupt("session %s: %v", key, e)
			}
		}
		if cur != nil && sessionID(cur) == sessionID(m) {
			if e := follow(key, cur, m, was); e != nil {
				return e
			}
		} else {
			var old *lifecycle.LegacyFacts
			if cur != nil {
				old = docFacts(key, cur, was)
			}
			to, _ := docState(m)
			if e := lifecycle.Replace(old, cur != nil && gone != nil && gone([]byte(text)), to); e != nil {
				return fmt.Errorf("sqlite: session %s: %w", key, e)
			}
		}
		e := tx.QueryRowContext(ctx, `INSERT INTO session_docs (device, session_id, doc, doc_rev, updated) VALUES (?, ?, ?, 1, ?)
			ON CONFLICT (device) DO UPDATE SET session_id = excluded.session_id, doc = excluded.doc,
			doc_rev = session_docs.doc_rev + 1, updated = excluded.updated RETURNING doc_rev`,
			key, sessionID(m), string(doc), s.opts.Now().UnixMilli()).Scan(&rev)
		if e != nil {
			return fmt.Errorf("sqlite: put session %s: %w", key, e)
		}
		return s.recordLaunch(ctx, tx, key, cur, m, box)
	})
	return rev, err
}

// MergeSession is the compare-and-set of the legacy write_session(fields=, expect=), in one transaction: nothing is written
// unless a record exists, its id is doc's id, and every expect field holds its value; then only the named fields of doc are
// copied in (stop_by only while the record has none). It reports whether it wrote. A change of `state` that
// domain/lifecycle does not allow is a *lifecycle.TransitionError and nothing is written. box is PutSession's.
func (s *Store) MergeSession(ctx context.Context, key string, doc []byte, fields []string, expect map[string]json.RawMessage,
	box ...lifecycle.BoxState) (wrote bool, rev int64, err error) {
	if verr := ValidSessionKey(key); verr != nil {
		return false, 0, verr
	}
	in, err := objectDoc(doc)
	if err != nil {
		return false, 0, err
	}
	err = s.tx(ctx, func(tx *sql.Tx) error {
		var text string
		switch e := tx.QueryRowContext(ctx, `SELECT doc, doc_rev FROM session_docs WHERE device = ?`, key).Scan(&text, &rev); {
		case errors.Is(e, sql.ErrNoRows):
			return nil
		case e != nil:
			return fmt.Errorf("sqlite: session %s: %w", key, e)
		}
		cur, e := objectDoc([]byte(text))
		if e != nil {
			return corrupt("session %s: %v", key, e)
		}
		if !jsonEqual(cur["id"], in["id"]) {
			return nil
		}
		for k, v := range expect {
			if !jsonEqual(cur[k], v) {
				return nil
			}
		}
		before := maps.Clone(cur)
		for _, k := range fields {
			v, ok := in[k]
			if !ok || (k == "stop_by" && !isNull(cur[k])) {
				continue
			}
			cur[k] = v
		}
		if refused := follow(key, before, cur, rev); refused != nil {
			return refused
		}
		merged, e := json.Marshal(cur)
		if e != nil || len(merged) > MaxSessionDoc {
			return fmt.Errorf("%w: merged document", ErrSessionRecord)
		}
		rev++
		if _, e := tx.ExecContext(ctx, `UPDATE session_docs SET session_id = ?, doc = ?, doc_rev = ?, updated = ? WHERE device = ?`,
			sessionID(cur), string(merged), rev, s.opts.Now().UnixMilli(), key); e != nil {
			return fmt.Errorf("sqlite: merge session %s: %w", key, e)
		}
		if e := s.recordLaunch(ctx, tx, key, before, cur, box); e != nil {
			return e
		}
		wrote = true
		return nil
	})
	return wrote, rev, err
}

// Sessions returns every stored document by key.
func (s *Store) Sessions(ctx context.Context) (out map[string]json.RawMessage, err error) {
	rows, err := s.db.QueryContext(ctx, `SELECT device, doc FROM session_docs ORDER BY device`)
	if err != nil {
		return nil, fmt.Errorf("sqlite: list sessions: %w", err)
	}
	defer func() { err = errors.Join(err, rows.Close()) }()
	out = make(map[string]json.RawMessage)
	for rows.Next() {
		var key, doc string
		if err := rows.Scan(&key, &doc); err != nil {
			return nil, fmt.Errorf("sqlite: scan session: %w", err)
		}
		out[key] = json.RawMessage(doc)
	}
	if err := rows.Err(); err != nil {
		return nil, fmt.Errorf("sqlite: list sessions: %w", err)
	}
	return out, nil
}

// SessionRows returns every stored document and its revision by key (Reconcile builds each lifecycle snapshot from them).
func (s *Store) SessionRows(ctx context.Context) (docs map[string]json.RawMessage, revs map[string]int64, err error) {
	rows, err := s.db.QueryContext(ctx, `SELECT device, doc, doc_rev FROM session_docs ORDER BY device`)
	if err != nil {
		return nil, nil, fmt.Errorf("sqlite: list sessions: %w", err)
	}
	defer func() { err = errors.Join(err, rows.Close()) }()
	docs, revs = make(map[string]json.RawMessage), make(map[string]int64)
	for rows.Next() {
		var key, doc string
		var rev int64
		if err := rows.Scan(&key, &doc, &rev); err != nil {
			return nil, nil, fmt.Errorf("sqlite: scan session: %w", err)
		}
		docs[key], revs[key] = json.RawMessage(doc), rev
	}
	if err := rows.Err(); err != nil {
		return nil, nil, fmt.Errorf("sqlite: list sessions: %w", err)
	}
	return docs, revs, nil
}

// PutBoot replaces the boot record of a run.
func (s *Store) PutBoot(ctx context.Context, run string, doc []byte) error {
	if err := ValidBootRun(run); err != nil {
		return err
	}
	if _, err := objectDoc(doc); err != nil {
		return err
	}
	_, err := s.db.ExecContext(ctx, `INSERT INTO boot_records (run_id, doc, updated) VALUES (?, ?, ?)
		ON CONFLICT (run_id) DO UPDATE SET doc = excluded.doc, updated = excluded.updated`, run, string(doc), s.opts.Now().UnixMilli())
	if err != nil {
		return fmt.Errorf("sqlite: put boot %s: %w", run, err)
	}
	return nil
}

// Boot returns the boot record of a run.
func (s *Store) Boot(ctx context.Context, run string) ([]byte, bool, error) {
	if err := ValidBootRun(run); err != nil {
		return nil, false, err
	}
	var doc string
	err := s.db.QueryRowContext(ctx, `SELECT doc FROM boot_records WHERE run_id = ?`, run).Scan(&doc)
	switch {
	case errors.Is(err, sql.ErrNoRows):
		return nil, false, nil
	case err != nil:
		return nil, false, fmt.Errorf("sqlite: boot %s: %w", run, err)
	}
	return []byte(doc), true, nil
}

// SessionImport is one legacy session.json (Key: device name or SoloSession) or boot.json (Run) to move in.
type SessionImport struct {
	Key string
	Run string
	Doc []byte
}

// LegacySessionsImported reports whether the one-time import of an older kit's session.json files has run.
func (s *Store) LegacySessionsImported(ctx context.Context) (bool, error) {
	var v int
	err := s.db.QueryRowContext(ctx, `SELECT value FROM meta WHERE key = ?`, legacySessionsImported).Scan(&v)
	switch {
	case errors.Is(err, sql.ErrNoRows):
		return false, nil
	case err != nil:
		return false, fmt.Errorf("sqlite: read %s: %w", legacySessionsImported, err)
	}
	return v == 1, nil
}

// ImportLegacySessions records an older kit's sessions (Key set) and boot records (Run set) and marks the import done, in
// one transaction. A record already in a table wins over the file. It reports false when the import already ran.
func (s *Store) ImportLegacySessions(ctx context.Context, records []SessionImport) (bool, error) {
	for _, r := range records {
		if _, err := objectDoc(r.Doc); err != nil {
			return false, err
		}
		if r.Run != "" {
			if err := ValidBootRun(r.Run); err != nil {
				return false, err
			}
		} else if err := ValidSessionKey(r.Key); err != nil {
			return false, err
		}
	}
	done := false
	now := s.opts.Now().UnixMilli()
	err := s.tx(ctx, func(tx *sql.Tx) error {
		var v int
		switch err := tx.QueryRowContext(ctx, `SELECT value FROM meta WHERE key = ?`, legacySessionsImported).Scan(&v); {
		case err == nil && v == 1:
			return nil
		case err != nil && !errors.Is(err, sql.ErrNoRows):
			return fmt.Errorf("sqlite: read %s: %w", legacySessionsImported, err)
		}
		for _, r := range records {
			var err error
			if r.Run != "" {
				_, err = tx.ExecContext(ctx, `INSERT INTO boot_records (run_id, doc, updated) VALUES (?, ?, ?)
					ON CONFLICT (run_id) DO NOTHING`, r.Run, string(r.Doc), now)
			} else {
				m, _ := objectDoc(r.Doc)
				_, err = tx.ExecContext(ctx, `INSERT INTO session_docs (device, session_id, doc, doc_rev, updated) VALUES (?, ?, ?, 1, ?)
					ON CONFLICT (device) DO NOTHING`, r.Key, sessionID(m), string(r.Doc), now)
			}
			if err != nil {
				return fmt.Errorf("sqlite: import session record: %w", err)
			}
		}
		if _, err := tx.ExecContext(ctx, `INSERT INTO meta (key, value) VALUES (?, 1)
			ON CONFLICT (key) DO UPDATE SET value = 1`, legacySessionsImported); err != nil {
			return fmt.Errorf("sqlite: mark %s: %w", legacySessionsImported, err)
		}
		done = true
		return nil
	})
	if err != nil {
		return false, err
	}
	return done, nil
}
