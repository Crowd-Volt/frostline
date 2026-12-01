package serve

import (
	"context"
	"time"

	"frostline/adapters/sqlite" //nolint:depguard // the token store is tested on a real SQLite file: modes, write-ahead files, a second process
	"frostline/ports"
)

// sqliteBackend is the token database the member's serve runs on (cmd wires it in production). A test over the store uses the
// real one, since what it checks is what happens to a real file: its mode, its write-ahead files, a second process on it.
func sqliteBackend(ctx context.Context, path string) (ports.ServeTokenBook, error) {
	return sqlite.OpenServeTokens(ctx, path)
}

func testTokens(dir string, now func() time.Time) *Tokens { return NewTokens(dir, now, sqliteBackend) }
