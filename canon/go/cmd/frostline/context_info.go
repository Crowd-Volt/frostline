package main

import (
	"bytes"
	"context"
	"crypto/rand"
	"encoding/json"
	"errors"
	"os"
	"os/signal"
	"slices"
	"strings"

	"frostline/adapters/extension"
	"frostline/api/wire"
	"frostline/cli/argparse"
	"frostline/cli/callerio"
	"frostline/cli/frontdocs"
	"frostline/cli/local"
	"frostline/cli/remote"
	"frostline/render"
	"frostline/schema"
)

// routeContextInfo answers `version` and `help` when a context is chosen: a laptop has no kit, so version shows this front
// and asks the box for its build, and help lists what a context carries. It reports false for every other command or none.
// helpJSON is --json on the line: help is text otherwise, piped or not.
func (app *frontend) routeContextInfo(
	ctx context.Context,
	tokens []string,
	contextName string,
	view render.VersionView,
	opts argparse.Options,
	helpJSON bool,
) (int, bool) {
	command := ""
	if len(tokens) > 0 {
		command = tokens[0]
	}
	switch command {
	case "version", "--version", "help", "", "-h", "--help", "--help-all":
	default:
		return 0, false
	}
	caller, rc, err := app.resolveRemote(contextName)
	if err != nil {
		return app.remoteFailure(command, view.JSON, err), true
	}
	if caller == nil {
		return 0, false
	}
	if command == "version" || command == "--version" {
		return app.contextVersion(ctx, caller, &rc, view), true
	}
	var words []string
	if command == "help" && len(tokens) > 1 {
		for _, word := range tokens[1:] {
			if !strings.HasPrefix(word, "-") {
				words = append(words, word)
			}
		}
	}
	all := command == "--help-all" || command == "help" && (slices.Contains(tokens, "--all") || slices.Contains(tokens, "--help-all"))
	opts.Advanced = slices.Contains(tokens, "--help-all")
	return app.contextHelp(&rc, words, helpJSON, all, opts), true
}

// contextVersion prints the box's `version` and this front's build; a box that does not answer fails after the front's line.
func (app *frontend) contextVersion(ctx context.Context, caller remoteCaller, rc *remote.Resolved, view render.VersionView) int {
	build, err := app.build()
	if err != nil {
		return writeFailure(app.stderr, err)
	}
	box := remote.DisplayNameSoon(ctx, &rc.Context, view)
	front := render.Front{Target: string(build.Target), SHA256: build.Digest.String()}
	call := &wire.Call{
		V: wire.Version, ID: wire.CallID(rand.Text()), Verb: "version", Args: json.RawMessage("{}"),
		Reply: wire.ReplyText, Output: wire.OutputJSON, TTY: app.tty, Cwd: "/", Origin: callOrigin(app.originLookup),
	}
	interrupts := make(chan os.Signal, 2)
	signal.Notify(interrupts, os.Interrupt)
	defer signal.Stop(interrupts)
	var out bytes.Buffer
	reply, err := caller.Call(ctx, call, &callerio.Transfer{}, local.Streams{Stdout: &out, Stderr: app.stderr}, interrupts,
		func(context.Context, wire.Artifact, *os.File) error { return nil })
	if errors.Is(err, local.ErrInterrupted) {
		return 130
	}
	if err != nil {
		if !view.JSON {
			_ = render.FrontLine(app.stdout, front, <-box)
		}
		return app.remoteFailure("version", view.JSON, err)
	}
	if reply.Code != 0 {
		_, _ = app.stdout.Write(out.Bytes())
		return reply.Code
	}
	if err = render.ContextVersion(app.stdout, &render.ContextView{Context: rc.Name, Box: <-box, Front: front, VersionView: view}, out.Bytes()); err != nil {
		return writeFailure(app.stderr, err)
	}
	return 0
}

// contextHelp is `help`, `help --all`, `help VERB [ACTION]` and the bare command through a context.
func (app *frontend) contextHelp(rc *remote.Resolved, words []string, jsonMode, all bool, opts argparse.Options) int {
	catalog, err := schema.Commands()
	if err != nil {
		return writeFailure(app.stderr, err)
	}
	host := remote.HostName(rc.URL)
	if host == "" {
		host = "BOX"
	}
	say := func(text string) int { return app.printResult(false, nil, strings.TrimRight(text, "\n")) }
	if len(words) == 0 && jsonMode {
		return app.printResult(true, map[string]any{"ok": true, "cmd": "help", "context": rc.Name, "box": frontdocs.ContextVerbs(&catalog),
			"this_machine": []string{"connect", "login", "context", "update", "compare", "rn", "mcp", "version", "help"}}, "")
	}
	if len(words) == 0 {
		return say(frontdocs.Laptop(&catalog, rc.Name, rc.URL, host, all, opts))
	}
	if page := frontdocs.Front(words[0]); page != nil {
		return say(page.Render(opts.Columns, opts.Color))
	}
	if !catalog.Owns(words[0]) {
		return writeCommandError(app.stdout, app.stderr, "help", jsonMode, render.ClientUsage,
			"help "+words[0]+" is box-only: topic pages are text in the box's kit, and serve gives them to administrator tokens only",
			"ssh YOU@"+host+" frostline help "+words[0], 2)
	}
	if words[0] != "version" && words[0] != "update" {
		if r := remoteRefusal(words[0], words[0]); r != "" {
			return writeCommandError(app.stdout, app.stderr, "help", jsonMode, render.ClientUsage, r, "ssh YOU@"+host+" frostline help "+words[0], 2)
		}
	}
	parsed, err := argparse.Parse(&catalog, append(slices.Clone(words), "--help"), opts)
	if err != nil || parsed.Help == "" {
		return writeCommandError(app.stdout, app.stderr, "help", jsonMode, render.ClientUsage,
			"no help here for "+strings.Join(words, " "), "frostline help", 2)
	}
	return say(parsed.Help)
}

// shippedRows lists the extensions the kit ships that the front would run, for the help pages.
func shippedRows(catalog *schema.Catalog, kit string) func() []argparse.Row {
	return func() (rows []argparse.Row) {
		for _, listed := range extension.Shipped(kit) {
			if namedDevice(listed.Name, 40) && !catalog.Owns(listed.Name) {
				rows = append(rows, argparse.Row{Label: listed.Name, Text: listed.Description})
			}
		}
		return rows
	}
}
