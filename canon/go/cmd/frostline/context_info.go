package main

import (
	"bytes"
	"context"
	"crypto/rand"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/signal"
	"slices"
	"strings"

	"frostline/api/wire"
	"frostline/cli/argparse"
	"frostline/cli/callerio"
	"frostline/cli/compare"
	"frostline/cli/local"
	"frostline/cli/remote"
	"frostline/render"
	"frostline/schema"
)

const (
	helpHeader = `frostline through the context %s (%s): devices run on the box; files you name are uploaded from this machine.

On this machine:
  login        log in to a box (an invite, or a URL with its pin and a token)
  context      ls | use NAME | rm NAME: the boxes this machine has logged in to
  update       replace this front with the build the box pins
  compare      compare two builds or runs
  forward      let the box's device reach a service on this machine (Metro, a backend)
  rn           React Native: run this machine's Metro for a device
  mcp          the MCP server for an agent on this machine (mcp install registers it)
  version      this front and the box's build
  help         this list; help VERB shows a verb's flags

On your devices on the box:
`
	helpFooter = `
Every other command is box-only for now: run it over ssh (ssh YOU@%s frostline COMMAND).
`
	helpWidth = 100
	rnUsage   = `Launch a React Native or Expo development build with a local Metro packager.

usage: frostline rn up [APP] [--port PORT] [--forward PORT] [--wait-for LABEL]   run where Metro runs, and leave it running
       frostline rn up --attach | rn down | rn status
       frostline rn reload [--expect LABEL] [--settle S]
       frostline rn push ... | rn adapter

example: frostline rn up MyApp --port 8081 --wait-for Home`
)

// asksForRNHelp is `help rn`, `rn help` and `rn ... --help` (anything after `--` is not a help request). The front answers
// them from rnUsage; through a context, contextHelp answers `help rn` first, with the same text.
func asksForRNHelp(tokens []string) bool {
	switch {
	case len(tokens) < 2:
		return false
	case tokens[0] == "help":
		return tokens[1] == "rn"
	}
	return tokens[0] == "rn" && (tokens[1] == "help" || helpRequested(tokens[1:]))
}

// routeContextInfo answers `version` and `help` when a context is chosen. A laptop has no kit, so neither can come from
// the files a box reads: version shows this front and asks the box for its build, and help lists what a context carries.
// It reports false when no context is chosen, and for every other command.
func (app *frontend) routeContextInfo(ctx context.Context, tokens []string, contextName string, jsonMode bool, opts argparse.Options) (int, bool) {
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
		return app.remoteFailure(command, jsonMode, err), true
	}
	if caller == nil {
		return 0, false
	}
	if command == "version" || command == "--version" {
		return app.contextVersion(ctx, caller, &rc, jsonMode), true
	}
	var words []string
	if command == "help" && len(tokens) > 1 {
		for _, word := range tokens[1:] {
			if !strings.HasPrefix(word, "-") {
				words = append(words, word)
			}
		}
	}
	return app.contextHelp(&rc, words, jsonMode, opts), true
}

// contextVersion prints this front's build, then the box's own answer to `version`. A box that does not answer fails the
// command after the front's line, so the half that is known is never lost.
func (app *frontend) contextVersion(ctx context.Context, caller remoteCaller, rc *remote.Resolved, jsonMode bool) int {
	build, err := app.build()
	if err != nil {
		return writeFailure(app.stderr, err)
	}
	if !jsonMode {
		if _, err = fmt.Fprintf(app.stdout, "this machine: frostline front %s %.12s (context %s, %s)\n", build.Target, build.Digest.String(), rc.Name, rc.URL); err != nil {
			return writeFailure(app.stderr, err)
		}
	}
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
		return app.remoteFailure("version", jsonMode, err)
	}
	if reply.Code != 0 {
		_, _ = app.stdout.Write(out.Bytes())
		return reply.Code
	}
	front := render.Front{Target: string(build.Target), SHA256: build.Digest.String()}
	if err = render.ContextVersion(app.stdout, rc.Name, front, out.Bytes(), jsonMode); err != nil {
		return writeFailure(app.stderr, err)
	}
	return 0
}

