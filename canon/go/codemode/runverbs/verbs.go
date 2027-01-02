package runverbs

import (
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"math/big"
	"slices"
	"strconv"
	"strings"
	"unicode/utf8"

	"frostline/codemode"
	"frostline/codemode/runjson"
	"frostline/codemode/runpolicy"
	"frostline/domain/lazyre"
	"frostline/domain/observe"
)

const (
	maxText  = 4096
	maxItems = 96
)

var (
	numberText = lazyre.New(`^-?[0-9]{1,9}(\.[0-9]{1,6})?$`)  //nolint:gochecknoglobals // a compiled constant
	safeKey    = lazyre.New(`^[A-Za-z][A-Za-z0-9_.-]{0,39}$`) //nolint:gochecknoglobals // a compiled constant
)

// VerbArgsError is a malformed CLI route argument, with the accepted step shape (a Python ValueError of kind usage).
type VerbArgsError struct {
	Verb       string // the verb as it may be shown: a plain identifier, else "<an option>"
	Argument   string
	Accepted   string // the verb's step shape, "" when the verb is no route
	message    string
	DidYouMean []string
}

func (e *VerbArgsError) Error() string { return e.message }

// Kind is the error kind a failed call carries.
func (*VerbArgsError) Kind() string { return "usage" }

// Record is the error's fields a reply carries: the argument, and the accepted shape and close names when there are any.
func (e *VerbArgsError) Record() runjson.Object {
	out := runjson.Object{"argument": e.Argument}
	if e.Accepted != "" {
		out["accepted"] = e.Accepted
	}
	if len(e.DidYouMean) > 0 {
		names := make([]any, 0, len(e.DidYouMean))
		for _, name := range e.DidYouMean {
			names = append(names, name)
		}
		out["did_you_mean"] = names
	}
	return out
}

// NewVerbArgsError is VerbArgsError(verb, argument, problem, did_you_mean).
func NewVerbArgsError(verb jsonValue, argument, problem string, didYouMean []string) *VerbArgsError {
	e := &VerbArgsError{Verb: ShownKey(verb), Argument: argument, DidYouMean: didYouMean}
	if name, ok := verb.(string); ok {
		if _, known := RouteNamed(name); known {
			e.Accepted = VerbUsage(name)
		}
	}
	hint, shape := "", ""
	if len(didYouMean) > 0 {
		hint = " Did you mean " + strings.Join(didYouMean, ", ") + "?"
	}
	if e.Accepted != "" {
		shape = " Accepted: " + e.Accepted
	}
	e.message = fmt.Sprintf("%s: %s %s.%s%s", e.Verb, argument, problem, hint, shape)
	return e
}

// ShownKey is a guest-supplied key name, only when it is a plain identifier (never echo arbitrary text).
func ShownKey(key jsonValue) string {
	if s, ok := key.(string); ok && safeKey.MatchString(s) {
		return s
	}
	return "<an option>"
}

// FlagName is the flag a key names: clearState, clear_state and clear-state all name --clear-state (without the dashes).
func FlagName(key string) string {
	var b strings.Builder
	var prev rune = -1
	for _, r := range key {
		if r >= 'A' && r <= 'Z' && (prev >= 'a' && prev <= 'z' || prev >= '0' && prev <= '9') {
			b.WriteByte('-')
		}
		b.WriteRune(r)
		prev = r
	}
	return strings.ToLower(strings.ReplaceAll(b.String(), "_", "-"))
}

func closeNames(word string, names []string) []string {
	return observe.CloseMatches(word, names, 3, 0.6)
}

// OptionType is the type notation of an option of kind in a JSON step.
func OptionType(kind string) string {
	switch {
	case kind == "F":
		return "boolean"
	case kind == "N2":
		return "[number, number]"
	case kind == "COND":
		return `["first-ui" | "ready" | "device-gone" | "cache-ready" | "background-idle"] | ["run-done" | "file", string]`
	case kind == "N+":
		return "number | number[]"
	case strings.HasPrefix(kind, "N"):
		return "number"
	case kind == "C":
		return "number | string"
	case strings.HasSuffix(kind, "+"):
		return "string[]"
	}
	return "string"
}

