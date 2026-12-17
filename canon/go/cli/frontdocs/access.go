package frontdocs

import "frostline/cli/argparse"

// ServePage, TokenPage and TeamPage are `--help` of the commands that let other machines and people in. `help team` stays the
// guide (TeamGuide): how a teammate gets onto the box, step by step.
var (
	ServePage = argparse.Page{
		Summary: "Let your laptop reach this box",
		Body: "serve invite makes an invite for your own laptop on a one-person box and switches the box's HTTPS service on for " +
			"your account. On a team box an admin makes it with frostline team invite. The service itself runs in the " +
			"background: frostline serve starts it by hand, in this shell.",
		Usage: []string{
			"frostline serve invite [--host HOST]",
			"frostline serve invite --revoke ID",
			"frostline serve [--listen IP:PORT] [--i-understand-public]",
		},
		Sections: []argparse.Section{{Title: "Flags", Rows: []argparse.Row{
			{Label: "--host HOST", Text: "invite: the name or address the laptop uses, when the box has no tailnet"},
			{Label: "--revoke ID", Text: "invite: withdraw an invite nobody used"},
			{Label: "--listen IP:PORT", Text: "serve: the one address to listen on"},
			{Label: "--i-understand-public", Text: "serve: allow an address that is not private (not supported)"},
		}}},
		Examples: []string{
			"frostline serve invite",
			"frostline serve invite --host 127.0.0.1   (through an ssh tunnel)",
		},
		SeeAlso: []string{"frostline help team", "frostline token"},
	}
	TokenPage = argparse.Page{
		Summary: "Tokens for a laptop, an agent or a job",
		Body:    "A token lets one login drive this box as you, within its scopes and devices. It is printed once. Run these in a shell on the box.",
		Usage: []string{
			"frostline token create --name NAME --scope SCOPES [--device DEVICE]... [--ttl TIME]",
			"frostline token ls",
			"frostline token revoke NAME",
		},
		Sections: []argparse.Section{{Title: "Flags", Rows: []argparse.Row{
			{Label: "--name NAME", Text: "create: the token's name, for ls and revoke (required)"},
			{Label: "--scope SCOPES", Text: "create: drive, install, forward or admin, separated by commas (required)"},
			{Label: "--device DEVICE", Text: "create: only this device; repeat it for more (default: every device of yours)"},
			{Label: "--ttl TIME", Text: "create: how long it lasts, such as 12h or 30d (default 30d, at most 365d)"},
		}}, {Title: "Scopes", Rows: []argparse.Row{
			{Label: "drive", Text: "start, stop, read and control devices"},
			{Label: "install", Text: "add apps"},
			{Label: "forward", Text: "carry a port of the other machine to a device"},
			{Label: "admin", Text: "the rest, builds included, which run code as you"},
		}}},
		Examples: []string{
			"frostline token create --name ci --scope drive --device ci --ttl 7d",
			"frostline token revoke ci   (its open sessions end too)",
		},
		SeeAlso: []string{"frostline serve", "frostline help team"},
	}
	TeamPage = argparse.Page{
		Summary: "Share one box with a team",
		Body:    "Each member has their own devices, apps, data and login. Changes need sudo; a member with --admin may read the lists.",
		Usage: []string{
			"sudo frostline team add NAME [--host HOST]",
			"sudo frostline team invite NAME [--host HOST]",
			"sudo frostline team invite --revoke ID NAME",
			"sudo frostline team remove NAME [--force]",
			"sudo frostline team set NAME [--slots N] [--admin|--no-admin]",
			"sudo frostline team box --slots N [--admin NAME]",
			"frostline team ls [--devices]",
		},
		Sections: []argparse.Section{{Title: "Commands", Rows: []argparse.Row{
			{Label: "add", Text: "add a Linux account to the team and print its install line"},
			{Label: "invite", Text: "a new install line for a member, or withdraw an unused one"},
			{Label: "remove", Text: "take a member off the box"},
			{Label: "set", Text: "how many devices a member may run, and whether they may read the lists"},
			{Label: "box", Text: "the box's total of devices; makes a personal box a team box"},
			{Label: "ls", Text: "the members, or with --devices who runs what"},
		}}, {Title: "Flags", Rows: []argparse.Row{
			{Label: "--host HOST", Text: "the name or address laptops use, when the box has no tailnet"},
			{Label: "--slots N", Text: "devices at once, for one member (set) or the box (box)"},
			{Label: "--force", Text: "remove: also stop the devices the member has running"},
		}}},
		Examples: []string{
			"sudo frostline team box --slots 24 --admin ana",
			"sudo frostline team add ben",
			"sudo frostline team set ben --slots 4",
		},
		SeeAlso: []string{"frostline help team   (the steps for a new member)", "frostline serve"},
	}
	// UpdatePage is `update --help` on a machine without the kit's updater (a laptop): the box's page is the catalog's.
	UpdatePage = argparse.Page{
		Summary: "Update this laptop's frostline",
		Body: "Replaces this frostline with the build your box pins, checked against the box's key. Its kit changes only on the " +
			"box. --rollback puts back the build that was here before the last update.",
		Usage:    []string{"frostline [--context NAME] update [--rollback]"},
		Examples: []string{"frostline update", "frostline update --rollback"},
		SeeAlso:  []string{"frostline context", "frostline version"},
	}
)
