package typecheck

import (
	"errors"
	"fmt"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"unicode/utf16"
	"unicode/utf8"

	"frostline/codemode"
)

// Diagnostic is one thing the compiler said, at the script's own line and column.
type Diagnostic struct {
	Code       string `json:"code"`
	Message    string `json:"message"`
	DidYouMean string `json:"did_you_mean,omitempty"`
	Accepted   string `json:"accepted,omitempty"` // the typed signature of the method a wrong name meant
	Line       int    `json:"line"`
	Column     int    `json:"column"`
}

// finding is a diagnostic as the compiler printed it: its line in the wrapped file and its chain of messages.
type finding struct {
	chain              []string
	line, column, code int
}

const (
	maxMessage   = 400
	shownDevices = 8
)

// syntax are the parse errors: the script cannot run as written. The 8000s are type syntax in a .js script, which the
// sandbox does not strip.
var syntax = []int{1002, 1003, 1005, 1009, 1010, 1011, 1109, 1110, 1126, 1127, 1128, 1134, 1135, 1136, 1137, 1138, 1160, 1161, 1434,
	1435, 1436, 1442, 1472, 8002, 8003, 8004, 8006, 8008, 8009, 8010, 8011, 8012, 8013, 8016, 8017}

// unknownMember are "property does not exist" diagnostics, refused when the object is d, a namespace or fl.
var unknownMember = []int{2339, 2551}

// argument are the diagnostics of a wrong argument, refused inside a call of d.*, fl.* or search: a wrong type, an unknown
// option, a wrong count, a missing property.
var argument = []int{2322, 2345, 2353, 2554, 2555, 2559, 2561, 2739, 2740, 2741, 2769, 2820}

var (
	diagnosticLine = regexp.MustCompile(`^script\.(?:ts|js)\((\d+),(\d+)\): error TS(\d+): (.*)$`)
	otherLine      = regexp.MustCompile(`^(?:\S+\(\d+,\d+\): )?error TS\d+: `)
	ownType        = regexp.MustCompile(`on type '(FrostlineDevice|FrostlineHelpers|FrostlineGroup|Frostline\w+(?:Namespace|Group))'`)
	missingName    = regexp.MustCompile(`^Property '([^']+)' does not exist`)
	notAssignable  = regexp.MustCompile(`(?:Type|Argument of type) '(.+?)' is not assignable to (?:parameter of )?type '(.+)'`)
	didYouMean     = regexp.MustCompile(`Did you mean (?:to write )?'([^']+)'`)
	literal        = regexp.MustCompile(`"|(?:^|[^\w])\d`)
)

var errUnreadable = errors.New("the checker's output could not be read")

// parse reads the compiler's output. Diagnostics of other files (the declarations) are dropped; anything that is not a
// diagnostic is an error.
func parse(output string) ([]finding, error) {
	var found []finding
	ours := false
	for line := range strings.SplitSeq(output, "\n") {
		switch match := diagnosticLine.FindStringSubmatch(line); {
		case match != nil:
			row, rowErr := strconv.Atoi(match[1])
			column, columnErr := strconv.Atoi(match[2])
			code, codeErr := strconv.Atoi(match[3])
			if err := errors.Join(rowErr, columnErr, codeErr); err != nil {
				return nil, fmt.Errorf("%w: %w", errUnreadable, err)
			}
			found, ours = append(found, finding{line: row, column: column, code: code, chain: []string{match[4]}}), true
		case otherLine.MatchString(line):
			ours = false
		case strings.HasPrefix(line, " "):
			if ours && len(found) > 0 {
				last := &found[len(found)-1]
				last.chain = append(last.chain, strings.TrimSpace(line))
			}
		case strings.TrimSpace(line) != "":
			return nil, fmt.Errorf("%w: %q", errUnreadable, clip(line, 200))
		}
	}
	return found, nil
}

// offset is the byte index in script of the 1-based line and column, the column counted in UTF-16 units as the compiler does.
func offset(lines []string, line, column int) int {
	at := 0
	for _, before := range lines[:max(0, min(line-1, len(lines)))] {
		at += len(before) + 1
	}
	if line < 1 || line > len(lines) {
		return at
	}
	current := lines[line-1]
	for units, i := column-1, 0; units > 0 && i < len(current); {
		r, width := utf8.DecodeRuneInString(current[i:])
		units -= max(1, utf16.RuneLen(r))
		i += width
		at += width
	}
	return at
}

