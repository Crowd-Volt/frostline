package sqlite_test

import (
	"bytes"
	"crypto/sha256"
	"database/sql"
	"encoding/hex"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
	"time"

	"frostline/adapters/sqlite"
)

const code = "K7Q29XPM"

// An invite is spent once, only by the uid it was minted for, and a try by another uid does not burn it.
func TestEnrollCodeRedeemsOnceForItsUID(t *testing.T) {
	now := time.Unix(1_800_000_000, 0)
	store := open(t, filepath.Join(t.TempDir(), "s.sqlite"), sqlite.Options{Now: func() time.Time { return now }})
	ctx := t.Context()
	if _, _, err := store.MintEnrollCode(ctx, 1001, code, time.Hour); err != nil {
		t.Fatal(err)
	}
	for name, try := range map[string]struct {
		code string
		uid  uint32
	}{"another uid": {code, 1002}, "a wrong code": {"K7Q29XPN", 1001}, "an empty code": {"", 1001}} {
		if err := store.RedeemEnrollCode(ctx, try.uid, try.code); !errors.Is(err, sqlite.ErrEnrollCode) {
			t.Errorf("%s: %v", name, err)
		}
	}
	if n, _ := store.EnrollCodes(ctx); n != 1 {
		t.Fatalf("a refused redeem changed the table: %d rows", n)
	}
	if err := store.RedeemEnrollCode(ctx, 1001, code); err != nil {
		t.Fatalf("the owner's redeem: %v", err)
	}
	if err := store.RedeemEnrollCode(ctx, 1001, code); !errors.Is(err, sqlite.ErrEnrollCode) {
		t.Fatalf("a second redeem: %v", err)
	}
}

func TestEnrollCodeExpiresAndIsBounded(t *testing.T) {
	now := time.Unix(1_800_000_000, 0)
	store := open(t, filepath.Join(t.TempDir(), "s.sqlite"), sqlite.Options{Now: func() time.Time { return now }})
	ctx := t.Context()
	if _, _, err := store.MintEnrollCode(ctx, 1001, code, time.Hour); err != nil {
		t.Fatal(err)
	}
	now = now.Add(time.Hour)
	if err := store.RedeemEnrollCode(ctx, 1001, code); !errors.Is(err, sqlite.ErrEnrollCode) {
		t.Fatalf("an expired code redeemed: %v", err)
	}
	for i := range sqlite.MaxLiveEnrollCodes {
		if _, _, err := store.MintEnrollCode(ctx, 1001, "AAAAAAA"+string(rune('A'+i)), time.Hour); err != nil {
			t.Fatalf("mint %d: %v", i, err)
		}
	}
	if _, _, err := store.MintEnrollCode(ctx, 1001, "BBBBBBBB", time.Hour); !errors.Is(err, sqlite.ErrEnrollLimit) {
		t.Fatalf("a ninth live invite: %v", err)
	}
	if _, _, err := store.MintEnrollCode(ctx, 1002, "CCCCCCCC", time.Hour); err != nil {
		t.Fatalf("another uid's mint: %v", err)
	}
	if _, _, err := store.MintEnrollCode(ctx, 1002, "", time.Hour); err == nil {
		t.Fatal("an empty code was stored")
	}
}

