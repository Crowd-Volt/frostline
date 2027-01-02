package reviewflow

import (
	"encoding/json"
	"fmt"
	"maps"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"

	"frostline/codemode/runpolicy"
	"frostline/domain/nextstep"
)

const (
	maxFlow      = 256 << 10
	maxCommands  = 400
	maxFlowDepth = 8
)

// usageError is a call that is wrong as it is written: nothing was started.
type usageError struct {
	message string
	next    nextstep.Step
}

func (e *usageError) Error() string { return e.message }

func usage(format string, args ...any) *usageError {
	return &usageError{message: fmt.Sprintf(format, args...)}
}

// Steps is a flow as it is played: a script that drives the phone through d.
type Steps struct {
	Name  string // the flow's own name
	Body  string // the source between the wrapper's lines
	Count int    // its commands, or its lines
	Flow  bool   // it was a Maestro flow
	Typed bool   // TypeScript, whose names are checked before it runs. A flow, and a function of a script that ran, are plain JavaScript
}

// ReadSteps reads the steps from a file: a Maestro flow (.yaml, .yml), or a script (.ts, .js) with d in it, a function of d or plain
// statements. A flow finds the values of ENV under their names, before those of its own header.
func ReadSteps(path string, env map[string]string) (*Steps, []byte, error) {
	data, err := readBounded(path)
	if err != nil {
		return nil, nil, err
	}
	name := strings.TrimSuffix(filepath.Base(path), filepath.Ext(path))
	switch ext := strings.ToLower(filepath.Ext(path)); ext {
	case ".yaml", ".yml":
		steps, err := flowSteps(string(data), filepath.Dir(path), env)
		if err != nil {
			return nil, nil, err
		}
		if steps.Name == "" {
			steps.Name = name
		}
		return steps, data, nil
	case ".ts", ".js":
		return &Steps{Name: name, Body: scriptBody(string(data), ext == ".ts"), Count: strings.Count(string(data), "d."), Typed: ext == ".ts"}, data, nil
	}
	return nil, nil, usage("--flow takes a Maestro flow (.yaml) or a script with d in it (.ts, .js), not %s", filepath.Base(path))
}

func readBounded(path string) ([]byte, error) {
	info, err := os.Stat(path)
	if err != nil {
		return nil, usage("the flow %s cannot be read: %v", path, err)
	}
	if !info.Mode().IsRegular() || info.Size() > maxFlow {
		return nil, usage("the flow %s is not a file of at most %d KiB", path, maxFlow>>10)
	}
	data, err := os.ReadFile(path) // #nosec G304 -- the caller's own flow
	if err != nil {
		return nil, usage("the flow %s cannot be read: %v", path, err)
	}
	return data, nil
}

var function = regexp.MustCompile(`^(?:async\s*)?(?:\(|function\b|[A-Za-z_$][\w$]*\s*=>)`) //nolint:gochecknoglobals // a constant pattern

// scriptBody is a script's source as one function of d.
func scriptBody(source string, typed bool) string {
	bare := strings.TrimSpace(source)
	for strings.HasPrefix(bare, "//") {
		_, rest, _ := strings.Cut(bare, "\n")
		bare = strings.TrimSpace(rest)
	}
	if function.MatchString(bare) && strings.Contains(bare, "=>") || strings.HasPrefix(bare, "function") || strings.HasPrefix(bare, "async function") {
		return strings.TrimSuffix(strings.TrimSpace(source), ";")
	}
	if typed {
		return "async (d: FrostlineDevice) => {\n" + source + "\n}"
	}
	return "async (d) => {\n" + source + "\n}"
}

// flowReader turns a Maestro flow into calls of the wrapper's own helpers (script.go).
type flowReader struct {
	env   map[string]string
	dir   string
	out   []string
	count int
	begun bool // an input was made, so a launchApp starts the app again
	gone  bool // stopApp: the next command starts the app
}

func flowSteps(text, dir string, env map[string]string) (*Steps, error) {
	documents, err := runpolicy.ReadFlow(text)
	if err != nil {
		return nil, usage("%v", err)
	}
	r := &flowReader{dir: dir, env: map[string]string{}}
	maps.Copy(r.env, env)
	f, err := r.head(documents)
	if err != nil {
		return nil, err
	}
	if err := r.play(f, 0); err != nil {
		return nil, err
	}
	if r.count == 0 {
		return nil, usage("the flow has no commands")
	}
	return &Steps{Name: f.name, Body: "(d) => {\n" + strings.Join(r.out, "\n") + "\n}", Count: r.count, Flow: true}, nil
}

