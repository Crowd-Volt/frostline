package sqlite

import (
	"context"
	"crypto/hmac"
	"crypto/rand"
	"crypto/sha256"
	"database/sql"
	"encoding/base64"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
	"syscall"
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
	// ErrEnrollTaken is a fresh code that equals a live one: the caller draws another.
	ErrEnrollTaken = errors.New("sqlite: that invite code is already live")
)

// EnrollKeyFile is the key invite codes are stored under, beside the database (the core's 0700 control directory): made on
// first use, 0600, never in the database. A code is 40 bits, so its plain hash in a copied database (a backup, a snapshot)
// would give it back in minutes; keyed, the copy alone tests nothing.
const EnrollKeyFile = "enroll-codes.key"

const enrollKeySize = 32

// enrollDigest is the stored form of code: HMAC-SHA256 under this store's enroll key, hex.
func (s *Store) enrollDigest(code string) (string, error) {
	key, err := s.enrollKeyBytes()
	if err != nil {
		return "", err
	}
	mac := hmac.New(sha256.New, key)
	_, _ = mac.Write([]byte(code))
	return hex.EncodeToString(mac.Sum(nil)), nil
}

// enrollKeyBytes reads the key file, making it first when it does not exist, and keeps it for the store's life.
func (s *Store) enrollKeyBytes() ([]byte, error) {
	s.enrollMu.Lock()
	defer s.enrollMu.Unlock()
	if s.enrollKey != nil {
		return s.enrollKey, nil
	}
	if s.enrollKeyPath == "" {
		return nil, errors.New("sqlite: this store keeps no invites")
	}
	key, err := readEnrollKey(s.enrollKeyPath)
	if errors.Is(err, os.ErrNotExist) {
		if key, err = createEnrollKey(s.enrollKeyPath); errors.Is(err, os.ErrExist) {
			key, err = readEnrollKey(s.enrollKeyPath) // another opener made it first
		}
	}
	if err != nil {
		return nil, fmt.Errorf("sqlite: invite key: %w", err)
	}
	s.enrollKey = key
	return key, nil
}

// createEnrollKey makes the key file: written and synced under a fresh private name, then linked into place, so the file is
// never seen half written (by a second opener or after a crash). link(2) does not follow or replace what is at path: an existing
// file or link there is os.ErrExist.
func createEnrollKey(path string) ([]byte, error) {
	key := make([]byte, enrollKeySize+6)
	if _, err := rand.Read(key); err != nil {
		return nil, err //nolint:wrapcheck // wrapped by the caller
	}
	tmp := path + "." + hex.EncodeToString(key[enrollKeySize:]) + ".tmp"
	key = key[:enrollKeySize]
	f, err := os.OpenFile(tmp, os.O_WRONLY|os.O_CREATE|os.O_EXCL|syscall.O_NOFOLLOW, 0o600) // #nosec G304 -- beside the core's own database
	if err != nil {
		return nil, err //nolint:wrapcheck // wrapped by the caller
	}
	defer func() { _ = os.Remove(tmp) }()
	_, err = f.WriteString(base64.StdEncoding.EncodeToString(key) + "\n")
	if err == nil {
		err = f.Sync()
	}
	if cerr := f.Close(); err == nil {
		err = cerr
	}
	if err == nil {
		err = os.Link(tmp, path)
	}
	if err != nil {
		return nil, err //nolint:wrapcheck // callers test for ErrExist
	}
	if d, derr := os.Open(filepath.Dir(path)); derr == nil { // the link itself survives a crash
		_ = d.Sync()
		_ = d.Close()
	}
	return key, nil
}

// readEnrollKey reads the key file: a small regular file, not a link, this uid's and closed to group and others.
func readEnrollKey(path string) ([]byte, error) {
	f, err := os.OpenFile(path, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0) // #nosec G304 -- beside the core's own database
	if err != nil {
		return nil, err //nolint:wrapcheck // callers test for ErrNotExist
	}
	defer func() { _ = f.Close() }()
	info, err := f.Stat()
	if err != nil || !info.Mode().IsRegular() || info.Size() > 256 {
		return nil, fmt.Errorf("%s is not a small regular file", path)
	}
	if st, ok := info.Sys().(*syscall.Stat_t); !ok || int(st.Uid) != os.Geteuid() || info.Mode().Perm()&0o077 != 0 { //nolint:gosec // G115: a uid
		return nil, fmt.Errorf("%s must be this account's and closed to everyone else (mode 0600)", path)
	}
	data, err := io.ReadAll(io.LimitReader(f, 256))
	if err != nil {
		return nil, err //nolint:wrapcheck // wrapped by the caller
	}
	key, err := base64.StdEncoding.DecodeString(strings.TrimSpace(string(data)))
	if err != nil || len(key) != enrollKeySize {
		return nil, fmt.Errorf("%s is damaged", path)
	}
	return key, nil
}