// VerbUsage is one line describing the JSON step of route name.
func VerbUsage(name string) string {
	route, ok := RouteNamed(name)
	if !ok {
		return ""
	}
	params := make([]string, 0, len(route.Pos))
	for _, kind := range route.Pos {
		params = append(params, OptionType(kind))
	}
	for i, choices := range route.Choices {
		quoted := make([]string, 0, len(choices))
		for _, c := range choices {
			quoted = append(quoted, codemode.Quote(c, true))
		}
		if i < len(params) {
			params[i] = strings.Join(quoted, " | ")
		}
	}
	var fields []string
	if len(params) > 0 {
		shown := make([]string, 0, len(params))
		for i, kind := range params {
			mark := "?"
			if i < route.MinPos {
				mark = ""
			}
			shown = append(shown, kind+mark)
		}
		fields = append(fields, "pos: ["+strings.Join(shown, ", ")+"]")
	}
	if len(route.Flags) > 0 {
		need := route.RequiredFlags
		flags := make([]string, 0, len(route.Flags))
		for flag := range route.Flags {
			flags = append(flags, flag)
		}
		slices.SortFunc(flags, func(a, b string) int {
			if an, bn := !slices.Contains(need, a), !slices.Contains(need, b); an != bn {
				if an {
					return 1
				}
				return -1
			}
			return strings.Compare(a, b)
		})
		more := ""
		if len(flags) > 24 {
			flags, more = flags[:24], "; ..."
		}
		parts := make([]string, 0, len(flags))
		for _, flag := range flags {
			mark := "?"
			if slices.Contains(need, flag) {
				mark = ""
			}
			parts = append(parts, fmt.Sprintf("%q%s: %s", flag[2:], mark, OptionType(route.Flags[flag])))
		}
		head := "flags?: {"
		if len(need) > 0 {
			head = "flags: {"
		}
		fields = append(fields, head+strings.Join(parts, "; ")+more+"}")
	}
	if len(fields) == 0 {
		return name + " step"
	}
	return name + " step: {" + strings.Join(fields, ", ") + "}"
}

// coerceNumber is a number an agent wrote as text ("5", "-1.5") as the number; any other value as it is.
func coerceNumber(value any) any {
	text, ok := value.(string)
	if !ok || !numberText.MatchString(text) {
		return value
	}
	if strings.Contains(text, ".") {
		f, err := strconv.ParseFloat(text, 64)
		if err != nil {
			return value
		}
		return runjson.Float(f)
	}
	n, err := strconv.ParseInt(text, 10, 64)
	if err != nil {
		return value
	}
	return json.Number(strconv.FormatInt(n, 10))
}

// pyNumberText is str(value) of a JSON number as Python prints the int or float it decodes to.
func pyNumberText(value any) string {
	switch n := value.(type) {
	case json.Number:
		if _, isInt := runjson.Int(n); isInt || !strings.ContainsAny(string(n), ".eE") {
			if i, ok := new(big.Int).SetString(string(n), 10); ok {
				return i.String()
			}
		}
		if record, err := codemode.ParseRecord([]byte(n)); err == nil {
			return record.JSON(codemode.JSONStyle{})
		}
		return string(n)
	case int:
		return strconv.Itoa(n)
	case int64:
		return strconv.FormatInt(n, 10)
	case float64:
		return pyNumberText(runjson.Float(n))
	}
	return fmt.Sprint(value)
}

// isNumber is `isinstance(v, (int, float)) and not isinstance(v, bool)`.
func isNumber(value any) bool {
	switch value.(type) {
	case json.Number, int, int64, float64:
		return true
	}
	return false
}

