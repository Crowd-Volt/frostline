package main

import (
	"bytes"
	"context"
	"encoding/hex"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"frostline/cli/serve"
	"frostline/cli/servebox"
	"frostline/cli/team"
)

func serveApp(t *testing.T, env map[string]string, uid int) (*frontend, *bytes.Buffer, *bytes.Buffer, *[]string) {
	t.Helper()
	var out, errs bytes.Buffer
	var pythonArgs []string
	home := t.TempDir()
	app := &frontend{stdout: &out, stderr: &errs, uid: func() int { return uid }, getenv: func(k string) string { return env[k] },
		lookupEnv: func(k string) (string, bool) { v, ok := env[k]; return v, ok }, home: func() (string, error) { return home, nil },
		exec: func(path string, argv, _ []string) int { pythonArgs = append([]string{path}, argv...); return 7 }}
	app.client.Socket = "/run/test/core.sock"
	app.admin = servebox.Admin{TeamFile: filepath.Join(home, "no-team.json"), ListenFile: filepath.Join(home, "no-serve-listen")} // a personal box, unless a test writes a team.json
	return app, &out, &errs, &pythonArgs
}

// serve and the box form `token` run the Go process on every box: there is no Python serve and no switch. Root and the
// service user are refused.
func TestServeRunsTheGoProcess(t *testing.T) {
	var got *serve.Options
	app, _, _, python := serveApp(t, nil, 1000)
	app.serveRun = func(_ context.Context, o *serve.Options) error { got = o; return nil }
	argv := []string{"serve", "--listen", "127.0.0.1:7411"}
	if code, handled := app.routeCaller(context.Background(), "/kit", argv, argv, "", false); !handled || code != 0 || len(*python) != 0 || got == nil {
		t.Fatalf("code %d handled %t python %v", code, handled, *python)
	}
	home, _ := app.home()
	if got.Kit != "/kit" || got.CoreSocket != "/run/test/core.sock" || got.Listen.Addr.String() != "127.0.0.1:7411" || got.Listen.Exposed ||
		got.Dirs != serve.DefaultDirs(home) {
		t.Fatalf("options %+v", got)
	}

	for _, caller := range []struct {
		uid int
	}{{0}} {
		for _, argv := range [][]string{{"serve"}, {"token", "ls"}} {
			app, _, _, _ = serveApp(t, nil, caller.uid)
			app.serveRun = func(context.Context, *serve.Options) error { t.Fatal("a refused caller started serve"); return nil }
			if code, handled := app.routeCaller(context.Background(), "/kit", argv, argv, "", false); !handled || code != 2 {
				t.Fatalf("%v as %+v: code %d handled %t", argv, caller, code, handled)
			}
		}
	}
}

func TestServeOptionsAreChecked(t *testing.T) {
	for name, c := range map[string]struct {
		want string
		argv []string
	}{
		"unknown option": {"Unknown option", []string{"serve", "--tls-off"}},
		"all interfaces": {"--i-understand-public", []string{"serve", "--listen", "0.0.0.0:7400"}},
		"a host name":    {"not a host name", []string{"serve", "--listen=box:7400"}},
	} {
		app, _, errs, _ := serveApp(t, nil, 1000)
		app.serveRun = func(context.Context, *serve.Options) error { t.Fatalf("%s: serve started", name); return nil }
		if code, _ := app.routeCaller(context.Background(), "/kit", c.argv, c.argv, "", false); code != 2 || !strings.Contains(errs.String(), c.want) {
			t.Errorf("%s: code %d stderr %q", name, code, errs.String())
		}
	}
	app, _, errs, _ := serveApp(t, nil, 1000)
	app.serveRun = func(context.Context, *serve.Options) error { return os.ErrPermission }
	if code, _ := app.routeCaller(context.Background(), "/kit", []string{"serve", "--listen", "127.0.0.1:7400"}, []string{"serve", "--listen", "127.0.0.1:7400"}, "", false); code != 1 ||
		!strings.Contains(errs.String(), "Permission denied") {
		t.Fatalf("a failed serve: code %d stderr %q", code, errs.String())
	}
}

