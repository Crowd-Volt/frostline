package sqlite

import (
	"bytes"
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"maps"
	"path/filepath"
	"reflect"
	"slices"
	"strings"
	"sync"

	"frostline/domain/lazyre"
	"frostline/domain/lifecycle"
	"frostline/domain/model"
	"frostline/ports"
)

// SoloSession is the key of the solo session (the one started without --device). It is not a valid device name.
const SoloSession = "@solo"

// MaxSessionDoc bounds one stored document (a session record is a few KiB).
const MaxSessionDoc = 256 << 10

var (
	// ErrSessionRecord is a key or document the tables never hold.
	ErrSessionRecord = errors.New("sqlite: invalid session record")
	bootRunRE        = lazyre.New(`^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$`)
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
func (s *Store) IsRecordError(err error) bool {
	return errors.Is(err, ErrSessionRecord) || errors.Is(err, ErrRunDoc) || errors.Is(err, ErrAppRecord)
}

// ValidRun is ValidBootRun (the handler's projection checks the run id it writes under).
func (s *Store) ValidRun(run string) error { return ValidBootRun(run) }

// Session returns the document stored for key, its revision, and whether there is one.
func (s *Store) Session(ctx context.Context, key string) (doc []byte, rev int64, found bool, err error) {
	if verr := ValidSessionKey(key); verr != nil {
		return nil, 0, false, verr
	}
	var text string
	err = s.reads().QueryRowContext(ctx, `SELECT doc, doc_rev FROM session_docs WHERE device = ?`, key).Scan(&text, &rev)
	switch {
	case errors.Is(err, sql.ErrNoRows):
		return nil, 0, false, nil
	case err != nil:
		return nil, 0, false, fmt.Errorf("sqlite: session %s: %w", key, err)
	}
	return []byte(text), rev, true, nil
}

// SessionsChanged returns a channel that is closed at the next change to the session record at key (a put, or a merge that
// wrote), so a wait on a record reads it again when it may have changed and not on a timer. Every writer is in this process: the
// Python runtime writes through the core's _session verb.
func (s *Store) SessionsChanged(key string) <-chan struct{} {
	s.changeMu.Lock()
	defer s.changeMu.Unlock()
	if s.changed == nil {
		s.changed = map[string]chan struct{}{}
	}
	if s.changed[key] == nil {
		s.changed[key] = make(chan struct{})
	}
	return s.changed[key]
}

// SessionsChangedSince names the session records that changed after mark, the now of an earlier call (0: any time since the store was
// opened), so a reader that keeps what it read of all records asks only for those again. A record is named after its change is
// written: take the mark first and read then, and no change is missed (one may be read twice).
func (s *Store) SessionsChangedSince(mark uint64) (keys []string, now uint64) {
	s.changeMu.Lock()
	defer s.changeMu.Unlock()
	if s.changes == mark {
		return nil, mark
	}
	for key, at := range s.changedAt {
		if at > mark {
			keys = append(keys, key)
		}
	}
	return keys, s.changes
}

func (s *Store) sessionsChanged(key string) {
	s.changeMu.Lock()
	defer s.changeMu.Unlock()
	if s.changedAt == nil {
		s.changedAt = map[string]uint64{}
	}
	s.changes++
	s.changedAt[key] = s.changes
	if ch := s.changed[key]; ch != nil {
		close(ch)
		delete(s.changed, key) // the next SessionsChanged makes a new one
	}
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

// over reports whether a record is of a finished session.
func over(m map[string]json.RawMessage) bool {
	state, _ := docState(m)
	return lifecycle.Finished(state)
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
// A record written finished, or under a new id over another, ends the device's input row with it (endInput).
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
			if e := heldElsewhere(ctx, tx, key, sessionID(m)); e != nil {
				return e
			}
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
		if over(m) || (cur != nil && sessionID(cur) != sessionID(m)) {
			if e := s.endInput(ctx, tx, key); e != nil {
				return e
			}
		}
		return s.recordLaunch(ctx, tx, key, cur, m, box)
	})
	if err == nil {
		s.sessionsChanged(key)
	}
	return rev, err
}

