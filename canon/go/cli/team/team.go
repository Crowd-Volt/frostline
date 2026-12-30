// Package team is `frostline team`: the root and administrator front of a team box. Every change is an operation of the arbiter, the
// root service behind /run/frostline-nsd/nsd.sock (cli/arbiter), which learns who is asking from the kernel; the front only says plainly
// that changes need root, and prints the invite the member's own front minted.
package team

import (
	"context"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/netip"
	"os"
	"os/user"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"syscall"

	"frostline/api/https"
	"frostline/api/invitecode"
	"frostline/api/wire"
	"frostline/cli/arbiter"
	"frostline/cli/remote"
	"frostline/cli/servebox"
	"frostline/domain/nextstep"
	"frostline/render"
)

// Usage is the one line of the verb's forms.
const Usage = "frostline team add NAME [--host HOST] | invite NAME [--host HOST] | invite --revoke ID NAME | remove NAME [--force] | " +
	"ls [--devices] | set NAME [--slots N] [--admin|--no-admin] | box --slots N [--admin NAME]"

// maxTeamSlots bounds a slot cap the front accepts; the arbiter holds the real limits.
const maxTeamSlots = 1000

// Asker is what the team verbs ask of the arbiter (cli/arbiter.Client in production).
type Asker interface {
	TeamLs(ctx context.Context) (arbiter.Listing, error)
	TeamAdd(ctx context.Context, name string) (arbiter.Member, error)
	TeamRemove(ctx context.Context, name string, force, wait bool) (arbiter.Removed, error)
	TeamSetMember(ctx context.Context, name string, slots *int, admin *bool) (arbiter.Member, error)
	TeamSetBox(ctx context.Context, boxSlots int, first string) (arbiter.Box, error)
	TeamEnroll(ctx context.Context, name, action, value string) (json.RawMessage, error)
	Devices(ctx context.Context, all bool) ([]arbiter.Device, error)
}

// teamOutcome is what `team add` and `team invite` print: the invite is shown here and nowhere else.
type teamOutcome struct {
	Name    string `json:"name"`
	Serve   string `json:"serve"`
	Invite  string `json:"invite,omitempty"` // flinv4 for `frostline login` in tools; a person gets Install
	Install string `json:"install,omitempty"`
	Code    string `json:"code,omitempty"` // the one secret in Install, as printed (XXXX-XXXX)
	ID      string `json:"id,omitempty"`
	Port    int    `json:"port"`
	Expires int64  `json:"expires,omitempty"`
	joined  bool   // an account new on the team: its first phone takes longer
}

// teamCall is one parsed `frostline team ...`.
type teamCall struct {
	slots    *int
	admin    *bool
	boxSlots *int
	verb     string // add, invite, revoke, remove, ls, set, box
	name     string
	host     string
	id       string
	first    string // box --admin NAME
	force    bool
	devices  bool
}

// mutates reports a call that changes the team: root's alone.
func (c *teamCall) mutates() bool { return c.verb != "ls" }

// Env is what the verbs take from the front.
type Env struct {
	// Owner is what `_connect` takes beyond the rest (nil takes this machine's own).
	Owner *Owner
	// Kit is the kit this front belongs to: `_connect client` and the installer read its client builds.
	Kit      string
	Out, Err io.Writer
	Asker    Asker // nil asks the arbiter at its socket
	// Fail writes a command error the way the front does and returns the exit code.
	Fail func(kind render.ClientErrorKind, message string, next nextstep.Step, code int) int
	// Interfaces lists the box's interface addresses (servebox.SystemInterfaces).
	Interfaces func() (map[string][]netip.Addr, error)
	Admin      *servebox.Admin
	// Processes is how many processes an account runs here (nil counts them).
	Processes func(name string) int
	// Origin is where the call was made from: only a direct shell (wire.OriginCLI) mints an owner's invite, and a gated
	// origin (an MCP or Code Mode child, a forced ssh command, serve) neither changes nor lists a team.
	Origin wire.Origin
	Euid   int // the effective uid: changes are root's
}

