package main

import (
	"bytes"
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"testing"

	"frostline/api/wire"
	"frostline/cli/local"
	"frostline/schema"
	"frostline/session"
)

// shellCore stands in for the core: it says MINE to the question whose shell the caller is, and keeps every other call.
type shellCore struct {
	socket string
	mine   string
	says   string // what it prints for every other call
	calls  []wire.Call
	asked  int
	mu     sync.Mutex
}

func newShellCore(t *testing.T, mine string) *shellCore {
	t.Helper()
	dir, err := os.MkdirTemp("/tmp", "fls") //nolint:usetesting // a short Unix socket path
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.RemoveAll(dir) })
	core := &shellCore{socket: filepath.Join(dir, "core.sock"), mine: mine}
	ctx, cancel := context.WithCancel(context.Background())
	listener, err := listenTestSocket(ctx, core.socket)
	if err != nil {
		cancel()
		t.Fatal(err)
	}
	t.Cleanup(func() { cancel(); _ = listener.Close() })
	go func() {
		for ctx.Err() == nil {
			_ = serveTestCall(listener, func(conn *wire.Conn, call *wire.Call) error {
				core.mu.Lock()
				defer core.mu.Unlock()
				if call.Verb == "_session" {
					core.asked++
					return conn.Send(wire.Exit{Code: 0, Result: json.RawMessage(core.mine)})
				}
				core.calls = append(core.calls, *call)
				if core.says != "" {
					if err := conn.Send(wire.Out{B64: []byte(core.says)}); err != nil {
						return err
					}
				}
				return conn.Send(wire.Exit{Code: 0})
			})
		}
	}()
	return core
}

// print sets what it prints for every other call; it serves already.
func (c *shellCore) print(says string) {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.says = says
}

func (c *shellCore) take() (calls []wire.Call, asked int) {
	c.mu.Lock()
	defer c.mu.Unlock()
	calls, asked, c.calls, c.asked = c.calls, c.asked, nil, 0
	return calls, asked
}

// shellFront is the front as an agent's shell types it, on a machine where an agent session is connected (or none).
func shellFront(t *testing.T, core *shellCore, connected bool, environ map[string]string) *frontend {
	t.Helper()
	state := t.TempDir()
	env := map[string]string{"FROSTLINE_STATE": state, "HOME": state}
	for key, value := range environ {
		env[key] = value
	}
	getenv := func(key string) string { return env[key] }
	if connected {
		store, err := session.Open(getenv)
		if err != nil {
			t.Fatal(err)
		}
		if _, err := store.Start("shell", session.StartOptions{Kind: session.KindMCP, PID: os.Getpid()}); err != nil {
			t.Fatal(err)
		}
	}
	return &frontend{stdin: strings.NewReader(""), stdout: new(bytes.Buffer), stderr: new(bytes.Buffer), getenv: getenv,
		lookupEnv: func(key string) (string, bool) { value, set := env[key]; return value, set },
		uid:       os.Getuid, client: local.Client{Socket: core.socket}, legacy: func(string, []string) int { return 97 }}
}

// The agent that typed a command gets its good answer in short; a script of the agent, a person, and whoever asks for every field gets
// every field, the result first.
func TestWhoGetsTheShortAnswer(t *testing.T) {
	const whole = `{"boot":{"t0":1},"device":"a-shell","ok":true,"run":"/r","state":"ready","up_s":5.6}`
	const ordered = `{"ok":true,"state":"ready","device":"a-shell","boot":{"t0":1},"run":"/r","up_s":5.6}` + "\n"
	const short = `{"ok":true,"state":"ready","device":"a-shell","up_s":5.6,"next":"frostline --device a-shell look",` +
		`"end":"frostline --device a-shell down","full":"frostline --device a-shell status --verbose"}` + "\n"
	const typed = `{"session":"shell","device":"a-shell","means":"a-shell","idle":false,"typed":true}`
	for name, c := range map[string]struct {
		env        map[string]string
		mine, want string
		argv       []string
	}{
		"the agent":                      {mine: typed, argv: []string{"up", "ParityLab"}, want: short},
		"the agent, with a device":       {mine: typed, argv: []string{"up", "ParityLab", "--device", "a-shell"}, want: short},
		"the agent, --json":              {mine: typed, argv: []string{"up", "ParityLab", "--json"}, want: ordered},
		"the agent, --verbose":           {mine: typed, argv: []string{"--verbose", "up", "ParityLab"}, want: ordered},
		"the agent, -v":                  {mine: typed, argv: []string{"up", "ParityLab", "-v"}, want: ordered},
		"the agent, FROSTLINE_OUTPUT":    {mine: typed, argv: []string{"up", "ParityLab"}, env: map[string]string{"FROSTLINE_OUTPUT": "json"}, want: ordered},
		"a script of the agent":          {mine: strings.Replace(typed, `"typed":true`, `"typed":false`, 1), argv: []string{"up", "ParityLab"}, want: ordered},
		"a core that does not say so":    {mine: strings.Replace(typed, `,"typed":true`, "", 1), argv: []string{"up", "ParityLab"}, want: ordered},
		"a person":                       {mine: `{}`, argv: []string{"up", "ParityLab"}, want: ordered},
		"another command, left as it is": {mine: typed, argv: []string{"look"}, want: whole + "\n"},
	} {
		t.Run(name, func(t *testing.T) {
			core := newShellCore(t, c.mine)
			core.print(whole + "\n")
			app := shellFront(t, core, true, c.env)
			out, _ := app.stdout.(*bytes.Buffer)
			if code := app.run(t.Context(), c.argv); code != 0 || out.String() != c.want {
				t.Errorf("exit %d\ngot  %swant %s%v", code, out, c.want, app.stderr)
			}
		})
	}
}

