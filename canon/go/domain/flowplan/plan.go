// Package flowplan reads a Maestro flow file's top-level steps before a run, as `frostline test flow` numbers them, and cuts a
// flow after one of them. Only the shape a flow has is read: the commands section (after `---`) is a block list, one command per
// item. A takeScreenshot step names a state (inline or as `path:` or `name:`); the assertVisible steps just before it are what
// the flow itself proved was on that screen. review/pack.py's flow_plan reads the same shape the same way, and its checkpoint
// ids are the state ids here.
package flowplan

import (
	"errors"
	"path"
	"regexp"
	"strconv"
	"strings"
)

// Step is one top-level step: its number (1-based, the report's `n`), its command, the state a takeScreenshot names, and the text
// an assertVisible asserts.
type Step struct {
	Cmd    string
	Shot   string
	Assert string
	under  string // the nested key with no value of its own that the lines below it belong to
	app    string // the app a launchApp names ("" for the flow's own)
	// line is the index of the item's first line in the file.
	line     int
	N        int
	optional bool
	keeps    bool // a launchApp that leaves a running app as it is (stopApp: false)
}

// State is a state the flow declares: a takeScreenshot step, by the id a review bundle gives its checkpoint.
type State struct {
	ID     string   `json:"id"`
	Labels []string `json:"labels,omitempty"`
	Step   int      `json:"step"`
}

// Plan is a flow file's top-level steps, and the file's lines they were read from.
type Plan struct {
	lines []string
	Steps []Step
	body  int // the index of the first line of the commands section
}

// ErrShape is a flow file this reader does not read: a commands section that is not a block list of one command per item.
var ErrShape = errors.New("the flow's commands are not a plain list of one command per item (flow style or another shape)")

// ErrNoState is a state the flow does not declare.
var ErrNoState = errors.New("no such state in the flow")

// Read reads text's top-level steps.
func Read(text string) (*Plan, error) {
	lines := strings.Split(text, "\n")
	p := &Plan{lines: lines}
	for i, line := range lines {
		if strings.TrimRight(line, " \t\r") == "---" {
			p.body = i + 1
			break
		}
	}
	indent := -1
	for i := p.body; i < len(lines); i++ {
		line := strings.TrimRight(lines[i], "\r")
		bare := strings.TrimLeft(line, " ")
		if strings.TrimSpace(bare) == "" || strings.HasPrefix(bare, "#") {
			continue
		}
		lead := len(line) - len(bare)
		if indent < 0 {
			if !strings.HasPrefix(bare, "- ") {
				return nil, ErrShape
			}
			indent = lead
		}
		switch {
		case lead == indent && strings.HasPrefix(bare, "-"):
			item := strings.TrimSpace(bare[1:])
			if strings.HasPrefix(item, "{") || strings.HasPrefix(item, "[") {
				return nil, ErrShape
			}
			step := Step{N: len(p.Steps) + 1, line: i}
			if cmd, rest, colon := strings.Cut(item, ":"); colon {
				step.Cmd = strings.TrimSpace(cmd)
				if strings.TrimSpace(rest) != "" {
					step.inline(scalar(rest))
				}
			} else {
				step.Cmd = scalar(item)
			}
			p.Steps = append(p.Steps, step)
		case lead <= indent:
			return nil, ErrShape
		case len(p.Steps) > 0:
			p.Steps[len(p.Steps)-1].nested(strings.TrimSpace(line))
		}
	}
	if len(p.Steps) == 0 {
		return nil, ErrShape
	}
	return p, nil
}

// AppID is the app that the header of text, a flow file of any shape, names ("" for none, or one that is only known when it runs).
func AppID(text string) string {
	for line := range strings.SplitSeq(text, "\n") {
		line = strings.TrimRight(line, " \t\r")
		if line == "---" {
			break
		}
		if value, ok := strings.CutPrefix(line, "appId:"); ok {
			if id := scalar(value); !strings.Contains(id, "$") {
				return id
			}
		}
	}
	return ""
}

func (s *Step) inline(value string) {
	switch s.Cmd {
	case "takeScreenshot":
		s.Shot = value
	case "assertVisible":
		s.Assert = value
	case "launchApp":
		s.app = value
	}
}

// nested reads a line inside the step: a takeScreenshot's path or name, an assertVisible's text, an extendedWaitUntil's visible
// text (an optional wait proves nothing).
func (s *Step) nested(line string) {
	key, rest, colon := strings.Cut(line, ":")
	if !colon {
		return
	}
	key, value := scalar(key), scalar(rest)
	switch {
	case s.Cmd == "takeScreenshot" && s.Shot == "" && (key == "path" || key == "name"):
		s.Shot = value
	case s.Cmd == "assertVisible" && s.Assert == "" && key == "text":
		s.Assert = value
	case s.Cmd == "launchApp" && key == "appId":
		s.app = value
	case s.Cmd == "launchApp" && key == "stopApp":
		s.keeps = value != "true" // YAML has many words for false: no, off, 0, nothing at all
	case s.Cmd == "extendedWaitUntil" && key == "optional":
		s.optional = value == "true"
	case s.Cmd == "extendedWaitUntil" && s.Assert == "" && (key == "visible" || (key == "text" && s.under == "visible")):
		s.Assert = value
	}
	if value == "" {
		s.under = key
	}
}

