package coderun

import (
	"bytes"
	"context"
	"errors"
	"io"
	"os/exec"
	"strings"

	"frostline/api/mcp"
	"frostline/cli/local"
	"frostline/cli/selfcall"
)

// Front runs the front in this process for one inner call of a run (codemode/run.Front).
type Front = func(ctx context.Context, argv, environ []string, stdin []byte, stdout io.Writer) int

// Call is one `frostline run`: its words after `run`, the device the front resolved, and where it reads and prints.
type Call struct {
	Stdin  io.Reader
	Stdout io.Writer
	Stderr io.Writer
	Device *string
	Words  []string
	JSON   bool
}

// Other says whether the words after `run` name one of its other verbs (`run show`, `run list`), not a script to run.
func Other(words []string) bool { return len(words) > 0 && (words[0] == "show" || words[0] == "list") }

// Invoker is `frostline mcp`'s execute: a `run` in this process, on the session's warm worker and type check cache (it starts no
// front and no Python for the run, nor for its inner calls). Any other command goes to Else.
type Invoker struct {
	Runner *Runner
	Else   mcp.Invoker
}

// Invoke implements mcp.Invoker.
func (i Invoker) Invoke(ctx context.Context, argv []string, stdin []byte) ([]byte, int, error) {
	device, words, isRun := runWords(argv)
	if !isRun {
		return i.Else.Invoke(ctx, argv, stdin) //nolint:wrapcheck // the other invoker's own error
	}
	var stdout bytes.Buffer
	code := i.Runner.Run(ctx, &Call{Stdin: bytes.NewReader(stdin), Stdout: &stdout, Stderr: io.Discard, Device: device, Words: words, JSON: true})
	return stdout.Bytes(), code, nil
}

// runWords reads the words execute sends (`--json [--device D] run ...`): the device and the words after run.
func runWords(argv []string) (*string, []string, bool) {
	if len(argv) < 2 || argv[0] != "--json" {
		return nil, nil, false
	}
	rest := argv[1:]
	var device *string
	if len(rest) >= 2 && rest[0] == "--device" {
		device = &rest[1]
		rest = rest[2:]
	}
	if len(rest) == 0 || rest[0] != "run" {
		return nil, nil, false
	}
	return device, rest[1:], true
}

// Legacy is the front's route to its kit client for one inner call: the client in the account's namespace with the call's
// environment, run as a child (this process is the run's, so nothing is exec'd).
func Legacy(ctx context.Context, environ []string, stdin []byte, stdout io.Writer) func(kit string, argv []string) int {
	return func(kit string, argv []string) int {
		path, args, env := local.InNamespace(kit, argv, environ) //nolint:contextcheck // bounds its own namespace ask
		return spawn(ctx, path, args, env, stdin, stdout)
	}
}

// spawn runs a child for one inner call that the front hands to its kit client, its stdout into stdout, bounded by ctx: its own
// process group, killed when ctx ends, and its pipes given up on a second later (code_mode_command's run_capped).
func spawn(ctx context.Context, path string, args, env []string, stdin []byte, stdout io.Writer) int {
	command := exec.CommandContext(ctx, path, args...) // #nosec G204 -- the kit's launcher with the front's own checked words
	command.Env = env
	command.Stdout = stdout
	if stdin != nil {
		command.Stdin = bytes.NewReader(stdin)
	}
	selfcall.Bound(command)
	err := command.Run()
	var exit *exec.ExitError
	switch {
	case errors.As(err, &exit):
		return exit.ExitCode()
	case err != nil:
		return 1
	}
	return 0
}

// NoExec is the front's exec for an inner call of a run: this process is the run's (and `frostline mcp`'s), so nothing replaces
// it; the call fails instead.
func NoExec(string, []string, []string) int { return 126 }

// LookupIn is a lookup over an environment list: of two entries of one name, the first (what getenv reads).
func LookupIn(environ []string) func(string) (string, bool) {
	return func(key string) (string, bool) {
		for _, entry := range environ {
			if name, value, _ := strings.Cut(entry, "="); name == key {
				return value, true
			}
		}
		return "", false
	}
}
