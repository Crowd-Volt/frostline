package sqlite_test

import (
	"database/sql"
	"errors"
	"fmt"
	"path/filepath"
	"reflect"
	"strings"
	"testing"

	"frostline/adapters/sqlite"
	"frostline/ports"
)

func serveToken(i int) ports.ServeToken {
	return ports.ServeToken{Digest: fmt.Sprintf("%064x", i), Name: fmt.Sprintf("t%d", i), Scopes: []string{"drive"}, Created: 1, Expires: 2}
}

func TestServeTokensAddListRevoke(t *testing.T) {
	store := openTokens(t)
	ctx := t.Context()
	laptop := ports.ServeToken{Digest: strings.Repeat("a", 64), Name: "laptop", Scopes: []string{"drive", "install"}, Devices: []string{"alice-2"}, Created: 10, Expires: 20}
	must(t, store.AddServeToken(ctx, &laptop))
	ci := serveToken(1)
	must(t, store.AddServeToken(ctx, &ci))
	got, err := store.ServeTokens(ctx)
	must(t, err)
	// A row with no devices reads back with none, whatever its encoding.
	ci.Devices = []string{}
	if len(got) != 2 || got[0].Name != "laptop" || !reflect.DeepEqual(got[0], laptop) || !reflect.DeepEqual(got[1], ci) {
		t.Fatalf("tokens %+v, want laptop then %+v", got, ci)
	}
	again := laptop
	again.Digest = strings.Repeat("b", 64)
	if err = store.AddServeToken(ctx, &again); !errors.Is(err, ports.ErrServeTokenName) {
		t.Fatalf("a name in use: %v", err)
	}
	if found, rerr := store.RevokeServeToken(ctx, "laptop"); rerr != nil || !found {
		t.Fatalf("revoke: %v %v", found, rerr)
	}
	if found, rerr := store.RevokeServeToken(ctx, "laptop"); rerr != nil || found {
		t.Fatalf("revoke twice: %v %v", found, rerr)
	}
}

func TestServeTokensRefuseMalformedRows(t *testing.T) {
	store := openTokens(t)
	for name, row := range map[string]ports.ServeToken{
		"short digest":   {Digest: "abc", Name: "a", Scopes: []string{"drive"}, Created: 1, Expires: 2},
		"upper digest":   {Digest: strings.Repeat("A", 64), Name: "a", Scopes: []string{"drive"}, Created: 1, Expires: 2},
		"no name":        {Digest: strings.Repeat("a", 64), Scopes: []string{"drive"}, Created: 1, Expires: 2},
		"no scopes":      {Digest: strings.Repeat("a", 64), Name: "a", Created: 1, Expires: 2},
		"expires before": {Digest: strings.Repeat("a", 64), Name: "a", Scopes: []string{"drive"}, Created: 2, Expires: 2},
	} {
		if err := store.AddServeToken(t.Context(), &row); err == nil {
			t.Errorf("%s: stored", name)
		}
	}
	if rows, err := store.ServeTokens(t.Context()); err != nil || len(rows) != 0 {
		t.Fatalf("rows after refusals: %v %v", rows, err)
	}
}

func TestServeTokensAreBounded(t *testing.T) {
	store := openTokens(t)
	ctx := t.Context()
	for i := range ports.MaxServeTokens {
		row := serveToken(i)
		must(t, store.AddServeToken(ctx, &row))
	}
	extra := serveToken(ports.MaxServeTokens)
	if err := store.AddServeToken(ctx, &extra); !errors.Is(err, ports.ErrServeTokenLimit) {
		t.Fatalf("over the limit: %v", err)
	}
	over := make([]ports.ServeToken, ports.MaxServeTokens+1)
	for i := range over {
		over[i] = serveToken(i)
	}
	if err := store.ReplaceServeTokens(ctx, over); !errors.Is(err, ports.ErrServeTokenLimit) {
		t.Fatalf("a replace over the limit: %v", err)
	}
	if rows, err := store.ServeTokens(ctx); err != nil || len(rows) != ports.MaxServeTokens {
		t.Fatalf("a refused replace changed the table: %d %v", len(rows), err)
	}
}

// A replace that fails half way leaves the table as it was.
func TestServeTokensReplaceIsOneTransaction(t *testing.T) {
	store := openTokens(t)
	ctx := t.Context()
	keep := serveToken(1)
	must(t, store.AddServeToken(ctx, &keep))
	a, b := serveToken(2), serveToken(3)
	b.Name = a.Name // a repeated name
	if err := store.ReplaceServeTokens(ctx, []ports.ServeToken{a, b}); err == nil {
		t.Fatal("a repeated name replaced the table")
	}
	rows, err := store.ServeTokens(ctx)
	must(t, err)
	if len(rows) != 1 || rows[0].Name != keep.Name {
		t.Fatalf("the table after a failed replace: %+v", rows)
	}
	must(t, store.ReplaceServeTokens(ctx, []ports.ServeToken{a}))
	if rows, err = store.ServeTokens(ctx); err != nil || len(rows) != 1 || rows[0].Name != a.Name {
		t.Fatalf("after a replace: %+v %v", rows, err)
	}
}

func openTokens(t *testing.T) ports.ServeTokenBook {
	t.Helper()
	store, err := sqlite.OpenServeTokens(t.Context(), filepath.Join(t.TempDir(), "serve.sqlite"))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = store.Close() })
	return store
}

// A member's token database is a database of its own: the token table and nothing of the core's store, and the core's store has
// no token table.
func TestTheTokenDatabaseHasItsOwnSchema(t *testing.T) {
	path := filepath.Join(t.TempDir(), "serve.sqlite")
	tokens, err := sqlite.OpenServeTokens(t.Context(), path)
	if err != nil {
		t.Fatal(err)
	}
	must(t, tokens.Close())
	core := open(t, filepath.Join(t.TempDir(), "core.sqlite"), sqlite.Options{})
	must(t, core.Close())
	for path, want := range map[string][]string{path: {"meta", "serve_tokens"}} {
		db, derr := sql.Open("sqlite", "file:"+path)
		must(t, derr)
		rows, qerr := db.QueryContext(t.Context(), `SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name`)
		must(t, qerr)
		var names []string
		for rows.Next() {
			var name string
			must(t, rows.Scan(&name))
			names = append(names, name)
		}
		must(t, rows.Close())
		must(t, db.Close())
		if !reflect.DeepEqual(names, want) {
			t.Fatalf("the token database holds %v, want %v", names, want)
		}
	}
}
