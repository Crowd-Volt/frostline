package serve

import (
	"context"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"syscall"
	"testing"
	"time"

	"frostline/api/https"
	"frostline/api/wire"
)

func tokenDir(t *testing.T) string {
	t.Helper()
	dir := filepath.Join(t.TempDir(), "serve")
	if err := os.Mkdir(dir, 0o700); err != nil {
		t.Fatal(err)
	}
	return dir
}

type clock struct {
	now time.Time
	mu  sync.Mutex
}

func (c *clock) Now() time.Time {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.now
}

func (c *clock) add(d time.Duration) {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.now = c.now.Add(d)
}

func TestTokenCreateAuthenticateRevoke(t *testing.T) {
	ctx := context.Background()
	c := &clock{now: time.Unix(1_700_000_000, 0)}
	store := testTokens(tokenDir(t), c.Now)
	if _, err := store.Authenticate(ctx, "flt_"+strings.Repeat("a", 43)); !errors.Is(err, https.ErrAuth) {
		t.Fatalf("empty store: %v", err)
	}
	secret, info, err := store.Create(ctx, CreateRequest{Name: "laptop", Scopes: []https.Scope{ScopeInstall, ScopeDrive, ScopeDrive},
		Devices: []wire.DeviceID{"alice-2"}, TTL: time.Hour})
	if err != nil {
		t.Fatal(err)
	}
	if !tokenText.MatchString(secret) || len(info.Scopes) != 2 || info.Expires-info.Created != 3600 {
		t.Fatalf("created %q %+v", secret, info)
	}
	grant, err := store.Authenticate(ctx, secret)
	if err != nil || grant.Name != "laptop" || len(grant.Devices) != 1 || grant.Devices[0] != "alice-2" ||
		len(grant.Scopes) != 2 || grant.Scopes[0] != ScopeDrive {
		t.Fatalf("grant %+v %v", grant, err)
	}
	last := "A"
	if strings.HasSuffix(secret, last) {
		last = "B"
	}
	for _, wrong := range []string{"", secret + "x", secret[:len(secret)-1] + last, "Bearer " + secret, strings.ToUpper(secret) + "!"} {
		if _, aerr := store.Authenticate(ctx, wrong); !errors.Is(aerr, https.ErrAuth) {
			t.Errorf("%q: %v", wrong, aerr)
		}
	}
	for _, name := range []string{tokensStore, tokensStore + "-wal"} { // the main file and the write-ahead log hold what was written
		data, rerr := os.ReadFile(filepath.Join(store.dir, name)) //nolint:gosec // the test's own store
		if rerr != nil && !errors.Is(rerr, os.ErrNotExist) || strings.Contains(string(data), secret) || strings.Contains(string(data), secret[4:]) {
			t.Fatalf("%s holds the secret (%v)", name, rerr)
		}
	}
	list, err := store.List(ctx)
	if err != nil || len(list) != 1 || list[0].Name != "laptop" {
		t.Fatalf("list %+v %v", list, err)
	}
	if _, _, err = store.Create(ctx, CreateRequest{Name: "laptop", Scopes: []https.Scope{ScopeDrive}}); !errors.Is(err, ErrTokenRequest) {
		t.Fatalf("duplicate name: %v", err)
	}
	c.add(time.Hour)
	if _, err = store.Authenticate(ctx, secret); !errors.Is(err, https.ErrAuth) {
		t.Fatalf("expired: %v", err)
	}
	second, _, err := store.Create(ctx, CreateRequest{Name: "ci", Scopes: []https.Scope{ScopeDrive}})
	if err != nil {
		t.Fatal(err)
	}
	if _, err = store.Authenticate(ctx, second); err != nil {
		t.Fatal(err)
	}
	if err = store.Revoke(ctx, "ci"); err != nil {
		t.Fatal(err)
	}
	if _, err = store.Authenticate(ctx, second); !errors.Is(err, https.ErrAuth) {
		t.Fatalf("revoked: %v", err)
	}
	if err = store.Revoke(ctx, "ci"); !errors.Is(err, ErrNoToken) {
		t.Fatalf("second revoke: %v", err)
	}
}

// A revoke by another process (another store over the same directory) applies to the next request.
func TestTokenRevokeSeenByARunningServe(t *testing.T) {
	ctx := context.Background()
	dir := tokenDir(t)
	running := testTokens(dir, time.Now)
	cli := testTokens(dir, time.Now)
	secret, _, err := cli.Create(ctx, CreateRequest{Name: "a", Scopes: []https.Scope{ScopeAdmin}})
	if err != nil {
		t.Fatal(err)
	}
	if _, err = running.Authenticate(ctx, secret); err != nil {
		t.Fatal(err)
	}
	if err = cli.Revoke(ctx, "a"); err != nil {
		t.Fatal(err)
	}
	if _, err = running.Authenticate(ctx, secret); !errors.Is(err, https.ErrAuth) {
		t.Fatalf("a revoked token still authenticates: %v", err)
	}
}