// A fresh code equal to a live one is refused (the core draws again); a revoke takes the random id the mint answered, which
// says nothing about the code (p-invite-short: a 40-bit code must not be derivable from what is printed).
func TestEnrollCodeIDIsRandomAndRevokes(t *testing.T) {
	now := time.Unix(1_800_000_000, 0)
	store := open(t, filepath.Join(t.TempDir(), "s.sqlite"), sqlite.Options{Now: func() time.Time { return now }})
	ctx := t.Context()
	id, _, err := store.MintEnrollCode(ctx, 1001, code, time.Hour)
	if sum := sha256.Sum256([]byte(code)); err != nil || len(id) != 12 || id == hex.EncodeToString(sum[:])[:12] {
		t.Fatalf("mint: %q %v", id, err)
	}
	if _, _, err = store.MintEnrollCode(ctx, 1002, code, time.Hour); !errors.Is(err, sqlite.ErrEnrollTaken) {
		t.Fatalf("a code equal to a live one: %v", err)
	}
	other, _, err := store.MintEnrollCode(ctx, 1001, "ZZZZZZZZ", time.Hour)
	if err != nil || other == id {
		t.Fatalf("second mint: %q %v", other, err)
	}
	if again, _, _ := store.MintEnrollCode(ctx, 1001, "YYYYYYYY", time.Hour); again == id || again == other {
		t.Fatal("ids repeat")
	}
	if n, rerr := store.RevokeEnrollCode(ctx, id); rerr != nil || n != 1 {
		t.Fatalf("revoke: %d %v", n, rerr)
	}
	if err = store.CheckEnrollCode(ctx, 1001, code); !errors.Is(err, sqlite.ErrEnrollCode) {
		t.Fatalf("a revoked code still checks: %v", err)
	}
	if err = store.CheckEnrollCode(ctx, 1001, "ZZZZZZZZ"); err != nil {
		t.Fatalf("revoking one code touched another: %v", err)
	}
	if n, _ := store.RevokeEnrollCode(ctx, id); n != 0 {
		t.Fatalf("a second revoke deleted %d", n)
	}
}

// A row an older core minted (no id, a long code this core refuses) does not count toward the live cap after an upgrade.
func TestEnrollRowsWithoutAnIDDoNotFillTheCap(t *testing.T) {
	now := time.Unix(1_800_000_000, 0)
	path := filepath.Join(t.TempDir(), "s.sqlite")
	first := open(t, path, sqlite.Options{Now: func() time.Time { return now }})
	must(t, first.Close())
	raw, err := sql.Open("sqlite", "file:"+path)
	if err != nil {
		t.Fatal(err)
	}
	ctx := t.Context()
	for i := range sqlite.MaxLiveEnrollCodes { // what an older core writes: no id
		if _, err = raw.ExecContext(ctx, `INSERT INTO enroll_codes (digest, uid, expires) VALUES (?, 1001, ?)`, strings.Repeat(string(rune('a'+i)), 64), now.Add(time.Hour).Unix()); err != nil {
			t.Fatal(err)
		}
	}
	must(t, raw.Close())
	store := open(t, path, sqlite.Options{Now: func() time.Time { return now }})
	if _, _, err := store.MintEnrollCode(ctx, 1001, code, time.Hour); err != nil {
		t.Fatalf("eight old rows kept a new invite out: %v", err)
	}
}

// A copy of the database without the key file beside it gives no code back: the stored value is keyed, so neither the plain
// sha256 of a guessed code nor a store opened on the copy can test a code against it. With the key file copied too, the
// code checks (the key, not the database, is what the copy lacked).
func TestEnrollDigestsNeedTheKeyFile(t *testing.T) {
	now := time.Unix(1_800_000_000, 0)
	dir := t.TempDir()
	path := filepath.Join(dir, "s.sqlite")
	first := open(t, path, sqlite.Options{Now: func() time.Time { return now }})
	ctx := t.Context()
	if _, _, err := first.MintEnrollCode(ctx, 1001, code, time.Hour); err != nil {
		t.Fatal(err)
	}
	must(t, first.Close())

	stolen := filepath.Join(t.TempDir(), "s.sqlite")
	copyFile(t, path, stolen)
	raw, err := sql.Open("sqlite", "file:"+stolen)
	if err != nil {
		t.Fatal(err)
	}
	var digest string
	if err = raw.QueryRowContext(ctx, `SELECT digest FROM enroll_codes`).Scan(&digest); err != nil {
		t.Fatal(err)
	}
	must(t, raw.Close())
	if sum := sha256.Sum256([]byte(code)); digest == hex.EncodeToString(sum[:]) {
		t.Fatal("the database holds the plain sha256 of the code: a copy gives every live code back in 2^40 hashes")
	}
	copied := open(t, stolen, sqlite.Options{Now: func() time.Time { return now }})
	if err = copied.CheckEnrollCode(ctx, 1001, code); !errors.Is(err, sqlite.ErrEnrollCode) {
		t.Fatalf("a copy without the key file checked the code: %v", err)
	}
	must(t, copied.Close())

	entries, err := os.ReadDir(dir)
	if err != nil {
		t.Fatal(err)
	}
	for _, e := range entries { // everything beside the database: the key file
		if !strings.HasPrefix(e.Name(), "s.sqlite") {
			copyFile(t, filepath.Join(dir, e.Name()), filepath.Join(filepath.Dir(stolen), e.Name()))
		}
	}
	withKey := open(t, stolen, sqlite.Options{Now: func() time.Time { return now }})
	if err = withKey.CheckEnrollCode(ctx, 1001, code); err != nil {
		t.Fatalf("with the key file beside it the code does not check: %v", err)
	}
}

