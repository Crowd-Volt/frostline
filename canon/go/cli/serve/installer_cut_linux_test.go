package serve

import (
	"context"
	"io"
	"net"
	"net/netip"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"slices"
	"strings"
	"sync"
	"testing"

	"frostline/cli/remote"
)

// installShells are the shells a person's `| sh` can be, and the ones they paste into.
var installShells = []struct {
	name string
	args []string
}{{"sh", []string{"-x"}}, {"dash", []string{"-x"}}, {"bash", []string{"--norc", "--noprofile", "-x"}}, {"zsh", []string{"-f", "-x"}}}

// inviteFor is an invite in the shape a box writes into the installer, for a box at address.
func inviteFor(address netip.AddrPort) remote.Invite {
	return remote.Invite{Host: address.Addr().String(), Port: int(address.Port()), Code: testCode, Seq: 1,
		Core: strings.Repeat("b", 64), PinSet: strings.Repeat("c", 64)}
}

// installTail is what the install line's curl writes after the script, byte for byte: the printed line run without its
// shell, against a port nothing listens on, so curl writes only its -w text.
func installTail(t *testing.T) string {
	t.Helper()
	curl, err := exec.LookPath("curl")
	if err != nil {
		t.Skip("curl is not installed")
	}
	var lc net.ListenConfig
	ln, err := lc.Listen(t.Context(), "tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	address := netip.MustParseAddrPort(ln.Addr().String())
	_ = ln.Close()
	line, piped := strings.CutSuffix(inviteFor(address).InstallLine(), " | sh")
	if !piped {
		t.Fatalf("the install line does not pipe into sh: %s", line)
	}
	// What -w writes is fixed text: a %{variable} or a %header{} there would let the server's answer into the shell.
	_, format, found := strings.Cut(line, " -w '")
	format, closed := strings.CutSuffix(format, "'")
	if !found || !closed || strings.ContainsAny(format, "%'") || strings.HasPrefix(format, "@") {
		t.Fatalf("the -w text is not fixed text: %q", line)
	}
	cmd := exec.CommandContext(t.Context(), "sh", "-c", line) // #nosec G204 -- the test runs the install line's curl
	cmd.Env = []string{"PATH=" + filepath.Dir(curl), "HOME=" + t.TempDir()}
	tail, err := cmd.Output()
	if err == nil || len(tail) == 0 {
		t.Fatalf("curl against a closed port: %v, %q", err, tail)
	}
	return string(tail)
}

// traced is each command the shell ran, as -x reports it: builtins and assignments too. Not the lines of /etc/zsh/zshenv,
// which a zsh reads whatever it is told.
func traced(stderr string) []string {
	var commands []string
	for line := range strings.Lines(stderr) {
		if strings.HasPrefix(line, "+") && !strings.HasPrefix(line, "+/etc/") {
			_, command, _ := strings.Cut(strings.TrimSuffix(line, "\n"), " ")
			commands = append(commands, command)
		}
	}
	return commands
}

// runInstaller feeds script to shell on stdin, as the install line does, with home as HOME and path as PATH.
func runInstaller(ctx context.Context, shell string, args []string, script, home, path string) (commands []string, output string, err error) {
	cmd := exec.CommandContext(ctx, shell, args...) // #nosec G204 -- the test runs the installer under each shell
	cmd.Env = []string{"HOME=" + home, "PATH=" + path, "TMPDIR=" + home}
	cmd.Stdin = strings.NewReader(script)
	var stderr strings.Builder
	cmd.Stdout, cmd.Stderr = io.Discard, &stderr
	err = cmd.Run()
	return traced(stderr.String()), stderr.String(), err
}

func servedInstaller(t *testing.T) string {
	t.Helper()
	return withInvite(t, installerScript(t), inviteFor(netip.MustParseAddrPort("127.0.0.1:1")).String())
}

// Every byte prefix of the installer a box serves, followed by what the line's curl appends, runs nothing of the script:
// the only commands a shell ever runs from a cut download are the appended ones, and it exits nonzero. PATH is empty, so
// a cut word that a shell took for a command would show in the trace and could run nothing.
func TestInstallCutAnywhereRunsNothing(t *testing.T) {
	tail := installTail(t)
	script := servedInstaller(t)
	appended := []string{"echo " + lineSaid, "exit 1"}
	for _, shell := range installShells {
		t.Run(shell.name, func(t *testing.T) {
			at, err := exec.LookPath(shell.name)
			if err != nil {
				t.Skipf("%s is not installed", shell.name)
			}
			t.Parallel()
			home, empty := t.TempDir(), t.TempDir()
			// the last byte is the closing line's newline: without it the script is whole
			cuts := make(chan int)
			var (
				workers sync.WaitGroup
				once    sync.Once
				bad     string
			)
			for range min(runtime.GOMAXPROCS(0), 4) {
				workers.Go(func() {
					for cut := range cuts {
						commands, output, rerr := runInstaller(t.Context(), at, shell.args, script[:cut]+tail, home, empty)
						if rerr == nil || (len(commands) != 0 && !slices.Equal(commands, appended)) {
							once.Do(func() { bad = "cut after " + script[max(0, cut-60):cut] + "\n" + output })
						}
					}
				})
			}
			for cut := range len(script) - 1 {
				cuts <- cut
			}
			close(cuts)
			workers.Wait()
			if bad != "" {
				t.Fatalf("a cut installer ran something of its own, or succeeded: %s", bad)
			}
			if entries, _ := os.ReadDir(home); len(entries) != 0 {
				t.Fatalf("a cut installer wrote: %v", entries)
			}
			// curl got nothing at all
			commands, output, rerr := runInstaller(t.Context(), at, shell.args, tail, home, empty)
			if rerr == nil || !slices.Equal(commands, appended) || !strings.Contains(output, lineSaid) {
				t.Fatalf("an empty download: %v %q\n%s", rerr, commands, output)
			}
		})
	}
}

// A whole installer never reads or runs what follows it: not when main fails, not when it is interrupted, and not through
// a command of main's that reads stdin. The text after it here would leave a file, and a `)` would be a syntax error.
func TestInstallWholeNeverReadsOn(t *testing.T) {
	script := servedInstaller(t)
	for name, curl := range map[string]string{
		"refused":                `exit 22`,
		"reads stdin":            `cat >"$HOME/read"; exit 22`,
		"interrupted":            `kill -INT "$PPID"; exit 130`,
		"terminated":             `kill -TERM "$PPID"; exit 143`,
		"interrupted, continues": `kill -TERM "$PPID"; exit 0`,
		"hung up, continues":     `kill -HUP "$PPID"; exit 0`,
	} {
		for _, shell := range installShells {
			t.Run(name+" under "+shell.name, func(t *testing.T) {
				at, err := exec.LookPath(shell.name)
				if err != nil {
					t.Skipf("%s is not installed", shell.name)
				}
				home, shim := t.TempDir(), t.TempDir()
				if err = writeExec(filepath.Join(shim, "curl"), []byte("#!/bin/sh\n"+curl+"\n"), 0o755); err != nil {
					t.Fatal(err)
				}
				_, output, rerr := runInstaller(t.Context(), at, shell.args, script+"\nprintf x >\"$HOME/ran-on\"\n)\n", home, shim+":"+os.Getenv("PATH"))
				if rerr == nil || strings.Contains(output, "`)'") || strings.Contains(output, `")" unexpected`) {
					t.Fatalf("%v\n%s", rerr, output)
				}
				if read, _ := os.ReadFile(filepath.Join(home, "read")); len(read) != 0 { //nolint:gosec // G304: a test home
					t.Fatalf("a command of the installer read the script's pipe: %q", read)
				}
				if _, serr := os.Stat(filepath.Join(home, "ran-on")); serr == nil {
					t.Fatalf("the text after the installer ran:\n%s", output)
				}
			})
		}
	}
}
