package serve

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/base64"
	"errors"
	"io"
	"net"
	"net/netip"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
	"time"

	"frostline/api/https"
	"frostline/api/invitecode"
	"frostline/cli/remote"
)

var oldFront = []byte("the old front")

func smokeOK(context.Context, string) error { return nil }

// updater is a laptop: an installed front that is not the kit's build, and a context for the running serve.
type updater struct {
	rc   remote.Resolved
	r    *running
	exe  string
	self https.Build
}

func newUpdater(t *testing.T, kit string, digest https.Digest) *updater {
	t.Helper()
	r := startRunKit(t, kit, digest)
	secret, _, err := testTokens(r.dirs.Config, time.Now).Create(context.Background(), CreateRequest{Name: "laptop", Scopes: []https.Scope{ScopeDrive}, TTL: time.Hour})
	if err != nil {
		t.Fatal(err)
	}
	dir := t.TempDir()
	if err = os.Chmod(dir, 0o755); err != nil { //nolint:gosec // a laptop's own bin directory
		t.Fatal(err)
	}
	exe := filepath.Join(dir, "frostline")
	if err = writeExec(exe, oldFront, 0o755); err != nil {
		t.Fatal(err)
	}
	u := &updater{r: r, exe: exe, self: https.Build{Target: "linux-arm64", Digest: sha256.Sum256(oldFront)}}
	u.rc = remote.Resolved{Token: secret, Context: remote.Context{V: 1, Name: "box", Core: r.core, URL: "https://" + r.addr.String(), Pin: "sha256//" + base64.StdEncoding.EncodeToString(r.pin[:])}}
	return u
}

func (u *updater) read(t *testing.T, path string) string {
	t.Helper()
	b, err := os.ReadFile(path) // #nosec G304 -- a test's own file
	if err != nil {
		return "<" + err.Error() + ">"
	}
	return string(b)
}

func (u *updater) leftovers(t *testing.T) []string {
	t.Helper()
	var extra []string
	entries, _ := os.ReadDir(filepath.Dir(u.exe))
	for _, e := range entries {
		if n := e.Name(); n != "frostline" && n != "frostline.prev" && n != "frostline.lock" {
			extra = append(extra, n)
		}
	}
	return extra
}

// An update downloads the build the box pins, checks its hash against the manifest, starts it once, renames it over the
// front (the old one stays as .prev), and is a no-op the second time. Rollback swaps them and can be undone.
func TestUpdateAndRollback(t *testing.T) {
	kit, digest := kitWithPin(t)
	u := newUpdater(t, kit, digest)
	res, err := remote.Update(context.Background(), &u.rc, u.self, u.exe, remote.UpdateOptions{Want: digest, Smoke: smokeOK})
	if err != nil || !res.Changed || res.To != digest {
		t.Fatalf("update: %+v %v", res, err)
	}
	if got := u.read(t, u.exe); got != "front" || u.read(t, u.exe+".prev") != string(oldFront) || len(u.leftovers(t)) != 0 {
		t.Fatalf("front %q prev %q leftovers %v", got, u.read(t, u.exe+".prev"), u.leftovers(t))
	}
	if info, serr := os.Stat(u.exe); serr != nil || info.Mode().Perm() != 0o755 {
		t.Fatalf("mode %v %v", info, serr)
	}
	again := https.Build{Target: u.self.Target, Digest: digest}
	if res, err = remote.Update(context.Background(), &u.rc, again, u.exe, remote.UpdateOptions{Want: https.Digest{}, Smoke: smokeOK}); err != nil || res.Changed {
		t.Fatalf("a current front: %+v %v", res, err)
	}
	if res, err = remote.Rollback(u.exe); err != nil || !res.Changed || u.read(t, u.exe) != string(oldFront) || u.read(t, u.exe+".prev") != "front" {
		t.Fatalf("rollback: %+v %v %q", res, err, u.read(t, u.exe))
	}
	if _, err = remote.Rollback(u.exe); err != nil || u.read(t, u.exe) != "front" {
		t.Fatalf("rollback of the rollback: %v %q", err, u.read(t, u.exe))
	}
	if _, err = remote.Rollback(filepath.Join(t.TempDir(), "frostline")); !errors.Is(err, remote.ErrUpdate) {
		t.Fatalf("a rollback with nothing to go back to: %v", err)
	}
}

