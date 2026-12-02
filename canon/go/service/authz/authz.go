// Package authz decides what an admitted principal may do: the frostline_users.py rules, ported unchanged for the cases the
// service can decide from host facts alone (design §3). It is pure: every fact (owners, group members, uids) comes through
// Facts, so the rules are tested without a box.
//
// Decide returns a sealed Verdict. Allowed: the rules allow the call from host facts alone. Denied: they refuse it, in the
// CLI's words. LegacyOnly: the answer depends on a device's live session state (an unowned device's "started before
// multi-user mode", the solo session, numbered slots, run records), which only the legacy Python verb can see; it is
// never an authorization for a native handler. A fact that cannot be read is a denial (fail closed).
package authz

import (
	"fmt"
	"regexp"
	"slices"
	"strings"

	"frostline/schema"
)

// The groups.
const (
	AdminGroup = "frostline-admin"
	UsersGroup = "frostline-users"
)

// The command sets of frostline_users.py, unchanged.

// ReadOnly reports READ_ONLY membership.
func ReadOnly(v string) bool {
	switch v {
	case "devices", "wait", "ps", "apps", "help", "selftest", "version", "skill", "_shot", "receipt":
		return true
	}
	return false
}

// DeviceReads reports DEVICE_READS membership.
func DeviceReads(v string) bool {
	switch v {
	case "status", "screenshot", "ui-tree", "ocr", "find", "wait-for", "wait-stable", "look", "stats", "logs",
		"record", "audio", "snapshot", "_evidence", "expect":
		return true
	}
	return false
}

// ResolvedReads reports RESOLVED_READS membership.
func ResolvedReads(v string) bool {
	switch v {
	case "devices", "ps", "run", "wait", "doctor", "report", "autopsy", "_read-run", "_shot":
		return true
	}
	return false
}

// IsRead reports a verb of any read set.
func IsRead(v string) bool { return ReadOnly(v) || DeviceReads(v) || ResolvedReads(v) }

// NoDevice reports a verb the device owner check never applies to (frostline_users.NO_DEVICE and the read-only verbs that name
// no device's session): its manifest declares guard.device_gate "exempt". The catalog is the list.
func NoDevice(v string) bool { return schema.DeviceExempt(v) }

// Diagnostic reports the verbs that say what the box is doing (`doctor`, `ps`): they get call slots of their own (the server's
// MaxDiagCalls), so an account that holds its whole share of calls can still run them. `ps` is also what the runtime steps of a
// running call ask for the account's processes: refused for those calls' own share, the call that made it failed.
func Diagnostic(v string) bool { return v == "doctor" || v == "ps" }

// StoreVerb reports the internal verbs that read and write the core's own database (the session and ownership stores).
// The CLI's tools call them while a call of the same account runs, so the service gives them a lane and connection slots of
// their own: a store call is never refused because the calls it serves fill the device lane or the account's call slots.
// The manifest declares core_role "store".
func StoreVerb(v string) bool { return schema.StoreVerb(v) }

// Internal reports INTERNAL membership: prewarm and ls-prep, the runtime's own commands that have no underscore. The manifest
// declares guard.shared_box "runtime/admin" for them.
func Internal(v string) bool { return schema.RuntimeCommand(v) }

// Reserved reports a RESERVED device name.
func Reserved(v string) bool {
	switch v {
	case "bgcache", "bgls", "auto", "default":
		return true
	}
	return false
}

// LateReadGate reports the reads frostline_core.main checks later, against their own sources. A native handler for one of
// them must apply that gate itself (StatusRead for status, ReadDenial for look and screenshot and for every row ps and
// devices list).
func LateReadGate(v string) bool { return lateReadGate(v) || gatedObservation(v) }

// lateReadGate: device reads frostline_core.main checks later, against their own sources.
func lateReadGate(v string) bool {
	switch v {
	case "logs", "report", "autopsy", "record", "audio", "status", "snapshot", "wait", "version", "doctor", "ps", "devices", "apps":
		return true
	}
	return false
}

// gatedObservation: look, screenshot, ui-tree and the verbs that wait on the screen or search it. Decide still answers them where the device records settle it (another
// member's device is refused, the caller's own is allowed) and defers only the cases that need the session's run owner
// (no device named, or the caller's unowned default device); a native handler for them applies ReadDenial itself.
func gatedObservation(v string) bool {
	switch v {
	case "look", "screenshot", "ui-tree", "wait-for", "wait-stable", "find", "expect":
		return true
	}
	return false
}

