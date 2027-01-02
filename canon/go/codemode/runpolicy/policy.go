// Package runpolicy is the run policy of a Code Mode run (frostline_run_policy.py): what a token may run and reach. Verb and
// device permissions, and the token's own area, quota, app count and run records. The broker (codemode/run) applies it; the
// HTTP front applies the same rules.
//
// A token's policy is a decoded JSON object (runjson.Object); a nil Object is no authority at all (Python's None), which is not
// the same as an empty one.
package runpolicy

import (
	"errors"
	"fmt"
	"slices"
	"strings"

	"frostline/codemode/runjson"
	"frostline/domain/lazyre"
	"frostline/domain/nextstep"
)

// MCPAuthEnv carries the authenticated daemon's policy to its MCP child (mcp_run_auth reads it).
const MCPAuthEnv = "FROSTLINE_MCP_RUN_AUTH"

// PipeEnv is set by serve for a laptop's piped `frostline mcp`, and so for every process of that session.
const PipeEnv = "FROSTLINE_SERVE_PIPE"

var (
	devicePattern  = lazyre.New(`^[0-9A-Za-z][0-9A-Za-z-]{0,39}$`)                                      //nolint:gochecknoglobals // a compiled constant
	wordPattern    = lazyre.New(`^[A-Za-z0-9._:,@+%=#() -]{1,200}$`)                                    //nolint:gochecknoglobals // a compiled constant
	appNamePattern = lazyre.New(`^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}(/[A-Za-z0-9][A-Za-z0-9_.-]{0,63})?$`) //nolint:gochecknoglobals // a compiled constant
	runNamePattern = lazyre.New(`^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$`)                                  //nolint:gochecknoglobals // a compiled constant
	tokenName      = lazyre.New(`^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$`)                                    //nolint:gochecknoglobals // a compiled constant
	tokenHash      = lazyre.New(`^[a-f0-9]{64}$`)                                                       //nolint:gochecknoglobals // a compiled constant
)

// IsDevice is DEVICE.fullmatch: a device name.
func IsDevice(s string) bool { return devicePattern.MatchString(s) }

// IsWord is WORD.fullmatch: a short word (letters, digits and . _ : , @ + % = # ( ) - space).
func IsWord(s string) bool { return wordPattern.MatchString(s) }

// IsAppName is APPNAME.fullmatch: an added app's name, or owner/name.
func IsAppName(s string) bool { return appNamePattern.MatchString(s) }

// IsRunName is RUNNAME.fullmatch: a run record's name.
func IsRunName(s string) bool { return runNamePattern.MatchString(s) }

// scopes is SCOPES: every scope a token may hold.
func scopes() []string { return []string{"drive", "install", "admin"} }

// FlagKind is one option of a verb and its kind (the verb table's kinds: F a flag, W a word, T+ text given more than once, ...).
type FlagKind struct {
	Flag string
	Kind string
}

// ExpectActions is EXPECT_ACTIONS: the actions that can say what must happen after them, in order.
func ExpectActions() []string { return []string{"tap", "swipe", "key", "type", "gesture"} }

// ExpectOpts is EXPECT_OPTS[action]: the expect options an action takes, in the table's order (nil for any other verb).
func ExpectOpts(action string) []FlagKind {
	visible := []FlagKind{{"--expect-visible", "T+"}, {"--expect-timeout", "W"}}
	switch action {
	case "tap":
		return append(visible, FlagKind{"--expect-gone", "T+"}, FlagKind{"--expect-change", "F"}, FlagKind{"--expect-contains", "F"})
	case "swipe", "key", "type", "gesture":
		return visible
	}
	return nil
}

// WaitCond is one `wait --for` condition and the kind of the argument it takes ("" for none, RUN a run name, PI a path in
// the token's area).
type WaitCond struct {
	Name string
	Arg  string
}

// WaitConds is WAIT_CONDS, in order.
func WaitConds() []WaitCond {
	return []WaitCond{{"first-ui", ""}, {"ready", ""}, {"device-gone", ""}, {"cache-ready", ""}, {"background-idle", ""},
		{"quiet", ""}, {"run-done", "RUN"}, {"file", "PI"}}
}

// WaitCondArg is WAIT_CONDS[name]: the kind of the condition's argument ("" for none), and false when it is no condition.
func WaitCondArg(name string) (arg string, known bool) {
	for _, c := range WaitConds() {
		if c.Name == name {
			return c.Arg, true
		}
	}
	return "", false
}

