package sqlite

import (
	"context"
	"database/sql"
	"encoding/json"
	"fmt"

	"frostline/domain/lazyre"
	"frostline/ports"
)

// The serve tokens of one account (cli/serve): the member's own serve, which a token authenticates to. Only the sha256 of a
// secret is kept (the secret is 256 random bits, shown once), against a name, scopes, devices and a lifetime. One store holds
// one account's tokens; there is no uid column, because a per-user core owns its store and no row belongs to another account.

var digestRE = lazyre.New(`^[0-9a-f]{64}$`)

func validServeToken(t *ports.ServeToken) error {
	switch {
	case !digestRE.MatchString(t.Digest):
		return fmt.Errorf("%w: digest", ports.ErrServeToken)
	case t.Name == "" || len(t.Scopes) == 0 || t.Expires <= t.Created:
		return fmt.Errorf("%w: %q", ports.ErrServeToken, t.Name)
	}
	return nil
}

// tokenWrite is tx for the token table. A member's serve and their token commands write this database at once, so a write
// waits behind the others as long as an open does (openWait), not for one statement's busyWait: on a slow disk the queue of
// writers is longer than that. A transaction that answered busy changed nothing, so it runs again.
func (s *Store) tokenWrite(ctx context.Context, fn func(*sql.Tx) error) error {
	return whileBusy(ctx, func(ctx context.Context) error { return s.tx(ctx, fn) })
}

// AddServeToken stores t. A name in use is ports.ErrServeTokenName; a full store is ports.ErrServeTokenLimit.
func (s *Store) AddServeToken(ctx context.Context, t *ports.ServeToken) error {
	if err := validServeToken(t); err != nil {
		return err
	}
	return s.tokenWrite(ctx, func(tx *sql.Tx) error { return insertServeToken(ctx, tx, t) })
}

func insertServeToken(ctx context.Context, tx *sql.Tx, t *ports.ServeToken) error {
	var n int
	if err := tx.QueryRowContext(ctx, `SELECT count(*) FROM serve_tokens`).Scan(&n); err != nil {
		return fmt.Errorf("sqlite: count serve tokens: %w", err)
	}
	if n >= ports.MaxServeTokens {
		return ports.ErrServeTokenLimit
	}
	var taken int
	if err := tx.QueryRowContext(ctx, `SELECT count(*) FROM serve_tokens WHERE name = ?`, t.Name).Scan(&taken); err != nil {
		return fmt.Errorf("sqlite: serve token name: %w", err)
	}
	if taken != 0 {
		return ports.ErrServeTokenName
	}
	scopes, err := encodeList(t.Scopes)
	if err != nil {
		return err
	}
	devices, err := encodeList(t.Devices)
	if err != nil {
		return err
	}
	if _, err = tx.ExecContext(ctx, `INSERT INTO serve_tokens (digest, name, scopes, devices, created, expires)
		VALUES (?, ?, ?, ?, ?, ?)`, t.Digest, t.Name, scopes, devices, t.Created, t.Expires); err != nil {
		return fmt.Errorf("sqlite: add serve token: %w", err)
	}
	return nil
}

// RevokeServeToken deletes the token of that name and says whether there was one.
func (s *Store) RevokeServeToken(ctx context.Context, name string) (bool, error) {
	var n int64
	err := s.tokenWrite(ctx, func(tx *sql.Tx) error {
		res, err := tx.ExecContext(ctx, `DELETE FROM serve_tokens WHERE name = ?`, name)
		if err != nil {
			return fmt.Errorf("sqlite: revoke serve token: %w", err)
		}
		if n, err = res.RowsAffected(); err != nil {
			return fmt.Errorf("sqlite: revoke serve token: %w", err)
		}
		return nil
	})
	if err != nil {
		return false, err
	}
	return n > 0, nil
}

// ServeTokens returns every token with its digest, by name. A request compares its secret's digest with all of them.
func (s *Store) ServeTokens(ctx context.Context) ([]ports.ServeToken, error) {
	rows, err := s.db.QueryContext(ctx, `SELECT digest, name, scopes, devices, created, expires FROM serve_tokens ORDER BY name`)
	if err != nil {
		return nil, fmt.Errorf("sqlite: serve tokens: %w", err)
	}
	defer func() { _ = rows.Close() }()
	var out []ports.ServeToken
	for rows.Next() {
		var t ports.ServeToken
		var scopes, devices string
		if err = rows.Scan(&t.Digest, &t.Name, &scopes, &devices, &t.Created, &t.Expires); err != nil {
			return nil, fmt.Errorf("sqlite: serve tokens: %w", err)
		}
		if t.Scopes, err = decodeList(scopes); err != nil {
			return nil, corrupt("serve token %s: %v", t.Name, err)
		}
		if t.Devices, err = decodeList(devices); err != nil {
			return nil, corrupt("serve token %s: %v", t.Name, err)
		}
		if err = validServeToken(&t); err != nil {
			return nil, corrupt("serve token %s: %v", t.Name, err)
		}
		out = append(out, t)
	}
	if err = rows.Err(); err != nil {
		return nil, fmt.Errorf("sqlite: serve tokens: %w", err)
	}
	return out, nil
}

// ReplaceServeTokens makes the table hold exactly tokens, in one transaction: the import of a tokens.json an older kit left
// (it is the whole truth then, as that kit never saw the rows). It refuses more than ports.MaxServeTokens, a repeated name and a
// repeated digest.
func (s *Store) ReplaceServeTokens(ctx context.Context, tokens []ports.ServeToken) error {
	if len(tokens) > ports.MaxServeTokens {
		return ports.ErrServeTokenLimit
	}
	for i := range tokens {
		if err := validServeToken(&tokens[i]); err != nil {
			return err
		}
	}
	return s.tokenWrite(ctx, func(tx *sql.Tx) error {
		if _, err := tx.ExecContext(ctx, `DELETE FROM serve_tokens`); err != nil {
			return fmt.Errorf("sqlite: replace serve tokens: %w", err)
		}
		for i := range tokens {
			if err := insertServeToken(ctx, tx, &tokens[i]); err != nil {
				return err
			}
		}
		return nil
	})
}

// encodeList stores a list of names as a JSON array, so a name never needs escaping in a delimited text.
func encodeList(list []string) (string, error) {
	if list == nil {
		list = []string{}
	}
	b, err := json.Marshal(list)
	if err != nil {
		return "", fmt.Errorf("sqlite: encode a list: %w", err)
	}
	return string(b), nil
}

func decodeList(text string) ([]string, error) {
	var list []string
	if err := json.Unmarshal([]byte(text), &list); err != nil {
		return nil, fmt.Errorf("decode a list: %w", err)
	}
	return list, nil
}

// OpenServeTokens opens the database at path as the token table of one member's serve (cli/serve wires it through cmd). It is a
// database of its own, with a schema of its own: a member's serve runs as that member, with no core to share a store with.
func OpenServeTokens(ctx context.Context, path string) (ports.ServeTokenBook, error) {
	store, err := openDB(ctx, path, &Options{}, serveMigrations, "")
	if err != nil {
		return nil, err
	}
	return store, nil
}
