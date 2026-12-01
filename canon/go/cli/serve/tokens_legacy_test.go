package serve

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"frostline/api/https"
	"frostline/ports"
)

func legacyDigest(secret string) string {
	sum := sha256.Sum256([]byte(secret))
	return hex.EncodeToString(sum[:])
}

func legacyFile(t *testing.T, dir, body string) {
	t.Helper()
	if err := os.WriteFile(filepath.Join(dir, legacyTokensFile), []byte(body), 0o600); err != nil {
		t.Fatal(err)
	}
}

// A box on a kit from before the SQLite store keeps its tokens: the first open imports tokens.json, the secrets still
// authenticate, and the file is gone (a revoke is never undone by a stale copy).
func TestLegacyTokensAreImportedOnce(t *testing.T) {
	ctx := context.Background()
	dir := tokenDir(t)
	secret := "flt_" + strings.Repeat("a", 43)
	legacyFile(t, dir, fmt.Sprintf(`{"v":1,"tokens":{%q:{"name":"laptop","scopes":["drive","install"],"devices":["alice-2"],"created":1700000000,"expires":4100000000}}}`,
		legacyDigest(secret)))
	store := testTokens(dir, time.Now)
	grant, err := store.Authenticate(ctx, secret)
	if err != nil || grant.Name != "laptop" || len(grant.Scopes) != 2 || len(grant.Devices) != 1 {
		t.Fatalf("an imported token: %+v %v", grant, err)
	}
	if _, err = os.Lstat(filepath.Join(dir, legacyTokensFile)); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("tokens.json still there: %v", err)
	}
	if err = store.Revoke(ctx, "laptop"); err != nil {
		t.Fatal(err)
	}
	if err = store.Close(); err != nil {
		t.Fatal(err)
	}
	// A reopen has no file to import, so the revoked token stays revoked.
	if _, err = testTokens(dir, time.Now).Authenticate(ctx, secret); !errors.Is(err, https.ErrAuth) {
		t.Fatalf("a revoked token after a reopen: %v", err)
	}
}

// After a rollback the older kit writes a tokens.json again: it is the whole truth then. Rows the older kit never saw are
// dropped (fail closed), not merged back.
func TestLegacyTokensReplaceTheRowsAfterARollback(t *testing.T) {
	ctx := context.Background()
	dir := tokenDir(t)
	store := testTokens(dir, time.Now)
	kept, _, err := store.Create(ctx, CreateRequest{Name: "new-kit", Scopes: []https.Scope{ScopeDrive}})
	if err != nil {
		t.Fatal(err)
	}
	if err = store.Close(); err != nil {
		t.Fatal(err)
	}
	old := "flt_" + strings.Repeat("b", 43)
	legacyFile(t, dir, fmt.Sprintf(`{"v":1,"tokens":{%q:{"name":"old-kit","scopes":["admin"],"created":1700000000,"expires":4100000000}}}`, legacyDigest(old)))
	store = testTokens(dir, time.Now)
	if _, err = store.Authenticate(ctx, old); err != nil {
		t.Fatalf("the older kit's token: %v", err)
	}
	if _, err = store.Authenticate(ctx, kept); !errors.Is(err, https.ErrAuth) {
		t.Fatalf("a token the older kit never saw: %v", err)
	}
}

func TestLegacyTokensRefusedWhenMalformedOrNotPrivate(t *testing.T) {
	ctx := context.Background()
	digest := strings.Repeat("a", 64)
	for name, body := range map[string]string{
		"unknown field":  `{"v":1,"tokens":{},"extra":1}`,
		"duplicate key":  `{"v":1,"v":1,"tokens":{}}`,
		"bad version":    `{"v":2,"tokens":{}}`,
		"bad digest":     `{"v":1,"tokens":{"abc":{"name":"a","scopes":["drive"],"created":1,"expires":2}}}`,
		"bad scope":      `{"v":1,"tokens":{"` + digest + `":{"name":"a","scopes":["root"],"created":1,"expires":2}}}`,
		"no scopes":      `{"v":1,"tokens":{"` + digest + `":{"name":"a","scopes":[],"created":1,"expires":2}}}`,
		"trailing bytes": `{"v":1,"tokens":{}} x`,
		// Ruling 36: the reader's budgets. A file over 1 MiB is refused before it is read, and a well-formed file with
		// more than maxTokens tokens is refused, never truncated.
		"over the size cap":  `{"v":1,"tokens":{}}` + strings.Repeat(" ", maxTokenFile),
		"over the token cap": manyTokens(maxTokens + 1),
		"deep nesting":       `{"v":1,"tokens":{"x":` + strings.Repeat("[", 10000) + strings.Repeat("]", 10000) + `}}`,
	} {
		t.Run(name, func(t *testing.T) {
			dir := tokenDir(t)
			legacyFile(t, dir, body)
			store := testTokens(dir, time.Now)
			if _, err := store.Authenticate(ctx, "flt_"+strings.Repeat("a", 43)); !errors.Is(err, ErrTokenFile) {
				t.Fatalf("want ErrTokenFile, got %v", err)
			}
			if _, err := os.Lstat(filepath.Join(dir, legacyTokensFile)); err != nil {
				t.Fatalf("a refused file was removed: %v", err)
			}
		})
	}
	t.Run("file mode", func(t *testing.T) {
		dir := tokenDir(t)
		legacyFile(t, dir, `{"v":1,"tokens":{}}`)
		if err := os.Chmod(filepath.Join(dir, legacyTokensFile), 0o644); err != nil { //nolint:gosec // shared on purpose
			t.Fatal(err)
		}
		if _, err := testTokens(dir, time.Now).List(ctx); !errors.Is(err, ErrTokenFile) {
			t.Fatalf("a world-readable tokens.json: %v", err)
		}
	})
	t.Run("symlink", func(t *testing.T) {
		dir := tokenDir(t)
		target := filepath.Join(t.TempDir(), "real.json")
		if err := os.WriteFile(target, []byte(`{"v":1,"tokens":{}}`), 0o600); err != nil {
			t.Fatal(err)
		}
		if err := os.Symlink(target, filepath.Join(dir, legacyTokensFile)); err != nil {
			t.Fatal(err)
		}
		if _, err := testTokens(dir, time.Now).List(ctx); !errors.Is(err, ErrTokenFile) {
			t.Fatalf("a symlinked tokens.json: %v", err)
		}
	})
}

