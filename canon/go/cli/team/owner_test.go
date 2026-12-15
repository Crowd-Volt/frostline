package team

import (
	"context"
	"crypto/tls"
	"encoding/json"
	"errors"
	"net"
	"net/netip"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"

	"frostline/api/https"
	"frostline/api/wire"
	"frostline/cli/remote"
	"frostline/cli/serve"
	"frostline/cli/servebox"
)

const ownerMint = `{"name":"dev","code":"BBBB9XPM","id":"0123456789ab","core":"` + coreFP + `","pinset":"` + pinSet + `","seq":9,"expires":1900000000}`

// ownerBox is a one-person box seen by `serve invite`: it records everything the verb did to it.
type ownerBox struct {
	startErr, answerErr, mintErr, identityErr error
	minted                                    string
	did                                       []string
	notInstalled                              bool
}

func (b *ownerBox) Enabled(_ context.Context, unit string) bool {
	return unit == "frostline-core.socket" && !b.notInstalled
}

func (b *ownerBox) Start(_ context.Context, units ...string) error {
	b.did = append(b.did, "start "+strings.Join(units, " "))
	return b.startErr
}

// ownerEnv is a front on a one-person box (no team.json) with a tailnet address, run from a direct shell by `dev`.
func ownerEnv(t *testing.T, box *ownerBox) (*Env, func() string, func() string) {
	t.Helper()
	env, _, out, errs := newEnv(t, 1000)
	env.Origin = wire.OriginCLI
	dir := t.TempDir()
	env.Admin = &servebox.Admin{TeamFile: filepath.Join(dir, "team.json"), ListenFile: filepath.Join(dir, "serve-listen"),
		Account: func(int) (string, error) { return "dev", nil }}
	env.Interfaces = func() (map[string][]netip.Addr, error) {
		return map[string][]netip.Addr{"tailscale0": {netip.MustParseAddr("100.100.1.2")}}, nil
	}
	if box.minted == "" {
		box.minted = ownerMint
	}
	env.Owner = &Owner{Units: box,
		Mint: func(_ context.Context, action, value string) (json.RawMessage, error) {
			box.did = append(box.did, action+" "+value)
			return json.RawMessage(box.minted), box.mintErr
		},
		Identity: func(context.Context) (https.Pin, error) {
			box.did = append(box.did, "identity")
			return https.Pin{1, 2, 3}, box.identityErr
		},
		Answers: func(_ context.Context, addr netip.AddrPort, pin https.Pin) error {
			box.did = append(box.did, "answers "+addr.String())
			return box.answerErr
		}}
	return env, out.String, errs.String
}

func invite(env *Env, jsonMode bool, args ...string) int {
	return Route(context.Background(), env, append([]string{"serve", "invite"}, args...), jsonMode)
}

const startUnits = "start frostline-serve.service frostline-forward-broker.socket frostline-mcp-broker.socket"

func TestOwnerInviteIsTheTeamInviteForTheOwnAccount(t *testing.T) {
	box := &ownerBox{}
	env, out, errs := ownerEnv(t, box)
	if code := invite(env, true); code != 0 {
		t.Fatalf("code %d: %s", code, errs())
	}
	var got teamOutcome
	if err := json.Unmarshal([]byte(out()), &got); err != nil {
		t.Fatal(err)
	}
	inv, err := remote.ParseInvite(got.Invite) // the very parser `frostline login` uses
	if err != nil || inv.Host != "100.100.1.2" || inv.Port != servebox.DefaultPort || inv.Code != "BBBB9XPM" || inv.Pin != (https.Pin{1, 2, 3}) || inv.Core != coreFP || inv.Seq != 9 {
		t.Fatalf("invite %+v %v", inv, err)
	}
	if got.Name != "dev" || got.ID != "0123456789ab" || got.Code != "BBBB-9XPM" ||
		got.Install != "curl -q -fsS --connect-timeout 20 --pinnedpubkey "+inv.PinString()+" -k https://100.100.1.2:7400/i/BBBB-9XPM"+lineTail {
		t.Fatalf("outcome %+v", got)
	}
	// identity before the serve starts, the serve answering before a code exists, one code for the own account
	want := []string{"identity", startUnits, "answers 100.100.1.2:7400", "mint dev"}
	if !slices.Equal(box.did, want) {
		t.Fatalf("did %q, want %q", box.did, want)
	}
}

func TestOwnerInviteThroughATunnel(t *testing.T) {
	box := &ownerBox{}
	env, out, errs := ownerEnv(t, box)
	env.Interfaces = func() (map[string][]netip.Addr, error) { return map[string][]netip.Addr{}, nil }
	if code := invite(env, false); code != 2 || len(box.did) != 0 || !strings.Contains(errs(), "--host 127.0.0.1") {
		t.Fatalf("no tailnet and no --host: code %d did %q err %s", code, box.did, errs())
	}
	if code := invite(env, false, "--host=127.0.0.1"); code != 0 {
		t.Fatalf("code %d: %s", code, errs())
	}
	for _, part := range []string{"ssh -N -L 7400:127.0.0.1:7400 dev@BOX", "-k https://127.0.0.1:7400/i/BBBB-9XPM" + lineTail, "frostline serve invite --revoke 0123456789ab", PinWarning} {
		if !strings.Contains(out(), part) {
			t.Fatalf("missing %q in:\n%s", part, out())
		}
	}
}