// run is one call of the verb.
type run struct {
	*Env
	asker Asker
	words []string // the call's own, after `team`
	json  bool
}

// Route answers the words of this package: `team ...`, and the box's side of `frostline connect` (`_connect ...`).
func Route(ctx context.Context, env *Env, tokens []string, jsonMode bool) int {
	if len(tokens) > 0 && tokens[0] == "_connect" {
		return Connect(ctx, env, tokens[1:])
	}
	if len(tokens) > 0 {
		tokens = tokens[1:] // the word `team`
	}
	return Run(ctx, env, tokens, jsonMode)
}

// Run is `frostline team ...` for args (the words after `team`): root (and, for `ls`, an administrator member) from a direct shell
// makes members and prints their invites. Its result is the exit code. A gated origin may neither change nor list a team.
func Run(ctx context.Context, env *Env, args []string, jsonMode bool) int {
	r := &run{Env: env, asker: env.Asker, words: args, json: jsonMode}
	if r.asker == nil {
		r.asker = &arbiter.Client{}
	}
	if r.Origin.Restricted() && r.Origin != wire.OriginExtension {
		return r.Fail(render.ClientPermission, "team changes and invites require a direct shell as your Unix account", teamHelp(), 2)
	}
	call, problem := parseTeam(args)
	if problem != "" {
		return r.Fail(render.ClientUsage, problem, teamHelp(), 2)
	}
	if call.mutates() && r.Euid != 0 {
		return r.Fail(render.ClientPermission, "team changes need root: "+rootCommand(&call), r.asRoot(&call), 2)
	}
	switch call.verb {
	case "ls":
		return r.list(ctx, &call)
	case "remove":
		return r.remove(ctx, &call)
	case "revoke":
		return r.revoke(ctx, &call)
	case "set":
		return r.set(ctx, &call)
	case "box":
		return r.box(ctx, &call)
	default:
		return r.invite(ctx, &call)
	}
}

// rootCommand is the call as root would type it.
func rootCommand(c *teamCall) string {
	switch c.verb {
	case "revoke":
		return "frostline team invite --revoke " + c.id + " " + c.name
	case "box":
		return "frostline team box --slots N"
	case "set":
		return "frostline team set " + c.name
	default:
		return "frostline team " + c.verb + " " + c.name
	}
}

// parseTeam reads the words after `team`; a non-empty problem is a usage message.
func parseTeam(args []string) (teamCall, string) {
	if len(args) == 0 {
		return teamCall{}, "usage: " + Usage
	}
	call := teamCall{verb: args[0]}
	rest := args[1:]
	switch call.verb {
	case "add", "invite", "remove", "ls", "set", "box":
	default:
		return teamCall{}, fmt.Sprintf("team has no %q: %s", clipWord(call.verb), Usage)
	}
	for i := 0; i < len(rest); i++ {
		word := rest[i]
		key, inline, hasInline := strings.Cut(word, "=")
		value := func() (string, bool) {
			if hasInline {
				return inline, true
			}
			if i+1 < len(rest) {
				i++
				return rest[i], true
			}
			return "", false
		}
		switch {
		case key == "--host" && (call.verb == "add" || call.verb == "invite"):
			v, ok := value()
			if !ok || v == "" || call.host != "" {
				return teamCall{}, "--host takes one host name or address"
			}
			call.host = v
		case key == "--revoke" && call.verb == "invite":
			v, ok := value()
			if !ok || v == "" || call.id != "" {
				return teamCall{}, "--revoke takes one invite id"
			}
			call.id, call.verb = v, "revoke"
		case key == "--force" && !hasInline && call.verb == "remove":
			call.force = true
		case key == "--devices" && !hasInline && call.verb == "ls":
			call.devices = true
		case key == "--slots" && (call.verb == "set" || call.verb == "box"):
			v, ok := value()
			n, err := strconv.Atoi(v)
			if !ok || err != nil || n < 0 || n > maxTeamSlots || call.slots != nil || call.boxSlots != nil {
				return teamCall{}, fmt.Sprintf("--slots takes a number from 0 to %d", maxTeamSlots)
			}
			if call.verb == "box" {
				call.boxSlots = &n
			} else {
				call.slots = &n
			}
		case key == "--admin" && !hasInline && call.verb == "set" && call.admin == nil:
			yes := true
			call.admin = &yes
		case key == "--no-admin" && !hasInline && call.verb == "set" && call.admin == nil:
			no := false
			call.admin = &no
		case key == "--admin" && call.verb == "box" && call.first == "":
			v, ok := value()
			if !ok || !servebox.AccountRE.MatchString(v) {
				return teamCall{}, "--admin takes the account that becomes the team's first administrator"
			}
			call.first = v
		case strings.HasPrefix(word, "-") || call.name != "" || call.verb == "ls" || call.verb == "box":
			return teamCall{}, fmt.Sprintf("unexpected %q: %s", clipWord(word), Usage)
		default:
			call.name = word
		}
	}
	problem := teamProblem(&call)
	return call, problem
}