// A build that does not start never replaces the front; nothing is left beside it.
func TestUpdateSmokeFails(t *testing.T) {
	kit, digest := kitWithPin(t)
	u := newUpdater(t, kit, digest)
	broken := func(context.Context, string) error { return errors.New("exec format error") }
	if _, err := remote.Update(context.Background(), &u.rc, u.self, u.exe, remote.UpdateOptions{Want: digest, Smoke: broken}); !errors.Is(err, remote.ErrUpdate) {
		t.Fatalf("err %v", err)
	}
	if u.read(t, u.exe) != string(oldFront) || len(u.leftovers(t)) != 0 || u.read(t, u.exe+".prev")[0] != '<' {
		t.Fatalf("front %q leftovers %v", u.read(t, u.exe), u.leftovers(t))
	}
}

// A kit file that does not match its pin (the box refuses to send it), a manifest that disagrees with the digest the 409
// named, and a context pinned to another key each leave the front as it was.
func TestUpdateUnverifiable(t *testing.T) {
	kit, digest := kitWith(t, []byte("pinned front"), []byte("swapped front"), []byte(stubInstaller))
	u := newUpdater(t, kit, digest)
	if _, err := remote.Update(context.Background(), &u.rc, u.self, u.exe, remote.UpdateOptions{Want: digest, Smoke: smokeOK}); !errors.Is(err, remote.ErrUpdate) {
		t.Fatalf("a kit file that is not its pin: %v", err)
	}
	if _, err := remote.Update(context.Background(), &u.rc, u.self, u.exe, remote.UpdateOptions{Want: https.Digest(sha256.Sum256([]byte("other"))), Smoke: smokeOK}); !errors.Is(err, remote.ErrUpdate) || !strings.Contains(err.Error(), "two different builds") {
		t.Fatalf("a want that is not the manifest's: %v", err)
	}
	other := u.rc
	other.Pin = "sha256//" + base64.StdEncoding.EncodeToString(bytes.Repeat([]byte{7}, 32))
	if _, err := remote.Update(context.Background(), &other, u.self, u.exe, remote.UpdateOptions{Want: digest, Smoke: smokeOK}); err == nil {
		t.Fatal("updated from a box whose key is not the pinned one")
	}
	if u.read(t, u.exe) != string(oldFront) || len(u.leftovers(t)) != 0 {
		t.Fatalf("front %q leftovers %v", u.read(t, u.exe), u.leftovers(t))
	}
}

// unameShim is a PATH folder whose uname answers as the given system and CPU.
func unameShim(t *testing.T, system, machine string) string {
	t.Helper()
	dir := t.TempDir()
	body := "#!/bin/sh\ncase $1 in -s) echo " + system + ";; *) echo " + machine + ";; esac\n"
	if err := writeExec(filepath.Join(dir, "uname"), []byte(body), 0o755); err != nil {
		t.Fatal(err)
	}
	return dir
}

// loginRecorder is a front that writes its arguments to $HOME/login.args and, for login, then what it read on stdin: the
// installer must hand it `login - --set-origin` with the invite on stdin, never the invite as an argument.
var loginRecorder = []byte("#!/bin/sh\nprintf '%s\\n' \"$@\" > \"$HOME/login.args\"\n[ \"$1\" != login ] || cat >> \"$HOME/login.args\"\n")

// curlShim is a PATH folder whose curl refuses to run when the invite code is on its command line (in either spelling),
// except for the install line's own fetch of /i/CODE, which a person pastes; any other curl is the real one.
func curlShim(t *testing.T, code string) string {
	t.Helper()
	curl, err := exec.LookPath("curl")
	if err != nil {
		t.Skip("curl is not installed")
	}
	dir := t.TempDir()
	body := "#!/bin/sh\ncase \"$*\" in */i/*) ;; *" + code + "* | *" + invitecode.Display(code) + "*)\n" +
		"\techo \"the invite code is on curl's command line: $*\" >&2; exit 97 ;;\nesac\nexec " + curl + " \"$@\"\n"
	if err = writeExec(filepath.Join(dir, "curl"), []byte(body), 0o755); err != nil {
		t.Fatal(err)
	}
	return dir
}