// widened says that a plain-JavaScript variable over literals widened to string or number, which no literal union accepts.
func widened(chain []string, surface *Surface) bool {
	for _, said := range slices.Backward(chain) {
		match := notAssignable.FindStringSubmatch(said)
		if match == nil {
			continue
		}
		source, target := match[1], match[2]
		if !slices.Contains([]string{"string", "number", "string[]", "number[]"}, source) {
			return false
		}
		return literal.MatchString(target) || slices.ContainsFunc(surface.LiteralTypes, func(name string) bool {
			return regexp.MustCompile(`\b` + regexp.QuoteMeta(name) + `\b`).MatchString(target)
		})
	}
	return false
}

// script is the checked script as the classifier reads it.
type script struct {
	surface *Surface
	handles map[string]bool
	lang    string
	lines   []string
	found   []token
	devices []string // the names d.on accepts, nil when they were not read
	known   bool
}

func newScript(source, lang string, devices []string, known bool, surface *Surface) *script {
	found := tokenize(source)
	return &script{surface: surface, lang: lang, lines: strings.Split(source, "\n"), found: found,
		handles: deviceVariables(found), devices: devices, known: known}
}

// classify splits what the compiler found into refusals and warnings.
func (s *script) classify(found []finding) (refusals, warnings []Diagnostic) {
	refusals, warnings = []Diagnostic{}, []Diagnostic{}
	for _, f := range found {
		entry, refuse := s.judge(f)
		if refuse {
			refusals = append(refusals, entry)
		} else {
			warnings = append(warnings, entry)
		}
	}
	return refusals, warnings
}

func (s *script) judge(f finding) (Diagnostic, bool) {
	if len(f.chain) == 0 {
		return Diagnostic{Code: "TS" + strconv.Itoa(f.code), Line: 1, Column: 1}, false
	}
	said := f.chain[0]
	message := said
	if len(f.chain) > 1 {
		message = strings.TrimSuffix(said, ".") + ": " + f.chain[len(f.chain)-1]
	}
	// one wrapper line sits above the script
	entry := Diagnostic{Code: "TS" + strconv.Itoa(f.code), Line: min(max(f.line-1, 1), len(s.lines)), Column: f.column}
	refuse := slices.Contains(syntax, f.code)
	switch {
	case slices.Contains(unknownMember, f.code):
		owner := ownType.FindStringSubmatch(said)
		name := missingName.FindStringSubmatch(said)
		if owner == nil || name == nil {
			break
		}
		if at := offset(s.lines, f.line-1, f.column); !s.called(at) && (owner[1] == "FrostlineHelpers" || caught(s.found, at)) {
			break // fl is a plain object: reading a member it lacks (fl.help?.()) is no error. d throws, and a try catches it
		}
		refuse = true
		if scope, group := groupScope(owner[1]); group {
			message = s.groupMessage(message, scope, name[1])
		} else {
			entry.DidYouMean, entry.Accepted = s.surface.Meant(namespaceOf(owner[1]), name[1])
		}
		if match := didYouMean.FindStringSubmatch(said); entry.DidYouMean == "" && match != nil {
			entry.DidYouMean = match[1]
		}
	case slices.Contains(argument, f.code):
		call := enclosingCall(s.found, offset(s.lines, f.line-1, f.column))
		refuse = ownCall(call, s.handles, s.surface) && (s.lang != "js" || !widened(f.chain, s.surface))
		if match := didYouMean.FindStringSubmatch(strings.Join(f.chain, " ")); match != nil {
			entry.DidYouMean = match[1]
		}
		if name, ok := s.unknownDevice(f.chain, call, offset(s.lines, f.line-1, f.column)); ok {
			entry.DidYouMean = nearest(name, s.devices)
			message = s.deviceMessage(name, entry.DidYouMean)
		}
	}
	entry.Message = clip(message, maxMessage)
	return entry, refuse
}

// called says whether the name at offset is called there: name(
func (s *script) called(offset int) bool {
	for i, t := range s.found {
		if t.start >= offset {
			return i+1 < len(s.found) && s.found[i+1].is("(")
		}
	}
	return false
}