func copyFile(t *testing.T, from, to string) {
	t.Helper()
	data, err := os.ReadFile(from) // #nosec G304 -- a test's own temp file
	if err != nil {
		t.Fatal(err)
	}
	must(t, os.WriteFile(to, data, 0o600))
}

// The key file is made on the first invite, 0600, beside the database. A key file another account could read, or a link in
// its place, is refused: no invite is minted or checked under a key the core does not hold alone.
func TestEnrollKeyFileIsPrivate(t *testing.T) {
	dir := t.TempDir()
	key := filepath.Join(dir, sqlite.EnrollKeyFile)
	store := open(t, filepath.Join(dir, "s.sqlite"), sqlite.Options{})
	if _, err := os.Lstat(key); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("opening the store made the key: %v", err)
	}
	if _, _, err := store.MintEnrollCode(t.Context(), 1001, code, time.Hour); err != nil {
		t.Fatal(err)
	}
	if info, err := os.Lstat(key); err != nil || !info.Mode().IsRegular() || info.Mode().Perm() != 0o600 {
		t.Fatalf("key file: %v %v", info, err)
	}

	for name, spoil := range map[string]func(t *testing.T, path string){
		"group-readable": func(t *testing.T, path string) { must(t, os.Chmod(path, 0o640)) }, // #nosec G302 -- readable by the group on purpose
		"a link": func(t *testing.T, path string) {
			target := path + ".real"
			must(t, os.Rename(path, target))
			must(t, os.Symlink(target, path))
		},
		"short": func(t *testing.T, path string) { // a well-formed key of 16 bytes
			must(t, os.WriteFile(path, []byte("AAAAAAAAAAAAAAAAAAAAAA==\n"), 0o600))
		},
		"damaged": func(t *testing.T, path string) { must(t, os.WriteFile(path, []byte("not base64\n"), 0o600)) },
		"oversize": func(t *testing.T, path string) {
			must(t, os.WriteFile(path, append([]byte("AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="), bytes.Repeat([]byte(" "), 300)...), 0o600))
		},
		"a fifo": func(t *testing.T, path string) {
			must(t, os.Remove(path))
			must(t, syscall.Mkfifo(path, 0o600))
		},
	} {
		t.Run(name, func(t *testing.T) {
			d := t.TempDir()
			first := open(t, filepath.Join(d, "s.sqlite"), sqlite.Options{})
			if _, _, err := first.MintEnrollCode(t.Context(), 1001, code, time.Hour); err != nil {
				t.Fatal(err)
			}
			must(t, first.Close())
			spoil(t, filepath.Join(d, sqlite.EnrollKeyFile))
			again := open(t, filepath.Join(d, "s.sqlite"), sqlite.Options{})
			err := again.CheckEnrollCode(t.Context(), 1001, code)
			if err == nil || errors.Is(err, sqlite.ErrEnrollCode) {
				t.Fatalf("check under a %s key: %v (want a refusal that names the key)", name, err)
			}
			// a damaged key is fixed by deleting it, and the refusal says so and what it costs
			if damaged := name == "short" || name == "damaged"; damaged != strings.Contains(err.Error(), "delete it: the next invite or code check makes a new key, and every invite still unused stops working") {
				t.Fatalf("check under a %s key: %v", name, err)
			}
			if _, _, err := again.MintEnrollCode(t.Context(), 1001, "ZZZZZZZZ", time.Hour); err == nil {
				t.Fatalf("mint under a %s key", name)
			}
		})
	}
}