// ValueFor is value_for: the CLI word of one value of kind, checked; a refused value is a *ValueError.
func ValueFor(kind string, value jsonValue, area Area) (string, error) {
	if kind == "C" && isNumber(value) {
		return ValueFor("N", value, area)
	}
	if strings.HasPrefix(kind, "N") {
		value = coerceNumber(value)
		f, finite := runjson.Number(value)
		if !isNumber(value) || !finite {
			return "", valueError("expected a finite number")
		}
		if _, bound, ok := strings.Cut(kind, ":"); ok {
			limit, err := strconv.ParseFloat(bound, 64)
			if err != nil || f < 0 || f > limit {
				return "", valueError("number is outside the declared interval")
			}
		}
		return pyNumberText(value), nil
	}
	text, ok := value.(string)
	if !ok || text == "" || kind != "J" && utf8.RuneCountInString(text) > maxText || strings.ContainsFunc(text, func(r rune) bool { return r < 32 && (kind != "JS" || r != '\n' && r != '\t') }) {
		return "", valueError("expected bounded text without control characters")
	}
	if kind != "L" && strings.HasPrefix(text, "--") {
		return "", valueError("flag-like values are refused")
	}
	switch kind {
	case "RUN":
		if !runpolicy.IsRunName(text) {
			return "", valueError("expected a run name")
		}
	case "W":
		if !runpolicy.IsWord(text) || strings.Trim(text, " .") == "" {
			return "", valueError("expected a short word")
		}
	case "PI", "PO", "PO-":
		return artifactPath(area, text, kind != "PI")
	case "A":
		if !runpolicy.IsAppName(text) {
			return artifactPath(area, text, false)
		}
	case "APP":
		if !runpolicy.IsAppName(text) {
			return "", valueError("expected an app name or use the app artifact option")
		}
	}
	return text, nil
}

// vector is value when it is a list of count items.
func vector(value any, count int) ([]any, error) {
	list, ok := value.([]any)
	if !ok || len(list) != count {
		return nil, valueError(fmt.Sprintf("expected %d arguments", count))
	}
	return list, nil
}

// isScalarArg is `isinstance(args, (str, int, float)) and not isinstance(args, bool)`.
func isScalarArg(value any) bool {
	_, text := value.(string)
	return text || isNumber(value)
}

// normalArgs is (pos, flags, rest) from what an agent writes: {pos, flags}, a bare list or value for pos, flags at the top
// level, opts/options for flags, camelCase or snake_case flag names and one string for a list flag.
func normalArgs(name string, route *Route, args any, admin bool) (pos any, flags runjson.Object, rest runjson.Object, err error) {
	switch {
	case isList(args):
		args = runjson.Object{"pos": args}
	case isScalarArg(args):
		args = runjson.Object{"pos": []any{args}}
	}
	obj, ok := args.(runjson.Object)
	if !ok {
		return nil, nil, nil, NewVerbArgsError(name, "the second argument", "is not an object", nil)
	}
	declared := maps2(route.Flags, nil)
	if admin {
		declared = maps2(route.Flags, route.AdminFlags)
	}
	var holders []string
	for _, key := range []string{"flags", "opts", "options"} {
		if _, ok := obj[key]; ok {
			holders = append(holders, key)
		}
	}
	if len(holders) > 1 {
		return nil, nil, nil, NewVerbArgsError(name, strings.Join(holders, " and "), "both hold flags: use flags only", nil)
	}
	raw := runjson.Object{}
	if len(holders) == 1 {
		held, isObj := obj[holders[0]].(runjson.Object)
		if !isObj {
			return nil, nil, nil, NewVerbArgsError(name, holders[0], "is not an object of flags", nil)
		}
		raw = held
	}
	type pair struct {
		value any
		key   string
	}
	var pairs []pair
	for _, key := range sortedKeys(raw) {
		pairs = append(pairs, pair{key: key, value: raw[key]})
	}
	for _, key := range sortedKeys(obj) {
		if key != "pos" && key != "image" && !slices.Contains(holders, key) {
			pairs = append(pairs, pair{key: key, value: obj[key]})
		}
	}
	flags = runjson.Object{}
	names := make([]string, 0, len(declared))
	for flag := range declared {
		names = append(names, flag)
	}
	sortStrings(names)
	for _, p := range pairs {
		flag := FlagName(p.key)
		if _, adminOnly := route.AdminFlags["--"+flag]; !admin && adminOnly {
			return nil, nil, nil, &runpolicy.Refused{Status: 403, Kind: "scope", Message: name + " needs admin permission for this option"}
		}
		kind, known := declared["--"+flag]
		if !known {
			where := "is not pos, flags, image or an option of this verb"
			if _, inRaw := raw[p.key]; inRaw {
				where = "is not an option of this verb"
			}
			var hints []string
			for _, c := range closeNames("--"+flag, names) {
				hints = append(hints, `flags["`+c[2:]+`"]`)
			}
			return nil, nil, nil, NewVerbArgsError(name, ShownKey(p.key), where, hints)
		}
		if _, twice := flags[flag]; twice {
			return nil, nil, nil, NewVerbArgsError(name, ShownKey(p.key), "is given twice", nil)
		}
		value := p.value
		if _, isText := value.(string); (isText || isNumber(value)) && strings.HasSuffix(kind, "+") {
			value = []any{value}
		}
		if strings.HasPrefix(kind, "N") && kind != "N2" && kind != "N+" {
			value = coerceNumber(value)
		}
		flags[flag] = value
	}
	pos, given := obj["pos"]
	if !given {
		pos = route.Raw["default_pos"]
		if pos == nil {
			pos = []any{}
		}
	}
	if isScalarArg(pos) {
		pos = []any{pos}
	}
	rest = runjson.Object{}
	if image, ok := obj["image"]; ok {
		rest["image"] = image
	}
	return pos, flags, rest, nil
}