func clipWord(s string) string { return s[:min(len(s), 40)] }

// teamProblem says what a parsed call lacks.
func teamProblem(c *teamCall) string {
	needsName := c.verb != "ls" && c.verb != "box"
	switch {
	case needsName && c.name == "":
		return "usage: " + Usage
	case needsName && !servebox.AccountRE.MatchString(c.name):
		return fmt.Sprintf("%q is not an account name", clipWord(c.name))
	case c.verb == "revoke" && c.id == "":
		return "usage: " + Usage
	case c.verb == "set" && c.slots == nil && c.admin == nil:
		return "team set needs --slots N, --admin or --no-admin"
	case c.verb == "box" && c.boxSlots == nil:
		return "team box needs --slots N"
	}
	return ""
}

func teamHelp() nextstep.Step { return nextstep.Frostline("team", "--help") }

// again is the call as it was typed, as root where it changes the team.
func (r *run) again() nextstep.Step {
	words := append([]string{"team"}, r.words...)
	if len(r.words) != 0 && r.words[0] == "ls" {
		return nextstep.Frostline(words...)
	}
	return nextstep.Program("sudo", append([]string{"frostline"}, words...)...)
}

// asRoot is the call for sudo, as it works on this box: an invite that needs --host here has it.
func (r *run) asRoot(call *teamCall) nextstep.Step {
	if call.host == "" && (call.verb == "add" || call.verb == "invite") {
		if _, err := r.inviteHost(r.Interfaces); errors.Is(err, errLoopback) {
			return r.overSSH()
		}
	}
	return r.again()
}

// overSSH is the invite of this call with the address that a laptop uses through an ssh tunnel.
func (r *run) overSSH() nextstep.Step {
	return nextstep.Program("sudo", append(append([]string{"frostline", "team"}, r.words...), "--host", tunnelHost)...).
		Hint("the laptop then comes over ssh; for a laptop on your network put this box's address there into " + servebox.ListenPath + " first")
}

// next is what to do after the arbiter refused with code.
func (r *run) next(code string) nextstep.Step {
	switch code {
	case arbiter.CodeNoTeam:
		return teamHelp().Hint("a one-person box has no team: your own laptop joins it with connect; team box makes it a team box")
	case arbiter.CodeMemberBusy: // --force would end the member's devices under them
		return nextstep.Frostline("team", "ls", "--devices").Hint("the member's devices are up: ask them to end those; --force removes the member and ends them")
	case arbiter.CodeOneAccount: // the same call would be refused again
		return nextstep.Words("make the team on another machine: a virtual or a real one, or a container whose store is on a tmpfs")
	case arbiter.CodeNotMember:
		return nextstep.Words("ask an administrator of the box to add you to its team")
	}
	return r.again()
}

// failed reports an arbiter error as a command error: the service's own line, and what to try.
func (r *run) failed(err error) int {
	var refusal *arbiter.Refusal
	switch {
	case errors.As(err, &refusal):
		return r.Fail(render.ClientPermission, refusal.Message, r.next(refusal.Code), 1)
	case errors.Is(err, arbiter.ErrUnreachable):
		return r.Fail(render.ClientPermission, err.Error(), nextstep.Program("systemctl", "status", "frostline-nsd.socket"), 1)
	default:
		return r.Fail(render.ClientPermission, err.Error(), nextstep.Step{}, 1)
	}
}

