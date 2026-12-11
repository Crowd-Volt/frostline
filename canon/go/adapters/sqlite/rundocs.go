package sqlite

import (
	"context"
	"database/sql"
	"errors"
	"fmt"
	"time"

	"frostline/ports"
)

// MaxRunDocs bounds the documents the table keeps: the oldest runs' are dropped past it, so a box that has made thousands of
// runs does not grow the store without end. A run whose folder was kept has its evidence; this was its summary.
const MaxRunDocs = 20000

// ErrRunDoc is a run id or kind the table never holds, or a document that is not one JSON object.
var ErrRunDoc = errors.New("sqlite: invalid run document")

func validRunDoc(kind ports.RunDocKind, run string, doc []byte) error {
	switch kind {
	case ports.RunLastAction, ports.RunHeldKeys, ports.RunSession, ports.RunBoot:
	default:
		return fmt.Errorf("%w: kind %q", ErrRunDoc, kind)
	}
	if err := ValidBootRun(run); err != nil {
		return fmt.Errorf("%w: run id %q", ErrRunDoc, run)
	}
	if doc != nil {
		if _, err := objectDoc(doc); err != nil {
			return fmt.Errorf("%w: %w", ErrRunDoc, err)
		}
	}
	return nil
}

// PutRunDoc replaces the run's document of that kind.
func (s *Store) PutRunDoc(ctx context.Context, run string, kind ports.RunDocKind, doc []byte) error {
	if err := validRunDoc(kind, run, doc); err != nil {
		return err
	}
	if kind == ports.RunBoot { // the boot record is a table of its own: a core of an older kit reads it there
		return s.PutBoot(ctx, run, doc)
	}
	now := s.opts.Now()
	return s.tx(ctx, func(tx *sql.Tx) error { return putRunDocTx(ctx, tx, run, string(kind), doc, now) })
}

// putRunDocTx writes one run document inside tx and drops the oldest past MaxRunDocs.
func putRunDocTx(ctx context.Context, tx *sql.Tx, run, kind string, doc []byte, now time.Time) error {
	var had int
	if err := tx.QueryRowContext(ctx, `SELECT count(*) FROM run_docs WHERE run_id = ? AND kind = ?`, run, kind).Scan(&had); err != nil {
		return fmt.Errorf("sqlite: put run %s %s: %w", kind, run, err)
	}
	if _, err := tx.ExecContext(ctx, `INSERT INTO run_docs (run_id, kind, doc, updated) VALUES (?, ?, ?, ?)
		ON CONFLICT (run_id, kind) DO UPDATE SET doc = excluded.doc, updated = excluded.updated`, run, kind, string(doc), now.UnixMilli()); err != nil {
		return fmt.Errorf("sqlite: put run %s %s: %w", kind, run, err)
	}
	if had != 0 { // a replace: the table did not grow
		return nil
	}
	var n int
	if err := tx.QueryRowContext(ctx, `SELECT count(*) FROM run_docs`).Scan(&n); err != nil {
		return fmt.Errorf("sqlite: count run documents: %w", err)
	}
	if n > MaxRunDocs {
		if _, err := tx.ExecContext(ctx, `DELETE FROM run_docs WHERE (run_id, kind) IN (SELECT run_id, kind FROM run_docs ORDER BY updated LIMIT ?)`, n-MaxRunDocs); err != nil {
			return fmt.Errorf("sqlite: trim run documents: %w", err)
		}
	}
	return nil
}

// RunDoc returns the run's document of that kind. found is false when the run has none.
func (s *Store) RunDoc(ctx context.Context, run string, kind ports.RunDocKind) (doc []byte, found bool, err error) {
	if verr := validRunDoc(kind, run, nil); verr != nil {
		return nil, false, verr
	}
	if kind == ports.RunBoot {
		return s.Boot(ctx, run)
	}
	var text string
	err = s.reads().QueryRowContext(ctx, `SELECT doc FROM run_docs WHERE run_id = ? AND kind = ?`, run, string(kind)).Scan(&text)
	switch {
	case errors.Is(err, sql.ErrNoRows):
		return nil, false, nil
	case err != nil:
		return nil, false, fmt.Errorf("sqlite: run %s %s: %w", kind, run, err)
	}
	return []byte(text), true, nil
}

// RecentRunDocs returns the documents of that kind of the runs written last, newest first, at most limit of them (at most 200).
func (s *Store) RecentRunDocs(ctx context.Context, kind ports.RunDocKind, limit int) (out []ports.RunDocRow, err error) {
	if verr := validRunDoc(kind, "x", nil); verr != nil {
		return nil, verr
	}
	limit = max(1, min(limit, 200))
	rows, err := s.reads().QueryContext(ctx, `SELECT run_id, doc FROM run_docs WHERE kind = ? ORDER BY updated DESC, run_id DESC LIMIT ?`, string(kind), limit)
	if err != nil {
		return nil, fmt.Errorf("sqlite: recent run %s documents: %w", kind, err)
	}
	defer func() { err = errors.Join(err, rows.Close()) }()
	for rows.Next() {
		var row ports.RunDocRow
		var doc string
		if err = rows.Scan(&row.Run, &doc); err != nil {
			return nil, fmt.Errorf("sqlite: recent run %s documents: %w", kind, err)
		}
		row.Doc = []byte(doc)
		out = append(out, row)
	}
	if err = rows.Err(); err != nil {
		return nil, fmt.Errorf("sqlite: recent run %s documents: %w", kind, err)
	}
	return out, nil
}