// setupLook: MEMBER_SETUP_FLAGS.
func setupLook(verb, flag string) (isSetupVerb, ok bool) {
	switch verb {
	case "setup":
		switch flag {
		case "--status", "--list", "--json", "-h", "--help":
			return true, true
		}
		return true, false
	case "update":
		switch flag {
		case "--list", "--json", "-h", "--help":
			return true, true
		}
		return true, false
	}
	return false, false
}

// memberHidden: MEMBER_HIDDEN, the underscore verbs a member may type. Declared by each verb's manifest (guard.shared_box
// "member"); the Python CLI reads the same declaration.
func memberHidden(v string) bool { return schema.MemberHidden(v) }

// InternalStep reports the steps the core runs itself, as the caller, for one of its own verbs (`up`, `relaunch` and `down` run `_runtime`, `test` runs `_test-step`,
// `add` runs `_warm-app`; status, stats and wait ask `_runtime state`; `record` runs `_record-capture`). Each declares core_role
// "step" in its manifest, and that is the whole list. No call
// from any route may name one: the service answers it as an unknown command to a member, an admin, the service and root alike,
// and the step itself refuses to run unless the core started it. They are not in MEMBER_HIDDEN: that list is what a member may
// type, and nobody may type these.
func InternalStep(v string) bool { return schema.CoreStep(v) }

var (
	deviceRE  = regexp.MustCompile(`^[0-9A-Za-z][0-9A-Za-z-]{0,15}$`)
	slotRE    = regexp.MustCompile(`^[dt][0-9]{1,2}$`)
	sessionRE = regexp.MustCompile(`^a-[0-9A-Za-z][0-9A-Za-z-]{0,13}$`)
	// memberSpaceRE: a member's own device namespace, u<uid>-NAME (MemberDevice); never the start of an account's folded name
	memberSpaceRE = regexp.MustCompile(`^u[0-9]+-`)
	ownerRE       = regexp.MustCompile(`^[A-Za-z0-9_][A-Za-z0-9._-]{0,63}$`)
	nonDev        = regexp.MustCompile(`[^0-9A-Za-z-]+`)
)

// Facts are the host facts the rules read. Every method reports a read failure as an error: the rules then deny.
type Facts interface {
	InGroup(account, group string) (bool, error)         // listed member, or the account's primary group
	MemberList() ([]string, error)                       // accounts in frostline-users, sorted
	UID(account string) (uid uint32, ok bool, err error) // passwd uid (ok false: no such account)
	Owner(device string) (owner string, found bool, err error)
}

// Caller is the principal as the rules see it. Account empty means the service user or root (single-user behaviour),
// exactly as frostline_users.caller() returns None for them. Team is the caller policy's team mode (a users group is
// configured): it never depends on reading the group file, so an unreadable file cannot turn a team box single-user.
type Caller struct {
	Account string
	Team    bool
}

// Request is the part of a call the rules read.
type Request struct {
	Verb         string   // top-level verb, aliases resolved
	Sub          string   // the verb's action (data list, ...), when it has one
	Device       string   // the device the call names (empty: the service resolves the caller's default later)
	Flags        []string // option tokens, for the setup/update look-only rule
	Force        bool     // --force
	Read         bool     // the verb is a read (ReadOnly, DeviceReads, ResolvedReads)
	RunOwnerOnly bool     // a Code Mode inner call: only a device the member owns
	// EveryDevice: the call names no device and means every device of the caller (`down --all`); its handler scopes them.
	EveryDevice bool
}

// Denial is a refusal in the CLI's own words: one JSON line {ok:false, error:"permission", message, next, ...} and exit 2.
type Denial struct {
	Message    string
	Next       string
	Owner      string // the device's recorded owner, when the rule read one
	NotStarted bool   // nobody has started the device and the caller may: no rights are missing, the first up is
}

// Class is the refusal's error class: permission, or no-session when the device only has no app yet.
func (d *Denial) Class() string {
	if d.NotStarted {
		return "no-session"
	}
	return "permission"
}

// ExitCode is the CLI's exit status of that class (frostline_core.EXIT: permission 2, no-session 3).
func (d *Denial) ExitCode() int {
	if d.NotStarted {
		return 3
	}
	return 2
}

func (d *Denial) Error() string { return d.Message }