// The token verbs run on the box through the front: the member's own store under the member's own home.
func TestTokenVerbsThroughTheFront(t *testing.T) {
	app, out, _, _ := serveApp(t, nil, 1000)
	if code, handled := app.routeCaller(context.Background(), "/kit", []string{"token", "create", "--name", "a", "--scope", "drive"},
		[]string{"token", "create", "--name", "a", "--scope", "drive"}, "", false); !handled || code != 0 || !strings.HasPrefix(out.String(), "flt_") {
		t.Fatalf("create: %d %t %q", code, handled, out.String())
	}
	home, _ := app.home()
	if _, err := os.Stat(filepath.Join(home, ".config", "frostline", "serve", "serve.sqlite")); err != nil {
		t.Fatal(err)
	}
	out.Reset()
	if code, _ := app.routeCaller(context.Background(), "/kit", []string{"token", "ls"}, []string{"token", "ls"}, "", false); code != 0 || !strings.Contains(out.String(), `"name": "a"`) {
		t.Fatalf("token ls: %d %q", code, out.String())
	}
}

// `frostline token` is the front's own verb even for a team member: it must not be taken for an extension and handed to the
// legacy caller (the lab 5 replay: "no verb 'token'").
func TestTokenIsNotAnExtensionForATeamMember(t *testing.T) {
	app, out, _, _ := serveApp(t, nil, 1000)
	app.legacy = func(string, []string) int { t.Fatal("token went to the legacy caller"); return 1 }
	app.lookupEnv = func(string) (string, bool) { return "", false }
	if code := app.run(context.Background(), []string{"token", "ls"}); code != 0 || !strings.Contains(out.String(), "[]") {
		t.Fatalf("code %d out %q", code, out.String())
	}
}

// `token create --device D` pins the token: the front's own --device is not the pin, so the verb still gets the word.
func TestTokenCreateKeepsItsDevicePin(t *testing.T) {
	app, out, _, _ := serveApp(t, nil, 1000)
	app.lookupEnv = func(string) (string, bool) { return "", false }
	if code := app.run(context.Background(), []string{"token", "create", "--name", "pinned", "--scope", "drive", "--device", "d1"}); code != 0 || !strings.HasPrefix(out.String(), "flt_") {
		t.Fatalf("create: %d %q", code, out.String())
	}
	home, _ := app.home()
	if store := storedTokens(t, home); !strings.Contains(store, `"d1"`) {
		t.Fatalf("the token is not pinned: %s", store)
	}
}

// A team box gives each account a port in team.json; a member never picks one, and no entry means no serve. The unit passes no
// --listen: the admin's serve-listen file is how a team box serves a LAN or VPN address, on the member's own port.
func TestServeTeamPortAndListenAddressComeFromTheAdminFiles(t *testing.T) {
	team := adminTempFile(t, `{"v":1,"box_slots":24,"members":{"alice":{"uid":1000,"port":7403,"slots":6,"admin":false}}}`)
	for _, test := range []struct {
		name, file, want, refusal string
		argv                      []string
	}{
		{name: "a LAN address", file: "10.1.2.3\n", argv: []string{"serve"}, want: "10.1.2.3:7403"},
		{name: "a VPN's address in its range", file: "fd00::7", argv: []string{"serve"}, want: "[fd00::7]:7403"},
		{name: "the command line wins", file: "10.1.2.3", argv: []string{"serve", "--listen", "127.0.0.1"}, want: "127.0.0.1:7403"},
		{name: "another member's port", file: "", argv: []string{"serve", "--listen", "127.0.0.1:7404"}, refusal: "this account's port is 7403"},
		{name: "public", file: "203.0.113.9", argv: []string{"serve"}, refusal: "--i-understand-public"},
		{name: "all interfaces", file: "0.0.0.0", argv: []string{"serve"}, refusal: "one IP address"},
		{name: "with a port", file: "10.1.2.3:7403", argv: []string{"serve"}, refusal: "without a port"},
		{name: "a name", file: "box.lan", argv: []string{"serve"}, refusal: "one IP address"},
	} {
		t.Run(test.name, func(t *testing.T) {
			app, out, errs, _ := serveApp(t, nil, 1000)
			app.admin = servebox.Admin{Owner: myUID(), TeamFile: team, ListenFile: app.admin.ListenFile, Account: func(int) (string, error) { return "alice", nil }}
			if test.file != "" {
				app.admin.ListenFile = adminTempFile(t, test.file)
			}
			var got *serve.Options
			app.serveRun = func(_ context.Context, o *serve.Options) error { got = o; return nil }
			code, _ := app.routeCaller(context.Background(), "/kit", test.argv, test.argv, "", false)
			switch {
			case test.refusal != "":
				if code == 0 || got != nil || !strings.Contains(errs.String()+out.String(), test.refusal) {
					t.Fatalf("code %d, ran %t: %s%s", code, got != nil, out, errs)
				}
			case code != 0 || got == nil || got.Listen.Addr.String() != test.want || got.Listen.Exposed:
				t.Fatalf("code %d %+v: %s", code, got, errs)
			}
		})
	}
}

