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
  forward      let the box's device reach a service on this machine (Metro, a backend)
  rn           React Native: run this machine's Metro for a device
  mcp          the MCP server for an agent on this machine
  skill        --install the agent skill on this machine, or --print it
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

// TeamGuide is `frostline help team`: how a teammate or their agent gets onto a box. The front answers it on the box and on a
// laptop, where there is no kit to read.
const TeamGuide = `Teammate setup

An agent: MCP over ssh acts as you, on your own device, with every tool:

  claude mcp add frostline -- ssh you@BOX frostline mcp

On the box itself: frostline skill --install

A laptop can also drive the box with its own frostline, without ssh:

  1. On the team box (installed with --team) your admin runs:  sudo frostline team add NAME
     (team invite NAME makes a fresh invite). It switches on your serve and prints an invite (flinv3:...)
     and one install line.
  2. Run that line on the laptop. It installs frostline, checks it against the box's key and logs in, so
     there is no separate login step.
  3. For Claude Code on the laptop:  claude mcp add frostline -- frostline mcp --device NAME
     and  frostline skill --install

Then frostline up App, frostline look and the rest run from the laptop with your own token.
frostline context ls lists your boxes, frostline help the verbs that run from the laptop (help VERB for
flags), frostline version the laptop's front and the box's build, and frostline ps your own devices.
Anything else is box-only and is refused with the reason and the ssh form; so are help topics other than
team.

Known limits (0.1 preview) through a laptop context, not over ssh:

  - MCP execute, search and the screenshot work for your own devices; a box on an older kit refuses them,
    so use the ssh line. Code Mode is on by default. An admin can turn it off with --no-code-mode at
    install, or: echo off | sudo tee /etc/frostline/run
  - frostline forward --device lap1 (an alias) and the front's self-update need a box on this release or
    newer. An older kit's update would not follow a context.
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