func isList(v any) bool {
	_, ok := v.([]any)
	return ok
}

func maps2(a, b map[string]string) map[string]string {
	out := make(map[string]string, len(a)+len(b))
	for k, v := range a {
		out[k] = v
	}
	for k, v := range b {
		out[k] = v
	}
	return out
}

// unknownVerb is the refusal of a name that is no route.
func unknownVerb(name any) error {
	var hints []string
	if text, ok := name.(string); ok {
		hints = closeNames(text, RouteNames())
	}
	return NewVerbArgsError(name, "the verb name", "is not a code-mode verb", hints)
}

// Normalized is the {pos, flags[, image]} an agent meant: normal_args, then path arguments as caller paths (/tmp/mp -> out/mp;
// flag paths stay strict). The broker derives outputs and budgets from this, the same as Translate.
func Normalized(name jsonValue, args jsonValue, admin bool) (runjson.Object, error) {
	text, _ := name.(string)
	route, ok := RouteNamed(text)
	if _, isText := name.(string); !isText || !ok {
		return nil, unknownVerb(name)
	}
	pos, flags, rest, err := normalArgs(text, route, args, admin)
	if err != nil {
		return nil, err
	}
	if list, isList := pos.([]any); isList {
		out := make([]any, 0, len(list))
		for i, value := range list {
			if i < len(route.Pos) {
				value = CallerPath(route.Pos[i], value)
			}
			out = append(out, value)
		}
		pos = out
	}
	result := runjson.Object{"pos": pos, "flags": flags}
	for k, v := range rest {
		result[k] = v
	}
	return result, nil
}

// pinnedValueWords are the words a value rule judges, each the verb's own name for what it does; any other value is refused.
func pinnedValueWords() map[[2]string][]string {
	conds := runpolicy.WaitConds()
	words := make([]string, 0, len(conds))
	for _, c := range conds {
		words = append(words, c.Name)
	}
	return map[[2]string][]string{{"wait", "--for"}: words}
}

// PinnedRefusal is why serve's serve_pinned rule refuses this command line to the token, false for none: a device-pinned
// token (admin or not) may not set the rule's flags or start the rule's values with its words, and no token but an unpinned
// admin may start its unprivileged values with theirs. Read from the catalog for the verb the words name, on the script's words
// before the broker adds its own (OwnRuns' checked --run). device list is answered instead, cut to the token's devices.
func PinnedRefusal(rec runjson.Object, argv []string) (string, bool) {
	return pinnedRefusal(rec, argv, pinnedValueWords())
}