// withHost is the next step of an invite that needs the address a laptop reaches the box at.
func withHost() nextstep.Step {
	return teamHelp().Hint("give the box's name or address, as a laptop reaches it, with --host")
}

// teamList prints one line for each member and, with --devices, the live devices of each.
func (r *run) list(ctx context.Context, call *teamCall) int {
	asker := r.asker
	listing, err := asker.TeamLs(ctx)
	if err != nil {
		return r.failed(err)
	}
	var devices []arbiter.Device
	if call.devices {
		if devices, err = asker.Devices(ctx, true); err != nil {
			return r.failed(err)
		}
	}
	warning := r.serveWarning()
	if r.json {
		reply := struct {
			LendingOff   string           `json:"lending_off,omitempty"`
			ServeWarning string           `json:"serve_warning,omitempty"`
			Members      []arbiter.Member `json:"members"`
			Devices      []arbiter.Device `json:"devices,omitempty"`
			BoxSlots     int              `json:"box_slots"`
			BoxHeld      int              `json:"box_held"`
		}{listing.LendingOff, warning, listing.Members, devices, listing.BoxSlots, listing.BoxHeld}
		if reply.Members == nil {
			reply.Members = []arbiter.Member{}
		}
		_ = json.NewEncoder(r.Out).Encode(reply)
		return 0
	}
	width := 0
	for i := range listing.Members {
		width = max(width, len(listing.Members[i].Name))
	}
	_, _ = fmt.Fprintf(r.Out, "box  slots %d/%d  members %d\n", listing.BoxHeld, listing.BoxSlots, len(listing.Members))
	for i := range listing.Members {
		m := &listing.Members[i]
		role := "member"
		if m.Admin {
			role = "admin"
		}
		_, _ = fmt.Fprintf(r.Out, "%-*s  port %d  slots %d/%d  %-6s  serve %s\n", width, m.Name, m.Port, m.Held, m.Slots, role, orWord(m.Serve, "unknown"))
		for _, d := range devices {
			if d.Member == m.Name {
				_, _ = fmt.Fprintf(r.Out, "  %s  pid %d  %s  %s\n", d.Device, d.PID, sinceText(d.Since), d.Kind)
			}
		}
	}
	if listing.LendingOff != "" {
		_, _ = fmt.Fprintf(r.Out, "memory  lending off (%s): every member's ceiling is its share; run install.sh --team again\n", listing.LendingOff)
	}
	if warning != "" {
		_, _ = fmt.Fprintf(r.Out, "serve   warning: %s\n", warning)
	}
	return 0
}

func orWord(s, fallback string) string {
	if s == "" {
		return fallback
	}
	return s
}

func sinceText(t arbiter.Instant) string {
	if t.IsZero() {
		return "since unknown"
	}
	return "since " + t.UTC().Format("2006-01-02 15:04 MST")
}

// processesOf is how many processes the account runs on this machine, 0 where nobody can say.
func processesOf(name string) int {
	account, err := user.Lookup(name)
	if err != nil {
		return 0
	}
	folders, _ := filepath.Glob("/proc/[0-9]*") //nolint:errcheck // a fixed pattern
	n := 0
	for _, folder := range folders {
		if info, err := os.Stat(folder); err == nil {
			if owner, ok := info.Sys().(*syscall.Stat_t); ok && strconv.FormatUint(uint64(owner.Uid), 10) == account.Uid {
				n++
			}
		}
	}
	return n
}