// Only a direct shell of the account mints: every other origin is refused before anything is touched, an extension child too.
func TestOwnerInviteRefusesEveryOriginButADirectShell(t *testing.T) {
	for _, origin := range []wire.Origin{"", wire.OriginSSHForced, wire.OriginServe, wire.OriginCodeMode, wire.OriginMCP, wire.OriginJournal, wire.OriginGated, wire.OriginExtension} {
		for _, args := range [][]string{nil, {"--revoke", "0123456789ab"}} {
			box := &ownerBox{}
			env, _, errs := ownerEnv(t, box)
			env.Origin = origin
			if code := invite(env, false, args...); code != 2 || len(box.did) != 0 || !strings.Contains(errs(), "direct shell") {
				t.Errorf("origin %q %q: code %d did %q err %s", origin, args, code, box.did, errs())
			}
		}
	}
}

func TestOwnerInviteRefusals(t *testing.T) {
	team := `{"v":1,"box_slots":8,"members":{"dev":{"uid":1000,"port":7401,"net":1,"slots":4,"admin":false}}}`
	for name, c := range map[string]struct {
		arrange func(t *testing.T, env *Env, box *ownerBox)
		says    string
		args    []string
		code    int
		touched bool // the serve was switched on before the refusal
	}{
		"root":                 {arrange: func(_ *testing.T, env *Env, _ *ownerBox) { env.Euid = 0 }, says: "not as root", code: 2},
		"unknown word":         {args: []string{"alice"}, says: "unexpected", code: 2},
		"host without value":   {args: []string{"--host"}, says: "takes one value", code: 2},
		"host twice":           {args: []string{"--host", "a", "--host", "b"}, says: "takes one value", code: 2},
		"revoke with host":     {args: []string{"--revoke", "x", "--host", "h"}, says: "takes no --host", code: 2},
		"revoke of a non id":   {args: []string{"--revoke", "a b"}, says: "takes the id", code: 2},
		"host that is no host": {args: []string{"--host", "evil/x"}, says: "cannot be used", code: 2},
		"host with a space":    {args: []string{"--host", "a b"}, says: "cannot be used", code: 2},
		"unnamed account": {arrange: func(_ *testing.T, env *Env, _ *ownerBox) {
			env.Admin.Account = func(int) (string, error) { return "", errors.New("no such uid") }
		}, says: "cannot name this account", code: 1},
		"team box": {arrange: func(t *testing.T, env *Env, _ *ownerBox) {
			env.Admin.Owner = uint32(os.Getuid()) //nolint:gosec // G115: a uid
			if err := os.WriteFile(env.Admin.TeamFile, []byte(team), 0o600); err != nil {
				t.Fatal(err)
			}
		}, says: "sudo frostline team invite dev", code: 2},
		"damaged team record": {arrange: func(t *testing.T, env *Env, _ *ownerBox) {
			env.Admin.Owner = uint32(os.Getuid()) //nolint:gosec // G115: a uid
			if err := os.WriteFile(env.Admin.TeamFile, []byte("{"), 0o600); err != nil {
				t.Fatal(err)
			}
		}, says: "team.json", code: 1},
		"another account's box": {arrange: func(_ *testing.T, _ *Env, box *ownerBox) { box.notInstalled = true }, says: "installed for another account", code: 2},
		"no identity":           {arrange: func(_ *testing.T, _ *Env, box *ownerBox) { box.identityErr = errors.New("not private") }, says: "not private", code: 1},
		"units do not start":    {arrange: func(_ *testing.T, _ *Env, box *ownerBox) { box.startErr = errors.New("no unit") }, says: "could not switch on", code: 1, touched: true},
		"serve does not answer": {arrange: func(_ *testing.T, _ *Env, box *ownerBox) { box.answerErr = errors.New("refused") }, says: "does not answer", code: 1, touched: true},
		"port held by another":  {arrange: func(_ *testing.T, _ *Env, box *ownerBox) { box.answerErr = https.ErrPin }, says: "another program holds", code: 1, touched: true},
		"the core refuses":      {arrange: func(_ *testing.T, _ *Env, box *ownerBox) { box.mintErr = errors.New("too many invites outstanding") }, says: "too many invites", code: 1, touched: true},
		"unreadable mint":       {arrange: func(_ *testing.T, _ *Env, box *ownerBox) { box.minted = `{"code":"x y"}` }, says: "unreadable", code: 1, touched: true},
	} {
		box := &ownerBox{}
		env, out, errs := ownerEnv(t, box)
		if c.arrange != nil {
			c.arrange(t, env, box)
		}
		code := invite(env, false, c.args...)
		if code != c.code || !strings.Contains(strings.ToLower(errs()), strings.ToLower(c.says)) || strings.Contains(out(), "/i/") {
			t.Errorf("%s: code %d err %q out %q", name, code, errs(), out())
		}
		started := slices.Contains(box.did, startUnits)
		minted := slices.ContainsFunc(box.did, func(s string) bool { return strings.HasPrefix(s, "mint") })
		wantMint := name == "the core refuses" || name == "unreadable mint"
		if started != c.touched || minted != wantMint {
			t.Errorf("%s: did %q", name, box.did)
		}
	}
}