func pinnedRefusal(rec runjson.Object, argv []string, valueWords map[[2]string][]string) (string, bool) {
	if len(argv) == 0 {
		return "", false
	}
	t := table()
	verb := argv[0]
	if two := strings.Join(argv[:min(2, len(argv))], " "); slices.Contains(t.Names, two) {
		verb = two
	}
	op := t.Pinned[verb]
	rule := op.Rule
	pinned := runjson.Truthy(rec["devices"])
	end := len(argv)
	if at := slices.Index(argv, "--"); at >= 0 {
		end = at
	}
	words := argv[1:max(1, end)]
	if pinned && rule.Refuse && slices.Contains(pinnedRefused(), strings.ReplaceAll(verb, " ", "-")) {
		return verb + " reaches past one device; a token pinned to a device cannot use it", true
	}
	refused := map[string][]string{}
	if pinned {
		for flag, starts := range rule.Values {
			refused[flag] = slices.Clone(starts)
		}
	}
	if pinned || !runpolicy.IsAdmin(rec) {
		for flag, starts := range rule.Unprivileged {
			refused[flag] = append(refused[flag], starts...)
		}
	}
	ruled := slices.Clone(rule.Flags)
	for flag := range rule.Values {
		ruled = append(ruled, flag)
	}
	for flag := range refused {
		ruled = append(ruled, flag)
	}
	abbreviates := func(flag string) bool {
		return slices.ContainsFunc(ruled, func(r string) bool { return strings.HasPrefix(r, flag) })
	}
	// no door writes an option after `--`: a ruled one there is refused, not left to the core's parser
	if (pinned || len(refused) > 0) && slices.Contains(argv, "--") {
		for _, word := range argv[min(len(words)+2, len(argv)):] {
			if flag, _, _ := strings.Cut(word, "="); len(flag) > 2 && abbreviates(flag) {
				return verb + " " + flag + " after --: a token pinned to a device cannot use it", true
			}
		}
	}
	for i, word := range words {
		flag, _, _ := strings.Cut(word, "=")
		// argparse takes an abbreviation of a ruled flag as the flag: refused, so the rule never hangs on the spelling
		if strings.HasPrefix(flag, "--") && !slices.Contains(op.Flags, flag) && abbreviates(flag) {
			return verb + " " + flag + ": spell the flag out in full", true
		}
		if pinned && slices.Contains(rule.Flags, flag) {
			return verb + " " + flag + " reaches past the device this token is pinned to", true
		}
		// a ruled value only as a door writes it: the option, then one of the verb's own words (no alias, no cond:arg)
		starts, isRefused := refused[flag]
		if !isRefused {
			continue
		}
		value, hasValue := "", false
		if word == flag && i+1 < len(words) {
			value, hasValue = words[i+1], true
		}
		known := valueWords[[2]string{verb, flag}]
		isKnown := hasValue && slices.Contains(known, value)
		shown := verb + " " + word
		if hasValue {
			shown = verb + " " + flag + " " + value
		}
		ruledValue := hasValue && slices.Contains(starts, value)
		switch {
		case pinned && (!isKnown || ruledValue):
			return shown + ": a token pinned to a device cannot use it", true
		case !isKnown: // a member's token: the true reason, not the pinned one
			return shown + ": a scoped token names the value by its own word (" + flag + " WORD)", true
		case ruledValue:
			return shown + ": only an administrator's token can use it", true
		}
	}
	return "", false
}

// CheckedRoute is the route of name, refused to a token that may not use it: a device-pinned token (admin or not) a route
// that reaches past one device, a scoped token another device or a route outside its scopes. rec nil is no
// authority.
func CheckedRoute(name jsonValue, rec runjson.Object, device *string) (*Route, error) {
	text, _ := name.(string)
	route, ok := RouteNamed(text)
	if _, isText := name.(string); !isText || !ok {
		return nil, unknownVerb(name)
	}
	if rec != nil && runjson.Truthy(rec["devices"]) && slices.Contains(pinnedRefused(), text) {
		return nil, &runpolicy.Refused{Status: 403, Kind: "scope", Message: text + " reaches past one device; a token pinned to a device cannot use it"}
	}
	if rec != nil && !runpolicy.IsAdmin(rec) {
		got, err := runpolicy.DeviceFor(rec, device)
		if err != nil {
			return nil, err
		}
		if !runpolicy.SameDevice(got, device) {
			return nil, &runpolicy.Refused{Status: 403, Kind: "scope", Message: "the token needs permission for the selected device"}
		}
		held := runpolicy.ScopesOf(rec)
		if !slices.ContainsFunc(route.Scope, func(s string) bool { return slices.Contains(held, s) }) {
			return nil, runpolicy.ScopeRefusal(rec, text, route.Scope)
		}
	}
	return route, nil
}