// scalar is a plain or quoted YAML scalar on one line, its comment left out.
func scalar(text string) string {
	t := strings.TrimSpace(text)
	if t != "" && (t[0] == '"' || t[0] == '\'') {
		q := t[0]
		end := strings.IndexByte(t[1:], q)
		if end >= 0 {
			end++
		}
		for q == '\'' && end > 0 && end+1 < len(t) && t[end+1] == '\'' { // '' is a quote inside single quotes
			next := strings.IndexByte(t[end+2:], q)
			if next < 0 {
				end = -1
				break
			}
			end += 2 + next
		}
		body := t[1:]
		if end > 0 {
			body = t[1:end]
		}
		if q == '\'' {
			return strings.ReplaceAll(body, "''", "'")
		}
		return doubleQuoted(t[1:])
	}
	return strings.TrimSpace(commentRe.Split(t, 2)[0])
}

// doubleQuoted is the body of a double-quoted YAML scalar, up to its closing quote, with its escapes read (\\ \" \n \t \/ \uXXXX;
// another escape is kept as written).
func doubleQuoted(t string) string {
	var b strings.Builder
	for i := 0; i < len(t); i++ {
		c := t[i]
		switch {
		case c == '"':
			return b.String()
		case c != '\\' || i+1 == len(t):
			b.WriteByte(c)
			continue
		}
		i++
		switch e := t[i]; e {
		case '\\', '"', '/':
			b.WriteByte(e)
		case 'n':
			b.WriteByte('\n')
		case 't':
			b.WriteByte('\t')
		case 'u':
			if r, err := strconv.ParseUint(t[i+1:min(i+5, len(t))], 16, 32); err == nil && i+5 <= len(t) {
				b.WriteRune(rune(r))
				i += 4
				continue
			}
			b.WriteString(`\u`)
		default:
			b.WriteByte('\\')
			b.WriteByte(e)
		}
	}
	return b.String()
}

var commentRe = regexp.MustCompile(`\s+#`)

var slugRe = regexp.MustCompile(`[^a-z0-9]+`)

// slug is a state id: the takeScreenshot's file name, lower case, runs of other characters as one dash, at most 48 characters.
func slug(name string) string {
	s := strings.Trim(slugRe.ReplaceAllString(strings.ToLower(path.Base(name)), "-"), "-")
	if len(s) > 48 {
		s = s[:48]
	}
	if s == "" {
		return "state"
	}
	return s
}

// States are the states the flow declares, in flow order: each takeScreenshot step with a name, by its id (a name taken twice
// gets its step number), and the texts the assertVisible steps right before it assert, back to the last step that acts.
func (p *Plan) States() []State {
	var out []State
	taken := map[string]bool{}
	for i, s := range p.Steps {
		if s.Cmd != "takeScreenshot" || s.Shot == "" {
			continue
		}
		id := slug(s.Shot)
		if taken[id] {
			id = id[:min(len(id), 40)] + "-" + strconv.Itoa(s.N)
		}
		taken[id] = true
		out = append(out, State{ID: id, Step: s.N, Labels: p.asserted(i)})
	}
	return out
}

// quiet are the commands that look and wait without acting: the screen before them is the screen after them.
var quiet = map[string]bool{"assertVisible": true, "takeScreenshot": true, "waitForAnimationToEnd": true, "assertNotVisible": true,
	"extendedWaitUntil": true}

// asserted are the texts the assertVisible and extendedWaitUntil steps up to step index i-1 assert, back to the last step that
// acts, in flow order.
func (p *Plan) asserted(i int) []string {
	var out []string
	for j := i - 1; j >= 0 && quiet[p.Steps[j].Cmd]; j-- {
		if a := p.Steps[j].Assert; a != "" && !p.Steps[j].optional {
			out = append([]string{a}, out...)
		}
	}
	return out
}

// Find is the step a state names: a declared state's id, or a top-level step number. Its state carries the anchor labels.
func (p *Plan) Find(name string) (State, error) {
	for _, s := range p.States() {
		if s.ID == name {
			return s, nil
		}
	}
	n, err := strconv.Atoi(name)
	if err != nil || n < 1 || n > len(p.Steps) {
		return State{}, ErrNoState
	}
	return State{ID: strconv.Itoa(n), Step: n, Labels: p.asserted(n)}, nil
}

// Cut is the flow file with only its first n top-level steps: the header and every line before step n+1. Without a leading plain
// launchApp when dropLaunch is set and the first step is one (a device just brought up runs the app already); the answer says
// whether it was dropped.
func (p *Plan) Cut(n int, dropLaunch bool) (string, bool) {
	end := len(p.lines)
	if n < len(p.Steps) {
		end = p.Steps[n].line
	}
	lines := p.lines[:end]
	dropped := false
	if dropLaunch && n >= 1 && p.plainLaunch() {
		first := p.Steps[0].line
		next := end
		if len(p.Steps) > 1 && p.Steps[1].line < end {
			next = p.Steps[1].line
		}
		lines = append(append([]string{}, p.lines[:first]...), p.lines[next:end]...)
		dropped = true
	}
	return strings.Join(lines, "\n") + "\n", dropped
}

// StartsAnew says the flow begins by starting the app bundle anew, whatever runs of it.
func (p *Plan) StartsAnew(bundle string) bool {
	first := p.Steps[0]
	return first.Cmd == "launchApp" && !first.keeps && (first.app == "" || first.app == bundle)
}

// plainLaunch says the first step is a launchApp with nothing of its own (no clearState, arguments or other app).
func (p *Plan) plainLaunch() bool {
	first := p.Steps[0]
	if first.Cmd != "launchApp" {
		return false
	}
	end := len(p.lines)
	if len(p.Steps) > 1 {
		end = p.Steps[1].line
	}
	item := strings.TrimSpace(strings.TrimLeft(p.lines[first.line], " ")[1:])
	if item != "launchApp" && item != "launchApp:" {
		return false
	}
	for _, line := range p.lines[first.line+1 : end] {
		if bare := strings.TrimSpace(line); bare != "" && !strings.HasPrefix(bare, "#") {
			return false
		}
	}
	return true
}