// ForgetSession takes the record at key away, with the end of its input row (state clear --all --private: the device is an ordinary one
// from then on, and the record names the app and the run it was private with). The caller has seen that the session is over and that no
// start of the device is under way. No record is no error.
func (s *Store) ForgetSession(ctx context.Context, key string) error {
	if err := ValidSessionKey(key); err != nil {
		return err
	}
	err := s.tx(ctx, func(tx *sql.Tx) error {
		if _, e := tx.ExecContext(ctx, `DELETE FROM session_docs WHERE device = ?`, key); e != nil {
			return fmt.Errorf("sqlite: forget session %s: %w", key, e)
		}
		return s.endInput(ctx, tx, key)
	})
	if err == nil {
		s.sessionsChanged(key)
	}
	return err
}

// MergeSession is the compare-and-set of the legacy write_session(fields=, expect=), in one transaction: nothing is written
// unless a record exists, its id is doc's id, and every expect field holds its value; then only the named fields of doc are
// copied in (stop_by only while the record has none). It reports whether it wrote. A change of `state` that
// domain/lifecycle does not allow is a *lifecycle.TransitionError and nothing is written. box is PutSession's. A merge that
// leaves the record finished ends the device's input row with it (endInput).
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
		cur := map[string]json.RawMessage{}
		switch e := tx.QueryRowContext(ctx, `SELECT doc, doc_rev FROM session_docs WHERE device = ?`, key).Scan(&text, &rev); {
		case errors.Is(e, sql.ErrNoRows): // the key is empty: its session may have moved (MoveSession)
			if sessionID(in) == "" {
				return nil
			}
		case e != nil:
			return fmt.Errorf("sqlite: session %s: %w", key, e)
		default:
			if cur, e = objectDoc([]byte(text)); e != nil {
				return corrupt("session %s: %v", key, e)
			}
		}
		if !jsonEqual(cur["id"], in["id"]) {
			// bet2: a session SwapSessions or MoveSession moved to another key is merged there: its supervisor still names the key
			// it started under
			moved, found, moveErr := movedSession(ctx, tx, key, sessionID(in))
			if moveErr != nil || !found {
				return moveErr
			}
			key, rev, cur = moved.key, moved.rev, moved.doc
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
		if over(cur) {
			if e := s.endInput(ctx, tx, key); e != nil {
				return e
			}
		}
		if e := s.recordLaunch(ctx, tx, key, before, cur, box); e != nil {
			return e
		}
		wrote = true
		return nil
	})
	if err == nil && wrote {
		s.sessionsChanged(key)
	}
	return wrote, rev, err
}

// MovedSession is the record of session id under a key other than from, if a swap or a move put it there and from is the key it
// started under: one SQL scan of the session_id column, one document parsed (a moved session's readers ask every 2 s).
func (s *Store) MovedSession(ctx context.Context, from, id string) (key string, doc []byte, rev int64, found bool, err error) {
	if id == "" {
		return "", nil, 0, false, nil
	}
	var text string
	switch e := s.reads().QueryRowContext(ctx, `SELECT device, doc, doc_rev FROM session_docs WHERE session_id = ? AND device <> ?`,
		id, from).Scan(&key, &text, &rev); {
	case errors.Is(e, sql.ErrNoRows):
		return "", nil, 0, false, nil
	case e != nil:
		return "", nil, 0, false, fmt.Errorf("sqlite: session %s: %w", id, e)
	}
	fields, e := objectDoc([]byte(text))
	if e != nil {
		return "", nil, 0, false, corrupt("session %s: %v", key, e)
	}
	if !startedAt(fields, from) {
		return "", nil, 0, false, nil
	}
	return key, []byte(text), rev, true, nil
}

// startedAt says whether the session record doc was started under key: its supervisor records the folder it started in
// (stop_dir), which a swap or a move does not change. Only that key follows the session where it moved: any other
// name, empty or not, reaches no session by its id.
func startedAt(doc map[string]json.RawMessage, key string) bool {
	var dir string
	return key != "" && json.Unmarshal(doc["stop_dir"], &dir) == nil && dir != "" && filepath.Base(dir) == key
}

// heldElsewhere refuses a put of session id under key while another key holds it: one session has one record, and only a swap or
// a move puts it under another key.
func heldElsewhere(ctx context.Context, tx *sql.Tx, key, id string) error {
	if id == "" {
		return nil
	}
	var other string
	switch e := tx.QueryRowContext(ctx, `SELECT device FROM session_docs WHERE session_id = ? AND device <> ? LIMIT 1`, id, key).
		Scan(&other); {
	case errors.Is(e, sql.ErrNoRows):
		return nil
	case e != nil:
		return fmt.Errorf("sqlite: session %s: %w", id, e)
	}
	return fmt.Errorf("%w: session %s is held under device %s: only a swap or a move puts it under another", ErrSessionRecord, id, other)
}