// Translate is the checked route and the command line of a JSON step (translate). rec nil is no authority; device nil is no
// device field. A malformed step is a *VerbArgsError, a refused one a *runpolicy.Refused; a file system failure is passed on.
func Translate(name string, args jsonValue, area Area, rec runjson.Object, device *string) (*Route, []string, error) {
	route, err := CheckedRoute(name, rec, device)
	if err != nil {
		return nil, nil, err
	}
	norm, err := Normalized(name, args, rec == nil || runpolicy.IsAdmin(rec))
	if err != nil {
		return nil, nil, err
	}
	pos, isList := norm["pos"].([]any)
	flags, _ := norm["flags"].(runjson.Object)
	if !isList {
		return nil, nil, NewVerbArgsError(name, "pos", "is not a list", nil)
	}
	if least, most := route.MinPos, len(route.Pos); len(pos) < least || len(pos) > most {
		takes := strconv.Itoa(least)
		if most != least {
			takes += " to " + strconv.Itoa(most)
		}
		return nil, nil, NewVerbArgsError(name, "pos", fmt.Sprintf("has %d value(s); this verb takes %s", len(pos), takes), nil)
	}
	if image, ok := norm["image"]; ok {
		if _, isBool := image.(bool); !route.Screen || !isBool {
			return nil, nil, NewVerbArgsError(name, "image", "is a boolean, and only on a screen verb", nil)
		}
	}
	parsed := make([]string, 0, len(pos))
	for i, value := range pos {
		kind := route.Pos[i]
		word, wordErr := posValue(route, kind, value, area)
		if wordErr != nil {
			var ve *ValueError
			if errors.As(wordErr, &ve) {
				return nil, nil, NewVerbArgsError(name, fmt.Sprintf("pos[%d]", i), "was refused ("+ve.Message+")", nil)
			}
			return nil, nil, wordErr
		}
		parsed = append(parsed, word)
	}
	for index, choices := range route.Choices {
		if len(parsed) <= index || !slices.Contains(choices, parsed[index]) {
			quoted := make([]string, 0, len(choices))
			for _, c := range choices {
				quoted = append(quoted, codemode.Quote(c, true))
			}
			return nil, nil, NewVerbArgsError(name, fmt.Sprintf("pos[%d]", index), "must be one of "+strings.Join(quoted, ", "), nil)
		}
	}
	opts, tail, err := flagArgv(name, route, flags, area, rec)
	if err != nil {
		var ve *ValueError
		if errors.As(err, &ve) {
			return nil, nil, NewVerbArgsError(name, "flags", "were refused ("+ve.Message+")", nil)
		}
		return nil, nil, err
	}
	for _, flag := range route.RequiredFlags {
		if _, given := flags[flag[2:]]; !given {
			return nil, nil, NewVerbArgsError(name, "flags."+flag[2:], "is required", nil)
		}
	}
	// The subcommand selector is a fixed manifest entry, never guest argv.
	argv := slices.Clone(route.CLI)
	switch {
	case route.PosFirst:
		argv = slices.Concat(argv, parsed, opts, tail)
	case slices.ContainsFunc(parsed, func(v string) bool { return strings.HasPrefix(v, "-") }):
		// after `--` the core reads only plain words: the tail's options go before it
		argv = slices.Concat(argv, opts, tail, []string{"--"}, parsed)
	default:
		argv = slices.Concat(argv, opts, parsed, tail)
	}
	return route, argv, nil
}

// posValue is one positional's word: these routes put positionals before options with no `--`, so a leading `-` would read as
// an option there.
func posValue(route *Route, kind string, value any, area Area) (string, error) {
	if text, isText := value.(string); route.PosFirst && (kind == "W" || kind == "T") && isText && strings.HasPrefix(text, "-") {
		return "", valueError("a leading - is refused")
	}
	return ValueFor(kind, CallerPath(kind, value), area)
}

// flagArgv is the options of a step's flags, and the tail a wait condition adds after them.
func flagArgv(name string, route *Route, flags runjson.Object, area Area, rec runjson.Object) (opts, tail []string, err error) {
	for _, key := range sortedKeys(flags) {
		flag := "--" + key
		kind, known := route.Flags[flag]
		if !known {
			if kind, known = route.AdminFlags[flag]; !known {
				return nil, nil, NewVerbArgsError(name, "flags."+ShownKey(key), "is not an option of this verb", nil)
			}
			if rec != nil && !runpolicy.IsAdmin(rec) {
				return nil, nil, &runpolicy.Refused{Status: 403, Kind: "scope", Message: name + " needs admin permission for this option"}
			}
		}
		more, cond, err := AppendFlag(flag, kind, flags[key], area, opts)
		if err != nil {
			var ve *ValueError
			if errors.As(err, &ve) {
				return nil, nil, NewVerbArgsError(name, "flags."+ShownKey(key), "was refused ("+ve.Message+"); it takes "+OptionType(kind), nil)
			}
			return nil, nil, err
		}
		opts = more
		if cond != nil {
			tail = cond
		}
	}
	return opts, tail, nil
}

