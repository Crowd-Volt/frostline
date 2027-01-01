package frontdocs

import (
	"errors"
	"slices"
	"strings"

	"frostline/api/wire"
	"frostline/cli/argparse"
	"frostline/cli/compare"
	"frostline/cli/reviewflow"
	"frostline/cli/rn"
	"frostline/schema"
)

// LoginPage, ConnectPage and ContextPage are `frostline login --help`, `frostline connect --help` and `frostline context --help`.
var (
	LoginPage = argparse.Page{
		Summary: "Log in to a box",
		Body: "Saves the box as a context on this machine, so that frostline commands here run on its devices. " +
			"An admin makes the invite with frostline team invite NAME.",
		Usage: []string{
			"frostline login INVITE|- [--address HOST:PORT] [--name NAME] [--default-device DEVICE] [--set-origin]",
			"frostline login URL --pin PIN [--core-key FP] [--name NAME] [--default-device DEVICE] [--token-file FILE]",
		},
		Sections: []argparse.Section{{Title: "Flags", Rows: []argparse.Row{
			{Label: "-", Text: "read the invite from stdin, so it is not in the process list (the installer does this)"},
			{Label: "--address HOST:PORT", Text: "where this machine reaches the box, when the invite's address does not work here"},
			{Label: "--name NAME", Text: "the context's name (default: from the box)"},
			{Label: "--default-device DEVICE", Text: "the device commands use when they name none"},
			{Label: "--set-origin", Text: "let this box update the frostline on this machine"},
			{Label: "--pin PIN", Text: "with a URL: the box's pin, from its admin"},
			{Label: "--core-key FP", Text: "with a URL: the box's key fingerprint to expect"},
			{Label: "--token-file FILE", Text: "with a URL: read the token from this file"},
		}}},
		Examples: []string{"frostline login fl-invite-XXXX --name team", "frostline context ls"},
		SeeAlso:  []string{"frostline context", "frostline help team"},
	}
	ConnectPage = argparse.Page{
		Summary: "Connect this machine to a box over ssh",
		Body: "Whoever can ssh to the box connects with one line; nothing to keep open, no port, no code. The first time, on this " +
			"machine: ssh you@BOX frostline connect you@BOX | sh. It installs the box's client at ~/.local/bin/frostline and " +
			"connects. Later boxes: frostline connect you@BOX. Calls then reach the box through ssh, and ssh is opened again by " +
			"itself when the network drops. A host of ~/.ssh/config works as typed (its port, jump host and key apply).",
		Usage: []string{"frostline connect [-p PORT] [-J JUMP] [-i KEY] [--name NAME] [--default-device DEVICE] [USER@]HOST"},
		Sections: []argparse.Section{{Title: "Flags", Rows: []argparse.Row{
			{Label: "-p PORT", Text: "the box's ssh port"},
			{Label: "-J JUMP", Text: "jump host(s), as ssh -J takes them"},
			{Label: "-i KEY", Text: "the ssh key file"},
			{Label: "--name NAME", Text: "the context's name (default: the host)"},
			{Label: "--default-device DEVICE", Text: "the device commands use when they name none"},
		}}},
		Examples: []string{"ssh you@box frostline connect you@box | sh", "frostline connect lab", "frostline context rm lab"},
		SeeAlso:  []string{"frostline context", "frostline login"},
	}
	ContextPage = argparse.Page{
		Summary: "The boxes this machine uses",
		Usage:   []string{"frostline context ls | use NAME | rm NAME", "frostline --context NAME COMMAND"},
		Sections: []argparse.Section{{Title: "Commands", Rows: []argparse.Row{
			{Label: "ls", Text: "the boxes this machine has logged in to"},
			{Label: "use NAME", Text: "send commands to this box from now on"},
			{Label: "rm NAME", Text: "forget a box (log in again to use it)"},
		}}},
		Examples: []string{"frostline context use team", "frostline --context lab up MyApp"},
		SeeAlso:  []string{"frostline login"},
	}
)

