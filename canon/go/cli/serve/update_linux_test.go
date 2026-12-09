package serve

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/base64"
	"errors"
	"io"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
	"time"

	"frostline/api/https"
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
	if err = os.WriteFile(exe, oldFront, 0o755); err != nil { //nolint:gosec // a test binary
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
	kit, digest := kitWith(t, []byte("pinned front"), []byte("swapped front"), []byte("#!/bin/sh\n"))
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
	if err := os.WriteFile(filepath.Join(dir, "uname"), []byte(body), 0o755); err != nil { //nolint:gosec // a test shim
		t.Fatal(err)
	}
	return dir
}

// install runs the installer script with sh against r, as a laptop that uname says is system/machine; it returns the
// laptop's home and what the script printed.
func install(t *testing.T, shell string, script []byte, inv *remote.Invite, system, machine string, more ...string) (string, string, error) {
	t.Helper()
	return installIn(t, t.TempDir(), shell, script, inv, system, machine, more...)
}

// installIn is install on a laptop whose home is already made (it may hold an older client).
func installIn(t *testing.T, home, shell string, script []byte, inv *remote.Invite, system, machine string, more ...string) (string, string, error) {
	t.Helper()
	return installAs(t, "/bin/bash", home, shell, script, inv, system, machine, more...)
}

// installAs is installIn for a person whose login shell ($SHELL) is loginShell.
func installAs(t *testing.T, loginShell, home, shell string, script []byte, inv *remote.Invite, system, machine string, more ...string) (string, string, error) {
	t.Helper()
	for _, tool := range []string{"curl", "sh", "base64", "sha256sum", "mktemp"} {
		if _, err := exec.LookPath(tool); err != nil {
			t.Skipf("%s is not installed", tool)
		}
	}
	if os.Getuid() == 0 {
		t.Skip("the installer refuses root")
	}
	cmd := exec.CommandContext(t.Context(), shell, append([]string{"-s", "--", inv.String()}, more...)...) // #nosec G204 -- the test runs the installer under sh
	cmd.Stdin = bytes.NewReader(script)
	cmd.Env = []string{"HOME=" + home, "SHELL=" + loginShell, "PATH=" + unameShim(t, system, machine) + ":" + os.Getenv("PATH"), "TMPDIR=" + home}
	out, err := cmd.CombinedOutput()
	return home, string(out), err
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
			home, out, err := install(t, "sh", script, &inv, laptop.system, laptop.machine)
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
			home, out, err := installAs(t, "/usr/bin/fish", t.TempDir(), "sh", script, &inv, system, "arm64")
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

// The invite names an address this laptop cannot reach; --address sends every request through a forward on another port,
// still pinned to the invite's key, and hands the same address to `frostline login`.
func TestInstallAddress(t *testing.T) {
	script := installerScript(t)
	front := []byte("#!/bin/sh\nprintf '%s\\n' \"$@\" > \"$HOME/login.args\"\n")
	kit, digest := kitWith(t, front, front, script)
	r := startRunKit(t, kit, digest)
	inv := r.invite()
	inv.Host, inv.Port = "box.invalid", 7401
	tunnel := relayTo(t, r.addr.String())
	home, out, err := install(t, "sh", script, &inv, "Linux", "aarch64", "--address", tunnel)
	if err != nil || !strings.Contains(out, "/.local/bin/frostline. Next:\n") || !strings.Contains(out, "mcp install --device NAME") {
		t.Fatalf("%v\n%s", err, out)
	}
	args, rerr := os.ReadFile(filepath.Join(home, "login.args")) // #nosec G304 -- a test home
	if rerr != nil || !strings.Contains(string(args), "--set-origin\n--address\n"+tunnel+"\n") {
		t.Fatalf("login got %q: %v", args, rerr)
	}
	for _, bad := range [][]string{{"--address"}, {"--address", ""}, {"--address", "127.0.0.1"}, {"--address", "a b:1"}, {"--address", "::1:7401"}, {"--address", "127.0.0.1:0"}, {"--other", tunnel}} {
		home, out, err = install(t, "sh", script, &inv, "Linux", "aarch64", bad...)
		if err == nil || !strings.Contains(out, "the invite is still unused") {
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
			inv := r.invite()
			if failure.pinSet != "" {
				inv.PinSet = failure.pinSet
			}
			home, out, err := install(t, "sh", script, &inv, failure.system, failure.machine)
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
		})
	}
}

// A refused invite is not called unused.
func TestInstallRefused(t *testing.T) {
	script := installerScript(t)
	kit, digest := kitWith(t, []byte("#!/bin/sh\n"), []byte("#!/bin/sh\n"), script)
	r := startRunKit(t, kit, digest)
	r.denyEnroll.Store(true)
	inv := r.invite()
	_, out, err := install(t, "sh", script, &inv, "Linux", "aarch64")
	if err == nil || !strings.Contains(out, "did not accept the invite") || strings.Contains(out, "still unused") {
		t.Fatalf("%v\n%s", err, out)
	}
}