// AppendFlag appends FLAG's words to opts (and returns them); a wait condition returns its tail instead (cond, then opts as
// they were). A refused value is a *ValueError.
func AppendFlag(flag, kind string, value jsonValue, area Area, opts []string) (out, cond []string, err error) {
	switch {
	case kind == "F":
		b, isBool := value.(bool)
		if !isBool {
			return opts, nil, valueError("flag requires a boolean")
		}
		if b {
			opts = append(opts, flag)
		}
	case kind == "N2":
		pair, err := vector(value, 2)
		if err != nil {
			return opts, nil, err
		}
		words := []string{flag}
		for _, v := range pair {
			word, err := ValueFor("N", v, area)
			if err != nil {
				return opts, nil, err
			}
			words = append(words, word)
		}
		opts = append(opts, words...)
	case kind == "COND":
		list, isList := value.([]any)
		var name string
		if isList && len(list) > 0 {
			name, _ = list[0].(string)
		}
		extra, known := runpolicy.WaitCondArg(name)
		if !isList || len(list) == 0 || !known {
			return opts, nil, valueError("expected a declared wait condition")
		}
		count := 1
		if extra != "" {
			count = 2
		}
		if _, err := vector(value, count); err != nil {
			return opts, nil, err
		}
		cond = []string{flag, name}
		if extra != "" {
			word, err := ValueFor(extra, list[1], area)
			if err != nil {
				return opts, nil, err
			}
			cond = append(cond, word)
		}
		return opts, cond, nil
	case strings.HasSuffix(kind, "+"):
		list, isList := value.([]any)
		if !isList || len(list) > 32 {
			return opts, nil, valueError("expected at most 32 option values")
		}
		for _, v := range list {
			word, err := ValueFor(kind[:len(kind)-1], v, area)
			if err != nil {
				return opts, nil, err
			}
			opts = append(opts, flag+"="+word)
		}
	default:
		word, err := ValueFor(kind, value, area)
		if err != nil {
			return opts, nil, err
		}
		opts = append(opts, flag+"="+word)
	}
	return opts, nil, nil
}

// Rename is args with some keys renamed.
func Rename(args runjson.Object, names map[string]string) runjson.Object {
	out := make(runjson.Object, len(args))
	for key, value := range args {
		if to, ok := names[key]; ok {
			key = to
		}
		out[key] = value
	}
	return out
}

// ConditionFlags are an expect object's flags: visible and gone as lists, timeout in seconds ("5s"), each key with prefix and
// written as the command line's.
func ConditionFlags(args runjson.Object, prefix string) runjson.Object {
	flags := runjson.Object{}
	for key, value := range args {
		if _, isText := value.(string); isText && (key == "visible" || key == "gone") {
			value = []any{value}
		}
		if key == "timeout" {
			value = pyStr(value) + "s"
		}
		if key == "allowUnread" {
			key = "allow-unread"
		}
		flags[prefix+key] = value
	}
	return flags
}

// pyStr is str(value) of a decoded JSON value.
func pyStr(value any) string {
	switch v := value.(type) {
	case nil:
		return "None"
	case bool:
		if v {
			return "True"
		}
		return "False"
	case string:
		return v
	}
	if isNumber(value) {
		return pyNumberText(value)
	}
	if record, err := codemode.ParseRecord(runjson.Encode(value)); err == nil {
		return record.JSON(codemode.JSONStyle{})
	}
	return fmt.Sprint(value)
}

// dragHoldMS is how long a drag holds before it moves, when the call does not say.
const dragHoldMS = 1000

// keyError is Python's KeyError of a missing argument (its text is the key's repr).
func keyError(key string) error { return fmt.Errorf("'%s'", key) }

func member(args runjson.Object, key string) (any, error) {
	v, ok := args[key]
	if !ok {
		return nil, keyError(key)
	}
	return v, nil
}