func (r *run) remove(ctx context.Context, call *teamCall) int {
	count := r.Processes
	if count == nil {
		count = processesOf
	}
	running := count(call.name)
	if running > 0 { // said before it is done: the devices are the smaller part of what ends
		_, _ = fmt.Fprintf(r.Err, "frostline: team remove %s: this ends everything that %s runs on this machine, not only devices: %d processes now\n",
			call.name, call.name, running)
	}
	removed, err := r.asker.TeamRemove(ctx, call.name, call.force, false)
	var busy *arbiter.Refusal
	if errors.As(err, &busy) && busy.Code == arbiter.CodeTeamBusy { // REV-SEC-2532 L3: say why it waits, then wait
		_, _ = fmt.Fprintf(r.Err, "frostline: team remove %s: waiting: %s\n", call.name, busy.Message)
		removed, err = r.asker.TeamRemove(ctx, call.name, call.force, true)
	}
	if err != nil {
		return r.failed(err)
	}
	code := 0
	if len(removed.Problems) > 0 { // off the team, but something of the account's is left on the box: the admin must hear it
		code = 1
	}
	removed.Ended.Processes = running
	if r.json {
		_ = json.NewEncoder(r.Out).Encode(removed)
		return code
	}
	invites := map[string]string{arbiter.InvitesWithdrawn: "; its unused invites are withdrawn"}[removed.Invites]
	_, _ = fmt.Fprintf(r.Out, "%s: serve stopped, %d devices ended and with them all that it ran (%d processes), off the team (its home and state stay; tokens stay unusable until it is added again%s)\n",
		call.name, removed.Ended.Devices, running, invites)
	if removed.Invites == arbiter.InvitesKept { // nothing went wrong: the exit stays 0
		_, _ = fmt.Fprintf(r.Err, "frostline: team remove %s: its core did not withdraw its unused invites (it does not run, or it did not answer), so they are withdrawn when it is added again\n", call.name)
	}
	for _, problem := range removed.Problems {
		_, _ = fmt.Fprintf(r.Err, "frostline: team remove %s: left behind: %s\n", call.name, problem)
	}
	return code
}

func (r *run) set(ctx context.Context, call *teamCall) int {
	member, err := r.asker.TeamSetMember(ctx, call.name, call.slots, call.admin)
	if err != nil {
		return r.failed(err)
	}
	if r.json {
		_ = json.NewEncoder(r.Out).Encode(member)
		return 0
	}
	_, _ = fmt.Fprintf(r.Out, "%s: slots %d, %s\n", call.name, member.Slots, map[bool]string{true: "admin", false: "member"}[member.Admin])
	return 0
}

func (r *run) box(ctx context.Context, call *teamCall) int {
	box, err := r.asker.TeamSetBox(ctx, *call.boxSlots, call.first)
	if err != nil {
		return r.failed(err)
	}
	slots := box.Slots
	if strings.HasPrefix(box.Processes, "failed") { // the team is made; its members can still see each other's processes
		_, _ = fmt.Fprintf(r.Err, "frostline: team box: /proc is not hidden between members (%s); fix it, then run the kit's installer again (its team sync hides /proc)\n",
			box.Processes)
	}
	if r.json {
		reply := map[string]any{"box_slots": slots}
		if call.first != "" {
			reply["admin"] = call.first
		}
		if box.Processes != "" {
			reply["processes"] = box.Processes
		}
		_ = json.NewEncoder(r.Out).Encode(reply)
		return 0
	}
	if call.first != "" {
		add := "sudo frostline team add NAME"
		if _, err = r.inviteHost(r.Interfaces); errors.Is(err, errLoopback) {
			add += " --host " + tunnelHost
		}
		_, _ = fmt.Fprintf(r.Out, "team box: %d slots, %s is its first administrator; add members with: %s\n", slots, call.first, add)
		return 0
	}
	_, _ = fmt.Fprintf(r.Out, "team box: %d slots\n", slots)
	return 0
}

