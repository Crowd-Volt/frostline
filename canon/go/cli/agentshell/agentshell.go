// Package agentshell is what the front knows of a command that an agent typed into a shell of its own: the agent session it belongs to
// and the device it means. The core says it by the process that asks (session.Store.ShellOf); nothing in the environment does.
package agentshell

import (
	"context"
	"crypto/rand"
	"encoding/json"
	"io"
	"slices"
	"strings"
	"time"

	"frostline/api/wire"
	"frostline/cli/local"
	"frostline/session"
)

// Session is the agent session whose agent's own shell a command runs in. Nil is a person's shell, or one whose agent cannot be told.
type Session struct {
	// ID is the session: the command's calls carry it, as an execute's do.
	ID string `json:"session"`
	// Own is the session's own device, which a command that starts one without a name takes; "" is the one started without --device.
	Own wire.DeviceID `json:"device"`
	// Means is the device a command that names none means now (lifecycleverbs.Session.mine).
	Means wire.DeviceID `json:"means"`
	// Idle says that neither the session's own device nor one a person started without a name is up.
	Idle bool `json:"idle"`
	// Typed says that the agent typed this command itself, not a script of its (session.Store.Typed).
	Typed bool `json:"typed"`
}

// limit bounds the question: a core that does not answer in time leaves the command as it was typed.
const limit = 2 * time.Second

// never are the commands that never ask: `mcp` is the session's other half, and the rest reach no device.
var never = map[string]bool{ //nolint:gochecknoglobals // a fixed table
	"": true, "mcp": true, "version": true, "--version": true, "help": true, "-h": true, "--help": true, "--help-all": true, "context": true,
	"team": true, "token": true, "serve": true, "update": true,
}

// Command is the command that asks.
type Command struct {
	Getenv func(string) string
	// Remote says that a context sends the command to another machine, whose devices are not this machine's. It is asked last.
	Remote func() bool
	Client *local.Client
	Name   string // its first word
	Origin wire.Origin
}

// Of is the session of the command's shell, nil for none. Only a command of this machine's own shell asks, with a session connected: on a
// machine where no agent runs, nothing is asked.
func Of(ctx context.Context, c *Command) *Session {
	if never[c.Name] || strings.HasPrefix(c.Name, "_") || c.Getenv(session.Env) != "" || c.Origin != wire.OriginCLI && c.Origin != wire.OriginExtension {
		return nil
	}
	store, err := session.Open(c.Getenv)
	if err != nil || !store.Served() || c.Remote() {
		return nil
	}
	ctx, cancel := context.WithTimeout(ctx, limit)
	defer cancel()
	call := &wire.Call{V: wire.Version, ID: wire.CallID(rand.Text()), Verb: "_session", Args: json.RawMessage(`{"action":"mine"}`),
		Reply: wire.ReplyTyped, Output: wire.OutputJSON, Cwd: "/", Env: map[string]string{}, FDs: []wire.FDSpec{}}
	exit, err := c.Client.Call(ctx, call, nil, local.Streams{Stdin: strings.NewReader(""), Stdout: io.Discard, Stderr: io.Discard}, nil, nil)
	if err != nil || exit.Error != nil || exit.Code != 0 {
		return nil // an older core, or none: the command says so itself
	}
	var mine Session
	if json.Unmarshal(exit.Result, &mine) != nil || !session.Valid(mine.ID) {
		return nil
	}
	return &mine
}

// Device is the device a command that names none acts on. A listing and the app library reach no device.
func (s *Session) Device(tokens []string) wire.DeviceID {
	word := func(i int) string {
		if i < len(tokens) {
			return tokens[i]
		}
		return ""
	}
	switch {
	case s == nil || word(0) == "app", word(0) == "device" && (word(1) == "list" || word(1) == "types" || word(1) == "claim"):
		return ""
	case word(0) == "up", word(0) == "rn" && word(1) == "up", (word(0) == "test" || word(0) == "run") && s.Idle: // these start one when none is up
		return s.Own
	}
	return s.Means
}

// SessionID is the session a command's calls carry: the one its environment names, else its shell's.
func (s *Session) SessionID(named string) string {
	if named != "" || s == nil {
		return named
	}
	return s.ID
}

// Environ is environ with the shell's session named in it, for a process of this command that makes the calls itself.
func (s *Session) Environ(environ []string) []string {
	if s == nil {
		return environ
	}
	environ = slices.DeleteFunc(environ, func(entry string) bool { return strings.HasPrefix(entry, session.Env+"=") })
	return append(environ, session.Env+"="+s.ID)
}

// Reads says that the agent itself reads the answer of the command.
func (s *Session) Reads() bool { return s != nil && s.Typed }