// install runs the install line an admin is given for inv (remote.Invite.InstallLine: curl pinned to the serve's key, piped
// to shell) as a laptop that uname says is system/machine; it returns the laptop's home and what the line printed. The
// installer that runs is the one the serve answers GET /i/CODE with, from its kit.
func install(t *testing.T, shell string, inv *remote.Invite, system, machine string, more ...string) (string, string, error) {
	t.Helper()
	return installIn(t, t.TempDir(), shell, inv, system, machine, more...)
}

// installIn is install on a laptop whose home is already made (it may hold an older client). more is appended to the shell
// the line pipes into (`| sh -s -- ARGS`).
func installIn(t *testing.T, home, shell string, inv *remote.Invite, system, machine string, more ...string) (string, string, error) {
	t.Helper()
	return installAs(t, "/bin/bash", home, shell, inv, system, machine, more...)
}

// installAs is installIn for a person whose login shell ($SHELL) is loginShell.
func installAs(t *testing.T, loginShell, home, shell string, inv *remote.Invite, system, machine string, more ...string) (string, string, error) {
	t.Helper()
	for _, tool := range []string{"curl", "sh", "base64", "sha256sum", "mktemp"} {
		if _, err := exec.LookPath(tool); err != nil {
			t.Skipf("%s is not installed", tool)
		}
	}
	if os.Getuid() == 0 {
		t.Skip("the installer refuses root")
	}
	line := strings.TrimSuffix(inv.InstallLine(), "| sh") + "| " + shell
	if len(more) > 0 {
		line += " -s -- " + strings.Join(more, " ")
	}
	cmd := exec.CommandContext(t.Context(), "sh", "-c", line) // #nosec G204 -- the test runs the install line
	cmd.Env = []string{"HOME=" + home, "SHELL=" + loginShell, "PATH=" + unameShim(t, system, machine) + ":" + curlShim(t, inv.Code) + ":" + os.Getenv("PATH"),
		"TMPDIR=" + home}
	out, err := cmd.CombinedOutput()
	return home, string(out), err
}

// withInvite is script as a box answers it for invite (no checks: tests write damaged invites with it).
func withInvite(t *testing.T, script []byte, invite string) string {
	t.Helper()
	if strings.Count(string(script), InviteMarker) != 1 {
		t.Fatal("the installer has no single place for the invite")
	}
	return strings.Replace(string(script), InviteMarker, invite, 1)
}

func installerScript(t *testing.T) []byte {
	t.Helper()
	script, err := os.ReadFile("../../../stack/kit/client-install.sh")
	if err != nil {
		t.Fatal(err)
	}
	return script
}

// A laptop gets the build for its own system, picked by uname, and no other. (These names stay short: the fake core's
// socket lives under the test's temporary folder, and a unix socket path ends at 107 bytes.)
func TestInstallPicks(t *testing.T) {
	script := installerScript(t)
	fronts := map[https.Target][]byte{}
	for _, target := range []https.Target{"darwin-amd64", "darwin-arm64", "linux-amd64", "linux-arm64"} {
		fronts[target] = []byte("#!/bin/sh\n# " + string(target) + "\n")
	}
	for _, laptop := range []struct {
		system, machine string
		want            https.Target
	}{{"Linux", "x86_64", "linux-amd64"}, {"Linux", "aarch64", "linux-arm64"}, {"Darwin", "x86_64", "darwin-amd64"}, {"Darwin", "arm64", "darwin-arm64"}} {
		t.Run(string(laptop.want), func(t *testing.T) {
			kit := kitOf(t, fronts, script)
			r := startRunKit(t, kit, https.Digest(sha256.Sum256(fronts["linux-arm64"])))
			inv := r.invite()
			home, out, err := install(t, "sh", &inv, laptop.system, laptop.machine)
			if err != nil {
				t.Fatalf("%v\n%s", err, out)
			}
			if got, gerr := os.ReadFile(filepath.Join(home, ".local", "bin", "frostline")); gerr != nil || !bytes.Equal(got, fronts[laptop.want]) { //nolint:gosec // a test home
				t.Fatalf("installed %q: %v", got, gerr)
			}
			// REV-2429 nit 3: bash on a Mac starts as a login shell, which reads ~/.bash_profile, not ~/.bashrc
			bin := filepath.Join(home, ".local", "bin")
			rc := map[string]string{"Linux": "/.bashrc", "Darwin": "/.bash_profile"}[laptop.system]
			if want := "add it in " + home + rc + `: export PATH="` + bin + `:$PATH"`; !strings.Contains(out, want) {
				t.Errorf("the PATH note should say %s:\n%s", want, out)
			}
		})
	}
}