// flowFile is one file of a flow: its commands, and what its header has before and after them.
type flowFile struct {
	start, commands, ended *runpolicy.FlowNode
	name                   string
}

// play writes a file's commands, with what its header puts around them, as Maestro does for the flow and for the files it runs.
func (r *flowReader) play(f *flowFile, depth int) error {
	for _, list := range []*runpolicy.FlowNode{f.start, f.commands, f.ended} {
		if list == nil {
			continue
		}
		if err := r.commands(list, depth); err != nil {
			return err
		}
	}
	return nil
}

// head reads a flow's header, when it has one, and its commands.
func (r *flowReader) head(documents []*runpolicy.FlowNode) (*flowFile, error) {
	if len(documents) == 0 {
		return nil, usage("the flow is empty")
	}
	f := &flowFile{commands: documents[len(documents)-1]}
	if len(documents) > 1 {
		head := documents[0]
		if env := head.Get("env"); env != nil {
			for i, key := range env.Keys {
				if _, given := r.env[key]; given {
					continue
				}
				value, err := r.filled(env.Values[i].Text)
				if err != nil {
					return nil, err
				}
				r.env[key] = value
			}
		}
		if n := head.Get("name"); n != nil {
			f.name = n.Text
		}
		f.start, f.ended = head.Get("onFlowStart"), head.Get("onFlowComplete")
	}
	for _, list := range []*runpolicy.FlowNode{f.start, f.commands, f.ended} {
		if list != nil && !list.List {
			return nil, usage("the flow's commands are not a list")
		}
	}
	return f, nil
}

func (r *flowReader) commands(list *runpolicy.FlowNode, depth int) error {
	if depth > maxFlowDepth {
		return usage("the flow's files open each other more than %d deep", maxFlowDepth)
	}
	for _, item := range list.Items {
		name, arg := item.Text, (*runpolicy.FlowNode)(nil)
		if item.Map {
			if len(item.Keys) != 1 {
				return usage("a command of the flow has %d names, and one is right: %s", len(item.Keys), strings.Join(item.Keys, ", "))
			}
			name, arg = item.Keys[0], item.Values[0]
		}
		if r.count++; r.count > maxCommands {
			return usage("the flow has more than %d commands", maxCommands)
		}
		from := len(r.out)
		if err := r.command(name, arg, depth); err != nil {
			return err
		}
		if optional := arg.Get("optional"); optional != nil && yes(optional) { // what does not work is left out, as in Maestro
			r.out = append(r.out[:from:from], "__try(() => {", strings.Join(r.out[from:], "\n"), "});")
		}
	}
	return nil
}

func yes(n *runpolicy.FlowNode) bool {
	return slices.Contains([]string{"1", "true", "yes", "on"}, strings.ToLower(n.Text))
}

func (r *flowReader) add(format string, args ...any) {
	r.out = append(r.out, fmt.Sprintf(format, args...))
}

var variable = regexp.MustCompile(`\$\{([^}]*)\}`) //nolint:gochecknoglobals // a constant pattern

// text is a value with the flow's own variables in it, as a piece of the script.
func (r *flowReader) text(n *runpolicy.FlowNode) (string, error) {
	if n == nil || n.List || n.Map {
		return "", usage("a command of the flow has a list where a text belongs")
	}
	said, err := r.filled(n.Text)
	return copied.ReplaceAllString(quoted(said), `" + __copied + "`), err
}

// filled is a text with the values of the names in it.
func (r *flowReader) filled(text string) (string, error) {
	var problem error
	said := variable.ReplaceAllStringFunc(text, func(found string) string {
		key := strings.TrimSpace(found[2 : len(found)-1])
		if key == "maestro.copiedText" {
			return found
		}
		value, given := r.env[key]
		if !given {
			problem = usage("the flow uses %s, and a review knows only the names under env: in the flow and those of --env", found)
		}
		return value
	})
	return said, problem
}

// copied is what copyTextFrom read last: known only while the flow plays.
var copied = regexp.MustCompile(`\$\{\s*maestro\.copiedText\s*\}`) //nolint:gochecknoglobals // a constant pattern

