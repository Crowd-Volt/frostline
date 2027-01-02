package sqlite

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"

	"frostline/domain/lazyre"
	"frostline/ports"
)

// MaxFlowRuns bounds the flow runs the table keeps: the oldest go past it.
const MaxFlowRuns = 50

// MaxFlowRunTree bounds one run's flow folder, as a tar.
const MaxFlowRunTree = 16 << 20

// MaxFlowRunBytes bounds the kept runs' folders together: past it the oldest go, the newest always stays (SEC-3252: 50 full
// folders were 800 MiB at rest).
const MaxFlowRunBytes = 128 << 20

// ErrFlowRun is a flow run id the table never holds, or a document that is not one JSON object, or a folder over its bound.
var ErrFlowRun = errors.New("sqlite: invalid flow run")

var flowRunID = lazyre.New(`^[0-9a-f]{12}$`)

// PutFlowRun keeps a flow run: its document and its flow's folder; the oldest past MaxFlowRuns, or past MaxFlowRunBytes of
// folders, are dropped.
func (s *Store) PutFlowRun(ctx context.Context, id ports.FlowRunID, doc, tree []byte) error {
	if !flowRunID.MatchString(string(id)) || len(tree) == 0 || len(tree) > MaxFlowRunTree {
		return fmt.Errorf("%w: id %q, %d bytes", ErrFlowRun, id, len(tree))
	}
	if _, err := objectDoc(doc); err != nil {
		return fmt.Errorf("%w: %w", ErrFlowRun, err)
	}
	now := s.opts.Now()
	return s.tx(ctx, func(tx *sql.Tx) error {
		if _, err := tx.ExecContext(ctx, `INSERT INTO flow_runs (id, doc, tree, created) VALUES (?, ?, ?, ?)`, string(id), string(doc), tree,
			now.UnixMilli()); err != nil {
			return fmt.Errorf("sqlite: put flow run %s: %w", id, err)
		}
		if _, err := tx.ExecContext(ctx, `DELETE FROM flow_runs WHERE id NOT IN (SELECT id FROM flow_runs ORDER BY created DESC, id LIMIT ?)`,
			MaxFlowRuns); err != nil {
			return fmt.Errorf("sqlite: trim flow runs: %w", err)
		}
		if _, err := tx.ExecContext(ctx, `DELETE FROM flow_runs WHERE id IN (SELECT id FROM (SELECT id, SUM(length(tree)) OVER
			(ORDER BY created DESC, id ROWS UNBOUNDED PRECEDING) AS kept FROM flow_runs) WHERE kept > ? AND id <> ?)`,
			MaxFlowRunBytes, string(id)); err != nil {
			return fmt.Errorf("sqlite: trim flow runs: %w", err)
		}
		return nil
	})
}

// FlowRunDocs is every kept run's document, newest first, without their folders.
func (s *Store) FlowRunDocs(ctx context.Context) (docs []json.RawMessage, err error) {
	rows, err := s.reads().QueryContext(ctx, `SELECT doc FROM flow_runs ORDER BY created DESC, id`)
	if err != nil {
		return nil, fmt.Errorf("sqlite: flow runs: %w", err)
	}
	defer func() { err = errors.Join(err, rows.Close()) }()
	for rows.Next() {
		var doc string
		if err = rows.Scan(&doc); err != nil {
			return nil, fmt.Errorf("sqlite: flow runs: %w", err)
		}
		docs = append(docs, json.RawMessage(doc))
	}
	if err = rows.Err(); err != nil {
		return nil, fmt.Errorf("sqlite: flow runs: %w", err)
	}
	return docs, nil
}

// FlowRun returns a flow run's document and its flow's folder; found is false when the table does not hold it.
func (s *Store) FlowRun(ctx context.Context, id ports.FlowRunID) (doc, tree []byte, found bool, err error) {
	if !flowRunID.MatchString(string(id)) {
		return nil, nil, false, nil
	}
	var text string
	switch e := s.reads().QueryRowContext(ctx, `SELECT doc, tree FROM flow_runs WHERE id = ?`, string(id)).Scan(&text, &tree); {
	case errors.Is(e, sql.ErrNoRows):
		return nil, nil, false, nil
	case e != nil:
		return nil, nil, false, fmt.Errorf("sqlite: flow run %s: %w", id, e)
	}
	return []byte(text), tree, true, nil
}