// fish reads no `export PATH=` line: its PATH note gives the command that adds the folder for good (fish_add_path), on Linux and
// on a Mac, and names no startup file.
func TestInstallPathNoteForFish(t *testing.T) {
	script := installerScript(t)
	front := []byte("#!/bin/sh\n# front\n")
	for _, system := range []string{"Linux", "Darwin"} {
		t.Run(system, func(t *testing.T) {
			fronts := map[https.Target][]byte{"linux-arm64": front, "darwin-arm64": front}
			r := startRunKit(t, kitOf(t, fronts, script), https.Digest(sha256.Sum256(front)))
			inv := r.invite()
			home, out, err := installAs(t, "/usr/bin/fish", t.TempDir(), "sh", &inv, system, "arm64")
			if err != nil {
				t.Fatalf("%v\n%s", err, out)
			}
			want := "fish_add_path \"" + filepath.Join(home, ".local", "bin") + "\""
			if !strings.Contains(out, want) || strings.Contains(out, "export PATH=") || strings.Contains(out, "startup file") {
				t.Fatalf("the PATH note for fish should say %s:\n%s", want, out)
			}
		})
	}
}

// relayTo is a loopback port that carries every connection to addr, as `ssh -L` does.
func relayTo(t *testing.T, addr string) string {
	t.Helper()
	var lc net.ListenConfig
	ln, err := lc.Listen(t.Context(), "tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = ln.Close() })
	go func() {
		for {
			from, aerr := ln.Accept()
			if aerr != nil {
				return
			}
			go func() {
				defer func() { _ = from.Close() }()
				var d net.Dialer
				to, derr := d.DialContext(context.Background(), "tcp", addr)
				if derr != nil {
					return
				}
				defer func() { _ = to.Close() }()
				go func() { _, _ = io.Copy(to, from) }()
				_, _ = io.Copy(from, to)
			}()
		}
	}()
	return ln.Addr().String()
}

// Through a forward on another port (`ssh -L`), the line names the forward's end and nothing else changes: the box writes the
// address the laptop dialed into the installer, every request goes through it still pinned to the serve's key, and the login
// saves it. The installer takes no arguments (the --address of the old line is gone with it): any is refused, the invite unused.
func TestInstallThroughATunnel(t *testing.T) {
	script := installerScript(t)
	front := loginRecorder
	kit, digest := kitWith(t, front, front, script)
	r := startRunKit(t, kit, digest)
	tunnel := netip.MustParseAddrPort(relayTo(t, r.addr.String()))
	inv := r.invite()
	inv.Host, inv.Port = tunnel.Addr().String(), int(tunnel.Port())
	home, out, err := install(t, "sh", &inv, "Linux", "aarch64")
	if err != nil || !strings.Contains(out, "/.local/bin/frostline. Next:\n") || !strings.Contains(out, "mcp install --device NAME") {
		t.Fatalf("%v\n%s", err, out)
	}
	args, rerr := os.ReadFile(filepath.Join(home, "login.args")) // #nosec G304 -- a test home
	if rerr != nil || !strings.HasPrefix(string(args), "login\n-\n--set-origin\nflinv4:"+tunnel.Addr().String()+":"+strconv.Itoa(int(tunnel.Port()))+":") {
		t.Fatalf("login got %q: %v", args, rerr)
	}
	for _, bad := range [][]string{{"--address", tunnel.String()}, {"extra"}} {
		home, out, err = install(t, "sh", &inv, "Linux", "aarch64", bad...)
		if err == nil || !strings.Contains(out, "takes no arguments") || !strings.Contains(out, "the invite is still unused") {
			t.Fatalf("%q: %v\n%s", bad, err, out)
		}
		if _, serr := os.Stat(filepath.Join(home, ".local", "bin", "frostline")); !errors.Is(serr, os.ErrNotExist) {
			t.Fatalf("%q installed a binary: %v", bad, serr)
		}
	}
}

// Whatever stops an install before the login leaves the invite unused, says so, installs nothing, and the same invite then
// logs in: a kit without this system's build, a kit file that is not its pin, other builds than the invite names, a build
// that does not start here.
func TestInstallKeeps(t *testing.T) {
	script := installerScript(t)
	front := []byte("#!/bin/sh\n")
	broken := []byte("#!/bin/sh\nexit 126\n")
	for name, failure := range map[string]struct {
		system, machine, pinSet, says string
		pinned, onDisk                []byte
	}{
		"no build": {"Darwin", "arm64", "", "no client build for this system, darwin-arm64 (its kit ships: linux-arm64)", front, front},
		"bad file": {"Linux", "aarch64", "", "the client download failed", front, broken},
		"builds":   {"Linux", "aarch64", strings.Repeat("9", 64), "not the set your invite was made for", front, front},
		"no start": {"Linux", "aarch64", "", "does not run on this machine", broken, broken},
	} {
		t.Run(name, func(t *testing.T) {
			kit, digest := kitWith(t, failure.pinned, failure.onDisk, script)
			r := startRunKit(t, kit, digest)
			if failure.pinSet != "" {
				r.checkPinSet.Store(failure.pinSet) // the core vouches for other builds than serve offers
			}
			inv := r.invite()
			home, out, err := install(t, "sh", &inv, failure.system, failure.machine)
			if err == nil || !strings.Contains(out, failure.says) || !strings.Contains(out, "the invite is still unused") {
				t.Fatalf("%v\n%s", err, out)
			}
			if _, serr := os.Stat(filepath.Join(home, ".local", "bin", "frostline")); !errors.Is(serr, os.ErrNotExist) {
				t.Fatalf("a binary was installed: %v", serr)
			}
			if r.redeemed(testCode) || len(r.tokenNames(t)) != 0 {
				t.Fatalf("a failed install spent the invite (tokens %v)", r.tokenNames(t))
			}
			store, serr := remote.OpenStore(t.TempDir(), true)
			if serr != nil {
				t.Fatal(serr)
			}
			defer store.Close()
			if _, lerr := remote.LoginInvite(context.Background(), store, &remote.Context{Name: "box"}, r.invite(), r.build, false); lerr != nil {
				t.Fatalf("the invite no longer logs in: %v", lerr)
			}
			if !r.redeemed(testCode) {
				t.Fatal("the login after a failed install did not spend the invite")
			}
		})
	}
}

// A refused invite (used, withdrawn with --revoke, expired: the core says denied) gets no installer: the line's one fetch
// fails with 401, the line says what to do and exits nonzero, nothing is written, and the box asked its core once.
func TestInstallRefused(t *testing.T) {
	script := installerScript(t)
	kit, digest := kitWith(t, []byte("#!/bin/sh\n"), []byte("#!/bin/sh\n"), script)
	r := startRunKit(t, kit, digest)
	r.denyEnroll.Store(true)
	inv := r.invite()
	home, out, err := install(t, "sh", &inv, "Linux", "aarch64")
	if err == nil || !strings.Contains(out, "error: 401") || !strings.Contains(out, lineSaid) || strings.Contains(out, "frostline install:") {
		t.Fatalf("a refused invite: %v\n%s", err, out)
	}
	if entries, _ := os.ReadDir(home); len(entries) != 0 {
		t.Fatalf("something was written: %v", entries)
	}
}

// lineSaid is what the install line itself prints when curl got no installer.
const lineSaid = "frostline not installed: check your VPN or get a new line"

// A curl that reaches no installer (nothing listening, or a key that is not the pinned one) is not a silent success: the
// shell it pipes into exits nonzero with the next step, and the home stays empty.
func TestInstallLineFailsLoudly(t *testing.T) {
	front := []byte("#!/bin/sh\n")
	kit, digest := kitWith(t, front, front, installerScript(t))
	r := startRunKit(t, kit, digest)
	var lc net.ListenConfig
	ln, err := lc.Listen(t.Context(), "tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	gone := netip.MustParseAddrPort(ln.Addr().String())
	_ = ln.Close()
	for name, damage := range map[string]func(*remote.Invite){
		"no serve":  func(inv *remote.Invite) { inv.Port = int(gone.Port()) },
		"wrong pin": func(inv *remote.Invite) { inv.Pin[0] ^= 1 },
	} {
		t.Run(name, func(t *testing.T) {
			inv := r.invite()
			damage(&inv)
			home, out, err := install(t, "sh", &inv, "Linux", "aarch64")
			if err == nil || !strings.Contains(out, "curl: (") || !strings.Contains(out, lineSaid) {
				t.Fatalf("%v\n%s", err, out)
			}
			if entries, _ := os.ReadDir(home); len(entries) != 0 {
				t.Fatalf("something was written: %v", entries)
			}
		})
	}
}

// A terminal under Rosetta says x86_64 on an Apple silicon Mac: the installer takes the arm64 build. An Intel Mac, where
// sysctl knows no proc_translated, keeps the amd64 one.
func TestInstallUnderRosetta(t *testing.T) {
	fronts := map[https.Target][]byte{}
	for _, target := range []https.Target{"darwin-amd64", "darwin-arm64", "linux-arm64"} {
		fronts[target] = []byte("#!/bin/sh\n# " + string(target) + "\n")
	}
	script := installerScript(t)
	for translated, want := range map[string]https.Target{"1": "darwin-arm64", "0": "darwin-amd64"} {
		t.Run(translated, func(t *testing.T) {
			shim := t.TempDir()
			body := "#!/bin/sh\n[ \"$*\" = '-n sysctl.proc_translated' ] && echo " + translated + "\n"
			if err := writeExec(filepath.Join(shim, "sysctl"), []byte(body), 0o755); err != nil {
				t.Fatal(err)
			}
			t.Setenv("PATH", shim+":"+os.Getenv("PATH"))
			r := startRunKit(t, kitOf(t, fronts, script), https.Digest(sha256.Sum256(fronts["linux-arm64"])))
			inv := r.invite()
			home, out, err := install(t, "sh", &inv, "Darwin", "x86_64")
			if err != nil {
				t.Fatalf("%v\n%s", err, out)
			}
			if got, gerr := os.ReadFile(filepath.Join(home, ".local", "bin", "frostline")); gerr != nil || !bytes.Equal(got, fronts[want]) { //nolint:gosec // a test home
				t.Fatalf("installed %q: %v", got, gerr)
			}
		})
	}
}

// The installer script, run by sh against a real serve through curl's pinned key: with the unused invite it downloads the
// build the box pins, checks and starts it, installs it, and only then hands the invite to `frostline login` (no token is
// printed or on a command line). A box whose kit file is not its pin installs nothing.
func TestInstallScript(t *testing.T) {
	script := installerScript(t)
	front := loginRecorder
	run := func(t *testing.T, shell, kit string, digest https.Digest) (string, string, error) {
		t.Helper()
		r := startRunKit(t, kit, digest)
		inv := r.invite()
		return install(t, shell, &inv, "Linux", "aarch64")
	}
	for _, shell := range []string{"sh", "bash"} {
		if _, lerr := exec.LookPath(shell); lerr == nil {
			t.Run("installs under "+shell, func(t *testing.T) {
				kit, digest := kitWith(t, front, front, script)
				home, out, rerr := run(t, shell, kit, digest)
				if rerr != nil {
					t.Fatalf("%v\n%s", rerr, out)
				}
				if got, gerr := os.ReadFile(filepath.Join(home, ".local", "bin", "frostline")); gerr != nil || !bytes.Equal(got, front) { //nolint:gosec // a test home
					t.Fatalf("installed %q: %v", got, gerr)
				}
			})
		}
	}
	t.Run("installs", func(t *testing.T) {
		kit, digest := kitWith(t, front, front, script)
		home, out, rerr := run(t, "sh", kit, digest)
		if rerr != nil {
			t.Fatalf("%v\n%s", rerr, out)
		}
		got, err := os.ReadFile(filepath.Join(home, ".local", "bin", "frostline")) // #nosec G304 -- a test home
		if err != nil || !bytes.Equal(got, front) {
			t.Fatalf("installed %q: %v", got, err)
		}
		args, _ := os.ReadFile(filepath.Join(home, "login.args")) // #nosec G304 -- a test home
		if !strings.HasPrefix(string(args), "login\n-\n--set-origin\nflinv4:127.0.0.1:") || !strings.HasSuffix(string(args), ":"+testCode+"\n") || strings.Contains(out, "flt_") {
			t.Fatalf("login args %q, output %q", args, out)
		}
		if entries, _ := os.ReadDir(home); len(entries) != 2 { // .local and login.args: the work directory is gone
			t.Fatalf("left in the home: %v", entries)
		}
	})
	t.Run("swapped", func(t *testing.T) {
		kit, digest := kitWith(t, front, append([]byte("#!/bin/sh\n# swapped\n"), front...), script)
		home, out, rerr := run(t, "sh", kit, digest)
		if rerr == nil {
			t.Fatalf("installed from a kit file that is not its pin:\n%s", out)
		}
		if _, serr := os.Stat(filepath.Join(home, ".local", "bin", "frostline")); !errors.Is(serr, os.ErrNotExist) {
			t.Fatalf("a binary was installed: %v", serr)
		}
	})
	t.Run("pinset", func(t *testing.T) {
		// the digests the box serves are not the set the core vouched for (a kit switch, or a serve that says other things)
		kit, digest := kitWith(t, front, front, script)
		r := startRunKit(t, kit, digest)
		r.checkPinSet.Store(strings.Repeat("9", 64))
		inv := r.invite()
		home, out, rerr := install(t, "sh", &inv, "Linux", "aarch64")
		if rerr == nil || !strings.Contains(out, "not the set your invite was made for") {
			t.Fatalf("a wrong pin set installed: %v\n%s", rerr, out)
		}
		if _, serr := os.Stat(filepath.Join(home, ".local")); !errors.Is(serr, os.ErrNotExist) {
			t.Fatalf("something was installed: %v", serr)
		}
	})
	t.Run("wrong pin", func(t *testing.T) {
		// a line whose pin is not this serve's key fetches nothing, so nothing runs (curl: 90; sh reads an empty script)
		kit, digest := kitWith(t, front, front, script)
		r := startRunKit(t, kit, digest)
		inv := r.invite()
		inv.Pin[0] ^= 0xff
		home, out, _ := install(t, "sh", &inv, "Linux", "aarch64")
		if !strings.Contains(out, "public key does not match") || strings.Contains(out, "frostline install:") || len(r.cores) != 0 {
			t.Fatalf("a wrong pin:\n%s", out)
		}
		if entries, _ := os.ReadDir(home); len(entries) != 0 {
			t.Fatalf("something was written: %v", entries)
		}
	})
	t.Run("damaged", func(t *testing.T) {
		// the installer's own checks, should a box ever write an invite its parser would not take
		a64, c64, d64 := strings.Repeat("a", 64), strings.Repeat("c", 64), strings.Repeat("d", 64)
		for _, bad := range []string{
			"flinv4:host:70:abc:code", "flinv3:h:70:" + a64 + ":" + c64 + ":" + d64 + ":1:" + testCode, "flinv4:ho st:70:" + a64 + ":" + c64 + ":" + d64 + ":1:" + testCode,
			"https://x", "flinv4:h:" + strconv.Itoa(99999) + ":" + a64 + ":" + c64 + ":" + d64 + ":1:" + testCode, "flinv4:h:70:" + a64 + ":" + c64 + ":" + d64 + ":x:" + testCode,
			"flinv4:h:70:" + a64 + ":" + c64 + ":" + d64 + ":1:k7q29xpm", "flinv4:h:70:" + a64 + ":" + c64 + ":" + d64 + ":1:AAAAAAAAAAAAAAAAAAAAAA", "flinv4:h:70:" + a64 + ":" + c64 + ":" + testCode,
			"@INVITE_FROM_BOX@",
		} {
			cmd := exec.CommandContext(t.Context(), "sh", "-s") // #nosec G204 -- the test runs the installer under sh
			cmd.Stdin = strings.NewReader(withInvite(t, script, bad))
			if out, rerr := cmd.CombinedOutput(); rerr == nil || !strings.Contains(string(out), "frostline install:") {
				t.Fatalf("%q: %v %s", bad, rerr, out)
			}
		}
	})
}

// A manifest older than the one installed is a replay and is refused (S1); a context with no core key cannot update at all;
// a front in a directory that group or others can write, or does not own, is never touched (S4).
func TestUpdateRefusals(t *testing.T) {
	kit, digest := kitWithPin(t)
	u := newUpdater(t, kit, digest)
	ctx := context.Background()
	if _, err := remote.Update(ctx, &u.rc, u.self, u.exe, remote.UpdateOptions{Smoke: smokeOK, MinSeq: 99}); !errors.Is(err, remote.ErrUpdate) || !strings.Contains(err.Error(), "refusing to go back") {
		t.Fatalf("a lower sequence number: %v", err)
	}
	bare := u.rc
	bare.Core = ""
	if _, err := remote.Update(ctx, &bare, u.self, u.exe, remote.UpdateOptions{Smoke: smokeOK}); !errors.Is(err, remote.ErrUpdate) || !strings.Contains(err.Error(), "no core key") {
		t.Fatalf("a context without a core key: %v", err)
	}
	wrong := u.rc
	wrong.Core = strings.Repeat("0", 64)
	if _, err := remote.Update(ctx, &wrong, u.self, u.exe, remote.UpdateOptions{Smoke: smokeOK}); err == nil {
		t.Fatal("updated against another core key")
	}
	if err := os.Chmod(filepath.Dir(u.exe), 0o775); err != nil { //nolint:gosec // the unsafe directory under test
		t.Fatal(err)
	}
	if _, err := remote.Update(ctx, &u.rc, u.self, u.exe, remote.UpdateOptions{Smoke: smokeOK}); !errors.Is(err, remote.ErrUpdate) || !strings.Contains(err.Error(), "writable by group or others") {
		t.Fatalf("a group-writable directory: %v", err)
	}
	if _, err := remote.Rollback(u.exe); !errors.Is(err, remote.ErrUpdate) {
		t.Fatalf("rollback in a group-writable directory: %v", err)
	}
	if u.read(t, u.exe) != string(oldFront) {
		t.Fatalf("front %q", u.read(t, u.exe))
	}
}

// Rollback refuses a .prev that is a link, so a planted symlink never becomes the front.
func TestRollbackRefusesALinkedPrev(t *testing.T) {
	kit, digest := kitWithPin(t)
	u := newUpdater(t, kit, digest)
	if err := os.Symlink("/bin/sh", u.exe+".prev"); err != nil {
		t.Fatal(err)
	}
	if _, err := remote.Rollback(u.exe); !errors.Is(err, remote.ErrUpdate) {
		t.Fatalf("err %v", err)
	}
	if u.read(t, u.exe) != string(oldFront) {
		t.Fatalf("front %q", u.read(t, u.exe))
	}
}

// The kept previous build is not an executable on the PATH, and rollback makes the front executable again.
func TestPrevIsNotExecutable(t *testing.T) {
	kit, digest := kitWithPin(t)
	u := newUpdater(t, kit, digest)
	if _, err := remote.Update(context.Background(), &u.rc, u.self, u.exe, remote.UpdateOptions{Smoke: smokeOK}); err != nil {
		t.Fatal(err)
	}
	if info, err := os.Stat(u.exe + ".prev"); err != nil || info.Mode().Perm()&0o111 != 0 {
		t.Fatalf("prev %v %v", info, err)
	}
	if _, err := remote.Rollback(u.exe); err != nil {
		t.Fatal(err)
	}
	if info, err := os.Stat(u.exe); err != nil || info.Mode().Perm() != 0o755 {
		t.Fatalf("front after rollback %v %v", info, err)
	}
}

// The ssh client that came before the Go laptop front is a Python file in the same place. The install line replaces it
// and says so, and leaves what it saved (its boxes, its ssh sockets) where it was: the new front does not read them.
func TestInstallReplacesTheOlderSshClient(t *testing.T) {
	script := installerScript(t)
	front := []byte("#!/bin/sh\n")
	kit, digest := kitWith(t, front, front, script)
	r := startRunKit(t, kit, digest)
	inv := r.invite()
	home := t.TempDir()
	bin := filepath.Join(home, ".local", "bin")
	if err := os.MkdirAll(bin, 0o700); err != nil {
		t.Fatal(err)
	}
	older := "#!/usr/bin/env python3\n\"\"\"frostline (remote client, lab 4 first cut, 2026-11-17): run every `frostline` verb from a laptop\n\"\"\"\n"
	if err := writeExec(filepath.Join(bin, "frostline"), []byte(older), 0o755); err != nil {
		t.Fatal(err)
	}
	_, out, err := installIn(t, home, "sh", &inv, "Linux", "aarch64")
	if err != nil || !strings.Contains(out, "replacing the older ssh frostline client at "+bin+"/frostline") {
		t.Fatalf("%v\n%s", err, out)
	}
	if got, rerr := os.ReadFile(filepath.Join(bin, "frostline")); rerr != nil || !bytes.Equal(got, front) { //nolint:gosec // a test home
		t.Fatalf("the older client is still there: %q (%v)", got, rerr)
	}
}
