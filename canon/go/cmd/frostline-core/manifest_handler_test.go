package main

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/api/signedmanifest"
	"frostline/api/wire"
	"frostline/domain/principal"
)

func manifestKit(t *testing.T, digest string) string {
	t.Helper()
	kit := t.TempDir()
	dir := filepath.Join(kit, "libexec", "frostline-client")
	if err := os.MkdirAll(dir, 0o755); err != nil { //nolint:gosec // a test kit
		t.Fatal(err)
	}
	pin(t, kit, digest)
	return kit
}

func pin(t *testing.T, kit, digest string) {
	t.Helper()
	if err := os.WriteFile(filepath.Join(kit, "libexec", "frostline-client", "linux-arm64.sha256"), []byte(digest+"\n"), 0o644); err != nil { //nolint:gosec // a test kit
		t.Fatal(err)
	}
}

// The core signs the kit's pins with a key only it holds (0600, in its state), the sequence number grows only when the pins
// change, every origin may ask for the manifest, and a mint reports the key's fingerprint for the invite.
func TestEnrollManifest(t *testing.T) {
	a, b := strings.Repeat("a", 64), strings.Repeat("b", 64)
	kit, state := manifestKit(t, a), t.TempDir()
	sign := &signedmanifest.Signer{State: state, Kit: kit}
	store := testOwners(t)
	member := func(string) (uint32, error) { return 1001, nil }
	alice := principal.Principal{Account: "alice", UID: 1001}
	ask := func() signedmanifest.Manifest {
		t.Helper()
		out := enrollServe(t.Context(), store, member, sign, asCaller(alice, wire.OriginServe), "manifest", "client")
		var m signedmanifest.Manifest
		if out.Code != 0 || json.Unmarshal(out.Result, &m) != nil {
			t.Fatalf("manifest: %+v", out)
		}
		return m
	}
	first := ask()
	if first.Seq != 1 || first.Targets["linux-arm64"] != a {
		t.Fatalf("first %+v", first)
	}
	if _, err := os.Stat(filepath.Join(state, "client-manifest.key")); err == nil {
		t.Fatal("the signing key is in the state root, where device trees can read it")
	}
	if info, err := os.Stat(filepath.Join(state, signedmanifest.StateDir, "client-manifest.key")); err != nil || info.Mode().Perm() != 0o600 {
		t.Fatalf("key file %v %v", info, err)
	}
	if again := ask(); again.Seq != 1 || again.Sig != first.Sig {
		t.Fatalf("same pins, new sequence: %+v", again)
	}
	pin(t, kit, b)
	next := ask()
	if next.Seq != 2 || next.Key != first.Key {
		t.Fatalf("changed pins: %+v", next)
	}
	fp, err := sign.Fingerprint()
	if err != nil || next.Verify(fp) != nil || next.Verify(strings.Repeat("0", 64)) == nil {
		t.Fatalf("verify: %v", err)
	}
	admin := principal.Principal{Account: "boss", UID: 1000}
	out := enrollServe(t.Context(), store, member, sign, asCaller(admin, wire.OriginCLI), "mint", "alice")
	var minted struct {
		Core   string `json:"core"`
		PinSet string `json:"pinset"`
		Seq    uint64 `json:"seq"`
	}
	if out.Code != 0 || json.Unmarshal(out.Result, &minted) != nil || minted.Core != fp || minted.PinSet != next.PinSet() || len(minted.PinSet) != 64 || minted.Seq != next.Seq {
		t.Fatalf("mint %+v", out)
	}
	if out = enrollServe(t.Context(), store, member, sign, asCaller(admin, wire.OriginServe), "mint", "alice"); out.Code == 0 {
		t.Fatal("a serve origin minted")
	}
	// check answers serve the same anchors, as the core signs them now (serve writes them into the installer of GET /i/CODE)
	var code struct{ Code string }
	must(t, json.Unmarshal(enrollServe(t.Context(), store, member, sign, asCaller(admin, wire.OriginCLI), "mint", "alice").Result, &code))
	out = enrollServe(t.Context(), store, member, sign, asCaller(alice, wire.OriginServe), "check", code.Code)
	var checked struct {
		Account, Core, PinSet string
		Seq                   uint64
	}
	if out.Code != 0 || json.Unmarshal(out.Result, &checked) != nil || checked.Account != "alice" || checked.Core != fp || checked.PinSet != next.PinSet() || checked.Seq != next.Seq {
		t.Fatalf("check %+v %s", out, out.Result)
	}
	if out = enrollServe(t.Context(), store, member, sign, asCaller(alice, wire.OriginServe), "redeem", code.Code); out.Code != 0 || strings.Contains(string(out.Result), "pinset") {
		t.Fatalf("redeem %+v %s", out, out.Result)
	}
}
