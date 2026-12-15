package serve

import (
	"context"
	"crypto/sha256"
	"errors"
	"net/netip"
	"slices"
	"strings"
	"testing"
	"time"

	"frostline/api/https"
	"frostline/api/signedmanifest"
	"frostline/api/wire"
	"frostline/cli/remote"
)

const testCode = "K7Q29XPM" // the shape of a minted code (invitecode)

func (r *running) invite() remote.Invite {
	return remote.Invite{Host: "127.0.0.1", Port: int(netip.MustParseAddrPort(r.addr.String()).Port()), Pin: r.pin, Core: r.core, PinSet: r.pinset, Seq: r.seq, Code: testCode}
}

func (r *running) tokenNames(t *testing.T) []string {
	t.Helper()
	list, err := testTokens(r.dirs.Config, time.Now).List(context.Background())
	if err != nil {
		t.Fatal(err)
	}
	var names []string
	for _, tk := range list {
		names = append(names, string(tk.Name))
	}
	return names
}

// An invite logs a laptop in end to end: serve checks the code and then redeems it at the core AS the member (origin serve,
// verb _enroll), issues a drive+install+forward token that is neither admin nor pinned and lives 30 days, and the saved context's
// first authenticated call works.
func TestInviteLoginIssuesToken(t *testing.T) {
	r := startRun(t)
	store, err := remote.OpenStore(t.TempDir(), true)
	if err != nil {
		t.Fatal(err)
	}
	defer store.Close()
	done, err := remote.LoginInvite(context.Background(), store, &remote.Context{Name: "box"}, r.invite(), r.build, false)
	if err != nil || done.Stale || done.Seq == 0 {
		t.Fatalf("login: %+v err=%v", done, err)
	}
	for _, action := range []string{"check", "redeem"} { // verified with the unused code first, spent last
		seen := <-r.cores
		if seen.Verb != "_enroll" || seen.Origin != wire.OriginServe || string(seen.Args) != `{"action":"`+action+`","value":"`+testCode+`"}` {
			t.Fatalf("the core saw %s %s %s, want %s", seen.Verb, seen.Origin, seen.Args, action)
		}
	}
	list, err := testTokens(r.dirs.Config, time.Now).List(context.Background())
	if err != nil || len(list) != 1 {
		t.Fatalf("tokens: %v %v", list, err)
	}
	tk := list[0]
	if want := []https.Scope{ScopeDrive, ScopeForward, ScopeInstall}; !slices.Equal(tk.Scopes, want) || len(tk.Devices) != 0 {
		t.Fatalf("scopes %v devices %v", tk.Scopes, tk.Devices)
	}
	if left := time.Until(time.Unix(tk.Expires, 0)); left > 30*24*time.Hour || left < 30*24*time.Hour-time.Hour {
		t.Fatalf("the token lives %v, want 30 days", left)
	}
	if got, gerr := store.Get("box"); gerr != nil || got == nil {
		t.Fatalf("the context was not saved: %v", gerr)
	}
}

// A refused code (the core says denied) issues nothing, saves nothing and says one thing; after five refusals from one
// address serve stops asking the core at all.
func TestInviteRefusalLimited(t *testing.T) {
	r := startRun(t)
	r.denyEnroll.Store(true)
	store, err := remote.OpenStore(t.TempDir(), true)
	if err != nil {
		t.Fatal(err)
	}
	defer store.Close()
	for i := range 5 {
		_, err = remote.LoginInvite(context.Background(), store, &remote.Context{Name: "box"}, r.invite(), r.build, false)
		var re *https.RemoteError
		if !errors.As(err, &re) || re.Kind != https.KindAuth {
			t.Fatalf("try %d: %v", i, err)
		}
		<-r.cores
	}
	_, err = remote.LoginInvite(context.Background(), store, &remote.Context{Name: "box"}, r.invite(), r.build, false)
	var re *https.RemoteError
	if !errors.As(err, &re) || re.Kind != https.KindLimit {
		t.Fatalf("the sixth try: %v", err)
	}
	select {
	case seen := <-r.cores:
		t.Fatalf("a rate-limited request reached the core: %s", seen.Verb)
	default:
	}
	if names := r.tokenNames(t); len(names) != 0 {
		t.Fatalf("refused codes issued tokens: %v", names)
	}
	if !store.Empty() {
		if list, _, _ := store.List(); len(list) != 0 {
			t.Fatalf("a refused invite saved a context: %v", list)
		}
	}
}

// A client build the kit does not pin can still redeem (the code is spent), keeps the context, and is told to update.
func TestInviteStaleClient(t *testing.T) {
	r := startRun(t)
	store, err := remote.OpenStore(t.TempDir(), true)
	if err != nil {
		t.Fatal(err)
	}
	defer store.Close()
	old := https.Build{Target: "linux-arm64", Digest: https.Digest(sha256.Sum256([]byte("old")))}
	done, err := remote.LoginInvite(context.Background(), store, &remote.Context{Name: "box"}, r.invite(), old, false)
	if err != nil || !done.Stale {
		t.Fatalf("%+v err=%v", done, err)
	}
	if got, gerr := store.Get("box"); gerr != nil || got == nil {
		t.Fatalf("context not kept: %v", gerr)
	}
}

// No token of any scope reaches _enroll over /v2/call: the verb names no serve scope.
func TestNoTokenReachesEnroll(t *testing.T) {
	p := testPolicy(t)
	for _, scope := range []https.Scope{ScopeDrive, ScopeInstall, ScopeForward, ScopeAdmin} {
		if err := p.Admit(context.Background(), https.Grant{Name: "t", Scopes: []https.Scope{scope}}, policyCall("_enroll")); !errors.Is(err, https.ErrScope) {
			t.Errorf("%s: %v", scope, err)
		}
	}
}

