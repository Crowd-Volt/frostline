package sqlite

import (
	"context"
	"crypto/sha256"
	"database/sql"
	"encoding/hex"
	"errors"
	"fmt"
	"time"
)

// MaxLiveEnrollCodes bounds the unredeemed invites one uid holds, so a loop of mints cannot grow the table.
const MaxLiveEnrollCodes = 8

var (
	// ErrEnrollCode is a code that is unknown, expired, already used or minted for another uid. The four are one answer: a
	// caller learns nothing about which.
	ErrEnrollCode = errors.New("sqlite: the invite code is not valid for this account")
	// ErrEnrollLimit is a uid that already holds MaxLiveEnrollCodes live invites.
	ErrEnrollLimit = errors.New("sqlite: too many unredeemed invites for this account")
)

func enrollDigest(code string) string {
	sum := sha256.Sum256([]byte(code))
	return hex.EncodeToString(sum[:])
}

// EnrollID names a code for withdrawal without revealing it: the first 12 hex digits of its digest, printed at mint.
func EnrollID(code string) string { return enrollDigest(code)[:enrollIDLen] }

const enrollIDLen = 12

// ValidEnrollID reports whether id has the shape EnrollID returns.
func ValidEnrollID(id string) bool {
	if len(id) != enrollIDLen {
		return false
	}
	for _, r := range id {
		if (r < '0' || r > '9') && (r < 'a' || r > 'f') {
			return false
		}
	}
	return true
}

// RevokeEnrollCode deletes the live codes whose digest starts with id (12 hex digits: one in practice) and says how many.
func (s *Store) RevokeEnrollCode(ctx context.Context, id string) (int, error) {
	if !ValidEnrollID(id) {
		return 0, fmt.Errorf("sqlite: revoke invite: %w", ErrEnrollCode)
	}
	res, err := s.db.ExecContext(ctx, `DELETE FROM enroll_codes WHERE substr(digest, 1, ?) = ?`, enrollIDLen, id)
	if err != nil {
		return 0, fmt.Errorf("sqlite: revoke invite: %w", err)
	}
	n, err := res.RowsAffected()
	return int(n), err
}

// MintEnrollCode records the sha256 of code against uid until ttl from now. It forgets expired rows first and refuses a
// uid that holds MaxLiveEnrollCodes live ones. The code itself is never stored.
func (s *Store) MintEnrollCode(ctx context.Context, uid uint32, code string, ttl time.Duration) (expires time.Time, err error) {
	if len(code) < 16 || ttl <= 0 {
		return time.Time{}, fmt.Errorf("sqlite: enroll code: %w", ErrEnrollCode)
	}
	now := s.opts.Now()
	expires = now.Add(ttl)
	tx, err := s.db.BeginTx(ctx, nil)
	if err != nil {
		return time.Time{}, fmt.Errorf("sqlite: mint invite: %w", err)
	}
	defer func() {
		if err != nil {
			_ = tx.Rollback()
		}
	}()
	if _, err = tx.ExecContext(ctx, `DELETE FROM enroll_codes WHERE expires <= ?`, now.Unix()); err != nil {
		return time.Time{}, fmt.Errorf("sqlite: mint invite: %w", err)
	}
	var live int
	if err = tx.QueryRowContext(ctx, `SELECT count(*) FROM enroll_codes WHERE uid = ?`, int64(uid)).Scan(&live); err != nil {
		return time.Time{}, fmt.Errorf("sqlite: mint invite: %w", err)
	}
	if live >= MaxLiveEnrollCodes {
		return time.Time{}, ErrEnrollLimit
	}
	if _, err = tx.ExecContext(ctx, `INSERT INTO enroll_codes (digest, uid, expires) VALUES (?, ?, ?)`, enrollDigest(code), int64(uid), expires.Unix()); err != nil {
		return time.Time{}, fmt.Errorf("sqlite: mint invite: %w", err)
	}
	if err = tx.Commit(); err != nil {
		return time.Time{}, fmt.Errorf("sqlite: mint invite: %w", err)
	}
	return expires, nil
}

// CheckEnrollCode says whether RedeemEnrollCode would accept code for uid now, and spends nothing: it is what lets a new
// laptop fetch and verify its client before the invite is used. A refusal is the same ErrEnrollCode for every reason.
func (s *Store) CheckEnrollCode(ctx context.Context, uid uint32, code string) error {
	var n int
	if err := s.db.QueryRowContext(ctx, `SELECT count(*) FROM enroll_codes WHERE digest = ? AND uid = ? AND expires > ?`,
		enrollDigest(code), int64(uid), s.opts.Now().Unix()).Scan(&n); err != nil {
		return fmt.Errorf("sqlite: check invite: %w", err)
	}
	if n != 1 {
		return ErrEnrollCode
	}
	return nil
}

// RedeemEnrollCode spends code for uid in one statement: a live row of this digest AND this uid is deleted, anything else
// leaves every row alone, so a code tried by another account is not burned and a code is never spent twice.
func (s *Store) RedeemEnrollCode(ctx context.Context, uid uint32, code string) error {
	res, err := s.db.ExecContext(ctx, `DELETE FROM enroll_codes WHERE digest = ? AND uid = ? AND expires > ?`,
		enrollDigest(code), int64(uid), s.opts.Now().Unix())
	if err != nil {
		return fmt.Errorf("sqlite: redeem invite: %w", err)
	}
	if n, nerr := res.RowsAffected(); nerr != nil || n != 1 {
		return ErrEnrollCode
	}
	return nil
}

// EnrollCodes counts the invites held, expired or not (tests and doctor).
func (s *Store) EnrollCodes(ctx context.Context) (int, error) {
	var n int
	if err := s.db.QueryRowContext(ctx, `SELECT count(*) FROM enroll_codes`).Scan(&n); err != nil && !errors.Is(err, sql.ErrNoRows) {
		return 0, fmt.Errorf("sqlite: count invites: %w", err)
	}
	return n, nil
}