// storedSession is one session_docs row.
type storedSession struct {
	doc map[string]json.RawMessage
	key string
	rev int64
}

// movedSession is the row that holds session id under a key other than from (SwapSessions moved it there), if one does.
func movedSession(ctx context.Context, tx *sql.Tx, from, id string) (storedSession, bool, error) {
	if id == "" {
		return storedSession{}, false, nil
	}
	var text string
	out := storedSession{}
	switch e := tx.QueryRowContext(ctx, `SELECT device, doc, doc_rev FROM session_docs WHERE session_id = ? AND device <> ?`, id, from).
		Scan(&out.key, &text, &out.rev); {
	case errors.Is(e, sql.ErrNoRows):
		return out, false, nil
	case e != nil:
		return out, false, fmt.Errorf("sqlite: session %s: %w", id, e)
	}
	doc, e := objectDoc([]byte(text))
	if e != nil {
		return out, false, corrupt("session %s: %v", out.key, e)
	}
	if !startedAt(doc, from) {
		return storedSession{}, false, nil
	}
	out.doc = doc
	return out, true, nil
}

// The two moves of a swap: a session's record, and its input rows.
const (
	swapDocsDevice     = `UPDATE session_docs SET device = ? WHERE device = ?`
	swapSessionsDevice = `UPDATE sessions SET device = ? WHERE device = ?`
)

// SwapSessions exchanges the session records of keys a and b, and their input rows, in one transaction (bet2: a prepared,
// app-launched device takes over a device's name in place of a relaunch). Each key must hold the session the caller names
// (idA at a, idB at b), and neither may be finished; else ports.ErrSwapChanged and nothing is written. Each session keeps its own
// document and revision; only the key it is stored under changes. Writers that still name the old key follow the session
// id (MergeSession).
func (s *Store) SwapSessions(ctx context.Context, a, b, idA, idB string) error {
	if a == b || idA == "" || idB == "" || idA == idB {
		return fmt.Errorf("%w: a swap names two devices and two sessions", ErrSessionRecord)
	}
	return s.exchange(ctx, a, b, map[string]string{a: idA, b: idB})
}

// MoveSession puts session id, live at key from, under key to, with its input rows, in one transaction (up --state: a paused
// copy taken over under the caller's device name). Key to must hold no session or a finished one, which goes to from in its
// place; else ports.ErrSwapChanged and nothing is written. Writers that still name from follow the session id (MergeSession).
func (s *Store) MoveSession(ctx context.Context, to, from, id string) error {
	if to == from || id == "" {
		return fmt.Errorf("%w: a move names two devices and a session", ErrSessionRecord)
	}
	return s.exchange(ctx, to, from, map[string]string{from: id})
}

