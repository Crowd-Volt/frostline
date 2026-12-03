package sqlite

import (
	"context"
	"database/sql"
	"errors"
	"fmt"
	"strings"

	"frostline/domain/model"
	"frostline/domain/request"
	"frostline/ports"
)

// reconcileBoot invalidates the previous boot in the transaction that publishes the current boot ID.
func (s *Store) reconcileBoot(ctx context.Context) error {
	read := s.opts.BootID
	if read == nil {
		read = kernelBootID
	}
	current, err := read(ctx)
	if err != nil {
		return fmt.Errorf("sqlite: read kernel boot ID: %w", err)
	}
	current = strings.TrimSpace(current)
	if current == "" {
		return &model.InvalidValue{Field: "kernel boot ID"}
	}
	reconcile := func(tx *sql.Tx) error {
		var previous string
		err := tx.QueryRowContext(ctx, `SELECT boot_id FROM host_boot WHERE singleton = 1`).Scan(&previous)
		if err != nil && !errors.Is(err, sql.ErrNoRows) {
			return fmt.Errorf("sqlite: read journal boot ID: %w", err)
		}
		if previous == current {
			return nil
		}
		// A database from before boot tracking has no proof that its recorded sessions are from this boot.
		if endErr := s.endPriorBoot(ctx, tx); endErr != nil {
			return endErr
		}
		if _, writeErr := tx.ExecContext(ctx, `INSERT INTO host_boot (singleton, boot_id) VALUES (1, ?)
			ON CONFLICT (singleton) DO UPDATE SET boot_id = excluded.boot_id`, current); writeErr != nil {
			return fmt.Errorf("sqlite: write journal boot ID: %w", writeErr)
		}
		return nil
	}
	// Part of every open, so it waits behind the other openers as the WAL switch and the migrations do. Running it again is
	// safe: it writes only while the stored boot ID differs.
	return whileBusy(ctx, func(ctx context.Context) error { return s.tx(ctx, reconcile) })
}

func (s *Store) endPriorBoot(ctx context.Context, tx *sql.Tx) error {
	if _, err := tx.ExecContext(ctx, `INSERT INTO transitions
		(wall_ns, kind, device, generation, owner, request_id, from_phase, to_phase, revision)
		SELECT ?, 'session', device, generation, owner, '', phase, 'ended', revision + 1
		FROM sessions WHERE phase NOT IN ('ended', 'cleaned')`, s.opts.Now().UnixNano()); err != nil {
		return fmt.Errorf("sqlite: log previous boot sessions: %w", err)
	}
	if _, err := tx.ExecContext(ctx, `UPDATE sessions SET phase = 'ended', revision = revision + 1
		WHERE phase NOT IN ('ended', 'cleaned')`); err != nil {
		return fmt.Errorf("sqlite: end previous boot sessions: %w", err)
	}
	return s.eachOperation(ctx, tx, "", func(key ports.OperationKey, state request.State) error {
		if state == nil || !state.Phase().Pending() {
			return nil
		}
		return s.rejectPriorBootIntent(ctx, tx, key, state)
	})
}

func (s *Store) rejectPriorBootIntent(ctx context.Context, tx *sql.Tx, key ports.OperationKey, state request.State) error {
	refusal := model.Fail(model.CodeStaleSession, model.StagePlan, model.EffectNone, "session ended when the host rebooted")
	after, _, err := request.Transition(state, request.InjectionRejected{Error: refusal})
	if err != nil {
		return fmt.Errorf("sqlite: reject previous boot intent: %w", err)
	}
	payload, err := encodeOperation(after)
	if err != nil {
		return err
	}
	if _, err := tx.ExecContext(ctx, `UPDATE operations SET phase = 'rejected', payload = ?
		WHERE device = ? AND generation = ? AND owner = ? AND request_id = ?`,
		payload, key.Session.DeviceID, key.Session.Generation, key.Owner, key.RequestID); err != nil {
		return fmt.Errorf("sqlite: reject previous boot intent: %w", err)
	}
	return s.appendTransition(ctx, tx, &transition{
		kind: "operation", device: key.Session.DeviceID, generation: key.Session.Generation,
		owner: key.Owner, requestID: key.RequestID, from: state.Phase().String(), to: after.Phase().String(),
	})
}