func point(args runjson.Object, key, axis string) (any, error) {
	v, err := member(args, key)
	if err != nil {
		return nil, err
	}
	obj, ok := v.(runjson.Object)
	if !ok {
		return nil, fmt.Errorf("%s is not an object", key)
	}
	return member(obj, axis)
}

// GestureArgs is the route and its arguments of one d.gesture({kind, ...}) call (arguments already checked against the method's
// shape: a missing one is Python's KeyError).
func GestureArgs(args runjson.Object) (string, runjson.Object, error) {
	kind, err := member(args, "kind")
	if err != nil {
		return "", nil, err
	}
	expect, _ := args["expect"].(runjson.Object)
	flags := ConditionFlags(expect, "expect-")
	var pos []any
	route := "gesture-drag"
	switch kind {
	case "multitouch":
		if file, staged := args["planFile"]; staged {
			return "gesture-multitouch", runjson.Object{"pos": []any{file}, "flags": flags}, nil
		}
		plan, err := member(args, "plan")
		if err != nil {
			return "", nil, err
		}
		text, err := ScriptJSON(plan)
		if err != nil {
			return "", nil, err
		}
		flags["plan-json"] = text
		return "gesture-multitouch", runjson.Object{"pos": []any{}, "flags": flags}, nil
	case "rotate", "pinch":
		route = "gesture-" + kind.(string) //nolint:forcetypeassert // the case matched a string
		if ms, ok := args["durationMs"]; ok {
			flags["ms"] = ms
		}
		if distance, ok := args["distance"]; ok && kind == "rotate" {
			flags["distance"] = distance
		}
		last := "degrees"
		if kind == "pinch" {
			last = "scale"
		}
		for _, axis := range []string{"x", "y"} {
			v, err := point(args, "center", axis)
			if err != nil {
				return "", nil, err
			}
			pos = append(pos, v)
		}
		v, err := member(args, last)
		if err != nil {
			return "", nil, err
		}
		pos = append(pos, v)
	default:
		hold, ok := args["holdMs"]
		if !ok {
			hold = json.Number(strconv.Itoa(dragHoldMS))
		}
		flags["hold-ms"] = hold
		for _, end := range []string{"fromPoint", "to"} {
			for _, axis := range []string{"x", "y"} {
				v, err := point(args, end, axis)
				if err != nil {
					return "", nil, err
				}
				pos = append(pos, v)
			}
		}
	}
	return route, runjson.Object{"pos": pos, "flags": flags}, nil
}

// NetFakeArgs is the route arguments of one d.net.fake({...}) call: the fake as one JSON object, and beside it the file that a
// script names in its own folder.
func NetFakeArgs(args runjson.Object) (runjson.Object, error) {
	fake, flags := runjson.Object{}, runjson.Object{}
	for key, value := range args {
		if key == "file" {
			flags["file"] = value
			continue
		}
		fake[key] = value
	}
	text, err := ScriptJSON(fake)
	if err != nil {
		return nil, err
	}
	flags["fake-json"] = text
	return runjson.Object{"pos": []any{}, "flags": flags}, nil
}

// ScriptJSON is json.dumps(value, allow_nan=False, separators=(",", ":")) (ensure_ascii, Python's number spellings). A number
// out of a float's range is Python's ValueError.
func ScriptJSON(value jsonValue) (string, error) {
	if word, bad := outOfRange(value); bad {
		return "", valueError("Out of range float values are not JSON compliant: " + word)
	}
	record, err := codemode.ParseRecord(runjson.Encode(value))
	if err != nil {
		return "", err
	}
	return record.JSON(codemode.JSONStyle{Compact: true, ASCII: true}), nil
}

// outOfRange finds a JSON float that Python reads as infinity.
func outOfRange(value any) (string, bool) {
	switch v := value.(type) {
	case json.Number:
		if _, isInt := runjson.Int(v); isInt || !strings.ContainsAny(string(v), ".eE") {
			return "", false
		}
		f, err := strconv.ParseFloat(string(v), 64)
		if err != nil && math.IsInf(f, 0) {
			if f < 0 {
				return "-inf", true
			}
			return "inf", true
		}
	case []any:
		for _, item := range v {
			if word, bad := outOfRange(item); bad {
				return word, true
			}
		}
	case runjson.Object:
		for _, key := range sortedKeys(v) {
			if word, bad := outOfRange(v[key]); bad {
				return word, true
			}
		}
	}
	return "", false
}