// contextHelp is `help`, `help VERB [ACTION]` and the bare command through a context.
func (app *frontend) contextHelp(rc *remote.Resolved, words []string, jsonMode bool, opts argparse.Options) int {
	catalog, err := schema.Commands()
	if err != nil {
		return writeFailure(app.stderr, err)
	}
	host := remote.HostName(rc.URL)
	if host == "" {
		host = "BOX"
	}
	if len(words) == 0 {
		return app.laptopHelp(&catalog, rc, host, jsonMode)
	}
	say := func(text string) int {
		if _, werr := fmt.Fprintln(app.stdout, strings.TrimRight(text, "\n")); werr != nil {
			return writeFailure(app.stderr, werr)
		}
		return 0
	}
	switch words[0] {
	case "login":
		return say("usage: " + loginUsage)
	case "context":
		return say("usage: " + contextUsage)
	case "forward":
		return say(forwardUsage)
	case "compare":
		return say(compare.Help)
	case "rn":
		return say(rnUsage)
	}
	if !builtIn(&catalog, words[0]) {
		return writeCommandError(app.stdout, app.stderr, "help", jsonMode, render.ClientUsage,
			"help "+words[0]+" is box-only: topic pages are text in the box's kit, and serve gives them to administrator tokens only",
			"ssh YOU@"+host+" frostline help "+words[0], 2)
	}
	if words[0] != "version" && words[0] != "update" {
		if refusal := remoteRefusal(words[0]); refusal != "" {
			return writeCommandError(app.stdout, app.stderr, "help", jsonMode, render.ClientUsage, refusal, "ssh YOU@"+host+" frostline help "+words[0], 2)
		}
	}
	parsed, err := argparse.Parse(&catalog, append(slices.Clone(words), "--help"), opts)
	if err != nil || parsed.Help == "" {
		return writeCommandError(app.stdout, app.stderr, "help", jsonMode, render.ClientUsage,
			"no help here for "+strings.Join(words, " "), "frostline help", 2)
	}
	return say(parsed.Help)
}

// contextVerbs are the catalog's verbs a context sends to the box. It is derived from the same rule that refuses the
// others, so the list cannot drift from what runs.
func contextVerbs(catalog *schema.Catalog) []string {
	var verbs []string
	for name := range catalog.Verbs {
		if strings.HasPrefix(name, "_") || strings.Contains(name, " ") || name == "version" {
			continue
		}
		if status, known := schema.CoreRoute(name); known && (status == schema.RouteCore || status == schema.RoutePublic) {
			verbs = append(verbs, name)
		}
	}
	slices.Sort(verbs)
	return verbs
}

func (app *frontend) laptopHelp(catalog *schema.Catalog, rc *remote.Resolved, host string, jsonMode bool) int {
	verbs := contextVerbs(catalog)
	if jsonMode {
		encodeErr := json.NewEncoder(app.stdout).Encode(struct {
			Command string   `json:"cmd"`
			Context string   `json:"context"`
			Local   []string `json:"this_machine"`
			Box     []string `json:"box"`
			OK      bool     `json:"ok"`
		}{"help", rc.Name, []string{"login", "context", "update", "compare", "forward", "rn", "mcp", "version", "help"}, verbs, true})
		if encodeErr != nil {
			return writeFailure(app.stderr, encodeErr)
		}
		return 0
	}
	var text strings.Builder
	fmt.Fprintf(&text, helpHeader, rc.Name, rc.URL)
	line := " "
	for _, verb := range verbs {
		if len(line)+1+len(verb) > helpWidth {
			text.WriteString(line + "\n")
			line = " "
		}
		line += " " + verb
	}
	text.WriteString(line + "\n")
	fmt.Fprintf(&text, helpFooter, host)
	if _, err := io.WriteString(app.stdout, text.String()); err != nil {
		return writeFailure(app.stderr, err)
	}
	return 0
}