// A command that a chosen context sends to another machine has nothing of this machine's agent session.
func TestACommandThroughAContextAsksNoShellSession(t *testing.T) {
	core := newShellCore(t, `{"session":"shell","device":"a-shell","means":"a-shell","idle":false}`)
	app := shellFront(t, core, true, map[string]string{"FROSTLINE_CONTEXT": "box"})
	_ = app.run(t.Context(), []string{"look"}) // the context is none that is saved: the command itself fails
	if _, asked := core.take(); asked != 0 {
		t.Error("the question was asked")
	}
}

// A command of an agent's own shell that names no device goes to the device the core says it means, and carries the agent's session;
// one that names a device goes there, with the session; and nothing of it for a person.
func TestACommandOfAnAgentsShellGoesToItsSessionsDevice(t *testing.T) {
	const up = `{"session":"shell","device":"a-shell","means":"a-shell","idle":false}`
	const persons = `{"session":"shell","device":"a-shell","means":"","idle":false}`
	const idle = `{"session":"shell","device":"a-shell","means":"","idle":true}`
	for name, c := range map[string]struct {
		env          map[string]string
		mine         string
		device, says string
		argv         []string
		nobody       bool
	}{
		"look":                              {mine: up, argv: []string{"look"}, device: "a-shell", says: "shell"},
		"look while a person's is up":       {mine: persons, argv: []string{"look"}, says: "shell"},
		"up":                                {mine: up, argv: []string{"up", "ParityLab"}, device: "a-shell", says: "shell"},
		"up beside a person's":              {mine: persons, argv: []string{"up", "ParityLab"}, device: "a-shell", says: "shell"},
		"a flow with nothing up":            {mine: idle, argv: []string{"test", "flow", "x.yaml"}, device: "a-shell", says: "shell"},
		"a name":                            {mine: up, argv: []string{"--device", "ada", "look"}, device: "ada", says: "shell"},
		"a name behind the command":         {mine: up, argv: []string{"look", "--device", "ada"}, device: "ada", says: "shell"},
		"a name in the environment":         {mine: up, argv: []string{"look"}, env: map[string]string{"FROSTLINE_DEVICE": "ada"}, device: "ada", says: "shell"},
		"the one without a name, asked for": {mine: up, argv: []string{"--device", "solo", "look"}, device: "solo", says: "shell"},
		"the app library":                   {mine: up, argv: []string{"app", "list"}, says: "shell"},
		"a list":                            {mine: up, argv: []string{"device", "list"}, says: "shell"},
		"a session in the environment":      {mine: up, argv: []string{"look"}, env: map[string]string{session.Env: "named"}, device: "a-named", says: "named"},
		"a person":                          {mine: `{}`, argv: []string{"look"}},
		"a person, no agent on the machine": {mine: up, nobody: true, argv: []string{"look"}},
		"a script's own call":               {mine: up, argv: []string{"look"}, env: map[string]string{"FROSTLINE_RUN_ID": "r"}},
	} {
		t.Run(name, func(t *testing.T) {
			core := newShellCore(t, c.mine)
			app := shellFront(t, core, !c.nobody, c.env)
			if slices.Contains(c.argv, "x.yaml") {
				t.Chdir(t.TempDir())
				if err := os.WriteFile("x.yaml", []byte("appId: a\n---\n- back\n"), 0o600); err != nil {
					t.Fatal(err)
				}
			}
			code := app.run(t.Context(), c.argv)
			calls, asked := core.take()
			if code != 0 || len(calls) != 1 {
				t.Fatalf("exit %d, %d calls, %v %v", code, len(calls), app.stdout, app.stderr)
			}
			if got := calls[0]; string(got.Device) != c.device || got.Session != c.says {
				t.Errorf("went to device %q as session %q, want %q and %q", got.Device, got.Session, c.device, c.says)
			}
			if calls[0].RunOwnerOnly && c.env["FROSTLINE_RUN_ID"] == "" {
				t.Error("a plain command of the shell was sent as a script's")
			}
			if (c.nobody || c.env[session.Env] != "") && asked != 0 {
				t.Error("the core was asked, though no agent runs or the environment names the session")
			}
		})
	}
}