// verbScopes is VERBS: the scopes each verb a script reaches needs (any one of them); a verb not listed needs admin.
func verbScopes() map[string][]string {
	drive, install := []string{"drive"}, []string{"install"}
	table := map[string][]string{"app list": {"drive", "install"}, "version": {"drive", "install"}}
	for _, verb := range []string{"up", "down", "relaunch", "tap", "swipe", "gesture", "type", "key", "device rotate",
		"device posture", "record", "status", "device list", "device types", "logs", "report", "doctor", "device claim",
		"state list", "state save", "state restore", "state rm", "look", "wait", "expect", "test flow", "test save", "net", "net status",
		"autopsy", "run", "device open-url", "device clipboard", "device push", "device privacy", "device face-id", "device profile", "device memory", "device background-task", "device web", "device haptics", "device at", "device location",
		"device keyboard", "device accessibility", "device media", "device shake", "device pause", "device resume", "device home", "device foreground",
		"device lock", "device unlock", "device ask", "device appearance"} {
		table[verb] = drive
	}
	for _, verb := range []string{"app add", "app remove", "state push", "state clear"} {
		table[verb] = install
	}
	return table
}

// Refused is a call the policy refuses: an HTTP-like status, the error kind, the message, and what would let it through (Step).
type Refused struct {
	Kind    string
	Message string
	Step    nextstep.Step
	Status  int
}

func (r *Refused) Error() string { return r.Message }

func refused(status int, kind, message string) *Refused {
	return &Refused{Status: status, Kind: kind, Message: message}
}

// ScopesOf is the scopes a token holds (scopes_of), sorted.
func ScopesOf(rec runjson.Object) []string {
	var held []string
	switch s := rec["scopes"].(type) {
	case []any:
		for _, item := range s {
			if text, ok := item.(string); ok && !slices.Contains(held, text) {
				held = append(held, text)
			}
		}
	case string: // set("...") is its characters
		for _, r := range s {
			if !slices.Contains(held, string(r)) {
				held = append(held, string(r))
			}
		}
	case runjson.Object:
		for key := range s {
			held = append(held, key)
		}
	}
	slices.Sort(held)
	return held
}

// IsAdmin reports a token that holds the admin scope.
func IsAdmin(rec runjson.Object) bool { return slices.Contains(ScopesOf(rec), "admin") }

// ScopeRefusal is the refusal of a call the token's scopes do not cover: what is needed, what the token holds, and the one
// command that would let it through (a member mints their own tokens on their serve; a token cannot raise itself).
func ScopeRefusal(rec runjson.Object, what string, allowed []string) *Refused {
	held := ScopesOf(rec)
	holds := strings.Join(held, ", ")
	if holds == "" {
		holds = "no scopes"
	}
	r := refused(403, "scope", fmt.Sprintf("%s requires %s permission. This token holds %s.", what, strings.Join(allowed, " or "), holds))
	r.Step = nextstep.Help("token create").Hint(fmt.Sprintf("a token cannot raise itself: on the box, outside this token, create one with --scope %s",
		strings.Join(append(slices.Clone(held), allowed[0]), ",")))
	return r
}

// Delegated reports a token acting for someone else: anything but an administrator with no device pin (the member's own session).
func Delegated(rec runjson.Object) bool { return !IsAdmin(rec) || runjson.Truthy(rec["devices"]) }

// hasIdentity reports the token's name and credential id, as the front sends them.
func hasIdentity(rec runjson.Object) bool {
	name, nameOK := rec["name"].(string)
	digest, digestOK := rec["hash"].(string)
	return nameOK && digestOK && tokenName.MatchString(name) && tokenHash.MatchString(digest)
}

// RequireIdentity refuses a delegated authority that has no valid name and id (REVIEW-goru-jail finding 1): it would otherwise
// fall back to the member's own Code Mode files and have no quota or disk floor. No authority at all (nil), and an unpinned
// administrator, pass.
func RequireIdentity(rec runjson.Object) error {
	if rec != nil && Delegated(rec) && !hasIdentity(rec) {
		return refused(403, "permission", "a delegated token must come with its name and id")
	}
	return nil
}

// RequireVerbScope refuses a verb the token's scopes do not cover.
func RequireVerbScope(rec runjson.Object, verb string) error {
	allowed, ok := verbScopes()[verb]
	if !ok {
		allowed = []string{"admin"}
	}
	if !IsAdmin(rec) && !slices.ContainsFunc(ScopesOf(rec), func(s string) bool { return slices.Contains(allowed, s) }) {
		return ScopeRefusal(rec, verb, allowed)
	}
	return nil
}

// errExecutionAuthority is mcp_run_auth's refusal of a policy that does not have the shape the daemon writes.
var errExecutionAuthority = errors.New("invalid MCP execution authority") //nolint:gochecknoglobals // a sentinel error

