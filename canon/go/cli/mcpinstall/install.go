// Package mcpinstall is `frostline mcp install`: it puts Frostline's MCP server into the agent configs of the machine it
// runs on, so that Claude Code, Codex or Cursor there drives the box of a saved context, or, on the box itself, this box. It asks nothing, shows what it
// changed, and sends the box nothing.
package mcpinstall

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"os/user"
	"path/filepath"
	"slices"
	"strings"
	"syscall"

	"frostline/cli/frontdocs"
	"frostline/codemode"
	"frostline/domain/lazyre"
	"frostline/domain/nextstep"
	"frostline/domain/observe"
	"frostline/render"
	"frostline/schema"
)

const (
	serverName = "frostline"
	configEnv  = "FROSTLINE_CONFIG"
	hidden     = "(hidden)"
)

var deviceName = lazyre.New(`^[A-Za-z0-9][A-Za-z0-9-]*$`)

// ConnectLine is what `frostline mcp --connect` prints on the box: the command a member runs on their own machine.
func ConnectLine(getenv func(string) string) string {
	user := "you"
	for _, key := range []string{"FROSTLINE_CALLER", "USER"} {
		if value := getenv(key); value != "" {
			user = value
			break
		}
	}
	if user == "frostline" || !deviceName.MatchString(user) {
		user = "you"
	}
	return "frostline mcp install --device " + user
}

// OnBox is the box's own machine: its agents start `frostline mcp` here, with no context.
func OnBox(out io.Writer, getenv func(string) string, euid func() int, executable string, jsonMode bool) *Machine {
	return &Machine{Out: out, Getenv: getenv, euid: euid, Executable: executable, ContextDir: filepath.Join(getenv("HOME"), ".config", "frostline"),
		JSON: jsonMode}
}

// Machine is the caller's own: where the agents and their configs are.
type Machine struct {
	Out    io.Writer
	Getenv func(string) string
	// Tests stand in for the process and the account database; nil asks them.
	euid       func() int
	rootsHome  func() (string, error)
	Executable string // this front, as the agents will start it
	Context    string // the saved context the server connects through; "" on the box itself
	ContextDir string // where this front keeps its contexts
	Device     string // --device as the caller typed it, or ""
	JSON       bool
}

// entry is the server as every agent's config describes it.
type entry struct {
	env     map[string]string
	command string
	args    []string
}

// change is what editing one config comes to.
type change struct {
	removed, added string // the entry's old and new text, for the diff
	data           []byte
	unchanged      bool
}

type agent struct {
	edit   func([]byte, *entry) (change, error)
	skill  *file // where it reads the agent skill; Cursor reads none
	name   string
	title  string
	table  string // what the diff's hunk is about
	config file
	here   bool // this machine has the agent
}

// agents are the ones this command knows, at the places they read on this machine.
//
//   - Claude Code, user scope: .claude.json in CLAUDE_CONFIG_DIR, else in HOME; the older .config.json in its config folder
//     wins when it exists (checked against claude 2.1.332).
//   - Codex: config.toml in CODEX_HOME, else ~/.codex, and skills/NAME/SKILL.md there (checked against codex-cli 0.172.0 and,
//     for the skill, 0.177.4).
//   - Cursor, editor and CLI: ~/.cursor/mcp.json (cursor.com/docs/context/mcp).
func agents(getenv func(string) string) ([]agent, error) {
	home := getenv("HOME")
	if !filepath.IsAbs(home) {
		return nil, errors.New("HOME is not set to a folder")
	}
	folder := func(key, fallback string) (string, bool, error) {
		set := getenv(key)
		if set == "" {
			return filepath.Join(home, fallback), false, nil
		}
		abs, err := filepath.Abs(set)
		if err != nil {
			return "", false, fmt.Errorf("resolve %s: %w", key, err)
		}
		return abs, true, nil
	}
	claudeDir, claudeMoved, err := folder("CLAUDE_CONFIG_DIR", ".claude")
	if err != nil {
		return nil, err
	}
	codexDir, _, err := folder("CODEX_HOME", ".codex")
	if err != nil {
		return nil, err
	}
	claude := file{folder: home, name: ".claude.json"}
	if claudeMoved {
		claude.folder = claudeDir
	}
	if exists(filepath.Join(claudeDir, ".config.json")) {
		claude = file{folder: claudeDir, name: ".config.json"}
	}
	cursorDir := filepath.Join(home, ".cursor")
	return []agent{
		{name: "claude", title: "Claude Code", table: serversKey + "." + serverName, config: claude, edit: editJSON,
			skill: &file{folder: claudeDir, name: skillName},
			here:  exists(claudeDir) || exists(claude.path())},
		{name: "codex", title: "Codex", table: codexTable + "." + serverName, edit: editTOML,
			config: file{folder: codexDir, name: "config.toml"}, skill: &file{folder: codexDir, name: skillName}, here: exists(codexDir)},
		{name: "cursor", title: "Cursor", table: serversKey + "." + serverName, edit: editJSON,
			config: file{folder: cursorDir, name: "mcp.json"}, here: exists(cursorDir)},
	}, nil
}