func TestTokenRequestValidation(t *testing.T) {
	store := testTokens(tokenDir(t), time.Now)
	for _, req := range []CreateRequest{
		{Name: "", Scopes: []https.Scope{ScopeDrive}},
		{Name: "-x", Scopes: []https.Scope{ScopeDrive}},
		{Name: "a/b", Scopes: []https.Scope{ScopeDrive}},
		{Name: "ok"},
		{Name: "ok", Scopes: []https.Scope{"build"}},
		{Name: "ok", Scopes: []https.Scope{ScopeDrive}, Devices: []wire.DeviceID{"../x"}},
		{Name: "ok", Scopes: []https.Scope{ScopeDrive}, TTL: time.Second},
		{Name: "ok", Scopes: []https.Scope{ScopeDrive}, TTL: MaxTokenTTL + time.Hour},
		{Name: "ok", Scopes: []https.Scope{ScopeDrive}, TTL: -time.Hour},
	} {
		if _, _, err := store.Create(context.Background(), req); !errors.Is(err, ErrTokenRequest) {
			t.Errorf("%+v: %v", req, err)
		}
	}
	if _, err := os.Stat(filepath.Join(store.dir, tokensStore)); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("a refused request made the store: %v", err)
	}
}

// The store refuses every token while its directory or file is not private to this account, a symlink, a FIFO or not a
// database; it never repairs one.
func TestTokenFileMustBePrivateAndValid(t *testing.T) {
	ctx := context.Background()
	setup := func(t *testing.T) (*Tokens, string) {
		t.Helper()
		store := testTokens(tokenDir(t), time.Now)
		secret, _, err := store.Create(ctx, CreateRequest{Name: "a", Scopes: []https.Scope{ScopeDrive}})
		if err != nil {
			t.Fatal(err)
		}
		return store, secret
	}
	refused := func(t *testing.T, store *Tokens, secret string) {
		t.Helper()
		if _, err := store.Authenticate(ctx, secret); !errors.Is(err, ErrTokenFile) {
			t.Fatalf("want ErrTokenFile, got %v", err)
		}
	}
	t.Run("file mode", func(t *testing.T) {
		store, secret := setup(t)
		if err := os.Chmod(filepath.Join(store.dir, tokensStore), 0o644); err != nil { //nolint:gosec // shared on purpose
			t.Fatal(err)
		}
		refused(t, store, secret)
		refused(t, testTokens(store.dir, time.Now), secret) // and a store that opens it fresh
	})
	t.Run("dir mode", func(t *testing.T) {
		store, secret := setup(t)
		if err := os.Chmod(store.dir, 0o755); err != nil { //nolint:gosec // shared on purpose
			t.Fatal(err)
		}
		refused(t, store, secret)
		if _, _, err := store.Create(ctx, CreateRequest{Name: "b", Scopes: []https.Scope{ScopeDrive}}); !errors.Is(err, ErrTokenFile) {
			t.Fatalf("create in a shared directory: %v", err)
		}
	})
	t.Run("wal mode", func(t *testing.T) {
		store, secret := setup(t)
		wal := filepath.Join(store.dir, tokensStore+"-wal")
		if err := os.Chmod(wal, 0o644); err != nil { //nolint:gosec // shared on purpose
			t.Fatal(err)
		}
		refused(t, testTokens(store.dir, time.Now), secret)
	})
	for name, target := range map[string]func(t *testing.T, dir string) string{
		"symlink out": func(t *testing.T, _ string) string { return filepath.Join(t.TempDir(), tokensStore) },
		"symlink in":  func(_ *testing.T, dir string) string { return filepath.Join(dir, "real.sqlite") },
	} {
		t.Run(name, func(t *testing.T) {
			store, secret := setup(t)
			path := filepath.Join(store.dir, tokensStore)
			moved := target(t, store.dir)
			if err := os.Rename(path, moved); err != nil {
				t.Fatal(err)
			}
			link := moved
			if filepath.Dir(moved) == store.dir {
				link = filepath.Base(moved)
			}
			if err := os.Symlink(link, path); err != nil {
				t.Fatal(err)
			}
			refused(t, store, secret)
			refused(t, testTokens(store.dir, time.Now), secret)
		})
	}
	// The file a running serve opened is replaced by another regular file (a copy swapped in): refused, not followed.
	t.Run("replaced under a running store", func(t *testing.T) {
		store, secret := setup(t)
		path := filepath.Join(store.dir, tokensStore)
		if err := os.Rename(path, path+".old"); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(path, nil, 0o600); err != nil {
			t.Fatal(err)
		}
		refused(t, store, secret)
	})
	t.Run("deleted under a running store", func(t *testing.T) {
		store, secret := setup(t)
		if err := os.Remove(filepath.Join(store.dir, tokensStore)); err != nil {
			t.Fatal(err)
		}
		refused(t, store, secret)
	})
	// A malformed secret is refused before the store is read, so a broken store answers it auth, not a store error.
	t.Run("malformed secret", func(t *testing.T) {
		store, _ := setup(t)
		if err := os.Chmod(filepath.Join(store.dir, tokensStore), 0o644); err != nil { //nolint:gosec // shared on purpose
			t.Fatal(err)
		}
		if _, err := store.Authenticate(ctx, "not-a-token"); !errors.Is(err, https.ErrAuth) {
			t.Fatalf("malformed secret: %v", err)
		}
	})
	t.Run("fifo", func(t *testing.T) {
		store, secret := setup(t)
		path := filepath.Join(store.dir, tokensStore)
		if err := os.Remove(path); err != nil {
			t.Fatal(err)
		}
		if err := syscall.Mkfifo(path, 0o600); err != nil {
			t.Fatal(err)
		}
		done := make(chan error, 1)
		go func() { _, err := testTokens(store.dir, time.Now).Authenticate(ctx, secret); done <- err }()
		select {
		case err := <-done:
			if !errors.Is(err, ErrTokenFile) {
				t.Fatalf("fifo: %v", err)
			}
		case <-time.After(5 * time.Second):
			t.Fatal("Authenticate blocked on a FIFO")
		}
	})
	t.Run("not a database", func(t *testing.T) {
		dir := tokenDir(t)
		if err := os.WriteFile(filepath.Join(dir, tokensStore), []byte("this is not a database, at all, no"), 0o600); err != nil {
			t.Fatal(err)
		}
		refused(t, testTokens(dir, time.Now), "flt_"+strings.Repeat("a", 43))
	})
}