// Tokens survive the process: the store on disk is what a serve restarted by the member reads.
func TestTokensSurviveARestart(t *testing.T) {
	ctx := context.Background()
	dir := tokenDir(t)
	first := testTokens(dir, time.Now)
	secret, _, err := first.Create(ctx, CreateRequest{Name: "laptop", Scopes: []https.Scope{ScopeDrive}})
	if err != nil {
		t.Fatal(err)
	}
	if err = first.Close(); err != nil {
		t.Fatal(err)
	}
	if _, err = testTokens(dir, time.Now).Authenticate(ctx, secret); err != nil {
		t.Fatalf("after a restart: %v", err)
	}
}

// A hand-edited file or row never becomes a grant: the rules a new token is held to apply to what is read back as well
// (security review: an admin token pinned to a device, an unknown scope).
func TestStoredTokensAreHeldToTheRulesOfANewOne(t *testing.T) {
	ctx := context.Background()
	digest := legacyDigest("flt_" + strings.Repeat("a", 43))
	for name, body := range map[string]string{
		"admin pinned":  `{"v":1,"tokens":{"` + digest + `":{"name":"a","scopes":["admin"],"devices":["d1"],"created":1,"expires":4100000000}}}`,
		"unknown scope": `{"v":1,"tokens":{"` + digest + `":{"name":"a","scopes":["root"],"created":1,"expires":4100000000}}}`,
		"bad device":    `{"v":1,"tokens":{"` + digest + `":{"name":"a","scopes":["drive"],"devices":["../x"],"created":1,"expires":4100000000}}}`,
	} {
		t.Run("imported "+name, func(t *testing.T) {
			dir := tokenDir(t)
			legacyFile(t, dir, body)
			if _, err := testTokens(dir, time.Now).List(ctx); !errors.Is(err, ErrTokenFile) {
				t.Fatalf("want ErrTokenFile, got %v", err)
			}
			if _, err := os.Lstat(filepath.Join(dir, legacyTokensFile)); err != nil {
				t.Fatalf("a refused file was removed: %v", err)
			}
		})
	}
	t.Run("stored", func(t *testing.T) {
		store := testTokens(tokenDir(t), time.Now)
		secret, _, err := store.Create(ctx, CreateRequest{Name: "ok", Scopes: []https.Scope{ScopeDrive}})
		if err != nil {
			t.Fatal(err)
		}
		backend, err := store.open(ctx)
		if err != nil {
			t.Fatal(err)
		}
		// A row the store's own Create would never write: the database was edited under the serve.
		bad := ports.ServeToken{Digest: legacyDigest("x"), Name: "wide", Scopes: []string{"admin"}, Devices: []string{"d1"}, Created: 1, Expires: 4100000000}
		if err = backend.AddServeToken(ctx, &bad); err != nil {
			t.Fatal(err)
		}
		if _, err = store.Authenticate(ctx, secret); !errors.Is(err, ErrTokenFile) {
			t.Fatalf("one bad row must refuse every token: %v", err)
		}
	})
}

// A write-ahead file that is not private refuses the store, before a tokens.json is imported and again on every call.
func TestSidecarsMustBePrivateBeforeImportAndAfter(t *testing.T) {
	ctx := context.Background()
	dir := tokenDir(t)
	store := testTokens(dir, time.Now)
	secret, _, err := store.Create(ctx, CreateRequest{Name: "a", Scopes: []https.Scope{ScopeDrive}})
	if err != nil {
		t.Fatal(err)
	}
	wal := filepath.Join(dir, tokensStore+"-wal")
	if err = os.Chmod(wal, 0o644); err != nil { //nolint:gosec // shared on purpose
		t.Fatal(err)
	}
	if _, err = store.Authenticate(ctx, secret); !errors.Is(err, ErrTokenFile) {
		t.Fatalf("a world-readable -wal under a running store: %v", err)
	}
	other := testTokens(dir, time.Now)
	legacyFile(t, dir, `{"v":1,"tokens":{}}`)
	if _, err = other.List(ctx); !errors.Is(err, ErrTokenFile) {
		t.Fatalf("a fresh store over a shared -wal: %v", err)
	}
	if _, err = os.Lstat(filepath.Join(dir, legacyTokensFile)); err != nil {
		t.Fatalf("tokens.json imported into a store that is not private: %v", err)
	}
}