// The installer script, run by sh against a real serve through curl's pinned key: with the unused invite it downloads the
// build the box pins, checks and starts it, installs it, and only then hands the invite to `frostline login` (no token is
// printed or on a command line). A box whose kit file is not its pin installs nothing.
func TestInstallScript(t *testing.T) {
	script := installerScript(t)
	front := []byte("#!/bin/sh\nprintf '%s\\n' \"$@\" > \"$HOME/login.args\"\n")
	run := func(t *testing.T, shell, kit string, digest https.Digest) (string, string, error) {
		t.Helper()
		r := startRunKit(t, kit, digest)
		inv := r.invite()
		return install(t, shell, script, &inv, "Linux", "aarch64")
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
	t.Run("truncated", func(t *testing.T) {
		// a paste that stops before the last line, or inside the function, runs nothing
		for _, cut := range []string{strings.TrimSuffix(string(script), "main \"$@\"\n"), string(script[:len(script)/2])} {
			home := t.TempDir()
			cmd := exec.CommandContext(t.Context(), "sh", "-s", "--", "flinv3:127.0.0.1:1:"+strings.Repeat("a", 64)+":"+strings.Repeat("b", 64)+":"+strings.Repeat("c", 64)+":1:AAAAAAAAAAAAAAAAAAAAAA") // #nosec G204 -- the test runs the installer under sh
			cmd.Stdin = strings.NewReader(cut)
			cmd.Env = []string{"HOME=" + home, "PATH=" + os.Getenv("PATH"), "TMPDIR=" + home}
			out, _ := cmd.CombinedOutput()
			if entries, _ := os.ReadDir(home); len(entries) != 0 || strings.Contains(string(out), "frostline install:") {
				t.Fatalf("a truncated installer did something: %v %s", entries, out)
			}
		}
	})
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
		if !strings.HasPrefix(string(args), "login\nflinv3:127.0.0.1:") || !strings.HasSuffix(string(args), ":"+testCode+"\n--set-origin\n") || strings.Contains(out, "flt_") {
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
		// the digests the box serves are not the set the invite was made for (a kit switch, or a serve that says other things)
		kit, digest := kitWith(t, front, front, script)
		u := newUpdater(t, kit, digest)
		inv := u.r.invite()
		inv.PinSet = strings.Repeat("9", 64)
		home := t.TempDir()
		cmd := exec.CommandContext(t.Context(), "sh", "-s", "--", inv.String()) // #nosec G204 -- the test runs the installer under sh
		cmd.Stdin = bytes.NewReader(script)
		cmd.Env = []string{"HOME=" + home, "PATH=" + os.Getenv("PATH"), "TMPDIR=" + home}
		out, rerr := cmd.CombinedOutput()
		if rerr == nil || !strings.Contains(string(out), "not the set your invite was made for") {
			t.Fatalf("a wrong pin set installed: %v\n%s", rerr, out)
		}
		if entries, _ := os.ReadDir(home); len(entries) != 0 {
			t.Fatalf("something was written: %v", entries)
		}
	})
	t.Run("damaged", func(t *testing.T) {
		for _, bad := range []string{"flinv3:host:70:abc:code", "flinv1:h:70:" + strings.Repeat("a", 64) + ":AAAAAAAAAAAAAAAAAAAAAA", "flinv3:ho st:70:" + strings.Repeat("a", 64) + ":" + strings.Repeat("c", 64) + ":" + strings.Repeat("d", 64) + ":1:AAAAAAAAAAAAAAAAAAAAAA", "https://x", "flinv3:h:" + strconv.Itoa(99999) + ":" + strings.Repeat("a", 64) + ":" + strings.Repeat("c", 64) + ":" + strings.Repeat("d", 64) + ":1:AAAAAAAAAAAAAAAAAAAAAA", "flinv3:h:70:" + strings.Repeat("a", 64) + ":" + strings.Repeat("c", 64) + ":" + strings.Repeat("d", 64) + ":x:AAAAAAAAAAAAAAAAAAAAAA", "flinv2:h:70:" + strings.Repeat("a", 64) + ":" + strings.Repeat("c", 64) + ":" + strings.Repeat("d", 64) + ":AAAAAAAAAAAAAAAAAAAAAA", "flinv3:h:70:" + strings.Repeat("a", 64) + ":" + strings.Repeat("c", 64) + ":AAAAAAAAAAAAAAAAAAAAAA"} {
			cmd := exec.CommandContext(t.Context(), "sh", "-s", "--", bad) // #nosec G204 -- the test runs the installer under sh
			cmd.Stdin = bytes.NewReader(script)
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
	if err := os.WriteFile(filepath.Join(bin, "frostline"), []byte(older), 0o755); err != nil { //nolint:gosec // a test laptop
		t.Fatal(err)
	}
	_, out, err := installIn(t, home, "sh", script, &inv, "Linux", "aarch64")
	if err != nil || !strings.Contains(out, "replacing the older ssh frostline client at "+bin+"/frostline") {
		t.Fatalf("%v\n%s", err, out)
	}
	if got, rerr := os.ReadFile(filepath.Join(bin, "frostline")); rerr != nil || !bytes.Equal(got, front) { //nolint:gosec // a test home
		t.Fatalf("the older client is still there: %q (%v)", got, rerr)
	}
}
