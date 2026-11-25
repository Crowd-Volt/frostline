package main

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"strconv"
	"strings"
	"syscall"
	"time"

	"frostline/api/wire"
	"frostline/cli/session"
	"frostline/render"
)

const (
	noSessionMessage = "no agent session: the default device belongs to a session, not to the account"
	noSessionNext    = "eval $(frostline session start)   (or FROSTLINE_SESSION=ID in the environment, or --device NAME on each call)"
	keeperLifetime   = 24 * time.Hour
)

// helpRequested is frostline_cliux.help_requested: any help flag before "--".
func helpRequested(args []string) bool {
	for _, arg := range args {
		if arg == "--" {
			return false
		}
		if arg == "-h" || arg == "--help" {
			return true
		}
	}
	return false
}

// routeAgentSession answers `use` and `session`, the caller's own agent sessions, in the front.
func (app *frontend) routeAgentSession(ctx context.Context, tokens []string, jsonMode bool) (int, bool) {
	if len(tokens) == 0 || (tokens[0] != "use" && tokens[0] != "session") || helpRequested(tokens[1:]) {
		return 0, false
	}
	// As frostline_users.member_process_problem: these workflows belong to the caller's own account.
	if app.uid != nil && app.uid() == 0 {
		return writeCommandError(app.stdout, app.stderr, tokens[0], jsonMode, render.ClientUsage, "run this workflow as your own account without sudo", "frostline help "+tokens[0], 2), true
	}
	if app.isService != nil && app.isService() {
		return writeCommandError(app.stdout, app.stderr, tokens[0], jsonMode, render.ClientUsage, "run this workflow from your own account", "frostline help "+tokens[0], 2), true
	}
	store, err := session.Open(app.getenv)
	if err != nil {
		return writeCommandError(app.stdout, app.stderr, tokens[0], jsonMode, render.ClientUsage, err.Error(), "frostline help "+tokens[0], 2), true
	}
	if tokens[0] == "use" {
		return app.use(store, tokens[1:], jsonMode), true
	}
	return app.session(ctx, store, tokens[1:], jsonMode), true
}

func (app *frontend) printResult(jsonMode bool, result any, human string) int {
	if jsonMode {
		if err := json.NewEncoder(app.stdout).Encode(result); err != nil {
			return writeFailure(app.stderr, err)
		}
		return 0
	}
	_, _ = fmt.Fprintln(app.stdout, human)
	return 0
}

type useResult struct {
	Command       string     `json:"cmd"`
	DefaultDevice string     `json:"default_device"`
	Session       session.ID `json:"session"`
	OK            bool       `json:"ok"`
}

// use shows, sets or clears the device of this caller's agent session.
func (app *frontend) use(store *session.Store, args []string, jsonMode bool) int {
	fail := func(message, next string) int {
		return writeCommandError(app.stdout, app.stderr, "use", jsonMode, render.ClientUsage, message, next, 2)
	}
	record, err := store.Current(app.getenv)
	if err != nil {
		return fail(err.Error(), "frostline session start")
	}
	if record == nil {
		return fail(noSessionMessage, noSessionNext)
	}
	current := func() string {
		if again := store.Read(record.ID); again != nil {
			return again.DeviceName()
		}
		return session.DeviceOf(record.ID)
	}
	switch {
	case len(args) == 0:
		device := current()
		return app.printResult(jsonMode, useResult{"use", device, record.ID, true},
			fmt.Sprintf("Session %s: default device %s", record.ID, device))
	case len(args) == 1 && args[0] == "--clear":
		if _, err := store.SetDevice(record.ID, ""); err != nil {
			return fail(err.Error(), "frostline session start")
		}
		device := current()
		return app.printResult(jsonMode, useResult{"use", device, record.ID, true},
			fmt.Sprintf("+ Session %s is back on %s", record.ID, device))
	case len(args) != 1 || strings.HasPrefix(args[0], "-"):
		return fail("usage: frostline use [NAME | --clear]", "frostline help use")
	}
	name := args[0]
	if name == "auto" {
		return fail("--device auto is for up; name the device", "frostline use NAME")
	}
	if problem := deviceProblem(wire.DeviceID(name), "use"); problem != "" {
		return fail(problem, "frostline use NAME")
	}
	if _, err := store.SetDevice(record.ID, name); err != nil {
		return fail(err.Error(), "frostline session start")
	}
	return app.printResult(jsonMode, useResult{"use", name, record.ID, true},
		fmt.Sprintf("+ Session %s now defaults to device %s  (frostline use --clear: back to %s)", record.ID, name, session.DeviceOf(record.ID)))
}