// member is one key of a selector. What is known only while the flow plays is read then.
func member(key, value string) string {
	if strings.Contains(value, "__copied") {
		return "get " + key + "() { return " + value + "; }"
	}
	return key + ": " + value
}

func quoted(text string) string {
	data, _ := json.Marshal(text)
	return string(data)
}

// selector is what a command points at, as the helpers take it, and its name for a person.
func (r *flowReader) selector(command string, n *runpolicy.FlowNode) (string, error) {
	if n == nil {
		return "", usage("%s names nothing", command)
	}
	if !n.Map {
		text, err := r.text(n)
		return "{ " + member("text", text) + " }", err
	}
	var parts []string
	for i, key := range n.Keys {
		switch key {
		case "text", "id", "point":
			value, err := r.text(n.Values[i])
			if err != nil {
				return "", err
			}
			parts = append(parts, member(key, value))
		case "index":
			at, err := strconv.Atoi(n.Values[i].Text)
			if err != nil {
				return "", usage("%s: index is a whole number", command)
			}
			parts = append(parts, "index: "+strconv.Itoa(at))
		case "above", "below", "leftOf", "rightOf":
			if n.Values[i].Map && n.Values[i].Get("point") != nil {
				return "", usage("%s: %s takes a text or an id, not a point", command, key)
			}
			beside, err := r.selector(command+" "+key, n.Values[i])
			if err != nil {
				return "", err
			}
			parts = append(parts, key+": "+beside)
		case "enabled":
			parts = append(parts, "enabled: "+strconv.FormatBool(yes(n.Values[i])))
		case "optional", "label", "retryTapIfNoChange", "waitToSettleTimeoutMs", "allowOccluded":
		default:
			return "", usage("%s: a review does not know %s yet. Point at the element by text, id or point", command, key)
		}
	}
	if len(parts) == 0 {
		return "", usage("%s names nothing", command)
	}
	return "{ " + strings.Join(parts, ", ") + " }", nil
}

// millis is a time in ms, as a script writes it.
func millis(n *runpolicy.FlowNode, fallback string) (string, error) {
	if n == nil {
		return fallback, nil
	}
	v, err := strconv.ParseFloat(n.Text, 64)
	if err != nil || v < 0 || v > 600_000 {
		return "", usage("a time in the flow is a number of ms, not %q", n.Text)
	}
	return strconv.FormatFloat(v, 'f', -1, 64), nil
}

// command writes one command. What a review does not play is refused by its name before a phone starts.
func (r *flowReader) command(name string, arg *runpolicy.FlowNode, depth int) error {
	if r.gone && name != "launchApp" && name != "openLink" && name != "runFlow" {
		return usage("after stopApp a review plays launchApp or openLink, and not %s", name)
	}
	switch name {
	case "stopApp", "killApp":
		r.gone, r.begun = true, true
		return nil
	case "tapOn", "doubleTapOn", "longPressOn":
		sel, err := r.selector(name, arg)
		r.add("__press(%s, %s);", sel, map[string]string{"tapOn": "{}", "doubleTapOn": "{ count: 2 }", "longPressOn": "{ holdMs: 1200 }"}[name])
		r.begun = true
		return err
	case "assertVisible":
		sel, err := r.selector(name, arg)
		r.add("__see(%s, true, 10000);", sel)
		return err
	case "assertNotVisible":
		sel, err := r.selector(name, arg)
		r.add("__see(%s, false, 10000);", sel)
		return err
	case "extendedWaitUntil":
		return r.wait(arg)
	case "copyTextFrom":
		sel, err := r.selector(name, arg)
		r.add("__copy(%s);", sel)
		return err
	case "launchApp":
		r.gone = false
		if r.begun {
			r.add(`__input("the app", () => d.relaunch(%s));`, map[bool]string{true: "{ clearState: true }", false: ""}[arg.Get("clearState") != nil && yes(arg.Get("clearState"))])
		}
		return nil
	case "inputText", "openLink", "pressKey", "eraseText":
		return r.typed(name, arg)
	case "back", "hideKeyboard", "scroll", "waitForAnimationToEnd", "takeScreenshot", "startRecording", "stopRecording":
		return r.plain(name, arg)
	case "swipe":
		return r.swipe(arg)
	case "scrollUntilVisible":
		sel, err := r.selector(name, arg.Get("element"))
		if err != nil {
			return err
		}
		way := "DOWN"
		if d := arg.Get("direction"); d != nil {
			way = strings.ToUpper(d.Text)
		}
		limit, err := millis(arg.Get("timeout"), "20000")
		r.add("__scrollTo(%s, %s, %s);", sel, quoted(way), limit)
		r.begun = true
		return err
	case "runFlow":
		return r.runFlow(arg, depth)
	case "repeat":
		return r.repeat(arg, depth)
	case "retry":
		return r.retry(arg, depth)
	}
	return &usageError{message: "a review does not play " + name + ". It plays " + strings.Join(commands(), ", "),
		next: nextstep.Words("leave " + name + " out of the flow, or give the steps as a script with d in it (--flow FILE.ts)")}
}