func exists(path string) bool {
	_, err := os.Lstat(path)
	return !errors.Is(err, fs.ErrNotExist)
}

func usage(message string) error {
	return &frontdocs.Refusal{Kind: render.ClientUsage, Message: message, Next: nextstep.Help("mcp install")}
}

type options struct {
	clients []string
	// folders are the folders besides the agent's working folder its tools read from (Xcode's DerivedData for the app tool, say),
	// as the person named them here: written into the entry's own arguments, so no tool call or agent can name another
	folders []string
	dryRun  bool
	diff    bool // the terminal report also shows each entry's old and new lines
}

func parse(args []string) (options, error) {
	var o options
	for i := 0; i < len(args); i++ {
		flag, value, inline := strings.Cut(args[i], "=")
		switch {
		case args[i] == "--dry-run":
			o.dryRun = true
		case args[i] == "--diff":
			o.diff = true
		case flag == "--client" && (inline || i+1 < len(args)):
			if !inline {
				i++
				value = args[i]
			}
			if !slices.Contains([]string{"claude", "codex", "cursor"}, value) {
				return o, usage("--client is claude, codex or cursor, not " + fmt.Sprintf("%q", value))
			}
			o.clients = append(o.clients, value)
		case flag == codemode.FolderFlag && (inline || i+1 < len(args)):
			if !inline {
				i++
				value = args[i]
			}
			o.folders = append(o.folders, value)
		default:
			return o, usage("mcp install takes --client, --device, --folder, --dry-run and --diff, not " + args[i])
		}
	}
	return o, nil
}

// choose is the named agents or, with none named, every agent this machine has.
func (m *Machine) choose(all []agent, o options) ([]agent, error) {
	var chosen []agent
	for i := range all {
		if slices.Contains(o.clients, all[i].name) || len(o.clients) == 0 && all[i].here {
			chosen = append(chosen, all[i])
		}
	}
	if len(chosen) == 0 {
		each := make([]nextstep.Step, 0, len(all))
		for i := range all {
			o.clients = []string{all[i].name}
			each = append(each, m.again(o))
		}
		return nil, &frontdocs.Refusal{Kind: render.ClientUsage,
			Message: "found no Claude Code, Codex or Cursor config on this machine; name the one you use",
			Next:    each[0].Or(each[1:]...)}
	}
	return chosen, nil
}

// again is this call as it was typed, with the options of o: a next step keeps the box, the device and the folders of the entry.
func (m *Machine) again(o options) nextstep.Step {
	var words []string
	if m.Context != "" {
		words = append(words, "--context", m.Context)
	}
	words = append(words, "mcp", "install")
	for _, client := range o.clients {
		words = append(words, "--client", client)
	}
	if m.Device != "" {
		words = append(words, "--device", m.Device)
	}
	for _, folder := range o.folders {
		words = append(words, codemode.FolderFlag, folder)
	}
	if o.dryRun {
		words = append(words, "--dry-run")
	}
	return nextstep.Frostline(words...)
}

func (m *Machine) entry(folders []string) *entry {
	want := &entry{command: m.Executable, args: []string{"--context", m.Context, "mcp"}}
	if m.Context == "" { // on the box: the agent's server is this box's own
		want.args = []string{"mcp"}
	}
	if m.Device != "" {
		want.args = append(want.args, "--device", m.Device)
	}
	for _, root := range folders {
		want.args = append(want.args, codemode.FolderFlag, root)
	}
	// An agent starts the server with its own environment. Contexts kept anywhere but the default are named in the entry.
	if m.ContextDir != filepath.Join(m.Getenv("HOME"), ".config", "frostline") {
		want.env = map[string]string{configEnv: m.ContextDir}
	}
	return want
}

// result is one file in the report.
type result struct {
	Agent  string `json:"client"`
	Kind   string `json:"kind"` // "config" or "skill"
	Path   string `json:"path"`
	Change string `json:"change"` // "added", "updated", "unchanged" or "skipped"
	Diff   string `json:"diff,omitempty"`
	Note   string `json:"note,omitempty"`
	title  string // the agent's name in the terminal report
}

