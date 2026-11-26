package serve

import (
	"context"
	"crypto/sha256"
	"errors"
	"net/netip"
	"slices"
	"testing"
	"time"

	"frostline/api/https"
	"frostline/api/wire"
	"frostline/cli/remote"
)

const testCode = "AAAAAAAAAAAAAAAAAAAAAA" // 22 characters, the shape of a minted code

func (r *running) invite() remote.Invite {
	return remote.Invite{Host: "127.0.0.1", Port: int(netip.MustParseAddrPort(r.addr.String()).Port()), Pin: r.pin, Code: testCode}
}

func (r *running) tokenNames(t *testing.T) []string {
	t.Helper()
	list, err := NewTokens(r.dirs.Config, time.Now).List(context.Background())
	if err != nil {
		t.Fatal(err)
	}
	var names []string
	for _, tk := range list {
		names = append(names, string(tk.Name))
	}
	return names
}

// An invite logs a laptop in end to end: serve redeems the code at the core AS the member (origin serve, verb _enroll), issues
// a drive+install+forward token that is neither admin nor pinned, and the saved context's first authenticated call works.
func TestInviteLoginIssuesToken(t *testing.T) {
	r := startRun(t)
	store, err := remote.OpenStore(t.TempDir(), true)
	if err != nil {
		t.Fatal(err)
	}
	defer store.Close()
	stale, err := remote.LoginInvite(context.Background(), store, &remote.Context{Name: "box"}, r.invite(), r.build)
	if err != nil || stale {
		t.Fatalf("login: stale=%v err=%v", stale, err)
	}
	seen := <-r.cores
	if seen.Verb != "_enroll" || seen.Origin != wire.OriginServe || string(seen.Args) != `{"action":"redeem","value":"`+testCode+`"}` {
		t.Fatalf("the core saw %s %s %s", seen.Verb, seen.Origin, seen.Args)
	}
	list, err := NewTokens(r.dirs.Config, time.Now).List(context.Background())
	if err != nil || len(list) != 1 {
		t.Fatalf("tokens: %v %v", list, err)
	}
	tk := list[0]
	if want := []https.Scope{ScopeDrive, ScopeForward, ScopeInstall}; !slices.Equal(tk.Scopes, want) || len(tk.Devices) != 0 {
		t.Fatalf("scopes %v devices %v", tk.Scopes, tk.Devices)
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
		_, err = remote.LoginInvite(context.Background(), store, &remote.Context{Name: "box"}, r.invite(), r.build)
		var re *https.RemoteError
		if !errors.As(err, &re) || re.Kind != https.KindAuth {
			t.Fatalf("try %d: %v", i, err)
		}
		<-r.cores
	}
	_, err = remote.LoginInvite(context.Background(), store, &remote.Context{Name: "box"}, r.invite(), r.build)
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
	stale, err := remote.LoginInvite(context.Background(), store, &remote.Context{Name: "box"}, r.invite(), old)
	if err != nil || !stale {
		t.Fatalf("stale=%v err=%v", stale, err)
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