// Verdict is the closed set of answers.
//
//sumtype:decl
type Verdict interface{ verdict() }

// Allowed means the rules allow the call. Only Decide makes one (its field is unexported, and a zero Allowed is not valid).
type Allowed struct{ ok bool }

// LegacyOnly means only the legacy verb, which sees live session state, may decide. A native handler treats it as a denial.
type LegacyOnly struct{ ok bool }

// Denied is a refusal, in the CLI's words.
type Denied struct{ Denial *Denial }

func (Allowed) verdict()    {}
func (LegacyOnly) verdict() {}
func (Denied) verdict()     {}

// Valid reports whether the grant came from Decide.
func (a Allowed) Valid() bool { return a.ok }

// Valid reports whether the deferral came from Decide.
func (l LegacyOnly) Valid() bool { return l.ok }

func deny(d *Denial) Verdict { return Denied{Denial: d} }

// FactErrorMessage is the denial for a host fact that could not be read.
const FactErrorMessage = "Frostline could not read the account or device records it needs to check this call; nothing was done"

func factErr() *Denial {
	return &Denial{Message: FactErrorMessage, Next: "frostline doctor   (or ask an admin)"}
}

// view reads facts for one decision and remembers the first read failure.
type view struct {
	f   Facts
	err error
}

func (v *view) inGroup(a, g string) bool {
	ok, err := v.f.InGroup(a, g)
	v.fail(err)
	return ok && err == nil
}
func (v *view) members() []string {
	m, err := v.f.MemberList()
	v.fail(err)
	return m
}
func (v *view) uid(a string) (uint32, bool) {
	u, ok, err := v.f.UID(a)
	v.fail(err)
	return u, ok && err == nil
}
func (v *view) owner(d string) string {
	o, found, err := v.f.Owner(d)
	v.fail(err)
	if !found || err != nil {
		return ""
	}
	return o
}
func (v *view) fail(err error) {
	if err != nil && v.err == nil {
		v.err = err
	}
}

// IsAdmin reports frostline_users.is_admin: the service user or root (no account), or a member of frostline-admin. A
// group file that cannot be read makes nobody an admin.
func IsAdmin(c Caller, f Facts) bool {
	v := &view{f: f}
	return isAdmin(c, v) && v.err == nil
}

func isAdmin(c Caller, v *view) bool {
	return c.Account == "" || c.Account == "root" || v.inGroup(c.Account, AdminGroup)
}

// Fold folds an account name into a device name (frostline_users.fold).
func Fold(account string) string {
	n := strings.Trim(nonDev.ReplaceAllString(account, "-"), "-")
	if len(n) > 16 {
		n = n[:16]
	}
	n = strings.TrimRight(n, "-")
	if n == "" {
		n = "user"
	}
	if Reserved(strings.ToLower(n)) || slotRE.MatchString(n) || !deviceRE.MatchString(n) || memberSpaceRE.MatchString(n+"-") {
		n = "u-" + n
		if len(n) > 16 {
			n = n[:16]
		}
		n = strings.TrimRight(n, "-")
	}
	return n
}

// DefaultDevice is the caller's own device name; two members that fold alike each get a -<uid> suffix.
func DefaultDevice(account string, f Facts) string {
	return defaultDevice(account, &view{f: f})
}

func defaultDevice(account string, v *view) string {
	n := Fold(account)
	for _, m := range v.members() {
		if m != account && Fold(m) == n {
			uid, ok := v.uid(account)
			if !ok {
				return n
			}
			sfx := fmt.Sprintf("-%d", uid)
			cut := n
			if len(cut) > 16-len(sfx) {
				cut = cut[:16-len(sfx)]
			}
			cut = strings.TrimRight(cut, "-")
			if cut == "" {
				cut = "u"
			}
			return cut + sfx
		}
	}
	return n
}

func toolDevice(account string, v *view) (string, bool) {
	uid, ok := v.uid(account)
	if !ok {
		return "", false
	}
	return fmt.Sprintf("flb-u%d", uid), true
}

func ownDevices(account string, v *view) []string {
	base := defaultDevice(account, v)
	out := []string{base}
	for k := 2; k <= 16; k++ {
		sfx := fmt.Sprintf("-%d", k)
		cut := base
		if len(cut) > 16-len(sfx) {
			cut = cut[:16-len(sfx)]
		}
		out = append(out, strings.TrimRight(cut, "-")+sfx)
	}
	return out
}