func commands() []string {
	return []string{"launchApp", "tapOn", "doubleTapOn", "longPressOn", "assertVisible", "assertNotVisible", "extendedWaitUntil", "inputText", "eraseText",
		"pressKey", "back", "hideKeyboard", "swipe", "scroll", "scrollUntilVisible", "openLink", "waitForAnimationToEnd", "takeScreenshot", "startRecording", "stopRecording", "copyTextFrom", "runFlow", "repeat", "retry", "stopApp"}
}

func (r *flowReader) wait(arg *runpolicy.FlowNode) error {
	limit, err := millis(arg.Get("timeout"), "10000")
	if err != nil {
		return err
	}
	for _, key := range []string{"visible", "notVisible"} {
		if n := arg.Get(key); n != nil {
			sel, err := r.selector("extendedWaitUntil", n)
			r.add("__see(%s, %t, %s);", sel, key == "visible", limit)
			return err
		}
	}
	return usage("extendedWaitUntil needs visible or notVisible")
}

// own is a command's one text, given bare or under its key.
func own(arg *runpolicy.FlowNode, key string) *runpolicy.FlowNode {
	if arg != nil && arg.Map {
		return arg.Get(key)
	}
	return arg
}

func (r *flowReader) typed(name string, arg *runpolicy.FlowNode) error {
	key := map[string]string{"inputText": "text", "openLink": "link", "pressKey": "key", "eraseText": "charactersToErase"}[name]
	n := own(arg, key)
	if name == "eraseText" {
		count := "50"
		if n != nil && n.Text != "" {
			count = n.Text
		}
		if v, err := strconv.Atoi(count); err != nil || v < 1 || v > 500 {
			return usage("eraseText takes a number of characters")
		}
		r.add(`__input("backspace", () => d.key("backspace", { count: %s }));`, count)
		r.begun = true
		return nil
	}
	text, err := r.text(n)
	if err != nil {
		return err
	}
	switch name {
	case "inputText":
		r.add(`__input("", () => d.type(%s));`, text)
	case "openLink":
		if r.gone {
			r.gone = false
			r.add("__cold(%s);", text)
			break
		}
		r.add("__input(%s, () => d.device.openUrl(%s));", text, text)
	case "pressKey":
		keys := map[string]string{`"enter"`: `"return"`, `"backspace"`: `"backspace"`, `"tab"`: `"tab"`, `"escape"`: `"escape"`, `"space"`: `"space"`}
		k, known := keys[strings.ToLower(text)]
		if !known {
			return usage("pressKey: a review presses Enter, Backspace, Tab, Escape and Space, not %s", text)
		}
		r.add("__input(%s, () => d.key(%s));", k, k)
	}
	r.begun = true
	return nil
}

func (r *flowReader) plain(name string, arg *runpolicy.FlowNode) error {
	switch name {
	case "back":
		r.add(`__input("back", () => d.key("back"));`)
	case "hideKeyboard":
		r.add("__try(() => d.device.keyboard({ action: \"hide\" }));")
	case "scroll":
		r.add(`__swipe("UP", 400);`)
	case "waitForAnimationToEnd":
		limit, err := millis(arg.Get("timeout"), "15000")
		r.add("__rest(%s);", limit)
		return err
	default: // takeScreenshot and the recordings: every screen and every movement is kept anyway
		return nil
	}
	r.begun = true
	return nil
}

