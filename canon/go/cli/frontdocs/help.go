// Package frontdocs is what the Go front says and installs by itself, on the machine it runs on: the laptop help pages,
// `help team`, and the agent skill. None of it needs a kit or a box.
package frontdocs

import (
	"encoding/json"
	"fmt"
	"io"

	"frostline/cli/argparse"
)

// MCPPage is `frostline mcp --help`, on a box and through a context.
var MCPPage = argparse.Page{
	Summary: "The MCP server for agents",
	Body: "Serves two tools over stdio: execute runs a JavaScript or TypeScript script against your device, and search " +
		"finds its operations and types (also the frostline://run/fl.d.ts resource). A server started on a laptop " +
		"login adds app, rn and net, which run on the laptop.",
	Usage: []string{
		"frostline mcp [flags]",
		"frostline mcp install [--client claude|codex|cursor]... [--device NAME] [--folder DIR]... [--dry-run] [--diff]",
		"frostline mcp call TOOL [JSON-OBJECT]",
		"frostline mcp skill [--install [--dir DIR] | --refresh | --print]",
	},
	Sections: []argparse.Section{
		{Title: "Commands", Rows: []argparse.Row{
			{Label: "install", Text: "add this server to your agents (Claude Code, Codex, Cursor)"},
			{Label: "call", Text: "call one tool from a shell (arguments default to {}); prints its JSON result, exit 1 on a tool error"},
			{Label: "skill", Text: "install, refresh or print the agent skill"},
		}},
		{Title: "Flags", Rows: []argparse.Row{
			{Label: "--connect", Text: "on the box: print the command to run on your machine"},
			{Label: "--device NAME", Text: "calls that name no device go here (same as FROSTLINE_DEVICE)"},
			{Label: "--session ID", Text: "reconnect to this session before its grace ends"},
			{Label: "--name NAME", Text: "name this session's device a-NAME"},
			{Label: "--grace SECONDS", Text: "how long the session outlives its connection (5 to 3600, default 120)"},
			{Label: "--keep", Text: "keep the session for 7 days after the connection ends"},
			{Label: "--client NAME", Text: "install: only this agent (repeatable)"},
			{Label: "--dry-run", Text: "install: print the changes and write nothing"},
			{Label: "--diff", Text: "install: print each file's diff, not one line per file"},
		}},
		{Title: "Sessions", Text: "One connection is one agent session with its own device (a-ID). Until the grace ends, " +
			"its devices and the app data its runs made are its own. Then its devices go down and that app data is cleared; " +
			"snapshots it saved stay. A person takes a session's device from a shell with frostline --device NAME up APP. " +
			"The device you start without --device (solo) is yours: an agent reaches it only through a server started with " +
			"--device solo, which shares your live session with that agent, and so does any serve token not pinned to devices."},
		{Title: "Install", Text: "install writes the frostline server into each agent's user config, on the box for its own agents " +
			"or on a laptop for a box it logged in to (~/.claude.json or under " +
			"CLAUDE_CONFIG_DIR, ~/.codex/config.toml or under CODEX_HOME, ~/.cursor/mcp.json) and the skill for Claude Code. " +
			"It asks nothing and prints a line per file (--diff: diffs). " +
			"It writes every file or none, keeps each file's owner and mode, and changes nothing on the box. A config it cannot " +
			"parse, or one that is read-only, hard-linked or not a regular file, is left alone and the entry to add by hand is " +
			"printed. Run it as yourself, not with sudo."},
	},
	Examples: []string{
		"frostline mcp install   (on the box: every agent found here)",
		"frostline mcp install --client claude --device NAME   (on a laptop)",
		`frostline mcp call execute '{"device":"sim-2","script":"console.log(d.status())"}'`,
		"claude mcp add frostline -- ssh USER@BOX frostline mcp   (an agent on another machine)",
	},
	SeeAlso: []string{"frostline mcp skill --print", "frostline help team"},
}

// TeamGuide is `frostline help team`: how a teammate or their agent gets onto a box. The front answers it on the box and on a
// laptop, where there is no kit to read.
const TeamGuide = `Teammate setup

An agent: MCP over ssh acts as you, on your own device:

  claude mcp add frostline -- ssh you@BOX frostline mcp

An agent on the box itself: frostline mcp install (Claude Code, Codex and Cursor there, with the skill)

A laptop can also drive the box with its own frostline, without ssh:

  0. Your own one-person box needs no team: on the box, from your own shell, run  frostline serve invite
     (--host HOST names the address the laptop uses when the box has no tailnet; --revoke ID withdraws an
     unused invite). Then go on at step 2.
  1. On a team box your admin runs:  sudo frostline team add NAME
     (team invite NAME makes a fresh invite; team invite --revoke ID NAME withdraws one). It switches on your
     serve and prints one install line (curl ... /i/XXXX-XXXX | sh; the code is the invite). Keep its pin.
     A personal box becomes a team box first:
     sudo frostline team box --slots N --admin NAME. team ls shows the members and their devices (--devices);
     team set NAME --slots N sets how many devices one member may run; team remove NAME takes one off.
  2. Run that line on the laptop. It installs frostline, checks it against the box's key and logs in, so
     there is no separate login step.
  3. For the agents on the laptop:  frostline mcp install --device NAME
     It adds the MCP server to Claude Code (with the agent skill), Codex and Cursor, whichever are there, and shows
     what it changes (--dry-run only shows it). Another agent: have it run frostline mcp --device NAME, and
     frostline mcp skill --install --dir DIR puts the skill where it reads skills. An agent's tools read files of the laptop
     (execute's check files, the app tool's builds) only in the folder it was started in; --folder DIR (Xcode's
     DerivedData, say) opens that folder to them too.

Then frostline up App, frostline look and the rest run from the laptop with your own token.
frostline context ls lists your boxes, frostline help the verbs that run from the laptop (help VERB for
flags), frostline version the laptop's front and the box's build, and frostline device list your own devices.
Anything else is box-only and is refused with the reason and the ssh form; so are help topics other than
team.

Known limits (0.1 preview) through a laptop context, not over ssh:

  - MCP execute and search work for your own devices. Code Mode is on by default. An admin can turn it
    off with --no-code-mode at install, or: echo off | sudo tee /etc/frostline/run
  - run, gc, artifacts, setup, serve, team, token and device trust|untrust are box-only:
    use ssh, or execute where search lists an operation.
  - The invite's token drives MCP for your own devices. For one device only, make a pinned token on the box
    (frostline token create --name N --scope drive --device D) and log in with it under its own name:
    frostline login URL --pin PIN --core-key FP --name BOX-agent --token-file FILE
    URL and PIN: frostline context ls --json. FP: the 64 hex digits after the pin in the invite.
    Always pass --name, or the login replaces the invite's.
`

// HelpTeam prints `help team`.
func HelpTeam(out io.Writer, jsonMode bool) error {
	var err error
	if jsonMode {
		err = json.NewEncoder(out).Encode(struct {
			Command string `json:"cmd"`
			Topic   string `json:"topic"`
			Guide   string `json:"guide"`
			OK      bool   `json:"ok"`
		}{"help", "team", TeamGuide, true})
	} else {
		_, err = fmt.Fprint(out, TeamGuide)
	}
	if err != nil {
		return fmt.Errorf("print help team: %w", err)
	}
	return nil
}