// Concurrent writers (SQLite's immediate transactions) serialise: every create lands and the store stays valid.
func TestTokenConcurrentCreates(t *testing.T) {
	ctx := context.Background()
	dir := tokenDir(t)
	var wg sync.WaitGroup
	secrets := make([]string, 16)
	errs := make([]error, 16)
	for i := range secrets {
		wg.Add(1)
		go func() {
			defer wg.Done()
			secrets[i], _, errs[i] = testTokens(dir, time.Now).Create(ctx, CreateRequest{
				Name: https.TokenName("t" + string(rune('a'+i))), Scopes: []https.Scope{ScopeDrive}})
		}()
	}
	wg.Wait()
	store := testTokens(dir, time.Now)
	for i, secret := range secrets {
		if errs[i] != nil {
			t.Fatalf("create %d: %v", i, errs[i])
		}
		if _, err := store.Authenticate(ctx, secret); err != nil {
			t.Fatalf("token %d lost: %v", i, err)
		}
	}
}

func manyTokens(n int) string {
	var b strings.Builder
	b.WriteString(`{"v":1,"tokens":{`)
	for i := range n {
		if i > 0 {
			b.WriteString(",")
		}
		fmt.Fprintf(&b, `"%064x":{"name":"t%d","scopes":["drive"],"created":1,"expires":2}`, i, i)
	}
	b.WriteString("}}")
	return b.String()
}

// A hostile bearer value (huge, binary, near-miss) is refused by its shape alone: the store is not read.
func TestHostileSecretsAreRefusedByShape(t *testing.T) {
	store := testTokens(tokenDir(t), time.Now)
	if err := os.WriteFile(filepath.Join(store.dir, tokensStore), []byte("not a database"), 0o600); err != nil {
		t.Fatal(err)
	}
	for _, secret := range []string{strings.Repeat("a", 16<<10), "flt_" + strings.Repeat("\x00", 43), "flt_" + strings.Repeat("a", 42),
		"flt_" + strings.Repeat("a", 44), "flt_" + strings.Repeat("a", 42) + "\n", "FLT_" + strings.Repeat("a", 43)} {
		if _, err := store.Authenticate(context.Background(), secret); !errors.Is(err, https.ErrAuth) {
			t.Errorf("%.20q: %v (the store was read)", secret, err)
		}
	}
}