// FOUND 4: --device NAME is the same before a command and behind it, for every command the core serves and for `rn`.
func TestDeviceNameBeforeAndBehindEveryCommand(t *testing.T) {
	catalog, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	core := newShellCore(t, `{}`)
	seen := 0
	for path := range catalog.Verbs {
		if strings.HasPrefix(path, "_") || !catalog.Callable(path) {
			continue
		}
		words := strings.Fields(path)
		sent := func(argv []string) (string, []wire.Call) {
			app := shellFront(t, core, false, nil)
			_ = app.run(t.Context(), argv)
			calls, _ := core.take()
			out, _ := app.stderr.(*bytes.Buffer)
			return out.String(), calls
		}
		said, before := sent(append([]string{"--device", "ada"}, words...))
		saidBehind, behind := sent(append(slices.Clone(words), "--device", "ada"))
		if said != saidBehind || len(before) != len(behind) {
			t.Errorf("%s: %q before the command, %q behind it", path, said, saidBehind)
			continue
		}
		for i := range before {
			if before[i].Device != "ada" || behind[i].Device != "ada" {
				t.Errorf("%s: device %q before the command, %q behind it", path, before[i].Device, behind[i].Device)
			}
			seen++
		}
	}
	if seen < 15 {
		t.Errorf("only %d commands reached the core without arguments", seen)
	}
}

// Whose shell typed `rn up` goes with the process that waits for the label: the wait of an agent ends early, a person's does not (cli/rn).
func TestRnUpSaysThatAnAgentsShellTypedIt(t *testing.T) {
	const agents = `{"session":"shell","device":"a-shell","means":"a-shell","idle":false,"typed":false}`
	for name, c := range map[string]struct {
		mine      string
		connected bool
		agent     bool
	}{
		"an agent's shell, or a script in it":   {mine: agents, connected: true, agent: true},
		"a person's shell beside an agent":      {mine: `{}`, connected: true},
		"a machine where no agent is connected": {mine: agents},
	} {
		t.Run(name, func(t *testing.T) {
			dir := t.TempDir()
			t.Chdir(dir)
			app := shellFront(t, newShellCore(t, c.mine), c.connected, map[string]string{"HOME": dir})
			app.boxFront = fakeFront(t, "echo \"$*\" >> "+dir+"/calls\necho '{\"ok\":true}'\n")
			app.home = func() (string, error) { return dir, nil }
			_ = app.run(t.Context(), []string{"rn", "up", "MyApp", "--port", "9", "--wait-for", "Home"})
			calls, _ := os.ReadFile(dir + "/calls") //nolint:gosec // the test's own folder
			keeper := ""
			for line := range strings.Lines(string(calls)) {
				if strings.Contains(line, " --keeper") {
					keeper = line
				}
			}
			if keeper == "" || strings.Contains(keeper, " --agent-shell") != c.agent {
				t.Errorf("the keeper is %q of %q: %s%s", keeper, calls, app.stdout, app.stderr)
			}
		})
	}
}

func TestDeviceNameBeforeAndBehindRN(t *testing.T) {
	dir := t.TempDir()
	t.Chdir(dir)
	front := filepath.Join(dir, "front")
	if err := os.WriteFile(front, []byte("#!/bin/sh\necho \"$FROSTLINE_DEVICE $*\" >> "+dir+"/calls\necho '{\"ok\":true}'\n"), 0o700); err != nil { //nolint:gosec // the test's own program
		t.Fatal(err)
	}
	for _, argv := range [][]string{
		{"--device", "ada", "rn", "down"}, {"rn", "down", "--device", "ada"}, {"rn", "--device=ada", "down"},
	} {
		app := shellFront(t, newShellCore(t, `{}`), false, map[string]string{"HOME": dir})
		app.boxFront = front
		app.home = func() (string, error) { return dir, nil }
		_ = os.Remove(dir + "/calls")
		_ = app.run(t.Context(), argv)
		calls, err := os.ReadFile(dir + "/calls") //nolint:gosec // the test's own folder
		out, _ := app.stdout.(*bytes.Buffer)
		said, _ := app.stderr.(*bytes.Buffer)
		if strings.Contains(out.String()+said.String(), "nknown option --device") {
			t.Errorf("%v: %s%s", argv, out, said)
		}
		if err != nil || !strings.HasPrefix(string(calls), "ada ") {
			t.Errorf("%v: called the front with %q (%v): %s%s", argv, calls, err, out, said)
		}
	}
}