// mayStart is frostline_users.may_start without its live part (the device's current owner is passed in).
func mayStart(c Caller, admin bool, device, owner string, v *view) bool {
	if admin || device == "" {
		return true
	}
	for _, d := range ownDevices(c.Account, v) {
		if d == device {
			return true
		}
	}
	td, ok := toolDevice(c.Account, v)
	if uid, found := v.uid(c.Account); found && strings.HasPrefix(device, memberSpace(uid)) {
		return true
	}
	return (ok && td == device) || owner == c.Account || sessionRE.MatchString(device)
}

// MayStartDevice is frostline_users.may_start without its live part: whether the caller may start a session on a device nobody
// owns yet (an admin any, a member their own names, tool device and namespace). A box whose records cannot be read says no.
func MayStartDevice(c Caller, device string, f Facts) bool {
	v := &view{f: f}
	ok := mayStart(c, isAdmin(c, v), device, "", v)
	return ok && v.err == nil
}

func memberSpace(uid uint32) string { return fmt.Sprintf("u%d-", uid) }

// MemberDevice is frostline_users.member_device: the device a member's name means. Their own names stay (the default
// device and NAME-2.., the flb tool device, an agent session's device, a name already in their namespace, a device they
// own), and so does another member's device (their default or tool device, or one with an owner), for the owner check
// to refuse; any other name becomes u<uid>-NAME, so two members' "a" are two devices. Admins and single-owner boxes keep plain
// names. problem is a usage refusal for a name too long once prefixed.
func MemberDevice(c Caller, device string, f Facts) (mapped, problem string, err error) {
	if device == "" || device == "auto" || c.Account == "" || !c.Team || DeviceNameError(device, false) != "" {
		return device, "", nil
	}
	v := &view{f: f}
	if isAdmin(c, v) {
		return device, "", v.err
	}
	if slices.Contains(ownDevices(c.Account, v), device) || sessionRE.MatchString(device) {
		return device, "", v.err
	}
	if td, ok := toolDevice(c.Account, v); ok && td == device {
		return device, "", v.err
	}
	if slotRE.MatchString(device) || Reserved(strings.ToLower(device)) {
		return device, "", v.err // the box's numbered slots and the runtime's own devices mean the same to everyone
	}
	if v.owner(device) != "" || slices.ContainsFunc(reservedBy(device, v), func(m string) bool { return m != c.Account }) {
		return device, "", v.err // their own device, or another member's: the owner check decides
	}
	uid, found := v.uid(c.Account)
	if !found {
		return device, "", v.err
	}
	prefix := memberSpace(uid)
	if strings.HasPrefix(device, prefix) {
		return device, "", v.err
	}
	if DeviceNameError(prefix+device, false) != "" {
		return device, fmt.Sprintf("device %s is too long: on a shared box your device names are at most %d characters (they "+
			"live under %s)", device, 16-len(prefix), prefix), v.err
	}
	return prefix + device, "", v.err
}

func reservedBy(device string, v *view) []string {
	var out []string
	for _, m := range v.members() {
		td, ok := toolDevice(m, v)
		if defaultDevice(m, v) == device || (ok && td == device) {
			out = append(out, m)
		}
	}
	return out
}

// ReservedBy is frostline_users.reserved_by: the members whose default or tool device is device (none for most names).
func ReservedBy(device string, f Facts) ([]string, error) {
	v := &view{f: f}
	holders := reservedBy(device, v)
	return holders, v.err
}

// DeviceNameError is frostline_users.device_name_error: "" when the name is acceptable.
func DeviceNameError(name string, allowAuto bool) string {
	switch {
	case name == "":
		return ""
	case name == "auto" && allowAuto:
		return ""
	case name == "auto":
		return "--device auto is for up; name the device"
	case !deviceRE.MatchString(name):
		return fmt.Sprintf("device must match %s: at most %d characters (got %d), starting with an ASCII letter or digit; "+
			"the rest may also include hyphens", "[0-9A-Za-z][0-9A-Za-z-]{0,15}", 16, len([]rune(name)))
	}
	return ""
}

// Decide applies the rules in frostline_core.main's order: setup look-only, internal commands, the read gate, the Code
// Mode run gate, then the owner gate.
func Decide(c Caller, r *Request, f Facts) Verdict {
	if c.Account == "" || !c.Team {
		return Allowed{ok: true}
	}
	v := &view{f: f}
	out := decide(c, r, v)
	if v.err != nil {
		return deny(factErr())
	}
	return out
}