type write struct {
	to   file
	data []byte
	old  content
}

// Install answers `frostline mcp install ARGS`. Every config is read and edited, and every new file staged, before any is
// renamed into place, so one that cannot be changed safely leaves all of them as they were.
func (m *Machine) Install(args []string) error {
	o, err := parse(args)
	if err != nil {
		return err
	}
	if m.Device != "" && !deviceName.MatchString(m.Device) {
		return usage("a device name has only letters, digits and dashes")
	}
	if !filepath.IsAbs(m.Executable) || !filepath.IsAbs(m.ContextDir) {
		return &frontdocs.Refusal{Kind: render.ClientPublication, Message: "could not resolve where this frostline and its contexts are", Next: nextstep.Words("start Frostline by its full path")}
	}
	for i, root := range o.folders {
		absolute, absErr := filepath.Abs(root)
		if absErr == nil {
			absErr = codemode.CheckFolder(absolute, codemode.Home(m.Getenv))
		}
		resolved := absolute
		if absErr == nil {
			resolved, absErr = filepath.EvalSymlinks(absolute) // written resolved: a link changed later moves no root
		}
		if absErr != nil {
			return usage(codemode.FolderFlag + " " + root + ": " + absErr.Error())
		}
		o.folders[i] = resolved
	}
	all, err := agents(m.Getenv)
	if err != nil {
		return usage(err.Error())
	}
	root := m.isRoot()
	if root {
		if err = m.rootsOwnHome(m.Getenv("HOME")); err != nil {
			return m.refuseSudo(o, err)
		}
	}
	chosen, err := m.choose(all, o)
	if err != nil && o.dryRun && len(o.clients) == 0 {
		chosen, err = all, nil // a dry run on a machine with no agent config shows what each --client would write
	}
	if err != nil {
		return err
	}
	if root {
		if err = rootsOwnFolders(chosen); err != nil {
			return m.refuseSudo(o, err)
		}
	}
	results, writes, err := plan(chosen, m.entry(o.folders))
	if err != nil {
		return err
	}
	if !o.dryRun {
		preview := o
		preview.dryRun = true
		if err := apply(writes, m.again(preview).Hint("it shows what would change, and writes nothing")); err != nil {
			return err
		}
	}
	return m.report(results, o, len(writes) > 0)
}

func (m *Machine) isRoot() bool {
	if m.euid != nil {
		return m.euid() == 0
	}
	return os.Geteuid() == 0
}

// rootsOwnHome fails unless HOME is the folder the account database gives root, and root's. `sudo -E`, or a sudo that keeps
// HOME, leaves it the user's: what root makes there is root's, and the user's agents cannot read it.
func (m *Machine) rootsOwnHome(home string) error {
	lookup := m.rootsHome
	if lookup == nil {
		lookup = func() (string, error) {
			account, err := user.LookupId("0")
			if err != nil {
				return "", fmt.Errorf("look up root: %w", err)
			}
			return account.HomeDir, nil
		}
	}
	theirs, err := lookup()
	if err != nil {
		return fmt.Errorf("cannot tell where root's home is: %w", err)
	}
	here, hereErr := os.Stat(home)
	there, thereErr := os.Stat(theirs)
	if hereErr != nil || thereErr != nil || !os.SameFile(here, there) || !ownedByRoot(here) {
		return fmt.Errorf("HOME (%s) is not root's own home", home)
	}
	return nil
}

// rootsOwnFolders fails when root would write where another user's files are: CODEX_HOME or CLAUDE_CONFIG_DIR can name such
// a folder while HOME is root's.
func rootsOwnFolders(chosen []agent) error {
	for _, a := range chosen {
		files := []file{a.config}
		if a.skill != nil {
			files = append(files, *a.skill)
		}
		for _, f := range files {
			dir := filepath.Dir(f.path())
			info, err := os.Stat(dir)
			for errors.Is(err, fs.ErrNotExist) && dir != filepath.Dir(dir) {
				dir = filepath.Dir(dir)
				info, err = os.Stat(dir)
			}
			if err != nil || info == nil || !ownedByRoot(info) {
				return fmt.Errorf("%s is not root's folder", dir)
			}
		}
	}
	return nil
}

func ownedByRoot(info fs.FileInfo) bool {
	stat, ok := info.Sys().(*syscall.Stat_t)
	return ok && stat.Uid == 0
}

func (m *Machine) refuseSudo(o options, cause error) error {
	return &frontdocs.Refusal{Kind: render.ClientUsage,
		Message: "running as root, and " + cause.Error() + ": run frostline mcp install as yourself, not with sudo. Nothing was written",
		Next:    m.again(o).Hint("as yourself, not with sudo")}
}