type sessionRow struct {
	Connected *bool      `json:"connected"`
	GoneAt    *float64   `json:"gone_at"`
	ID        session.ID `json:"id"`
	Device    string     `json:"device"`
	Kind      string     `json:"kind"`
	Created   float64    `json:"created"`
	Keep      bool       `json:"keep"`
}

// session starts, lists and ends this caller's agent sessions.
func (app *frontend) session(ctx context.Context, store *session.Store, args []string, jsonMode bool) int {
	fail := func(message, next string, code int, kind render.ClientErrorKind) int {
		return writeCommandError(app.stdout, app.stderr, "session", jsonMode, kind, message, next, code)
	}
	verb, rest := "show", []string(nil)
	if len(args) > 0 {
		verb, rest = args[0], args[1:]
	}
	switch verb {
	case "start":
		return app.sessionStart(store, rest, jsonMode, fail)
	case "list", "show":
		return app.sessionList(store, jsonMode, fail)
	case "end":
		return app.sessionEnd(ctx, store, rest, jsonMode, fail)
	default:
		return fail("usage: frostline session [start | list | end [ID]]", "frostline help session", 2, render.ClientUsage)
	}
}

type failFunc func(message, next string, code int, kind render.ClientErrorKind) int

func (app *frontend) sessionStart(store *session.Store, rest []string, jsonMode bool, fail failFunc) int {
	var name, grace string
	keep, named := false, false
	for k := 0; k < len(rest); k++ {
		switch {
		case rest[k] == "--keep":
			keep = true
		case (rest[k] == "--name" || rest[k] == "--grace") && k+1 < len(rest):
			if rest[k] == "--name" {
				name, named = rest[k+1], true
			} else {
				grace = rest[k+1]
			}
			k++
		default:
			return fail("usage: frostline session start [--name NAME] [--keep] [--grace SECONDS]", "frostline help session", 2, render.ClientUsage)
		}
	}
	options := session.StartOptions{Kind: session.KindCLI, Keep: keep}
	if grace != "" {
		seconds, err := strconv.Atoi(strings.TrimSpace(grace))
		if err != nil {
			return fail(fmt.Sprintf("invalid literal for int() with base 10: %s", pythonRepr(grace)), "frostline help session", 2, render.ClientUsage)
		}
		options.Grace = &seconds
	}
	var record *session.Record
	var err error
	if named {
		record, err = store.Start(session.ID(name), options)
	} else {
		record, err = store.StartAnonymous(options)
	}
	if err != nil {
		return fail(err.Error(), "frostline help session", 2, render.ClientUsage)
	}
	export := "export " + session.Env + "=" + string(record.ID)
	result := struct {
		Command string     `json:"cmd"`
		Session session.ID `json:"session"`
		Device  string     `json:"device"`
		Export  string     `json:"export"`
		Next    string     `json:"next"`
		OK      bool       `json:"ok"`
	}{"session", record.ID, record.Device, export,
		fmt.Sprintf("%s   (every call of this agent then goes to device %s)", export, record.Device), true}
	return app.printResult(jsonMode, result, export)
}

func (app *frontend) sessionList(store *session.Store, jsonMode bool, fail failFunc) int {
	rows := []sessionRow{}
	for _, record := range store.List() {
		row := sessionRow{ID: record.ID, Device: record.Device, Kind: string(record.Kind), Keep: record.Keep, GoneAt: record.GoneAt, Created: record.Created}
		if live, watched := session.Connected(record); watched {
			row.Connected = &live
		}
		rows = append(rows, row)
	}
	mine := app.getenv(session.Env)
	var device *string
	if mine != "" {
		record, err := store.Current(app.getenv)
		if err != nil {
			return fail(err.Error(), "frostline help session", 2, render.ClientUsage)
		}
		if record != nil {
			name := record.DeviceName()
			device = &name
		}
	}
	if jsonMode {
		var current *string
		if mine != "" {
			current = &mine
		}
		return app.printResult(true, struct {
			Session  *string      `json:"session"`
			Device   *string      `json:"device"`
			Command  string       `json:"cmd"`
			Sessions []sessionRow `json:"sessions"`
			OK       bool         `json:"ok"`
		}{current, device, "session", rows, true}, "")
	}
	if mine != "" && device != nil {
		_, _ = fmt.Fprintf(app.stdout, "This shell: session %s, device %s\n", mine, *device)
	} else {
		_, _ = fmt.Fprintln(app.stdout, "This shell: no session (frostline session start)")
	}
	for _, row := range rows {
		state := row.Kind
		switch {
		case row.Connected != nil && *row.Connected:
			state = "connected"
		case row.GoneAt != nil:
			state = "gone"
		}
		kept := ""
		if row.Keep {
			kept = ", kept"
		}
		_, _ = fmt.Fprintf(app.stdout, "  %-14s device %-16s %s%s\n", row.ID, row.Device, state, kept)
	}
	return 0
}