// On a box with a team.json the account must be in it, by name and by uid; the refusal says what to ask for. A personal box needs none.
func TestServeOnATeamBoxRefusesAnAccountThatIsNotOnIt(t *testing.T) {
	team := adminTempFile(t, `{"v":1,"box_slots":24,"members":{"alice":{"uid":1000,"port":7403,"slots":6,"admin":false}}}`)
	for name, c := range map[string]struct {
		account string
		file    string
		want    string
		uid     int
	}{
		"not listed":     {"mallory", team, "sudo frostline team add mallory", 1003},
		"another uid":    {"alice", team, "sudo frostline team add alice", 1999},
		"a damaged file": {"alice", adminTempFile(t, `{"v":1,"box_slots":24,"members":{"alice":{"uid":1000,"port":80,"slots":6}}}`), "outside 7401-7499", 1000},
	} {
		app, _, errs, _ := serveApp(t, nil, c.uid)
		app.admin = servebox.Admin{Owner: myUID(), TeamFile: c.file, Account: func(int) (string, error) { return c.account, nil }}
		app.serveRun = func(context.Context, *serve.Options) error { t.Fatalf("%s: serve started", name); return nil }
		if code, _ := app.routeCaller(context.Background(), "/kit", []string{"serve"}, []string{"serve"}, "", false); code != 2 ||
			!strings.Contains(errs.String(), c.want) {
			t.Errorf("%s: code %d stderr %q", name, code, errs.String())
		}
	}
	app, _, _, _ := serveApp(t, nil, 1000)
	app.admin.Account = func(int) (string, error) { return "mallory", nil }
	var got *serve.Options
	app.serveRun = func(_ context.Context, o *serve.Options) error { got = o; return nil }
	if code, _ := app.routeCaller(context.Background(), "/kit", []string{"serve"}, []string{"serve"}, "", false); code != 0 || got == nil || got.Listen.Addr.Port() != servebox.DefaultPort {
		t.Fatalf("a personal box: code %d %+v", code, got)
	}
}

// `_serve-identity` is what `team.add` runs as the member: it makes the serve directories and the TLS identity and prints the pin,
// the same one the serve's first start finds.
func TestServeIdentityMakesTheIdentityAndPrintsItsPin(t *testing.T) {
	app, out, _, _ := serveApp(t, nil, 1000)
	if code := app.run(context.Background(), []string{"_serve-identity"}); code != 0 {
		t.Fatalf("code %d", code)
	}
	var first struct {
		Pin string `json:"pin"`
	}
	if err := json.Unmarshal(out.Bytes(), &first); err != nil || len(first.Pin) != 64 || strings.Trim(first.Pin, "0123456789abcdef") != "" {
		t.Fatalf("output %q: %v", out, err)
	}
	home, _ := app.home()
	dirs := serve.DefaultDirs(home)
	for _, dir := range []string{dirs.Config, dirs.State} {
		if info, err := os.Stat(dir); err != nil || info.Mode().Perm() != 0o700 {
			t.Fatalf("%s: %v %v", dir, info, err)
		}
	}
	out.Reset()
	if code := app.run(context.Background(), []string{"_serve-identity"}); code != 0 || !strings.Contains(out.String(), first.Pin) {
		t.Fatalf("a second run is the same identity: code %d %q, want pin %s", code, out, first.Pin)
	}
	if pin, err := dirs.Identity(context.Background(), time.Now()); err != nil || hex.EncodeToString(pin[:]) != first.Pin {
		t.Fatalf("serve's own identity: %x %v", pin, err)
	}
}