func decide(c Caller, r *Request, v *view) Verdict {
	admin := isAdmin(c, v)
	if d := setupCheck(r, admin); d != nil {
		return deny(d)
	}
	if d := hidden(c, r.Verb, admin); d != nil {
		return deny(d)
	}
	answer := Verdict(Allowed{ok: true})
	if r.Read {
		switch {
		case r.Verb == "receipt":
			// The journal scopes every lookup to the authenticated caller, including for an ended device.
		case !DeviceReads(r.Verb) || lateReadGate(r.Verb) || r.Device == "":
			answer = LegacyOnly{ok: true} // resolved later by the verb against its own sources
		default:
			owner := v.owner(r.Device)
			switch {
			case owner == c.Account:
			case owner == "" && r.Device == defaultDevice(c.Account, v):
				answer = LegacyOnly{ok: true} // the caller's own unowned device unless a live session's run says otherwise
			case owner == "" && mayStart(c, admin, r.Device, owner, v):
				return deny(notUp(r.Device))
			default:
				return deny(&Denial{Message: fmt.Sprintf("Device %s is private to its owner.", r.Device), Next: "frostline devices", Owner: owner})
			}
		}
	}
	if r.RunOwnerOnly {
		switch d := runOwner(c, r, admin, v).(type) {
		case Denied:
			return d
		case LegacyOnly:
			answer = LegacyOnly{ok: true}
		case Allowed:
		}
	}
	if r.Read {
		return answer
	}
	switch d := deviceCheck(c, r, admin, v).(type) {
	case Denied:
		return d
	case LegacyOnly:
		return LegacyOnly{ok: true}
	case Allowed:
	}
	return answer
}

// runOwner is frostline_core.run_owner_refusal: a Code Mode inner call reaches only a device its member owns.
func runOwner(c Caller, r *Request, admin bool, v *view) Verdict {
	denial := &Denial{Message: "a code-mode run reaches only a device its member owns", Next: "frostline devices"}
	if r.Device == "" || r.Device == "auto" {
		return deny(denial)
	}
	owner := v.owner(r.Device)
	if owner == c.Account {
		return LegacyOnly{ok: true} // the run's session record may still name another owner: the verb rechecks
	}
	if owner != "" || !mayStart(c, admin, r.Device, owner, v) {
		return deny(denial)
	}
	switch r.Verb {
	case "up", "status", "devices", "add", "apps", "push-file", "help", "skill":
		return LegacyOnly{ok: true} // allowed only when the device has no session: live state
	}
	return deny(notUp(r.Device))
}

// notUp refuses a call for a device nobody has started that the caller may start (an MCP session's own device before its
// first up): the same refusal, saying what is wrong instead of naming an owner the device does not have.
func notUp(device string) *Denial {
	return &Denial{Message: fmt.Sprintf("device %s has no app running yet: start one first", device),
		Next: "frostline up APP   (in a script: await d.up(APP))", NotStarted: device != "solo"}
}

// Hidden is frostline_users.hidden_check: the runtime's own commands (_* except MEMBER_HIDDEN, prewarm, ls-prep) are an
// admin's on a shared box. It runs before arguments are decoded.
func Hidden(c Caller, verb string, f Facts) *Denial {
	if InternalStep(verb) {
		return &Denial{Message: "this is a step of a Frostline command, run by the service itself; no caller runs it", Next: "frostline help"}
	}
	if c.Account == "" || !c.Team {
		return nil
	}
	v := &view{f: f}
	d := hidden(c, verb, isAdmin(c, v))
	if v.err != nil {
		return factErr()
	}
	return d
}

func hidden(c Caller, verb string, admin bool) *Denial {
	if admin || c.Account == "" {
		return nil
	}
	if (strings.HasPrefix(verb, "_") && !memberHidden(verb)) || Internal(verb) {
		return &Denial{Message: verb + " is the runtime's own command: on a shared box only an admin may run it directly",
			Next: "frostline help   (the commands for your own device)"}
	}
	return nil
}