func TestTokenValidWithdrawsRevokedExpiredAndRemadeGrants(t *testing.T) {
	ctx := context.Background()
	c := &clock{now: time.Unix(1_700_000_000, 0)}
	store := testTokens(tokenDir(t), c.Now)
	secret, _, err := store.Create(ctx, CreateRequest{Name: "laptop", Scopes: []https.Scope{ScopeDrive}, TTL: time.Hour})
	if err != nil {
		t.Fatal(err)
	}
	grant, err := store.Authenticate(ctx, secret)
	if err != nil || grant.Key == 0 {
		t.Fatalf("grant %+v %v", grant, err)
	}
	if !store.Valid(ctx, grant) {
		t.Fatal("a fresh grant is withdrawn")
	}
	other := grant
	other.Name = "someone-else"
	if store.Valid(ctx, other) {
		t.Fatal("a grant under another name stands")
	}
	other = grant
	other.Key ^= 1
	if store.Valid(ctx, other) {
		t.Fatal("a grant under an unknown key stands")
	}
	// Revoked, then made again under the same name: the old grant is withdrawn, the new one stands.
	if err = store.Revoke(ctx, "laptop"); err != nil {
		t.Fatal(err)
	}
	if store.Valid(ctx, grant) {
		t.Fatal("a revoked grant stands")
	}
	secret2, _, err := store.Create(ctx, CreateRequest{Name: "laptop", Scopes: []https.Scope{ScopeDrive}, TTL: time.Hour})
	if err != nil {
		t.Fatal(err)
	}
	grant2, err := store.Authenticate(ctx, secret2)
	if err != nil {
		t.Fatal(err)
	}
	if store.Valid(ctx, grant) || !store.Valid(ctx, grant2) {
		t.Fatal("the old token stands, or the new one does not")
	}
	c.add(2 * time.Hour)
	if store.Valid(ctx, grant2) {
		t.Fatal("an expired grant stands")
	}
	// A store that cannot be read withdraws every grant, as it refuses every token.
	c.add(-2 * time.Hour)
	if !store.Valid(ctx, grant2) {
		t.Fatal("setup")
	}
	if err = os.Chmod(filepath.Join(store.dir, tokensStore), 0o644); err != nil { //nolint:gosec // the test's wrong mode
		t.Fatal(err)
	}
	store2 := testTokens(store.dir, c.Now)
	if store2.Valid(ctx, grant2) {
		t.Fatal("a grant stands over a world-readable token file")
	}
}

func TestTokenRevokeFromAnotherProcessIsSeenByValid(t *testing.T) {
	ctx := context.Background()
	dir := tokenDir(t)
	serveSide := testTokens(dir, time.Now)
	secret, _, err := serveSide.Create(ctx, CreateRequest{Name: "laptop", Scopes: []https.Scope{ScopeDrive}, TTL: time.Hour})
	if err != nil {
		t.Fatal(err)
	}
	grant, err := serveSide.Authenticate(ctx, secret)
	if err != nil {
		t.Fatal(err)
	}
	if !serveSide.Valid(ctx, grant) {
		t.Fatal("setup")
	}
	shell := testTokens(dir, time.Now) // `frostline token revoke` in a shell on the box is another store on the same file
	if err = shell.Revoke(ctx, "laptop"); err != nil {
		t.Fatal(err)
	}
	if serveSide.Valid(ctx, grant) {
		t.Fatal("serve still honours a token the shell revoked")
	}
}

// A token is pinned only to a named device: auto (a launch word that makes a new device) and default both keep the saved data of
// the device started without --device, and solo is that device, so a pin to any of them would reach it. A named device is pinned
// as before.
func TestTokenStoreRefusesAPinToTheUnnamedDevice(t *testing.T) {
	store := testTokens(tokenDir(t), time.Now)
	for _, device := range []wire.DeviceID{"auto", "default", "solo"} {
		_, _, err := store.Create(context.Background(), CreateRequest{Name: https.TokenName("pinned-" + device), Scopes: []https.Scope{ScopeDrive}, Devices: []wire.DeviceID{"d1", device}})
		if !errors.Is(err, ErrTokenRequest) {
			t.Errorf("a token pinned to %s: %v", device, err)
		}
	}
	if _, _, err := store.Create(context.Background(), CreateRequest{Name: "pinned", Scopes: []https.Scope{ScopeDrive}, Devices: []wire.DeviceID{"d1"}}); err != nil {
		t.Fatalf("a token pinned to a named device: %v", err)
	}
}

// An admin token is never pinned to devices: pinning would only look like a limit, since the admin-only verbs carry their own
// device and run selectors (REVIEW-1676-1678-1679, #1679 finding 2).
func TestTokenStoreRefusesAnAdminTokenPinnedToDevices(t *testing.T) {
	store := testTokens(tokenDir(t), time.Now)
	for _, scopes := range [][]https.Scope{{ScopeAdmin}, {ScopeDrive, ScopeAdmin}} {
		_, _, err := store.Create(context.Background(), CreateRequest{Name: "pinned-admin", Scopes: scopes, Devices: []wire.DeviceID{"d1"}})
		if !errors.Is(err, ErrTokenRequest) {
			t.Errorf("scopes %v with a device: %v", scopes, err)
		}
	}
	if _, _, err := store.Create(context.Background(), CreateRequest{Name: "admin", Scopes: []https.Scope{ScopeAdmin}}); err != nil {
		t.Fatalf("an unpinned admin token: %v", err)
	}
}
