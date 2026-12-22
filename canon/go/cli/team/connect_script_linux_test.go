package team

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"

	"frostline/cli/serve"
)

// fakeClient is the "client build" the test kit ships: it records how the installer ran it.
const fakeClient = `#!/bin/sh
case "$1" in
context) exit 0 ;;
connect) printf '%s|%s|%s\n' "$FROSTLINE_CONNECT_INSTALLER" "$FROSTLINE_SHOWN_AS" "$*" >"$HOME/connected"; exit 0 ;;
esac
exit 3
`

// scriptKit is a kit with the fake client for every system the installer knows, its pins and the team installer.
func scriptKit(t *testing.T) string {
	t.Helper()
	kit := t.TempDir()
	dir := filepath.Join(kit, "libexec", "frostline-client")
	if err := os.MkdirAll(dir, 0o750); err != nil {
		t.Fatal(err)
	}
	sum := sha256.Sum256([]byte(fakeClient))
	files := map[string]string{"install.sh": "inv='" + serve.InviteMarker + "'\n"}
	for _, target := range installerTargets {
		files["frostline-"+target] = fakeClient
		files[target+".sha256"] = hex.EncodeToString(sum[:]) + "\n"
	}
	for name, body := range files {
		if err := os.WriteFile(filepath.Join(dir, name), []byte(body), 0o755); err != nil { //nolint:gosec // G306: a kit's programs
			t.Fatal(err)
		}
	}
	return kit
}

// laptop is a HOME and a PATH whose ssh prints what a chatty box shell prints, then the client the box serves: it logs its
// arguments, so the test sees exactly what reached ssh.
func laptop(t *testing.T, kit string) (home string, env []string) {
	t.Helper()
	home = t.TempDir()
	bin := t.TempDir()
	ssh := "#!/bin/sh\nprintf '%s\\n' \"$*\" >>\"$HOME/ssh-args\"\necho 'Welcome to the box!'\ncat '" + filepath.Join(kit, "libexec", "frostline-client") + "/frostline-'\"$(eval echo \\${$#})\"\n"
	if err := os.WriteFile(filepath.Join(bin, "ssh"), []byte(ssh), 0o755); err != nil { //nolint:gosec // G306: a stand-in program
		t.Fatal(err)
	}
	return home, []string{"HOME=" + home, "PATH=" + bin + ":/usr/bin:/bin", "SHELL=/bin/bash", "TMPDIR=" + t.TempDir()}
}

func script(t *testing.T, kit string, args ...string) (string, int, string) {
	t.Helper()
	env, _, out, errs := newEnv(t, 1000)
	env.Kit = kit
	code := ConnectScript(env, args)
	return out.String(), code, errs.String()
}

func runScript(t *testing.T, env []string, text string) (string, error) {
	t.Helper()
	cmd := exec.CommandContext(context.Background(), "sh")
	cmd.Stdin, cmd.Env = strings.NewReader(text), env
	var out bytes.Buffer
	cmd.Stdout, cmd.Stderr = &out, &out
	err := cmd.Run()
	return out.String(), err
}

// The installer a box prints installs its client and runs `connect` with the same words. A shell on the box that prints as it
// starts puts lines before the script and before the binary: sh runs those (not found) and the binary is taken from the end.
func TestConnectScriptInstallsAndConnects(t *testing.T) {
	kit := scriptKit(t)
	text, code, errs := script(t, kit, "-p", "2222", "-J", "me@jump", "--name", "lab", "you@box")
	if code != 0 {
		t.Fatalf("code %d: %s", code, errs)
	}
	if strings.Contains(text, serve.InviteMarker) || strings.Contains(text, "@BUILDS@") || strings.Contains(text, "@DEST@") {
		t.Fatalf("unfilled script:\n%s", text)
	}
	home, env := laptop(t, kit)
	said, err := runScript(t, env, "Welcome to the box!\n"+text)
	if err != nil {
		t.Fatalf("%v: %s", err, said)
	}
	installed, err := os.ReadFile(filepath.Join(home, ".local", "bin", "frostline")) //nolint:gosec // G304: the test's own file
	if err != nil || string(installed) != fakeClient {
		t.Fatalf("installed %q %v", installed, err)
	}
	ran, _ := os.ReadFile(filepath.Join(home, "connected")) //nolint:gosec // G304: the test's own file
	want := "1|" + filepath.Join(home, ".local", "bin", "frostline") + "|connect -p 2222 -J me@jump you@box --name lab\n"
	if string(ran) != want {
		t.Fatalf("ran %q, want %q", ran, want)
	}
	args, _ := os.ReadFile(filepath.Join(home, "ssh-args")) //nolint:gosec // G304: the test's own file
	if !strings.Contains(string(args), "-p 2222 -J me@jump -- you@box frostline _connect client ") {
		t.Fatalf("ssh ran with %q", args)
	}
	// ~/.local/bin is not on PATH here: the exact line to add, and no shell file written
	if !strings.Contains(said, `add this line to `+home+`/.bashrc: export PATH="`+home+`/.local/bin:$PATH"`) {
		t.Fatalf("no PATH line in %s", said)
	}
	if _, err = os.Stat(filepath.Join(home, ".bashrc")); err == nil {
		t.Fatal("the installer wrote a shell file")
	}
}

