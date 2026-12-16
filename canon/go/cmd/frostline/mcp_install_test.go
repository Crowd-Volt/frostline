package main

import (
	"encoding/json"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"

	"frostline/cli/frontdocs"
)

// `mcp install` through a context writes the agent configs of the machine that asked and sends the box nothing; the entry
// starts this front with that context and the device the caller named.
func TestMCPInstallThroughAContextWritesOnThisMachine(t *testing.T) {
	r, home := skillRig(t)
	r.app.executable = "/home/u/.local/bin/frostline"
	if code := r.run(t, "--json", "mcp", "install", "--client", "cursor", "--device", "lap1"); code != 0 {
		t.Fatalf("code %d: %s %s", code, r.stdout, r.stderr)
	}
	var reply struct {
		Context, Device string
		Files           []struct{ Client, Path, Change string }
		OK              bool
	}
	want := filepath.Join(home, ".cursor", "mcp.json")
	if err := json.Unmarshal(r.stdout.Bytes(), &reply); err != nil || !reply.OK || reply.Context != "box" || reply.Device != "lap1" ||
		len(reply.Files) != 1 || reply.Files[0].Path != want || reply.Files[0].Change != "added" {
		t.Fatalf("%v %s", err, r.stdout)
	}
	data, err := os.ReadFile(want) //nolint:gosec // a path under the test's own folder
	var config struct {
		Servers map[string]struct {
			Env     map[string]string
			Command string
			Args    []string
		} `json:"mcpServers"`
	}
	if err != nil || json.Unmarshal(data, &config) != nil {
		t.Fatalf("%v %s", err, data)
	}
	entry := config.Servers["frostline"]
	// the rig keeps its contexts outside HOME/.config, so the entry names that folder for the agent
	if entry.Command != r.app.executable || !slices.Equal(entry.Args, []string{"--context", "box", "mcp", "--device", "lap1"}) ||
		!filepath.IsAbs(entry.Env["FROSTLINE_CONFIG"]) {
		t.Fatalf("%+v", entry)
	}
	if r.got.n != 0 || *r.local != 0 {
		t.Fatalf("the box got %d calls and %d local fallbacks ran: nothing is installed anywhere but here", r.got.n, *r.local)
	}
}

// A device from the environment is the shell's, not the agent's: only --device goes into the entry. Help and a refused
// config answer without a call too.
func TestMCPInstallTakesOnlyATypedDeviceAndAnswersHelpHere(t *testing.T) {
	r, home := skillRig(t)
	getenv := r.app.getenv
	r.app.getenv = func(key string) string {
		if key == "FROSTLINE_DEVICE" {
			return "shell-device"
		}
		return getenv(key)
	}
	if code := r.run(t, "mcp", "install", "--client", "codex", "--dry-run", "--diff"); code != 0 || strings.Contains(r.stdout.String(), "shell-device") ||
		!strings.Contains(r.stdout.String(), "mcp_servers.frostline") {
		t.Fatalf("code %d: %s %s", code, r.stdout, r.stderr)
	}
	if _, err := os.Stat(filepath.Join(home, ".codex")); !os.IsNotExist(err) {
		t.Fatalf("a dry run wrote: %v", err)
	}
	r.stdout.Reset()
	if code := r.run(t, "mcp", "install", "--help"); code != 0 || !strings.Contains(r.stdout.String(), "--client claude|codex|cursor") {
		t.Fatalf("help %d: %s", code, r.stdout)
	}
	for _, line := range []string{"help mcp", "help mcp install"} {
		r.stdout.Reset()
		if code := r.run(t, strings.Fields(line)...); code != 0 || r.stdout.String() != frontdocs.MCPPage.Render(0, false) {
			t.Fatalf("%s: code %d: %s", line, code, r.stdout)
		}
	}
	r.stdout.Reset()
	if code := r.run(t, "--json", "mcp", "install", "--client", "emacs"); code != 2 || !strings.Contains(r.stdout.String(), `"ok":false`) {
		t.Fatalf("code %d: %s", code, r.stdout)
	}
	if r.got.n != 0 || *r.local != 0 {
		t.Fatalf("the box got %d calls, %d local fallbacks", r.got.n, *r.local)
	}
}

// `sudo frostline mcp install` with the user's HOME: root writes nothing there and says to run it without sudo.
func TestMCPInstallWithSudoSaysToRunItAsYourself(t *testing.T) {
	r, home := skillRig(t)
	r.app.uid = func() int { return 0 }
	if code := r.run(t, "mcp", "install", "--client", "cursor"); code != 2 || !strings.Contains(r.stderr.String(), "run frostline mcp install as yourself, not with sudo") {
		t.Fatalf("code %d: %s %s", code, r.stdout, r.stderr)
	}
	if left, err := os.ReadDir(home); err != nil || len(left) != 0 || r.got.n != 0 {
		t.Fatalf("written or sent: %v %v %d", left, err, r.got.n)
	}
}

// On the box itself (no saved context), `mcp install` writes this box's own entry: the agents there start `frostline mcp`.
func TestMCPInstallOnTheBoxWritesItsOwnEntry(t *testing.T) {
	r, home := newRig(t, ""), t.TempDir()
	getenv := r.app.getenv
	r.app.getenv = func(key string) string {
		if key == "HOME" {
			return home
		}
		return getenv(key)
	}
	r.app.executable = "/usr/local/bin/frostline"
	if err := os.Mkdir(filepath.Join(home, ".codex"), 0o700); err != nil {
		t.Fatal(err)
	}
	if code := r.run(t, "--json", "mcp", "install"); code != 0 {
		t.Fatalf("code %d: %s %s", code, r.stdout, r.stderr)
	}
	data, err := os.ReadFile(filepath.Join(home, ".codex", "config.toml")) //nolint:gosec // a path under the test's own folder
	if err != nil || !strings.Contains(string(data), `command = "/usr/local/bin/frostline"`) || !strings.Contains(string(data), `args = ["mcp"]`) ||
		strings.Contains(string(data), "--context") || strings.Contains(string(data), "FROSTLINE_CONFIG") {
		t.Fatalf("%v %s", err, data)
	}
	if r.got.n != 0 {
		t.Fatalf("the box got %d calls: install only writes this machine's configs", r.got.n)
	}
}