// teamInvite is `team add` and `team invite`. Both run the arbiter's idempotent add (REVIEW-1712 S1): a member's serve is switched
// on when its first invite is made, and only then, so an invite for a member whose serve an admin switched off switches it on
// again. Both end the same way: the member's own front mints a one-time code for NAME and this front prints it as an invite once.
func (r *run) invite(ctx context.Context, call *teamCall) int {
	name, host := call.name, call.host
	if host == "" { // before anything changes: a box that cannot name itself makes no member
		var err error
		if host, err = r.inviteHost(r.Interfaces); err != nil {
			next := withHost()
			if errors.Is(err, errLoopback) {
				next = r.overSSH()
			}
			return r.Fail(render.ClientUsage, err.Error(), next, 2)
		}
	}
	if warning := r.serveWarning(); warning != "" { // the address the invite's laptop reaches is the one the admin chose
		_, _ = fmt.Fprintf(r.Err, "frostline: team %s: warning: %s\n", call.verb, warning)
	}
	asker := r.asker
	member, err := asker.TeamAdd(ctx, name)
	if err != nil {
		return r.failed(err)
	}
	if member.Replaced != "" {
		_, _ = fmt.Fprintf(r.Err, "frostline: team %s: %s is off the team: that account is gone, and its number (%d) is %s's now\n", call.verb, member.Replaced, member.UID, name)
	}
	if member.Port == 0 {
		return r.Fail(render.ClientPermission, "the arbiter answered something unreadable", nextstep.Step{}, 1)
	}
	raw, err := hex.DecodeString(member.Pin)
	if err != nil || len(raw) != len(https.Pin{}) {
		return r.Fail(render.ClientPermission, "the arbiter reported a damaged pin", nextstep.Step{}, 1)
	}
	if member.Joined { // it starts with no unused invites: those of an earlier time on the team took the places of the new ones
		if _, err = asker.TeamEnroll(ctx, name, arbiter.EnrollRevoke, arbiter.EveryInvite); err != nil {
			return r.failed(err)
		}
	}
	minted, err := mintedInvite(ctx, asker, name)
	if err != nil {
		next := r.again()
		if strings.Contains(err.Error(), "too many unredeemed invites") { // sqlite.ErrEnrollLimit, as the member's core says it
			next = nextstep.Program("sudo", "frostline", "team", "invite", "--revoke", arbiter.EveryInvite, name).
				Hint("it withdraws the invites of " + name + " that nobody used; then the same line again")
		}
		return r.Fail(render.ClientPermission, err.Error(), next, 1)
	}
	inv := remote.Invite{Host: host, Port: member.Port, Code: minted.Code, Core: minted.Core, PinSet: minted.PinSet, Seq: minted.Seq}
	copy(inv.Pin[:], raw)
	if _, err = remote.ParseInvite(inv.String()); err != nil {
		return r.Fail(render.ClientUsage, fmt.Sprintf("--host %q cannot be used in an invite: a name or address only", host), withHost(), 2)
	}
	result := teamOutcome{Name: name, Port: member.Port, Serve: member.Serve, Invite: inv.String(), ID: minted.ID, Expires: minted.Expires, Install: inv.InstallLine(),
		Code: invitecode.Display(inv.Code), joined: member.Joined}
	return r.print(&result, member.UID)
}

func (r *run) print(o *teamOutcome, uid int) int {
	if r.json {
		_ = json.NewEncoder(r.Out).Encode(o)
		return 0
	}
	_, _ = fmt.Fprintf(r.Out, "%s: serve on port %d (%s)\n", o.Name, o.Port, o.Serve)
	if o.Serve != arbiter.ServeActive {
		_, _ = fmt.Fprintf(r.Out, "  the serve is not running; see: journalctl _SYSTEMD_USER_UNIT=frostline-serve.service _UID=%d\n", uid)
	}
	_, _ = fmt.Fprintf(r.Out, "on %s's laptop (one use, valid 24 h, shown only now; withdraw with: sudo frostline team invite --revoke %s %s):\n  %s\n  %s\n",
		o.Name, o.ID, o.Name, o.Install, PinWarning)
	if o.joined { // MEASURED 12-30, 8 CPUs: 54 s; the shared cache comes after it, and with it the next ones take 4 s
		_, _ = fmt.Fprintf(r.Out, "%s can start a phone now. The first one takes about a minute, once: the account makes its own copy of what a phone starts from.\n", o.Name)
	}
	return 0
}

// minted is what the member's `_enroll mint` answers.
type minted struct {
	Code    string `json:"code"`
	ID      string `json:"id"`
	Core    string `json:"core"`
	PinSet  string `json:"pinset"`
	Expires int64  `json:"expires"`
	Seq     uint64 `json:"seq"`
}

