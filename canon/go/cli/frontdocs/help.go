// Package frontdocs is what the Go front says and installs by itself, on the machine it runs on: the laptop help pages,
// `help team`, and the agent skill. None of it needs a kit or a box.
package frontdocs

import (
	"encoding/json"
	"fmt"
	"io"
)

// The texts of a laptop's help through a context. LaptopHeader takes the context's name and URL, LaptopFooter the box's host.
const (
	LaptopHeader = `frostline through the context %s (%s): devices run on the box; files you name are uploaded from this machine.

On this machine:
  login        log in to a box (an invite, or a URL with its pin and a token)
  context      ls | use NAME | rm NAME: the boxes this machine has logged in to
  update       replace this front with the build the box pins
  compare      compare two builds or runs
  net forward  let the box's device reach a service on this machine (Metro, a backend); net status lists them
  rn           React Native: run this machine's Metro for a device
  mcp          the MCP server for the agents on this machine; mcp install adds it to them, mcp skill installs the agent skill
  version      this front and the box's build
  help         this list; help VERB shows a verb's flags

On your devices on the box:
`
	LaptopFooter = `
Every other command is box-only for now: run it over ssh (ssh YOU@%s frostline COMMAND).
help team: setting up a teammate, and what a context does not carry yet.
`
	LaptopWidth = 100
)

// MCPHelp is `frostline mcp --help`, on a box and through a context.
const MCPHelp = `usage: frostline mcp [--connect] [--device NAME] [--session ID | --name NAME] [--keep] [--grace SECONDS]
       frostline mcp install [--client claude|codex|cursor]... [--device NAME] [--dry-run]
       frostline mcp call TOOL [JSON-OBJECT]
       frostline mcp skill [--install [--dir DIR] | --refresh | --print]

Run JavaScript or TypeScript with execute. Search for operations or read the frostline://run/fl.d.ts resource.
The server serves this build's agent skill: the skill://frostline/SKILL.md resource, or the frostline prompt.
The MCP client speaks JSON-RPC on stdin/stdout.

  frostline mcp                    serve the tools on stdio (what the client runs)
  frostline mcp --connect          on the box: print the command to run on your own machine
  frostline mcp install            on your own machine, after frostline login: add this server to the agents there
  frostline mcp skill --install    install the agent skill on this machine (--dir DIR: where it reads skills), or --print it
  frostline mcp skill --refresh    bring the installed copies to this build's text, keeping edited ones (update and each mcp start do it)
  frostline mcp --device NAME      every tool call goes to this device unless the call names another
                                   (the same as FROSTLINE_DEVICE=NAME)

mcp install writes the "frostline" server into the user config of each agent it finds, or of each --client named:
Claude Code (~/.claude.json, or under CLAUDE_CONFIG_DIR; it also gets the agent skill), Codex (~/.codex/config.toml,
or under CODEX_HOME) and Cursor (~/.cursor/mcp.json). The entry starts this frostline with the current context (or
--context NAME). It prints what it changes and asks nothing; --dry-run prints that and writes nothing. Running it again
changes nothing. It changes only this machine's files, never the box's, and does not follow a link out of a config
folder. Run it as yourself, not with sudo. A file it replaces keeps its owner, group and mode.

It writes every file or none: each new file is written beside the old one before any takes its place. It writes nothing
when a config cannot be parsed or is read-only, hard-linked or not a regular file (it prints the entry to add by hand),
or when a file cannot be written. If one cannot be moved into place after others were, it lists which were written and
which were not. A skill file it cannot safely replace is skipped, with a note.

One connection is one agent session with its own device, a-ID (a-NAME with --name); calls that name no device go to it. When the
connection ends, the device and its services go down after the grace (--grace SECONDS, 5 to 3600, default 120); with --keep
the grace is 7 days, and so it is when nothing was watching as the connection ended (the box restarted, or it had been
connected for more than 24 h). Reconnect with --session ID within the grace and it is the same session. The agent is told
its ID when it connects. Until the grace ends, the session's devices and the saved app data of every device its runs started
stay its own: no other agent session can use, save or start them. Then the session ends: its devices go down and the app
data its runs made is cleared; snapshots it saved (state save) are kept. Its keeper does this; each frostline mcp start
restarts the keepers a reboot or their one-day lifetime ended, the daily cleanup ends the sessions that are over their grace
with none, and uninstall leaves sessions in your state folder. A person frees a device a session started, from a shell:
frostline --device NAME up APP (the data becomes the person's) or frostline --device NAME state clear APP.

A shell call prints one JSON MCP tool result with content blocks and exits 1
if the tool reports an error. Arguments default to {}.

examples:
  frostline mcp call execute '{"device":"sim-2","script":"console.log(d.status())"}'
  frostline mcp install --client claude --device NAME
  claude mcp add frostline -- ssh USER@BOX frostline mcp
The tools are execute (a script against your device) and search (its operations and types), not one tool per CLI verb.
A server started on a laptop login adds rn and net, which run on the laptop.
`

// TeamGuide is `frostline help team`: how a teammate or their agent gets onto a box. The front answers it on the box and on a
// laptop, where there is no kit to read.
const TeamGuide = `Teammate setup

An agent: MCP over ssh acts as you, on your own device:

  claude mcp add frostline -- ssh you@BOX frostline mcp

On the box itself: frostline mcp skill --install

A laptop can also drive the box with its own frostline, without ssh:

  0. Your own one-person box needs no team: on the box, from your own shell, run  frostline serve invite
     (--host HOST names the address the laptop uses when the box has no tailnet; --revoke ID withdraws an
     unused invite). Then go on at step 2.
  1. On a team box your admin runs:  sudo frostline team add NAME
     (team invite NAME makes a fresh invite; team invite --revoke ID NAME withdraws one). It switches on your
     serve and prints an invite (flinv3:...) and one install line. A personal box becomes a team box first:
     sudo frostline team box --slots N --admin NAME. team ls shows the members and their devices (--devices);
     team set NAME --slots N sets how many devices one member may run; team remove NAME takes one off.
  2. Run that line on the laptop. It installs frostline, checks it against the box's key and logs in, so
     there is no separate login step.
  3. For the agents on the laptop:  frostline mcp install --device NAME
     It adds the MCP server to Claude Code (with the agent skill), Codex and Cursor, whichever are there, and shows
     what it changes (--dry-run only shows it). Another agent: have it run frostline mcp --device NAME, and
     frostline mcp skill --install --dir DIR puts the skill where it reads skills.

Then frostline up App, frostline look and the rest run from the laptop with your own token.
frostline context ls lists your boxes, frostline help the verbs that run from the laptop (help VERB for
flags), frostline version the laptop's front and the box's build, and frostline device list your own devices.
Anything else is box-only and is refused with the reason and the ssh form; so are help topics other than
team.

Known limits (0.1 preview) through a laptop context, not over ssh:

  - MCP execute and search work for your own devices. Code Mode is on by default. An admin can turn it
    off with --no-code-mode at install, or: echo off | sudo tee /etc/frostline/run
  - run, gc, watch, artifacts, setup, serve, team, token and device trust|untrust are box-only:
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