// Front is the page the front writes by hand for login, connect, context, compare, review, agent-device, appium, view, rn, mcp,
// serve, token and team; nil for any other name.
func Front(name string) *argparse.Page {
	switch name {
	case "login":
		return &LoginPage
	case "context":
		return &ContextPage
	case "connect":
		return &ConnectPage
	case "compare":
		return &compare.HelpPage
	case "review":
		return &reviewflow.HelpPage
	case "agent-device":
		return &AgentDevicePage
	case "appium":
		return &AppiumPage
	case "simctl":
		return &SimctlPage
	case "view":
		return &ViewPage
	case "rn":
		return &rn.UsagePage
	case "mcp":
		return &MCPPage
	case "serve":
		return &ServePage
	case "token":
		return &TokenPage
	case "team":
		return &TeamPage
	}
	return nil
}

// JSONAsked is --json on the line (before --): help is text otherwise, piped or not, as the CLI behind the front has it.
// FROSTLINE_OUTPUT=json does not make a help page JSON; only the agent topics (help loop, help first-hour) and an
// extension's help, which the CLI behind the front answers, honour it as well as --json.
func JSONAsked(argv []string) bool {
	return flagBeforeDashes(argv, "--json")
}

// flagBeforeDashes is flag on the line before any --; what follows -- belongs to the command, never to the front.
func flagBeforeDashes(argv []string, flag string) bool {
	for _, arg := range argv {
		if arg == "--" {
			return false
		}
		if arg == flag {
			return true
		}
	}
	return false
}

// HelpRequested is frostline_cliux.help_requested: any help flag before "--".
func HelpRequested(args []string) bool {
	return flagBeforeDashes(args, "-h") || flagBeforeDashes(args, "--help")
}

// Help is the box's human help for this line, in the one style (argparse/helpstyle.go), or "" when another route answers.
// It writes `frostline --help`, `help`, `help --all`, `help VERB` and the front's own pages (login, context, compare, rn,
// mcp, whether asked as `help NAME`, `help NAME --json` or `NAME --help`: the same page a context gives). A guide topic, an
// extension, an unknown word and every JSON form of a catalog page stay with the CLI behind the front, which answers them
// from the same catalog. shipped lists the extensions.
func Help(catalog *schema.Catalog, tokens []string, device wire.DeviceID, jsonAsked bool, opts argparse.Options, shipped func() []argparse.Row) string {
	return strings.TrimSuffix(help(catalog, tokens, string(device), jsonAsked, opts, shipped), "\n")
}

func help(catalog *schema.Catalog, tokens []string, device string, jsonAsked bool, opts argparse.Options, shipped func() []argparse.Row) string {
	if len(tokens) == 0 {
		return ""
	}
	columns, color := opts.Columns, opts.Color
	words := helpWords(tokens[1:])
	name := tokens[0]
	if name == "help" && len(words) > 0 {
		name = words[0]
	}
	// help NAME (even with --json, as through a context), rn help, and NAME --help, but not mcp skill --help, which is the
	// skill's own usage, and not simctl runtime -h, whose help build tools read as Apple's.
	asked := tokens[0] == "help" && len(words) > 0 ||
		name == "rn" && slices.Contains(tokens[1:2], "help") ||
		HelpRequested(tokens[1:]) && !slices.Equal(tokens[:min(2, len(tokens))], []string{"mcp", "skill"}) && !slices.Equal(tokens[:min(2, len(tokens))], []string{"simctl", "runtime"})
	if page := Front(name); page != nil && asked && (name != "team" || tokens[0] != "help") { // `help team` is the guide
		return page.Render(columns, color)
	}
	all := slices.Contains(tokens[1:], "--all") || slices.Contains(tokens[1:], "--help-all")
	switch {
	case jsonAsked:
		return ""
	case len(tokens) == 1 && tokens[0] == "--help-all", tokens[0] == "help" && len(words) == 0 && all:
		return argparse.All(nil, shipped(), nil, columns, color)
	case len(tokens) == 1 && slices.Contains([]string{"-h", "--help", "help"}, tokens[0]), tokens[0] == "help" && len(words) == 0:
		return top(device, shipped(), columns, color)
	case tokens[0] == "help":
		path := words[0]
		if len(words) > 1 && catalog.Parser(words[0]+" "+words[1]) != nil {
			path += " " + words[1]
		}
		grammar := catalog.Parser(path)
		if grammar == nil || words[0] == "team" || slices.Contains(schema.HelpIndex().Guides, words[0]) {
			return ""
		}
		return argparse.Help(grammar, columns, slices.Contains(tokens, "--help-all"), color)
	case tokens[0] == "update" && (HelpRequested(tokens[1:]) || flagBeforeDashes(tokens[1:], "--help-all")) && catalog.Parser("update") != nil:
		// The box's updater is Python with its own parser: its page is the catalog's, in the one style.
		return argparse.Help(catalog.Parser("update"), columns, flagBeforeDashes(tokens, "--help-all"), color)
	}
	return ""
}

