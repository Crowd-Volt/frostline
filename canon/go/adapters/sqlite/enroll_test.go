package sqlite_test

import (
	"errors"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"frostline/adapters/sqlite"
)

const code = "0123456789abcdef0123456789abcdef"

// An invite is spent once, only by the uid it was minted for, and a try by another uid does not burn it.
func TestEnrollCodeRedeemsOnceForItsUID(t *testing.T) {
	now := time.Unix(1_800_000_000, 0)
	store := open(t, filepath.Join(t.TempDir(), "s.sqlite"), sqlite.Options{Now: func() time.Time { return now }})
	ctx := t.Context()
	if _, err := store.MintEnrollCode(ctx, 1001, code, time.Hour); err != nil {
		t.Fatal(err)
	}
	for name, try := range map[string]struct {
		code string
		uid  uint32
	}{"another uid": {code, 1002}, "a wrong code": {code + "x", 1001}, "an empty code": {"", 1001}} {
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
	if _, err := store.MintEnrollCode(ctx, 1001, code, time.Hour); err != nil {
		t.Fatal(err)
	}
	now = now.Add(time.Hour)
	if err := store.RedeemEnrollCode(ctx, 1001, code); !errors.Is(err, sqlite.ErrEnrollCode) {
		t.Fatalf("an expired code redeemed: %v", err)
	}
	for i := range sqlite.MaxLiveEnrollCodes {
		if _, err := store.MintEnrollCode(ctx, 1001, strings.Repeat("a", 15)+string(rune('a'+i)), time.Hour); err != nil {
			t.Fatalf("mint %d: %v", i, err)
		}
	}
	if _, err := store.MintEnrollCode(ctx, 1001, strings.Repeat("b", 16), time.Hour); !errors.Is(err, sqlite.ErrEnrollLimit) {
		t.Fatalf("a ninth live invite: %v", err)
	}
	if _, err := store.MintEnrollCode(ctx, 1002, strings.Repeat("c", 16), time.Hour); err != nil {
		t.Fatalf("another uid's mint: %v", err)
	}
	if _, err := store.MintEnrollCode(ctx, 1002, "short", time.Hour); err == nil {
		t.Fatal("a short code was stored")
	}
}