func setupCheck(r *Request, admin bool) *Denial {
	if setup, _ := setupLook(r.Verb, ""); admin || !setup {
		return nil
	}
	onlyLook, looks := true, false
	for _, x := range r.Flags {
		flag, _, _ := strings.Cut(x, "=")
		_, ok := setupLook(r.Verb, flag)
		onlyLook = onlyLook && ok
		looks = looks || flag != "--json"
	}
	if onlyLook && looks {
		return nil
	}
	what := strings.Join(r.Flags, " ")
	if what == "" {
		what = "(set up)"
	}
	alt := "--list"
	if r.Verb == "setup" {
		alt = "--status"
	}
	return &Denial{
		Message: fmt.Sprintf("frostline %s %s changes the whole box: on a shared box only an admin (group %s) may run it", r.Verb, what, AdminGroup),
		Next:    fmt.Sprintf("frostline %s %s   (look only), or ask an admin", r.Verb, alt),
	}
}

// deviceCheck is frostline_users.device_check for every case decidable without a device's live session state.
func deviceCheck(c Caller, r *Request, admin bool, v *view) Verdict {
	if ReadOnly(r.Verb) || NoDevice(r.Verb) || (r.Verb == "data" && r.Sub == "list") || (r.EveryDevice && r.Device == "") {
		return Allowed{ok: true} // no one device to check
	}
	if r.Device == "" || r.Device == "auto" {
		return LegacyOnly{ok: true} // the solo session, or a device the verb resolves from the caller's sessions
	}
	owner := v.owner(r.Device)
	var holders []string
	for _, m := range reservedBy(r.Device, v) {
		if m != c.Account {
			holders = append(holders, m)
		}
	}
	if owner == c.Account && len(holders) == 0 {
		return Allowed{ok: true}
	}
	var what string
	switch {
	case owner == "" && Reserved(r.Device):
		what = fmt.Sprintf("the runtime's device %s", r.Device)
	case owner == "" && len(holders) == 0:
		if admin && r.Force {
			return Allowed{ok: true} // every live-state branch ends in the admin --force allowance
		}
		if r.Verb == "push-file" && !mayStart(c, admin, r.Device, owner, v) {
			what = fmt.Sprintf("device %s (outside your assigned device names)", r.Device)
			break
		}
		return LegacyOnly{ok: true} // live pre-multi-user devices, may_start: needs live state
	case owner == "":
		what = fmt.Sprintf("device %s (the default device of %s)", r.Device, strings.Join(holders, ", "))
	case owner == c.Account:
		what = fmt.Sprintf("device %s (it is also the default device of %s)", r.Device, strings.Join(holders, ", "))
	default:
		if r.Verb == "up" && slotRE.MatchString(r.Device) && mayStart(c, admin, r.Device, owner, v) {
			if admin && r.Force {
				return Allowed{ok: true}
			}
			return LegacyOnly{ok: true} // the slot is free to claim only while no session runs on it: live state
		}
		what = fmt.Sprintf("device %s (it belongs to %s)", r.Device, owner)
	}
	if admin && r.Force {
		return Allowed{ok: true}
	}
	var next, needs string
	if admin {
		next = fmt.Sprintf("frostline %s --force   (you are an admin: act on it anyway)", r.Verb)
		needs = " (or --force)"
		if r.Verb == "down" { // down takes no --force (the usage error says so): an admin reaches another account's devices through --all
			next = "frostline down --all   (you are an admin: it stops every device on the box, other accounts' too)"
			needs = ""
		}
	} else {
		next = fmt.Sprintf("frostline %s   (on your own device, %s; frostline devices shows who owns what)", r.Verb, defaultDevice(c.Account, v))
		needs = " or an admin with --force"
	}
	return deny(&Denial{Message: fmt.Sprintf("%s is not yours: %s needs its owner%s", what, r.Verb, needs), Next: next, Owner: owner})
}

// ValidOwner reports whether an owner value is a well-formed account name (frostline_users.OWNER_RE).
func ValidOwner(s string) bool { return ownerRE.MatchString(s) }

// StatusAnswer is what the status read gate lets a caller see.
type StatusAnswer int

// The status read gate's answers.
const (
	// StatusDenied refuses the read with the returned denial.
	StatusDenied StatusAnswer = iota
	// StatusFull returns the device's status.
	StatusFull
	// StatusUnclaimed returns only {"state": "none"} and the planning limits: a member's unclaimed device that is not
	// their default (or any device from a Code Mode run) has no session data to deliver.
	StatusUnclaimed
)