// VerbHelp is `VERB --help` for a verb the front hands to the CLI behind it: the front renders the page from the catalog. Like
// Help it returns the page without its last newline, ready for a line printer.
func VerbHelp(catalog *schema.Catalog, tokens []string, opts argparse.Options) string {
	parsed, err := argparse.Parse(catalog, tokens, opts)
	if err != nil {
		return ""
	}
	return strings.TrimSuffix(parsed.Help, "\n")
}

// HelpRefusal is the usage error for `help` with an option it does not take (anything but --all, --help-all, --json, -h,
// --help and the value options --deadline and --timeout), the same error the catalog's parser gives any verb's unknown flag;
// nil for every other line. canary r24: the line was answered with the top page here and the catalog (ok) behind the front.
// The CLI behind the front refuses the same options (frostline_core.py, the help branch): keep the two lists equal.
// `help expo` and its like are refused here with the way to rn: the CLI behind the front knows no framework by name.
func HelpRefusal(catalog *schema.Catalog, tokens []string, opts argparse.Options) *argparse.UsageError {
	if len(tokens) == 0 || tokens[0] != "help" {
		return nil
	}
	var bad []string
	for i, arg := range tokens[1:] {
		if arg == "--" {
			break
		}
		name, _, _ := strings.Cut(arg, "=")
		taken := slices.Contains([]string{"-h", "--help", "--all", "--help-all", "--json", "--deadline", "--timeout"}, name)
		if strings.HasPrefix(arg, "-") && !taken && (i == 0 || tokens[i] != "--deadline" && tokens[i] != "--timeout") {
			bad = append(bad, arg)
		}
	}
	line, words := append([]string{"help"}, bad...), helpWords(tokens[1:])
	switch {
	case len(bad) != 0:
	case len(words) != 0 && argparse.NamesRN(words[0]):
		line = words[:1]
	default:
		return nil
	}
	var usage *argparse.UsageError
	if _, err := argparse.Parse(catalog, line, opts); errors.As(err, &usage) {
		return usage
	}
	return nil
}

// helpWords are the words of `help WORDS`: not a flag, nor the value of the help verb's own --deadline or --timeout.
func helpWords(args []string) []string {
	var words []string
	for i, arg := range args {
		if strings.HasPrefix(arg, "-") || (i > 0 && (args[i-1] == "--deadline" || args[i-1] == "--timeout")) {
			continue
		}
		words = append(words, arg)
	}
	return words
}

func top(device string, shipped []argparse.Row, columns int, color bool) string {
	footer := "Output is JSON when piped or with --json. Pick a device with --device NAME."
	if device != "" {
		footer = "Device: " + device + " (another: --device NAME). JSON when piped or with --json."
	}
	var names []string
	for _, row := range shipped {
		names = append(names, row.Label)
	}
	return argparse.Top(nil, columns, color, names, []string{footer}, false)
}

// ContextVerbs are the catalog's verbs a context sends to the box. It is derived from the same rule that refuses the
// others, so the list cannot drift from what runs.
func ContextVerbs(catalog *schema.Catalog) []string {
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

// Laptop is `help` (or, with all, `help --all`) through a context: what this machine runs and what the box answers through
// it, with a footer naming the context, where its commands run and how to reach the rest of the box (host: its name).
func Laptop(catalog *schema.Catalog, name, url, host string, all bool, opts argparse.Options) string {
	box := map[string]bool{}
	for _, verb := range ContextVerbs(catalog) {
		box[verb] = true
	}
	footer := []string{
		"Context: " + name + " (" + url + "). Devices run on the box; files you name upload from here.",
		"Other box commands run over ssh: ssh YOU@" + host + " frostline COMMAND. Teammates: frostline help team.",
	}
	if all {
		return argparse.All(box, nil, footer, opts.Columns, opts.Color)
	}
	return argparse.Top(box, opts.Columns, opts.Color, nil, footer, true)
}