// newEnrollID names a code for withdrawal without revealing it: 12 random hex digits, kept beside the code's digest. It is
// never derived from the code: a code is 40 bits, so any fast function of it that is printed (the id is, at mint and in
// `--revoke ID`) would give the code back to whoever can hash 2^40 times.
func newEnrollID() (string, error) {
	var b [enrollIDLen / 2]byte
	if _, err := rand.Read(b[:]); err != nil {
		return "", fmt.Errorf("sqlite: invite id: %w", err)
	}
	return hex.EncodeToString(b[:]), nil
}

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

// RevokeEnrollCode deletes the live code with this id and says how many it deleted (0 or 1).
func (s *Store) RevokeEnrollCode(ctx context.Context, id string) (int, error) {
	if !ValidEnrollID(id) {
		return 0, fmt.Errorf("sqlite: revoke invite: %w", ErrEnrollCode)
	}
	res, err := s.db.ExecContext(ctx, `DELETE FROM enroll_codes WHERE id = ?`, id)
	if err != nil {
		return 0, fmt.Errorf("sqlite: revoke invite: %w", err)
	}
	n, err := res.RowsAffected()
	return int(n), err
}

// MintEnrollCode records the keyed digest of code (enrollDigest) against uid until ttl from now, with a fresh random id the admin withdraws it by.
// It forgets expired rows first, refuses a uid that holds MaxLiveEnrollCodes live ones and a code equal to a live one
// (ErrEnrollTaken). A row without an id (a long code an older core minted, dead to this one) does not count toward the cap: it
// expires within a day, and until then it must not keep the member from a new invite. The code itself is never stored.
func (s *Store) MintEnrollCode(ctx context.Context, uid uint32, code string, ttl time.Duration) (id string, expires time.Time, err error) {
	if code == "" || ttl <= 0 { // the core mints only invitecode.Valid codes; the store keeps any digest
		return "", time.Time{}, fmt.Errorf("sqlite: enroll code: %w", ErrEnrollCode)
	}
	if id, err = newEnrollID(); err != nil {
		return "", time.Time{}, err
	}
	digest, err := s.enrollDigest(code)
	if err != nil {
		return "", time.Time{}, err
	}
	now := s.opts.Now()
	expires = now.Add(ttl)
	tx, err := s.db.BeginTx(ctx, nil)
	if err != nil {
		return "", time.Time{}, fmt.Errorf("sqlite: mint invite: %w", err)
	}
	defer func() {
		if err != nil {
			_ = tx.Rollback()
		}
	}()
	if _, err = tx.ExecContext(ctx, `DELETE FROM enroll_codes WHERE expires <= ?`, now.Unix()); err != nil {
		return "", time.Time{}, fmt.Errorf("sqlite: mint invite: %w", err)
	}
	var live, taken int
	if err = tx.QueryRowContext(ctx, `SELECT coalesce(sum(uid = ? AND id IS NOT NULL), 0), coalesce(sum(digest = ?), 0) FROM enroll_codes`,
		int64(uid), digest).Scan(&live, &taken); err != nil {
		return "", time.Time{}, fmt.Errorf("sqlite: mint invite: %w", err)
	}
	if taken > 0 {
		err = ErrEnrollTaken
		return "", time.Time{}, err
	}
	if live >= MaxLiveEnrollCodes {
		err = ErrEnrollLimit
		return "", time.Time{}, err
	}
	if _, err = tx.ExecContext(ctx, `INSERT INTO enroll_codes (digest, uid, expires, id) VALUES (?, ?, ?, ?)`, digest, int64(uid), expires.Unix(), id); err != nil {
		return "", time.Time{}, fmt.Errorf("sqlite: mint invite: %w", err)
	}
	if err = tx.Commit(); err != nil {
		return "", time.Time{}, fmt.Errorf("sqlite: mint invite: %w", err)
	}
	return id, expires, nil
}

// CheckEnrollCode says whether RedeemEnrollCode would accept code for uid now, and spends nothing: it is what lets a new
// laptop fetch and verify its client before the invite is used. A refusal is the same ErrEnrollCode for every reason.
func (s *Store) CheckEnrollCode(ctx context.Context, uid uint32, code string) error {
	digest, err := s.enrollDigest(code)
	if err != nil {
		return err
	}
	var n int
	if err = s.db.QueryRowContext(ctx, `SELECT count(*) FROM enroll_codes WHERE digest = ? AND uid = ? AND expires > ?`,
		digest, int64(uid), s.opts.Now().Unix()).Scan(&n); err != nil {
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
	digest, err := s.enrollDigest(code)
	if err != nil {
		return err
	}
	res, err := s.db.ExecContext(ctx, `DELETE FROM enroll_codes WHERE digest = ? AND uid = ? AND expires > ?`,
		digest, int64(uid), s.opts.Now().Unix())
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