// apply stages every file, checks that none changed, and only then renames them into place. failed is the next step when that does not work.
func apply(writes []write, failed nextstep.Step) error {
	ready := make([]*staged, 0, len(writes))
	defer func() {
		for _, s := range slices.Backward(ready) { // newest first: its folders may be inside an older one's
			s.discard()
		}
	}()
	for _, w := range writes {
		s, err := w.to.stage(w.old, w.data)
		if err != nil {
			return refuseWrite(err, nil, nil, failed)
		}
		ready = append(ready, s)
	}
	for _, s := range ready {
		if err := s.unchanged(); err != nil {
			return refuseWrite(err, nil, nil, failed)
		}
	}
	return commit(ready, failed)
}

// commit renames the staged files into place. No rename covers two files, so a failure after the first one says which
// files have the new text and which do not.
func commit(ready []*staged, failed nextstep.Step) error {
	for i, s := range ready {
		if err := s.commit(); err != nil {
			return refuseWrite(err, ready[:i], ready[i:], failed)
		}
	}
	return nil
}

func refuseWrite(cause error, written, left []*staged, next nextstep.Step) error {
	paths := func(files []*staged) string {
		out := make([]string, len(files))
		for i, s := range files {
			out[i] = s.to.path()
		}
		return strings.Join(out, ", ")
	}
	message := "could not write: " + cause.Error() + ". Nothing was written"
	if len(written) > 0 {
		message = "could not write: " + cause.Error() + ". Written: " + paths(written) + ". Not written: " + paths(left)
	}
	return &frontdocs.Refusal{Kind: render.ClientPublication, Message: message, Next: next}
}

func plan(chosen []agent, want *entry) ([]result, []write, error) {
	var results []result
	var writes []write
	for _, a := range chosen {
		old, err := a.config.read()
		var c change
		if err == nil {
			c, err = a.edit(old.data, want)
			if err == nil && !c.unchanged {
				err = old.editable()
			}
			if err != nil {
				err = fmt.Errorf("%s %w", a.config.path(), err)
			}
		}
		if err != nil {
			return nil, nil, refuseConfig(&a, want, err)
		}
		r := result{Agent: a.name, Kind: "config", Path: a.config.path(), Change: "unchanged", title: a.title}
		if !c.unchanged {
			r.Change, r.Diff = "added", diff(a.config.path(), a.table, c.removed, c.added)
			if c.removed != "" {
				r.Change = "updated"
			}
			writes = append(writes, write{to: a.config, old: old, data: c.data})
		}
		results = append(results, r)
		if a.skill == nil {
			continue
		}
		r, w := planSkill(a.name, *a.skill)
		r.title = a.title
		results = append(results, r)
		if w != nil {
			writes = append(writes, *w)
		}
	}
	return results, writes, nil
}

// planSkill is the agent skill's file. One that cannot be replaced safely (a link out of the config folder, as some dotfile
// setups have, or a read-only file) does not stop the server's entry: the report says how to install the skill there.
func planSkill(client string, to file) (result, *write) {
	r := result{Agent: client, Kind: "skill", Path: to.path(), Change: "unchanged"}
	skip := func(why string) (result, *write) {
		r.Change, r.Note = "skipped", why+"; install it there yourself with frostline mcp skill --install --dir "+observe.ShellQuote(filepath.Dir(to.path()))
		return r, nil
	}
	old, err := to.read()
	if err != nil {
		return skip(err.Error())
	}
	text := []byte(schema.AgentSkillText())
	if old.exists && bytes.Equal(old.data, text) {
		return r, nil
	}
	if err := old.editable(); err != nil {
		return skip(to.path() + " " + err.Error())
	}
	r.Change = "added"
	if old.exists {
		r.Change = "updated"
	} else {
		old.mode = 0o644 // not a secret, and `mcp skill --install` writes it so
	}
	return r, &write{to: to, old: old, data: text}
}

func refuseConfig(a *agent, want *entry, cause error) error {
	var byHand string
	if a.config.name == "config.toml" {
		if c, err := editTOML([]byte{}, want); err == nil {
			byHand = c.added
		}
	} else if text, err := renderJSON(want, nil, "", "  "); err == nil {
		byHand = quoteJSON(serversKey) + ": {" + quoteJSON(serverName) + ": " + text + "}"
	}
	return &frontdocs.Refusal{Kind: render.ClientPublication,
		Message: a.title + ": " + cause.Error() + ". Nothing was written. To add the server yourself, put this in " + a.config.path() + ":\n" + byHand,
		Next:    nextstep.Words("fix the file and run this again, or pick the other agents with --client")}
}