func TestServeIdentityRefusesRoot(t *testing.T) {
	app, out, errs, _ := serveApp(t, nil, 0)
	if code := app.run(context.Background(), []string{"_serve-identity"}); code != 2 || out.Len() != 0 || !strings.Contains(errs.String(), "not root") {
		t.Fatalf("code %d out %q err %q", code, out, errs)
	}
	home, _ := app.home()
	if _, err := os.Stat(serve.DefaultDirs(home).Config); err == nil {
		t.Fatal("root's call made directories")
	}
}

func myUID() uint32 { return uint32(os.Getuid()) } //nolint:gosec // a uid

// adminTempFile writes content as a file this uid owns, mode 0644: what an administrator's file is, with the owner the test names.
func adminTempFile(t *testing.T, content string) string {
	t.Helper()
	path := filepath.Join(t.TempDir(), "admin-file")
	if err := os.WriteFile(path, []byte(content), 0o644); err != nil { //nolint:gosec // the mode an administrator's file has
		t.Fatal(err)
	}
	return path
}

// A team box's core is for members alone: the front says so itself, with the command that fixes it, and neither wakes the core's
// socket for a stranger nor starts a setup that would run without one.
func TestAStrangerOnATeamBoxIsToldBeforeTheCoreIsWoken(t *testing.T) {
	roster := adminTempFile(t, `{"v":1,"box_slots":8,"members":{"alice":{"uid":1000,"port":7401,"net":1,"slots":4,"admin":true}}}`)
	for _, argv := range [][]string{{"status"}, {"setup"}, {"mcp"}, {"up", "settings"}} {
		app, out, errs, python := serveApp(t, nil, 1001)
		app.admin = servebox.Admin{Owner: myUID(), TeamFile: roster, Account: func(int) (string, error) { return "bob", nil }}
		app.lookupEnv = func(string) (string, bool) { return "", false }
		woken := false
		app.client.Wake = func(context.Context) error { woken = true; return nil }
		code := app.run(context.Background(), argv)
		said := out.String() + errs.String()
		if code != 1 || woken || len(*python) != 0 || !strings.Contains(said, "bob is not a member of this team box") ||
			!strings.Contains(said, "ask an administrator of the box to add bob to its team") {
			t.Errorf("%v: code %d, woken %v, python %v, said %q", argv, code, woken, *python, said)
		}
	}
	// Help needs no core: the front prints it, where the launcher that prints it for a member would refuse a stranger.
	for _, argv := range [][]string{{}, {"help"}, {"--help"}, {"help", "up"}, {"help", "state", "clear", "--json"}} {
		app, out, errs, python := serveApp(t, nil, 1001)
		app.admin = servebox.Admin{Owner: myUID(), TeamFile: roster, Account: func(int) (string, error) { return "bob", nil }}
		app.lookupEnv = func(string) (string, bool) { return "", false }
		launched := false
		app.legacy = func(string, []string) int { launched = true; return 1 }
		code := app.run(context.Background(), argv)
		want := "Usage\n  frostline"
		if len(argv) > 1 {
			want += " " + argv[1]
		}
		if code != 0 || launched || len(*python) != 0 || !strings.Contains(out.String(), want) {
			t.Errorf("%v: code %d, launched %v, out %q, err %q", argv, code, launched, out.String(), errs.String())
		}
	}
	alice := &servebox.Admin{Owner: myUID(), TeamFile: roster, Account: func(int) (string, error) { return "alice", nil }}
	bob := &servebox.Admin{Owner: myUID(), TeamFile: roster, Account: func(int) (string, error) { return "bob", nil }}
	uid := func() int { return 1000 }
	for _, allowed := range []struct {
		admin   *servebox.Admin
		command string
		tokens  []string
	}{{alice, "status", []string{"status"}}, {bob, "status", []string{"status", "--help"}}, {bob, "help", []string{"help"}}} {
		if message, _, refused := team.StrangerRefusal(allowed.admin, uid, allowed.command, allowed.tokens); refused {
			t.Errorf("%v refused: %s", allowed.tokens, message)
		}
	}
}