// A download cut short anywhere runs nothing of it: no client, no connect.
func TestConnectScriptCutShortRunsNothing(t *testing.T) {
	kit := scriptKit(t)
	text, _, _ := script(t, kit, "you@box")
	for _, cut := range []int{len(text) / 4, len(text) / 2, len(text) - len("main </dev/null\nexit\n}\n")} {
		home, env := laptop(t, kit)
		if _, err := runScript(t, env, text[:cut]); err == nil {
			t.Errorf("cut at %d: exit 0", cut)
		}
		if _, err := os.Stat(filepath.Join(home, ".local")); err == nil {
			t.Errorf("cut at %d: installed", cut)
		}
		if _, err := os.Stat(filepath.Join(home, "ssh-args")); err == nil {
			t.Errorf("cut at %d: ran ssh", cut)
		}
	}
}

// Whatever the person typed after connect, the installer is written only from plain words, each in single quotes.
func TestConnectScriptRefusesHostileWords(t *testing.T) {
	kit := scriptKit(t)
	for _, args := range [][]string{{"you@box;id"}, {"$(id)@box"}, {"you@box", "`id`"}, {"-o", "ProxyCommand=id", "box"}, {"-J", "j;id", "box"},
		{"-i", "k'ey", "box"}, {"--name", "a;b", "box"}, {"--default-device", "$(x)", "box"}, {"-p", "1;id", "box"}, {}, {"box\nid"}} {
		text, code, _ := script(t, kit, args...)
		if code == 0 || text != "" {
			t.Errorf("%q: code %d wrote %q", args, code, text)
		}
	}
	text, code, errs := script(t, kit, "-i", "~/.ssh/id_ed25519", "you@192.0.2.4")
	if code != 0 || !strings.Contains(text, "-i' '~/.ssh/id_ed25519") && !strings.Contains(text, "'-i' '~/.ssh/id_ed25519' -- 'you@192.0.2.4'") {
		t.Fatalf("code %d %s\n%s", code, errs, text)
	}
	kitless := t.TempDir()
	if _, code, errs = script(t, kitless, "box"); code == 0 || !strings.Contains(errs, "client build") {
		t.Fatalf("a kit with no client builds: code %d %s", code, errs)
	}
}

// `connect client TARGET` answers the kit's own build, byte for byte, and nothing for a system the kit has none for.
func TestConnectClientWritesTheKitsBuild(t *testing.T) {
	env, _, out, errs := newEnv(t, 1000)
	env.Kit = scriptKit(t)
	if code := connectClient(env, "linux-arm64"); code != 0 || out.String() != fakeClient {
		t.Fatalf("exit %d, %d bytes written, want the %d of the build; %s", code, out.Len(), len(fakeClient), errs)
	}
	out.Reset()
	if code := connectClient(env, "plan9-mips"); code != 2 || out.Len() != 0 {
		t.Fatalf("a system with no build: exit %d, wrote %q", code, out)
	}
	env.Kit = t.TempDir()
	if code := connectClient(env, "linux-arm64"); code != 1 || out.Len() != 0 {
		t.Fatalf("a kit with no builds: exit %d, wrote %q", code, out)
	}
}