// diff shows the entry's old and new lines. The rest of the file is not part of it: it does not change, and an agent's
// config holds other servers' keys.
func diff(path, table, removed, added string) string {
	var out strings.Builder
	fmt.Fprintf(&out, "--- %s\n+++ %s\n@@ %s @@\n", path, path, table)
	mark := func(sign, text string) {
		if text == "" {
			return
		}
		lines := strings.Split(strings.ReplaceAll(text, "\r", ""), "\n")
		// A JSON entry's lines stand where it does in the file; the diff takes that indentation off.
		last := lines[len(lines)-1]
		indent := ""
		if strings.TrimSpace(last) == "}" {
			indent = strings.TrimSuffix(last, "}")
		}
		for _, line := range lines {
			out.WriteString(sign + strings.TrimPrefix(line, indent) + "\n")
		}
	}
	mark("-", removed)
	mark("+", added)
	return out.String()
}

// line is one file in the terminal report, its path from ~ when it is under home.
func (r *result) line(home string, dryRun bool) string {
	what := r.Change
	changed := what == "added" || what == "updated"
	if dryRun && changed {
		what = "would be " + what
	}
	label := r.title
	switch {
	case r.Kind == "skill":
		label += " skill"
	case changed && dryRun:
		what = serverName + " " + what
	case changed:
		what += " " + serverName
	}
	path := r.Path
	if rest, under := strings.CutPrefix(path, filepath.Clean(home)+string(filepath.Separator)); under {
		path = "~/" + rest
	}
	return label + ": " + what + " (" + path + ")\n"
}

// whoHas says which agent has what after the install: the tools and the skill, or the tools alone.
func whoHas(results []result) string {
	var both, tools []string
	for i := range results {
		if results[i].Kind != "config" {
			continue
		}
		if i+1 < len(results) && results[i+1].Kind == "skill" && results[i+1].Change != "skipped" {
			both = append(both, results[i].title)
		} else {
			tools = append(tools, results[i].title)
		}
	}
	var said []string
	for _, group := range []struct {
		what  string
		names []string
	}{{"Frostline's tools and skill", both}, {"the tools only", tools}} {
		if n := len(group.names); n > 0 {
			names, have := strings.Join(group.names, ", "), " has "
			if n > 1 {
				names, have = strings.Join(group.names[:n-1], ", ")+" and "+group.names[n-1], " have "
			}
			said = append(said, names+have+group.what)
		}
	}
	return strings.Join(said, "; ")
}

func (m *Machine) report(results []result, o options, changes bool) error {
	dryRun := o.dryRun
	message := whoHas(results)
	if dryRun {
		message = "" // nobody has anything yet
	}
	step := nextstep.Words("restart the agent, or reload its MCP servers; it then has Frostline's execute and search")
	switch {
	case !changes:
		step = nextstep.Words("nothing to change: the agents here already have this entry")
	case dryRun:
		write := o
		write.dryRun = false
		step = m.again(write).Hint("it writes these changes")
	}
	next := step.Said("")
	if m.JSON {
		enc := json.NewEncoder(m.Out)
		enc.SetEscapeHTML(false)
		if err := enc.Encode(struct {
			Command string `json:"cmd"`
			Message string `json:"message,omitempty"`
			Context string `json:"context"`
			Device  string `json:"device,omitempty"`
			nextstep.Said
			Files  []result `json:"files"`
			DryRun bool     `json:"dry_run"`
			OK     bool     `json:"ok"`
		}{"mcp install", message, m.Context, m.Device, next, results, dryRun, true}); err != nil {
			return fmt.Errorf("print the result: %w", err)
		}
		return nil
	}
	var out strings.Builder
	if dryRun {
		out.WriteString("Dry run: nothing is written.\n")
	}
	for i := range results {
		r := &results[i]
		out.WriteString(r.line(m.Getenv("HOME"), dryRun))
		if r.Note != "" {
			out.WriteString("  " + r.Note + "\n")
		}
		if o.diff {
			out.WriteString(r.Diff)
		}
	}
	if changes && !dryRun {
		next = nextstep.Words("restart the agents; they then have Frostline's tools").Said("")
	}
	if message != "" {
		out.WriteString(message + ".\n")
	}
	out.WriteString(strings.Join(next.Lines(), "\n") + "\n")
	if _, err := io.WriteString(m.Out, out.String()); err != nil {
		return fmt.Errorf("print: %w", err)
	}
	return nil
}