func (r *flowReader) swipe(arg *runpolicy.FlowNode) error {
	took, err := millis(arg.Get("duration"), "400")
	if err != nil {
		return err
	}
	r.begun = true
	if way := arg.Get("direction"); way != nil {
		up := strings.ToUpper(way.Text)
		if !slices.Contains([]string{"UP", "DOWN", "LEFT", "RIGHT"}, up) || arg.Get("from") != nil {
			return usage("swipe: a review takes a direction (UP, DOWN, LEFT, RIGHT), or start and end")
		}
		r.add("__swipe(%s, %s);", quoted(up), took)
		return nil
	}
	from, err := r.text(arg.Get("start"))
	if err != nil {
		return err
	}
	to, err := r.text(arg.Get("end"))
	r.add("__drag(%s, %s, %s);", from, to, took)
	return err
}

func (r *flowReader) runFlow(arg *runpolicy.FlowNode, depth int) error {
	if arg == nil {
		return usage("runFlow needs a file or commands")
	}
	keep := r.env
	defer func() { r.env = keep }()
	r.env = maps.Clone(keep)
	if env := arg.Get("env"); env != nil {
		inner := maps.Clone(keep)
		for i, key := range env.Keys {
			value, err := r.filled(env.Values[i].Text)
			if err != nil {
				return err
			}
			inner[key] = value
		}
		r.env = inner
	}
	closing := ""
	if when := arg.Get("when"); when != nil {
		var conditions []string
		for i, key := range when.Keys {
			if key != "visible" && key != "notVisible" {
				return usage("runFlow: a review knows when: visible and notVisible, not %s", key)
			}
			sel, err := r.selector("runFlow", when.Values[i])
			if err != nil {
				return err
			}
			conditions = append(conditions, fmt.Sprintf("__there(%s) === %t", sel, key == "visible"))
		}
		r.add("__flush();\nif (%s) {", strings.Join(conditions, " && "))
		closing = "}"
	}
	f := &flowFile{commands: arg.Get("commands")}
	if f.commands == nil {
		file := own(arg, "file")
		if file == nil {
			return usage("runFlow needs a file or commands")
		}
		var err error
		if f, err = r.file(file); err != nil {
			return err
		}
		dir := r.dir
		defer func() { r.dir = dir }()
		r.dir = filepath.Dir(filepath.Join(r.dir, file.Text))
	}
	if err := r.play(f, depth+1); err != nil {
		return err
	}
	if closing != "" {
		r.add("%s", closing)
	}
	return nil
}

func (r *flowReader) file(n *runpolicy.FlowNode) (*flowFile, error) {
	if n == nil || n.Text == "" {
		return nil, usage("runFlow needs a file or commands")
	}
	data, err := readBounded(filepath.Join(r.dir, n.Text))
	if err != nil {
		return nil, err
	}
	documents, err := runpolicy.ReadFlow(string(data))
	if err != nil {
		return nil, usage("%s: %v", n.Text, err)
	}
	return r.head(documents)
}

func (r *flowReader) repeat(arg *runpolicy.FlowNode, depth int) error {
	times, commands := arg.Get("times"), arg.Get("commands")
	if times == nil || commands == nil || arg.Get("while") != nil {
		return usage("repeat: a review takes times and commands")
	}
	n, err := strconv.Atoi(times.Text)
	if err != nil || n < 1 || n > 50 {
		return usage("repeat: times is 1 to 50")
	}
	for range n {
		if err := r.commands(commands, depth+1); err != nil {
			return err
		}
	}
	return nil
}

// retry plays its commands, or a file's, again when one of them fails: once more unless maxRetries says otherwise, at most three times, as Maestro does.
func (r *flowReader) retry(arg *runpolicy.FlowNode, depth int) error {
	if arg == nil || !arg.Map || (arg.Get("commands") == nil) == (arg.Get("file") == nil) {
		return usage("retry: a review takes commands or a file")
	}
	more := 1
	if n := arg.Get("maxRetries"); n != nil {
		var err error
		if more, err = strconv.Atoi(n.Text); err != nil || more < 0 {
			return usage("retry: maxRetries is a whole number")
		}
	}
	r.add("__retry(%d, () => {", min(more, 3))
	if err := r.runFlow(arg, depth); err != nil {
		return err
	}
	r.add("});")
	return nil
}