func TestOwnerRevoke(t *testing.T) {
	box := &ownerBox{minted: `{"id":"0123456789ab","revoked":1}`}
	env, out, errs := ownerEnv(t, box)
	if code := invite(env, false, "--revoke", "0123456789ab"); code != 0 || !slices.Equal(box.did, []string{"revoke 0123456789ab"}) || !strings.Contains(out(), "withdrawn") {
		t.Fatalf("code %d did %q out %s err %s", code, box.did, out(), errs())
	}
	box.mintErr = errors.New("core is down")
	if code := invite(env, false, "--revoke", "0123456789ab"); code != 1 || !strings.Contains(errs(), "Core is down") {
		t.Fatalf("code %d err %s", code, errs())
	}
}

// The probe takes only the serve that holds the account's key: another key on the port is told apart from silence.
func TestAnswersWantsThePinnedKey(t *testing.T) {
	dirs := serve.DefaultDirs(t.TempDir())
	if err := dirs.Ensure(); err != nil {
		t.Fatal(err)
	}
	identity, err := https.LoadIdentity(t.Context(), filepath.Join(dirs.Config, "tls"), time.Now())
	if err != nil {
		t.Fatal(err)
	}
	listener, err := (&net.ListenConfig{}).Listen(t.Context(), "tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	secure := tls.NewListener(listener, https.ServerTLS(&identity.Cert))
	defer func() { _ = secure.Close() }()
	go func() { // one handshake for each connection, then hang up
		for {
			conn, aerr := secure.Accept()
			if aerr != nil {
				return
			}
			if t, ok := conn.(*tls.Conn); ok {
				_ = t.HandshakeContext(context.Background())
			}
			_ = conn.Close()
		}
	}()
	addr := netip.MustParseAddrPort(listener.Addr().String())
	if err = answers(t.Context(), addr, identity.Pin); err != nil {
		t.Fatal(err)
	}
	if err = answers(t.Context(), addr, https.Pin{9}); !errors.Is(err, https.ErrPin) {
		t.Fatalf("another key: %v", err)
	}
	ctx, cancel := context.WithCancel(t.Context())
	cancel()
	if err = answers(ctx, addr, identity.Pin); err == nil || errors.Is(err, https.ErrPin) {
		t.Fatalf("no time left: %v", err)
	}
}

// The real units go to the account's own manager: enable --now of the three, after clearing an earlier failure.
func TestUserUnitsAskTheOwnManager(t *testing.T) {
	bin := t.TempDir()
	log := filepath.Join(bin, "log")
	script := "#!/bin/sh\necho \"$XDG_RUNTIME_DIR $*\" >> " + log + "\ncase \"$*\" in *broken*) echo boom >&2; exit 1;; esac\n"
	if err := os.WriteFile(filepath.Join(bin, "systemctl"), []byte(script), 0o700); err != nil { //nolint:gosec // G306: a stand-in program
		t.Fatal(err)
	}
	t.Setenv("PATH", bin+string(os.PathListSeparator)+"/bin")
	t.Setenv("XDG_RUNTIME_DIR", "/run/user/4242")
	units := userUnits{}
	if !units.Enabled(t.Context(), "frostline-core.socket") || units.Enabled(t.Context(), "broken.socket") {
		t.Fatal("is-enabled")
	}
	if err := units.Start(t.Context(), "a.service", "b.socket"); err != nil {
		t.Fatal(err)
	}
	if err := units.Start(t.Context(), "broken.service"); err == nil || !strings.Contains(err.Error(), "boom") {
		t.Fatalf("a failed start: %v", err)
	}
	got, err := os.ReadFile(log) //nolint:gosec // G304: the test's own file
	if err != nil {
		t.Fatal(err)
	}
	for _, line := range []string{"/run/user/4242 --user is-enabled --quiet frostline-core.socket", "/run/user/4242 --user reset-failed a.service b.socket",
		"/run/user/4242 --user enable --now a.service b.socket"} {
		if !strings.Contains(string(got), line+"\n") {
			t.Fatalf("missing %q in %s", line, got)
		}
	}
}