// MCPRunAuth decodes the policy from the authenticated daemon's private child environment (MCPAuthEnv), for the process of uid.
// Its errors are Python's ValueError texts; JSON that does not decode is refused with the decoder's own words.
func MCPRunAuth(raw string, uid int) (runjson.Object, error) {
	v, err := runjson.Decode([]byte(raw))
	if err != nil {
		return nil, fmt.Errorf("the MCP execution authority is not JSON: %w", err)
	}
	rec, ok := v.(runjson.Object)
	if !ok || !validAuthority(rec, uid) {
		return nil, errExecutionAuthority
	}
	_, named := rec["name"]
	_, hashed := rec["hash"]
	if (named || hashed || Delegated(rec)) && !hasIdentity(rec) {
		// a delegated token (not an unpinned administrator) is nothing without its name and credential id: they key its area,
		// its quota and its app list. REVIEW-goru-jail finding 1: never run it on the member's own files instead.
		if named || hashed {
			return nil, errors.New("invalid MCP artifact authority")
		}
		return nil, errors.New("a delegated token must come with its name and id")
	}
	return rec, nil
}

func validAuthority(rec runjson.Object, uid int) bool {
	got, isInt := runjson.Int(rec["uid"])
	if !isInt || got != int64(uid) {
		return false
	}
	held, ok := rec["scopes"].([]any)
	if !ok || len(held) == 0 {
		return false
	}
	for _, scope := range held {
		if s, isText := scope.(string); !isText || !slices.Contains(scopes(), s) {
			return false
		}
	}
	devices, ok := rec["devices"].([]any)
	if !ok {
		return false
	}
	for _, dev := range devices {
		if s, isText := dev.(string); !isText || !IsDevice(s) {
			return false
		}
	}
	return true
}

// pathParents is PATH_PARENTS: the words that only introduce a path verb (`state push`).
func pathParents() []string { return []string{"app", "device", "state"} }

// VerbOf is the verb a call's words name: the first word, or the two words of a path verb (`state push`); "" for no words.
func VerbOf(argv []string) string {
	switch {
	case len(argv) == 0:
		return ""
	case len(argv) > 1 && slices.Contains(pathParents(), argv[0]):
		return argv[0] + " " + argv[1]
	}
	return argv[0]
}

// devicesOf is the token's pinned devices (rec.get("devices") or []), its text entries.
func devicesOf(rec runjson.Object) []string {
	list, _ := rec["devices"].([]any)
	var out []string
	for _, item := range list {
		if s, ok := item.(string); ok {
			out = append(out, s)
		}
	}
	return out
}

// DeviceFor is the device the call runs on: a pinned token's (forced; another is refused), else the device field (a name) or
// none (nil). device nil is no device field.
func DeviceFor(rec runjson.Object, device *string) (*string, error) {
	if device != nil && !IsDevice(*device) {
		return nil, refused(400, "usage", "device is a name")
	}
	devs := devicesOf(rec)
	if len(devs) > 0 && !IsAdmin(rec) {
		given := device != nil && *device != ""
		if given && !slices.Contains(devs, *device) {
			return nil, refused(403, "device", "this token may not act on device "+*device)
		}
		if !given {
			if len(devs) > 1 {
				return nil, refused(403, "device", fmt.Sprintf("this token acts on %s: pass device", strings.Join(devs, ",")))
			}
			only := devs[0]
			return &only, nil
		}
	}
	return device, nil
}

// SameDevice reports two optional devices as equal (Python's `a == b` of str | None).
func SameDevice(a, b *string) bool {
	if a == nil || b == nil {
		return a == nil && b == nil
	}
	return *a == *b
}

// AuthorizeCodeCall refuses a call a scoped token may not make on this device: another device, record (admin only), a verb
// outside its scopes, or flag-like positional text after `--`. An administrator may make any.
func AuthorizeCodeCall(rec runjson.Object, device *string, argv []string) error {
	if IsAdmin(rec) {
		return nil
	}
	got, err := DeviceFor(rec, device)
	if err != nil {
		return err
	}
	if !SameDevice(got, device) {
		return refused(403, "scope", "the token needs permission for the selected device")
	}
	verb := VerbOf(argv)
	// Background take leases can outlive an individual output reservation.
	// The manifest separately permits quota-reserved foreground recording.
	if verb == "record" {
		return refused(403, "scope", "record requires admin permission")
	}
	action := strings.Join(argv[:min(2, len(argv))], " ") // an action with a scope of its own (test flow, net status), else its verb
	if _, own := verbScopes()[action]; !own {
		action = verb
	}
	if err := RequireVerbScope(rec, action); err != nil {
		return err
	}
	if at := slices.Index(argv, "--"); at >= 0 && slices.ContainsFunc(argv[at+1:], func(v string) bool { return strings.HasPrefix(v, "--") }) {
		return refused(403, "scope", verb+" cannot use flag-like positional text with scoped permission")
	}
	return nil
}