// exchange swaps the records of keys a and b. Each key in ids must hold that session, not finished; a key not in ids may hold
// nothing or a finished session.
func (s *Store) exchange(ctx context.Context, a, b string, ids map[string]string) error {
	for _, key := range []string{a, b} {
		if err := ValidSessionKey(key); err != nil {
			return err
		}
	}
	const parked = "~swap" // never a valid key: the row's place while the other moves
	err := s.tx(ctx, func(tx *sql.Tx) error {
		docs, revs := map[string]map[string]json.RawMessage{}, map[string]int64{}
		for _, key := range []string{a, b} {
			id, named := ids[key]
			var text string
			var rev int64
			query, args := `SELECT doc, doc_rev FROM session_docs WHERE device = ? AND session_id = ?`, []any{key, id}
			if !named {
				query, args = `SELECT doc, doc_rev FROM session_docs WHERE device = ?`, []any{key}
			}
			switch e := tx.QueryRowContext(ctx, query, args...).Scan(&text, &rev); {
			case errors.Is(e, sql.ErrNoRows) && !named:
				continue
			case errors.Is(e, sql.ErrNoRows):
				return ports.ErrSwapChanged
			case e != nil:
				return fmt.Errorf("sqlite: session %s: %w", key, e)
			}
			doc, e := objectDoc([]byte(text))
			if e != nil {
				return corrupt("session %s: %v", key, e)
			}
			if over(doc) == named { // a named session must be live, the other one over
				return ports.ErrSwapChanged
			}
			docs[key], revs[key] = doc, rev
		}
		for _, move := range [...]string{swapDocsDevice, swapSessionsDevice} {
			for _, step := range [][2]string{{parked, a}, {a, b}, {b, parked}} {
				if _, e := tx.ExecContext(ctx, move, step[0], step[1]); e != nil {
					return fmt.Errorf("sqlite: swap %s/%s: %w", a, b, e)
				}
			}
		}
		// each record names the device it is now (every reader's device(): down, status, the device list); its folder stays
		// the one it was started in (stop_dir)
		for from, to := range map[string]string{a: b, b: a} {
			var named string
			if docs[from] == nil || json.Unmarshal(docs[from]["device"], &named) != nil {
				continue
			}
			name, e := json.Marshal(to)
			if e != nil {
				return fmt.Errorf("sqlite: swap %s: %w", to, e)
			}
			docs[from]["device"] = name
			text, e := json.Marshal(docs[from])
			if e != nil {
				return fmt.Errorf("sqlite: swap %s: %w", to, e)
			}
			if _, e := tx.ExecContext(ctx, `UPDATE session_docs SET doc = ?, doc_rev = ?, updated = ? WHERE device = ?`,
				string(text), revs[from]+1, s.opts.Now().UnixMilli(), to); e != nil {
				return fmt.Errorf("sqlite: swap %s: %w", to, e)
			}
		}
		return nil
	})
	if err == nil {
		s.sessionsChanged(a)
		s.sessionsChanged(b)
	}
	return err
}

// Sessions returns every stored document by key.
func (s *Store) Sessions(ctx context.Context) (map[string]json.RawMessage, error) {
	return s.sessionsOf(ctx, `SELECT device, doc FROM session_docs ORDER BY device`)
}

// sessionsOf are the documents that query selects, by key.
func (s *Store) sessionsOf(ctx context.Context, query string, args ...any) (out map[string]json.RawMessage, err error) {
	rows, err := s.reads().QueryContext(ctx, query, args...)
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

// liveNames are the names of the session records that are not over, kept for the store's life.
type liveNames struct {
	names map[string]struct{} // nil: not read yet
	mark  uint64              // SessionsChangedSince
	mu    sync.Mutex          // held while the records are read
}

// LiveSessions is Sessions without the records whose state is ended or failed, read at one moment. An account keeps a record of every
// device name it ever used, and one start asks some ten times who is up: all of them are read once, and after that only those that
// were not over at the last look and those that changed since.
func (s *Store) LiveSessions(ctx context.Context) (map[string]json.RawMessage, error) {
	s.live.mu.Lock()
	defer s.live.mu.Unlock()
	changed, now := s.SessionsChangedSince(s.live.mark) // before the read: a change during it is read again
	var out map[string]json.RawMessage
	var err error
	if s.live.names == nil {
		out, err = s.Sessions(ctx)
	} else {
		names := make([]string, 0, len(s.live.names)+len(changed))
		names = slices.AppendSeq(names, maps.Keys(s.live.names))
		var asked []byte
		if asked, err = json.Marshal(append(names, changed...)); err == nil {
			out, err = s.sessionsOf(ctx, `SELECT device, doc FROM session_docs WHERE device IN (SELECT value FROM json_each(?))`, string(asked))
		}
	}
	if err != nil {
		return nil, err
	}
	names := make(map[string]struct{}, len(out))
	for key, doc := range out {
		if m, e := objectDoc(doc); e == nil && over(m) {
			delete(out, key)
			continue
		}
		names[key] = struct{}{}
	}
	s.live.names, s.live.mark = names, now
	return out, nil
}

// SessionRows returns every stored document and its revision by key (Reconcile builds each lifecycle snapshot from them).
func (s *Store) SessionRows(ctx context.Context) (docs map[string]json.RawMessage, revs map[string]int64, err error) {
	rows, err := s.reads().QueryContext(ctx, `SELECT device, doc, doc_rev FROM session_docs ORDER BY device`)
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
	err := s.reads().QueryRowContext(ctx, `SELECT doc FROM boot_records WHERE run_id = ?`, run).Scan(&doc)
	switch {
	case errors.Is(err, sql.ErrNoRows):
		return nil, false, nil
	case err != nil:
		return nil, false, fmt.Errorf("sqlite: boot %s: %w", run, err)
	}
	return []byte(doc), true, nil
}