// The id is printed on the administrator's terminal and the code is put into the laptop's install line: whatever the member's
// core answers, only plain tokens of the shapes the minting makes may reach either (the code: invitecode.Valid).
var idShape = regexp.MustCompile(`^[A-Za-z0-9_-]{1,64}$`)

// enroller asks a member's own core for an invite: through the arbiter (`team invite`) or directly (`_connect grant`).
type enroller interface {
	TeamEnroll(ctx context.Context, name, action, value string) (json.RawMessage, error)
}

func mintedInvite(ctx context.Context, asker enroller, name string) (minted, error) {
	raw, err := asker.TeamEnroll(ctx, name, arbiter.EnrollMint, name)
	if err != nil {
		return minted{}, fmt.Errorf("ask the member's core for the invite: %w", err)
	}
	var m minted
	if err = json.Unmarshal(raw, &m); err != nil || !invitecode.Valid(m.Code) || !idShape.MatchString(m.ID) || !remote.ValidCoreKey(m.Core) || !remote.ValidCoreKey(m.PinSet) || m.Seq == 0 {
		return minted{}, errors.New("the member's core answered the invite request with something unreadable")
	}
	return m, nil
}

func (r *run) revoke(ctx context.Context, call *teamCall) int {
	raw, err := r.asker.TeamEnroll(ctx, call.name, arbiter.EnrollRevoke, call.id)
	if err != nil {
		return r.failed(err)
	}
	if r.json {
		_, _ = r.Out.Write(raw)
		_, _ = io.WriteString(r.Out, "\n")
	} else {
		what := "invite " + call.id
		if call.id == arbiter.EveryInvite {
			what = "every invite of " + call.name
		}
		_, _ = fmt.Fprintf(r.Out, "%s withdrawn if it was still unused\n", what)
	}
	return 0
}

// tunnelHost is the address a laptop uses for a box whose serves listen on loopback only: its own end of an ssh tunnel.
const tunnelHost = "127.0.0.1"

var errLoopback = errors.New("this box's serves listen on loopback only (no tailnet address, and no LAN address in " + servebox.ListenPath + "); pass --host: the address the laptop will use (" + tunnelHost + " through an ssh tunnel)")

// inviteHost is the address the box's serves listen on, which an invite names when --host does not: the admin's serve-listen
// address, else the tailnet address. Loopback reaches no laptop as it stands, so it needs --host.
func (r *run) inviteHost(interfaces func() (map[string][]netip.Addr, error)) (string, error) {
	listen, err := r.boxListen(interfaces)
	if err != nil {
		return "", err
	}
	if a := listen.Addr.Addr(); a.IsLoopback() || a == (netip.Addr{}) {
		return "", errLoopback
	}
	return listen.Addr.Addr().String(), nil
}

// boxListen is where the box's serves listen: the admin's serve-listen address, else the tailnet address, else loopback.
func (r *run) boxListen(interfaces func() (map[string][]netip.Addr, error)) (servebox.Listen, error) {
	if r.Admin == nil {
		return servebox.Listen{}, errors.New("no administrator's files to read")
	}
	spec, err := r.Admin.ListenSpec()
	if err != nil {
		return servebox.Listen{}, err
	}
	listen, err := servebox.ResolveListen(servebox.ListenInput{Interfaces: interfaces, Port: servebox.FirstMemberPort, Spec: spec})
	if err != nil {
		return servebox.Listen{}, fmt.Errorf("find the address this box's serves listen on: %w", err)
	}
	return listen, nil
}

// serveWarning is what the box's serves warn about the address they listen on (servebox.Listen.BoxWarning), for the
// administrator who chose it; "" when there is nothing to say or the address cannot be read (serve itself says why).
func (r *run) serveWarning() string {
	listen, err := r.boxListen(r.Interfaces)
	if err != nil {
		return ""
	}
	return listen.BoxWarning()
}

// PinWarning is printed under every install line (and in the docs): the line is short enough to edit by hand, and the pin is
// the one part of it that must never go.
const PinWarning = "Do not remove the pin; without it anyone on the network path can run code on your laptop."