func (app *frontend) sessionEnd(ctx context.Context, store *session.Store, rest []string, jsonMode bool, fail failFunc) int {
	id, set := app.lookupEnv(session.Env)
	if len(rest) > 0 {
		id, set = rest[0], true
	}
	record := store.Read(session.ID(id))
	if id == "" || !session.Valid(id) || record == nil {
		shown := id
		if !set {
			shown = "None"
		}
		return fail("no such session of yours: "+shown, "frostline session list", 2, render.ClientUsage)
	}
	unlock, err := store.Lock(record.ID)
	if err != nil {
		return fail(err.Error(), "frostline help session", 2, render.ClientUsage)
	}
	// A person ending the session means whatever runs on its device now; the record goes only when the device is down.
	code, answer, finished := session.Teardown{Client: app.self()}.Down(ctx, record, nil, "session end: agent session "+id)
	downOK := finished && (code == 0 || answer.ErrorKind() == "no-session")
	if downOK {
		store.End(record.ID)
	}
	unlock()
	device := record.DeviceName()
	if !downOK {
		reason := answer.Reason()
		kind := render.ClientErrorKind("down-failed")
		if text := answer.ErrorKind(); text != "" {
			kind = render.ClientErrorKind(text)
		}
		return fail(fmt.Sprintf("device %s did not go down (exit %d: %s): session %s is kept; nothing was ended", device, code, clipRunes(reason, 200), id),
			fmt.Sprintf("frostline --device %s down   (then frostline session end %s)", device, id), 1, kind)
	}
	return app.printResult(jsonMode, struct {
		Command  string   `json:"cmd"`
		Ended    string   `json:"ended"`
		Device   string   `json:"device"`
		Stopped  []string `json:"stopped"`
		DownExit int      `json:"down_exit"`
		OK       bool     `json:"ok"`
	}{"session", id, device, []string{}, code, true}, fmt.Sprintf("Ended session %s: device %s down", id, device))
}

func clipRunes(text string, limit int) string {
	runes := []rune(text)
	if len(runes) > limit {
		return string(runes[:limit])
	}
	return text
}

// pythonRepr quotes a string as Python's repr does for the plain values a flag holds.
func pythonRepr(text string) string {
	if strings.Contains(text, "'") && !strings.Contains(text, `"`) {
		return `"` + text + `"`
	}
	return "'" + strings.ReplaceAll(strings.ReplaceAll(text, `\`, `\\`), "'", `\'`) + "'"
}

// self is the front's own executable, which session teardown and the keeper run.
func (app *frontend) self() string {
	if app.executable != "" {
		return app.executable
	}
	return selfExecutable()
}

func selfExecutable() string {
	if path, err := os.Executable(); err == nil {
		return path
	}
	return "/usr/local/bin/frostline"
}

// runKeeper is the hidden keeper entry the front starts for a connected session.
func runKeeper(ctx context.Context, getenv func(string) string, stdout io.Writer, self string, id string) int {
	if !session.Valid(id) {
		return 2
	}
	// fd 3 is the keeper lock StartKeeper handed over; the teardown's children must not inherit it.
	syscall.CloseOnExec(3)
	store, err := session.Open(getenv)
	if err != nil {
		return 1
	}
	ctx, cancel := context.WithTimeout(ctx, keeperLifetime)
	defer cancel()
	keeper := session.Keeper{Store: store, Teardown: session.Teardown{Client: self, Say: func(line string) { _, _ = fmt.Fprintln(stdout, line) }}}
	if _, err := keeper.Run(ctx, session.ID(id)); err != nil {
		return 1
	}
	return 0
}