// The downgrade relay (REVIEW-1721 S1): the invite was made for one set of client builds and the member's serve relays a
// manifest the same core signed for another (an older one). A login that records the box as the front's update origin
// refuses it before the code is redeemed, so no origin floor is ever taken from it; the same invite is still good for a
// login that records no origin.
func TestOriginLoginRefusesAManifestOfOtherBuilds(t *testing.T) {
	r := startRun(t)
	store, err := remote.OpenStore(t.TempDir(), true)
	if err != nil {
		t.Fatal(err)
	}
	defer store.Close()
	inv := r.invite()
	inv.PinSet = signedmanifest.PinSet(map[string]string{"linux-arm64": strings.Repeat("a", 64)}) // the builds the admin's invite names
	done, err := remote.LoginInvite(context.Background(), store, &remote.Context{Name: "box"}, inv, r.build, true)
	if err == nil || !strings.Contains(err.Error(), "invite was not used") || done.Seq != 0 {
		t.Fatalf("a manifest of other builds was taken as the origin: %+v, %v", done, err)
	}
	if got, gerr := store.Get("box"); gerr == nil && got != nil {
		t.Fatal("a context was saved for a manifest of other builds")
	}
	if r.redeemed(testCode) {
		t.Fatal("the refused login spent the invite")
	}
	// the invite of the builds the manifest names is taken
	if done, err = remote.LoginInvite(context.Background(), store, &remote.Context{Name: "box"}, r.invite(), r.build, true); err != nil || done.Seq == 0 || !r.redeemed(testCode) {
		t.Fatalf("the matching invite: %+v, %v", done, err)
	}
}

// A manifest older than the invite is refused before the code is spent, also one that names the very builds the invite
// was made for (the core signed A, then B, then A again: the first A would set the floor of later updates below B). This
// holds with and without --set-origin.
func TestLoginOldSeq(t *testing.T) {
	r := startRun(t)
	store, err := remote.OpenStore(t.TempDir(), true)
	if err != nil {
		t.Fatal(err)
	}
	defer store.Close()
	inv := r.invite()
	inv.Seq = r.seq + 2 // the admin's core had moved on when it made the invite; the box still offers the earlier one
	for _, origin := range []bool{true, false} {
		done, lerr := remote.LoginInvite(context.Background(), store, &remote.Context{Name: "box"}, inv, r.build, origin)
		if lerr == nil || !strings.Contains(lerr.Error(), "older than your invite") || !strings.Contains(lerr.Error(), "invite was not used") || done.Seq != 0 {
			t.Fatalf("origin %t: an older manifest was taken: %+v, %v", origin, done, lerr)
		}
	}
	if got, gerr := store.Get("box"); gerr == nil && got != nil {
		t.Fatal("a context was saved from an older manifest")
	}
	if r.redeemed(testCode) {
		t.Fatal("the refused login spent the invite")
	}
	// a manifest newer than the invite is taken
	inv.Seq = r.seq
	if done, lerr := remote.LoginInvite(context.Background(), store, &remote.Context{Name: "box"}, inv, r.build, true); lerr != nil || done.Seq != r.seq {
		t.Fatalf("the manifest of the invite: %+v, %v", done, lerr)
	}
}

// An invite whose core key was swapped saves nothing, on the invite path and on the installer's token-file path (REVIEW-1690b
// S1): the key must verify the box's signed manifest before any context exists.
func TestLoginRefusesAnotherCoreKeyBeforeSaving(t *testing.T) {
	r := startRun(t)
	store, err := remote.OpenStore(t.TempDir(), true)
	if err != nil {
		t.Fatal(err)
	}
	defer store.Close()
	inv := r.invite()
	inv.Core = strings.Repeat("0", 64)
	if _, err = remote.LoginInvite(context.Background(), store, &remote.Context{Name: "box"}, inv, r.build, false); err == nil || !strings.Contains(err.Error(), "does not verify") {
		t.Fatalf("a swapped core key logged in: %v", err)
	}
	if got, gerr := store.Get("box"); gerr == nil && got != nil {
		t.Fatal("a context was saved for a swapped core key")
	}
	if r.redeemed(testCode) {
		t.Fatal("a login that could not verify the box spent the invite")
	}
	if _, err = remote.LoginInvite(context.Background(), store, &remote.Context{Name: "again"}, r.invite(), r.build, false); err != nil || !r.redeemed(testCode) {
		t.Fatalf("the same invite after a refused login: %v", err)
	}
	// the token-file path: a token the box issued (a second invite), a wrong core key
	good := r.invite()
	good.Code = "BBBBBBBBBBBBBBBBBBBBBB"
	client, err := https.NewClient(good.URL(), good.Pin, "", r.build, "")
	if err != nil {
		t.Fatal(err)
	}
	got, err := client.Enroll(context.Background(), good.Code)
	if err != nil {
		t.Fatal(err)
	}
	c := &remote.Context{Name: "tf", URL: good.URL(), Pin: good.PinString(), Core: strings.Repeat("1", 64)}
	if err = remote.Login(context.Background(), store, c, got.Token, r.build); err == nil || !strings.Contains(err.Error(), "does not verify") {
		t.Fatalf("a wrong core key logged in by token: %v", err)
	}
	if rc, gerr := store.Get("tf"); gerr == nil && rc != nil {
		t.Fatal("a context was saved for a wrong core key")
	}
	c.Core = r.core
	if err = remote.Login(context.Background(), store, c, got.Token, r.build); err != nil {
		t.Fatalf("the right core key: %v", err)
	}
}