// unknownDevice is the literal name a diagnostic, inside call and at the byte offset at, says is no device's. The compiler
// names the type DeviceName only while the union has several members: with one device or none it prints the members, so
// inside d.on or d.all a target made of nothing else says the same.
func (s *script) unknownDevice(chain, call []string, at int) (string, bool) {
	if !s.known {
		return "", false
	}
	names := len(call) > 0 && (call[len(call)-1] == "on" || call[len(call)-1] == "all")
	for _, said := range chain {
		match := notAssignable.FindStringSubmatch(said)
		if len(match) != 3 {
			continue
		}
		declared := strings.Contains(match[2], "DeviceName")
		if !declared && (!names || !s.deviceTypes(match[2])) {
			continue
		}
		if name, quoted := strings.CutPrefix(match[1], `"`); quoted {
			if name = strings.TrimSuffix(name, `"`); codemode.IsDeviceName(name) { // else d.on(name, {create: true}) is no advice
				return name, true
			}
		} else if match[1] == "string" { // with no literal in the target the compiler widens the script's own
			if i := slices.IndexFunc(s.found, func(t token) bool { return t.kind == text && t.start == at }); i >= 0 &&
				codemode.IsDeviceName(s.found[i].text) {
				return s.found[i].text, true
			}
		}
	}
	return "", false
}

// deviceTypes says that a printed target type holds only what names a device: the caller's names, a handle, d.on's options.
func (s *script) deviceTypes(target string) bool {
	for part := range strings.SplitSeq(target, " | ") {
		name, quoted := strings.CutPrefix(part, `"`)
		if part != "FrostlineDevice" && part != "OnArguments" && (!quoted || !slices.Contains(s.devices, strings.TrimSuffix(name, `"`))) {
			return false
		}
	}
	return true
}

func (s *script) deviceMessage(name, meant string) string {
	// the run's own device comes first; a long list is cut
	list := strings.Join(s.devices[:min(len(s.devices), shownDevices)], ", ")
	if more := len(s.devices) - shownDevices; more > 0 {
		list += fmt.Sprintf(" and %d more: d.device.list()", more)
	}
	if list == "" {
		list = "none yet"
	}
	end := "."
	if meant != "" {
		end = fmt.Sprintf("; did you mean %q?", meant)
	}
	return fmt.Sprintf("%q is not one of your devices (%s)%s A new device: d.on(%q, {create: true})", name, list, end, name)
}

// namespaceOf is the namespace a declared type stands for: "" is d, "fl" the helpers.
func namespaceOf(declared string) string {
	switch declared {
	case "FrostlineDevice":
		return ""
	case "FrostlineHelpers":
		return "fl"
	}
	return strings.ToLower(strings.TrimSuffix(strings.TrimPrefix(declared, "Frostline"), "Namespace"))
}

// groupScope is the namespace a declared group type stands for ("" is the group itself), when declared is one.
func groupScope(declared string) (scope string, group bool) {
	scope, group = strings.CutSuffix(strings.TrimPrefix(declared, "Frostline"), "Group")
	return strings.ToLower(scope), group
}

// groupMessage says where a device method that no group has runs, as the worker's own refusal does; for any other name
// the compiler's message stands.
func (s *script) groupMessage(message, scope, name string) string {
	path := strings.TrimPrefix(scope+"."+name, ".")
	if !slices.ContainsFunc(s.surface.Methods, func(method string) bool { return method == path || strings.HasPrefix(method, path+".") }) {
		return message
	}
	return fmt.Sprintf("d.%s does not run on a group: call it on one member, g.members[i].%s", path, path)
}

// nearest is the candidate a mistyped name most likely meant, or "".
func nearest(name string, candidates []string) string {
	best, score := "", max(1, utf8.RuneCountInString(name)/3)+1
	for _, candidate := range candidates {
		if d := codemode.Distance(name, candidate); d < score {
			best, score = candidate, d
		}
	}
	return best
}

// clip cuts text to at most n bytes on a rune boundary.
func clip(value string, n int) string {
	if len(value) <= n {
		return value
	}
	for n > 0 && !utf8.RuneStart(value[n]) {
		n--
	}
	return value[:n]
}