// StatusSubject is what the host records say about the device the status call reads.
type StatusSubject struct {
	Device string // the resolved device ("solo" for the single session)
	// RunOwner is the owner record of the session's run ("" when the session has none). Read only with a session.
	RunOwner   string
	HasSession bool
}

// StatusRead is the late read gate of frostline_commands/status.py on a team box: its unclaimed-device answer, then
// frostline_core.require_read (frostline_users.code_read_denial and read_denial). A caller without an account (root or
// the service) reads everything, as read_actor's service flag does.
func StatusRead(c Caller, sub StatusSubject, runOwnerOnly bool, f Facts) (StatusAnswer, *Denial) {
	if c.Account == "" || !c.Team {
		return StatusFull, nil
	}
	v := &view{f: f}
	answer, d := statusRead(c, sub, runOwnerOnly, v)
	if v.err != nil {
		return StatusDenied, factErr()
	}
	return answer, d
}

func statusRead(c Caller, sub StatusSubject, runOwnerOnly bool, v *view) (StatusAnswer, *Denial) {
	private := &Denial{Message: fmt.Sprintf("Device %s is private to its owner.", sub.Device)}
	owner := sub.RunOwner
	if !sub.HasSession {
		owner = v.owner(sub.Device)
	}
	if !sub.HasSession && sub.Device != "solo" && owner == "" {
		for _, m := range reservedBy(sub.Device, v) {
			if m != c.Account {
				return StatusDenied, private
			}
		}
		if runOwnerOnly || sub.Device != defaultDevice(c.Account, v) {
			return StatusUnclaimed, nil
		}
	}
	if d := readDenial(c, sub, runOwnerOnly, v); d != nil {
		return StatusDenied, d
	}
	return StatusFull, nil
}

// ReadDenial is the late read gate of look and screenshot on a team box: frostline_users.code_read_denial, which
// frostline_core.live_session applies before it looks at the session. A caller without an account (root or the
// service) reads every device, as read_actor's service flag does, except from a Code Mode run, where it is refused as
// Python refuses it. Any caller outside a team reads everything. The subject is
// the device the call reads and, when the host has a session record for it, that session's run owner.
func ReadDenial(c Caller, sub StatusSubject, runOwnerOnly bool, f Facts) *Denial {
	if !c.Team {
		return nil
	}
	if c.Account == "" {
		if runOwnerOnly {
			// Python's code_read_denial refuses a Code Mode run unless its owner is the calling account, and no run is
			// owned by the service or root (they hold no owner record), so a Code Mode read as either is refused.
			return &Denial{Message: "A code-mode run reads only the selected device and its own run records."}
		}
		return nil
	}
	v := &view{f: f}
	d := readDenial(c, sub, runOwnerOnly, v)
	if v.err != nil {
		return factErr()
	}
	return d
}

// readDenial is code_read_denial for a named caller: sub.RunOwner is the owner the read is judged by (the session's run
// owner, or the device's own owner when there is no session).
func readDenial(c Caller, sub StatusSubject, runOwnerOnly bool, v *view) *Denial {
	owner := sub.RunOwner
	if !sub.HasSession {
		owner = v.owner(sub.Device)
	}
	if runOwnerOnly && owner != c.Account {
		return &Denial{Message: "A code-mode run reads only the selected device and its own run records."}
	}
	if owner == c.Account || !sub.HasSession && owner == "" && sub.Device == defaultDevice(c.Account, v) {
		return nil
	}
	if !sub.HasSession && owner == "" && mayStart(c, isAdmin(c, v), sub.Device, owner, v) {
		return &Denial{Message: notUp(sub.Device).Message, NotStarted: sub.Device != "solo"}
	}
	return &Denial{Message: fmt.Sprintf("Device %s is private to its owner.", sub.Device)}
}

// MayLookInside is whether account may name path (links resolved) in a call that reads the box as the service user: a member, on a
// shared box, only inside the folder of a device they own; an admin, and a box with no accounts, anywhere. trees are the box's device
// folders (links resolved) by device name, owners the recorded owner of each device.
func MayLookInside(c Caller, admin bool, path string, trees, owners map[string]string) bool {
	if !c.Team || c.Account == "" || admin {
		return true
	}
	for device, tree := range trees {
		if owners[device] == c.Account && strings.HasPrefix(path, strings.TrimRight(tree, "/")+"/") {
			return true
		}
	}
	return false
}
