package ports

import (
	"context"
	"errors"
)

// MaxServeTokens bounds the tokens one member's store holds.
const MaxServeTokens = 256

var (
	// ErrServeTokenName is a token name that is already in use.
	ErrServeTokenName = errors.New("a serve token with that name exists")
	// ErrServeTokenLimit is a store that already holds MaxServeTokens tokens.
	ErrServeTokenLimit = errors.New("the store holds the most serve tokens it may")
	// ErrServeToken is a token row the table never holds.
	ErrServeToken = errors.New("invalid serve token")
)

// ServeToken is one stored bearer token without its secret: the member's own `frostline serve` authenticates a request by the
// sha256 of the secret it carries. Scopes and Devices are the names the member sees, sorted.
type ServeToken struct {
	Digest  string // sha256 of the secret, 64 lowercase hex digits
	Name    string
	Scopes  []string
	Devices []string
	Created int64
	Expires int64
}

// ServeTokenBook is the token table of one account's store (adapters/sqlite): one store holds one account's tokens, so a row
// carries no uid and no core ever reads another account's rows.
type ServeTokenBook interface {
	// AddServeToken stores t. A name in use is ErrServeTokenName; a full store is ErrServeTokenLimit.
	AddServeToken(ctx context.Context, t *ServeToken) error
	// RevokeServeToken deletes the token of that name and says whether there was one.
	RevokeServeToken(ctx context.Context, name string) (bool, error)
	// ServeTokens returns every token with its digest, by name.
	ServeTokens(ctx context.Context) ([]ServeToken, error)
	// ReplaceServeTokens makes the table hold exactly tokens, in one transaction.
	ReplaceServeTokens(ctx context.Context, tokens []ServeToken) error
	Close() error
}
