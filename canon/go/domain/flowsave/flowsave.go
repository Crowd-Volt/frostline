// Package flowsave writes what was done on a device as a Maestro flow: the run's call record (service/calllog) has every call with its words
// and its answer, so a test can be made of it afterwards, without anybody having said before that it should be recorded.
package flowsave

import (
	"bytes"
	"cmp"
	"encoding/json"
	"fmt"
	"math"
	"slices"
	"strconv"
	"strings"

	"frostline/domain/lazyre"
)

// Flow is the file and what a reader of it has to know.
type Flow struct {
	YAML []byte
	// Needs are the variables that the flow asks its caller for: what was typed as a secret, and links, are not in the record.
	Needs []string
	Notes []string
	// Steps is how many commands it has; Checks how many of them look whether something is there.
	Steps, Checks int
}

// call is one line of the record.
type call struct {
	Argv   []string        `json:"argv"`
	Result json.RawMessage `json:"result"`
}

// seen is one thing that a look showed.
type seen struct {
	label, id, ref string
	x, y           float64
	frame          [4]float64 // x, y, width, height; no width when the look did not say
	taps           bool       // a button or a field
}

type writer struct {
	steps   []string
	notes   []string
	needs   []string
	screen  []seen   // the last look
	earlier []seen   // and the one before it
	answers []string // the buttons of the system's questions: those that every one has, and those that a look showed
	checks  int
	asked   bool // one of them was tapped
}

// questionWords are the buttons of iOS's own questions for a permission, for a tap with no look before it.
func questionWords() []string {
	return []string{"Allow", "Don’t Allow", "Don't Allow", "Allow Once", "Allow While Using App", "Allow Full Access", "Ask App Not to Track"}
}

// masked is a label of a field that holds a secret, as the observer gives it.
var masked = lazyre.New(`^<secure[^>]*>$`)

const (
	// stepsMost and textMost are more than a test that a person reads has: a run of days keeps its last hours of calls.
	stepsMost = 500
	textMost  = 2000
	rowsMost  = 500 // of one look, which the app fills
	near      = 1.5 // points: a tap on the place that a look gave for something
)

// Write makes the flow of app out of the record's lines: of everything since the app was last started, or with whole of all that is kept.
func Write(app string, record []byte, whole bool) *Flow {
	calls, unread := read(record)
	if !whole {
		calls = calls[sinceStart(calls):]
	}
	w := &writer{steps: []string{"- launchApp"}, answers: questionWords()}
	for i := range calls {
		if len(w.steps) >= stepsMost {
			w.note("only the first %d steps are in it", stepsMost)
			break
		}
		w.call(&calls[i], i == 0)
	}
	if unread > 0 {
		w.note("%d lines of the record could not be read", unread)
	}
	w.keepQuestions()
	out := &Flow{Checks: w.checks, Needs: w.needs}
	var b bytes.Buffer
	b.WriteString("# Saved by `frostline test save`: what was done on the device, step by step.\n")
	if app != "" {
		b.WriteString("appId: " + quote(app) + "\n")
	}
	b.WriteString("---\n")
	for _, s := range w.steps {
		b.WriteString(s + "\n")
		if strings.HasPrefix(s, "- ") { // the others are comments
			out.Steps++
		}
	}
	if w.checks == 0 {
		w.note("it checks nothing yet: add assertVisible with what should be on the screen at the end")
		if came := w.came(); len(came) != 0 {
			b.WriteString("# What the last step brought to the screen; keep what the test should look for:\n")
			for _, text := range came {
				b.WriteString("# - assertVisible: " + pattern(text) + "\n")
			}
		}
	}
	out.YAML, out.Notes = b.Bytes(), w.notes
	return out
}

func read(record []byte) (calls []call, unread int) {
	calls = []call{}
	for line := range bytes.Lines(record) {
		if len(bytes.TrimSpace(line)) == 0 {
			continue
		}
		var c call
		if json.Unmarshal(line, &c) != nil || len(c.Argv) == 0 {
			unread++
			continue
		}
		calls = append(calls, c)
	}
	return calls, unread
}

// sinceStart is the last call that started the app.
func sinceStart(calls []call) int {
	for i, c := range slices.Backward(calls) {
		if (c.Argv[0] == "up" || c.Argv[0] == "relaunch") && c.ok() {
			return i
		}
	}
	return 0
}

func (c *call) ok() bool {
	var said struct {
		OK bool `json:"ok"`
	}
	return json.Unmarshal(c.Result, &said) == nil && said.OK
}

func (w *writer) note(format string, args ...any) {
	if text := fmt.Sprintf(format, args...); !slices.Contains(w.notes, text) {
		w.notes = append(w.notes, text)
	}
}

func (w *writer) step(format string, args ...any) {
	w.steps = append(w.steps, fmt.Sprintf(format, args...))
}

func (w *writer) need(name string) string {
	if !slices.Contains(w.needs, name) {
		w.needs = append(w.needs, name)
	}
	return `"${` + name + `}"`
}

// words are a call's arguments: the plain ones, and the options by name, each with its values.
func words(argv []string) (plain []string, options map[string][]string) {
	plain, options = []string{}, map[string][]string{}
	for i, word := range argv {
		if word == "--" {
			return append(plain, argv[i+1:]...), options
		}
		if name, value, _ := strings.Cut(word, "="); strings.HasPrefix(word, "--") {
			options[name] = append(options[name], value)
			continue
		}
		plain = append(plain, word)
	}
	return plain, options
}

func (w *writer) call(c *call, first bool) {
	verb := c.Argv[0]
	if verb == "look" {
		w.looked(c.Result)
		return
	}
	if !c.ok() { // it did nothing, or nobody knows what
		return
	}
	plain, options := words(c.Argv[1:])
	switch verb {
	case "up":
		if !first {
			w.step("- launchApp")
		}
	case "relaunch":
		start := "- launchApp"
		if options["--clear-state"] != nil {
			start = "- launchApp:\n    clearState: true"
		}
		if first {
			w.steps = nil
		}
		w.step("%s", start)
	case "tap":
		w.tap(plain, options, c.Result)
	case "type":
		w.typing(plain, options, c.Result)
	case "key":
		w.key(plain, options)
	case "swipe":
		w.swipe(options, c.Result)
	case "wait":
		w.wait(plain, options)
	case "expect":
		w.expect(options)
	case "device":
		w.device(plain)
	case "gesture":
		w.step("# a %s was made here; a flow has no step for it", oneLine(strings.Join(plain[:min(len(plain), 1)], "")))
	}
	w.after(verb, options)
}

// after is what the call itself waited for once its input was in.
func (w *writer) after(verb string, options map[string][]string) {
	if verb == "expect" || verb == "wait" {
		return
	}
	contains := options["--expect-contains"] != nil
	for _, text := range options["--expect-visible"] {
		w.check("- extendedWaitUntil:\n    visible: %s\n    timeout: 10000", part(text, contains))
	}
	for _, text := range options["--expect-gone"] {
		w.check("- extendedWaitUntil:\n    notVisible: %s\n    timeout: 10000", part(text, contains))
	}
}

func (w *writer) check(format string, args ...any) {
	w.checks++
	w.step(format, args...)
}

func (w *writer) tap(plain []string, options map[string][]string, result json.RawMessage) {
	if values := options["--set"]; len(values) != 0 {
		which := slices.Concat(plain, options["--text"])
		w.step("# here: %s was set to %s; a flow has no step that brings a control to a value", oneLine(strings.Join(which, " ")), oneLine(strings.Join(values, ", ")))
		w.note("a control that was set to a value stands in it as a comment")
		return
	}
	command := "tapOn"
	switch {
	case options["--hold-ms"] != nil:
		command = "longPressOn"
	case slices.Equal(options["--count"], []string{"2"}):
		command = "doubleTapOn"
	}
	var at struct {
		X     *float64  `json:"x"`
		Y     *float64  `json:"y"`
		Label string    `json:"label"`
		Tap   []float64 `json:"tap"`
	}
	_ = json.Unmarshal(result, &at)
	x, y, placed := 0.0, 0.0, false
	switch {
	case at.X != nil && at.Y != nil:
		x, y, placed = *at.X, *at.Y, true
	case len(at.Tap) == 2:
		x, y, placed = at.Tap[0], at.Tap[1], true
	}
	named := at.Label
	if text := options["--text"]; named == "" && len(text) == 1 {
		named = text[0]
	}
	if named == "" && len(plain) == 1 && !strings.HasPrefix(plain[0], "@") {
		named = plain[0]
	}
	target := w.find(plain, named, x, y, placed)
	w.asked = w.asked || slices.Contains(w.answers, named) || target != nil && slices.Contains(w.answers, target.label)
	if target != nil {
		w.step("- %s:%s", command, w.selector(target))
		return
	}
	which := options["--index"]
	switch {
	case named != "" && len(which) == 1 && len(strings.Trim(which[0], "0123456789")) == 0:
		w.step("- %s:\n    text: %s\n    index: %s", command, pattern(named), which[0])
	case named != "":
		w.step("- %s: %s", command, pattern(named))
	case placed:
		w.step("- %s:\n    point: \"%s,%s\"", command, number(x), number(y))
		w.note("a tap at %s,%s met nothing that the look before it names: it holds on a screen of this size only", number(x), number(y))
	}
}

// keepQuestions has the flow's starts ask for permissions when a question was answered by hand: a launchApp without `permissions` allows
// everything, as in Maestro, and the question would not come.
func (w *writer) keepQuestions() {
	if !w.asked {
		return
	}
	for i, s := range w.steps {
		if start, cleared := strings.CutPrefix(s, "- launchApp:"); cleared {
			w.steps[i] = "- launchApp:" + start + "\n    permissions: {all: unset}"
		} else if s == "- launchApp" {
			w.steps[i] = "- launchApp:\n    permissions: {all: unset}"
		}
	}
	w.note("a question for a permission was answered here: each start in the flow forgets the answer, so that it is asked again")
}

// find is what the last look showed of the thing that was tapped: by its ref, by its place, or by its words.
func (w *writer) find(plain []string, named string, x, y float64, placed bool) *seen {
	if len(plain) == 1 && strings.HasPrefix(plain[0], "@") {
		ref, _, _ := strings.Cut(plain[0], "~")
		for i := range w.screen {
			if own, _, _ := strings.Cut(w.screen[i].ref, "~"); own == ref {
				return &w.screen[i]
			}
		}
	}
	best, size := -1, math.Inf(1)
	for i := range w.screen {
		s := &w.screen[i]
		if named != "" && s.label != named && s.id != named || s.label == "" && s.id == "" {
			continue
		}
		inside, area := placed && math.Hypot(s.x-x, s.y-y) <= near, 0.0
		if s.frame[2] > 0 {
			inside, area = placed && x >= s.frame[0] && x <= s.frame[0]+s.frame[2] && y >= s.frame[1] && y <= s.frame[1]+s.frame[3], s.frame[2]*s.frame[3]
		}
		if !inside {
			continue
		}
		if !s.taps { // a button around a text is what was meant
			area += 1e6
		}
		if area < size {
			best, size = i, area
		}
	}
	if best < 0 && named != "" { // it has moved since the look: a name that only one thing has is still that thing's
		same := func(s *seen) bool { return s.label == named || s.id == named }
		if w.count(same) == 1 {
			best = slices.IndexFunc(w.screen, func(s seen) bool { return same(&s) })
		}
	}
	if best < 0 {
		return nil
	}
	return &w.screen[best]
}

// selector names one thing of the screen: by its identifier, which no translation changes, by its words, or by its words and which of them.
func (w *writer) selector(s *seen) string {
	if s.id != "" && w.count(func(o *seen) bool { return o.id == s.id }) == 1 {
		return "\n    id: " + pattern(s.id)
	}
	if s.label == "" {
		return fmt.Sprintf("\n    point: \"%s,%s\"", number(s.x), number(s.y))
	}
	same := func(o *seen) bool { return o == s || strings.EqualFold(o.label, s.label) && !w.around(o) }
	if w.count(same) == 1 {
		return " " + pattern(s.label)
	}
	before := w.count(func(o *seen) bool { return o != s && same(o) && o.before(s) })
	return fmt.Sprintf("\n    text: %s\n    index: %d", pattern(s.label), before)
}

// before says that a flow's index counts o first: from the top of the screen down, in one row from the left, in whole points.
func (o *seen) before(s *seen) bool {
	x1, y1, x2, y2 := o.x, o.y, s.x, s.y
	if o.frame[2] > 0 && s.frame[2] > 0 {
		x1, y1, x2, y2 = o.frame[0], o.frame[1], s.frame[0], s.frame[1]
	}
	return cmp.Or(cmp.Compare(math.Trunc(y1), math.Trunc(y2)), cmp.Compare(math.Trunc(x1), math.Trunc(x2))) < 0
}

// around says that o stands around a thing of the same name: a button and the text in it count once.
func (w *writer) around(o *seen) bool {
	return w.count(func(in *seen) bool {
		return in != o && strings.EqualFold(in.label, o.label) && in.frame != o.frame && in.frame[2] > 0 && in.frame[0] >= o.frame[0] && in.frame[1] >= o.frame[1] &&
			in.frame[0]+in.frame[2] <= o.frame[0]+o.frame[2] && in.frame[1]+in.frame[3] <= o.frame[1]+o.frame[3]
	}) != 0
}

func (w *writer) count(holds func(*seen) bool) (n int) {
	for i := range w.screen {
		if holds(&w.screen[i]) {
			n++
		}
	}
	return n
}

func (w *writer) typing(plain []string, options map[string][]string, result json.RawMessage) {
	if into := options["--into"]; len(into) == 1 {
		w.tap(into[:1], nil, nil)
	} else if len(plain) != 0 && strings.HasPrefix(plain[0], "@") {
		w.tap(plain[:1], nil, nil)
	}
	if options["--clear"] != nil {
		w.step("- eraseText: 100")
	}
	var said struct {
		Secure any    `json:"field_secure"`
		Text   string `json:"text"`
	}
	_ = json.Unmarshal(result, &said)
	switch {
	case options["--secret"] != nil || said.Secure == true: // a password field's text is a secret, also when nobody said so
		w.step("- inputText: %s", w.need("PASSWORD"+more(w.secrets())))
	case said.Text != "":
		w.step("- inputText: %s", literal(said.Text))
	}
	if options["--submit"] != nil {
		w.step("- pressKey: Enter")
	}
}

// secrets is how many secret texts there are already: each has a name of its own.
func (w *writer) secrets() (n int) {
	for _, name := range w.needs {
		if strings.HasPrefix(name, "PASSWORD") {
			n++
		}
	}
	return n
}

func more(n int) string {
	if n == 0 {
		return ""
	}
	return "_" + strconv.Itoa(n+1)
}

func (w *writer) key(plain []string, options map[string][]string) {
	if len(plain) == 0 {
		return
	}
	if options["--up"] != nil || options["--down"] != nil || options["--timeline"] != nil {
		w.step("# keys were held here; a flow has no step for it")
		return
	}
	times := 1
	if n := options["--count"]; len(n) == 1 {
		times, _ = strconv.Atoi(n[0])
	}
	switch name := strings.ToLower(plain[0]); name {
	case "back":
		w.step("- back")
	case "return", "enter":
		w.step("- pressKey: Enter")
	case "backspace", "delete":
		w.step("- eraseText: %d", max(1, min(times, 1000)))
	case "dismiss":
		w.step("- hideKeyboard")
	case "tab":
		w.step("- pressKey: Tab")
	default:
		w.step("# the key %s was pressed here; a flow has no step for it", oneLine(name))
	}
}

func (w *writer) swipe(options map[string][]string, result json.RawMessage) {
	if toward := options["--toward"]; len(toward) == 1 { // a side holds on a screen of any size
		if slices.Contains([]string{"up", "down", "left", "right"}, toward[0]) {
			w.step("- swipe:\n    direction: %s", strings.ToUpper(toward[0]))
		}
		return
	}
	var at struct {
		From []float64 `json:"from"`
		To   []float64 `json:"to"`
		MS   float64   `json:"duration_ms"`
	}
	if json.Unmarshal(result, &at) != nil || len(at.From) != 2 || len(at.To) != 2 {
		return
	}
	step := fmt.Sprintf("- swipe:\n    start: \"%s,%s\"\n    end: \"%s,%s\"", number(at.From[0]), number(at.From[1]), number(at.To[0]), number(at.To[1]))
	if at.MS > 0 && at.MS < 60_000 {
		step += "\n    duration: " + number(math.Round(at.MS))
	}
	w.step("%s", step)
}

func (w *writer) wait(plain []string, options map[string][]string) {
	switch {
	case len(plain) == 0:
		if options["--still"] != nil {
			w.step("- waitForAnimationToEnd")
		}
		return
	case options["--gone"] != nil:
		w.check("- extendedWaitUntil:\n    notVisible: %s\n    timeout: 10000", part(plain[0], options["--contains"] != nil))
	default:
		w.check("- extendedWaitUntil:\n    visible: %s\n    timeout: 10000", part(plain[0], options["--contains"] != nil))
	}
}

func (w *writer) expect(options map[string][]string) {
	for _, text := range options["--visible"] {
		w.check("- assertVisible: %s", part(text, options["--contains"] != nil))
	}
	for _, text := range options["--gone"] {
		w.check("- assertNotVisible: %s", part(text, options["--contains"] != nil))
	}
}

// part is the pattern of a text that was looked for whole, or with --contains anywhere in a label.
func part(text string, contains bool) string {
	if !contains {
		return pattern(text)
	}
	return scalar(".*" + escape(text) + ".*")
}

func (w *writer) device(plain []string) {
	if len(plain) == 0 {
		return
	}
	second := ""
	if len(plain) > 1 {
		second = plain[1]
	}
	switch plain[0] {
	case "open-url":
		w.step("- openLink: %s", w.need("LINK"))
		w.note("the record does not keep links, which may hold a secret: give LINK")
	case "home":
		w.step("- pressKey: Home")
	case "foreground":
		w.step("- launchApp:\n    stopApp: false")
	case "rotate":
		if to := map[string]string{"portrait": "PORTRAIT", "upside-down": "UPSIDE_DOWN", "landscape-left": "LANDSCAPE_LEFT", "landscape-right": "LANDSCAPE_RIGHT"}[second]; to != "" {
			w.step("- setOrientation: %s", to)
		}
	case "location":
		if lat, lon, ok := place(plain[1:]); ok {
			w.step("- setLocation:\n    latitude: %s\n    longitude: %s", lat, lon)
		}
	case "appearance":
		if to := map[string]string{"dark": "enabled", "light": "disabled"}[second]; to != "" {
			w.step("- setDarkMode: %s", to)
		}
	case "clipboard", "list", "types", "memory", "profile", "hold", "release", "ask", "claim", "lock", "unlock":
	default:
		w.step("# here: frostline device %s", oneLine(strings.Join(plain, " ")))
		w.note("a change of the device that a flow has no step for stands in it as a comment")
	}
}

// place is the point of `device location set LAT,LON`.
func place(plain []string) (lat, lon string, ok bool) {
	if len(plain) != 2 || plain[0] != "set" {
		return "", "", false
	}
	a, b, _ := strings.Cut(plain[1], ",")
	x, err1 := strconv.ParseFloat(strings.TrimSpace(a), 64)
	y, err2 := strconv.ParseFloat(strings.TrimSpace(b), 64)
	if err1 != nil || err2 != nil || !(math.Abs(x) <= 90) || !(math.Abs(y) <= 180) {
		return "", "", false
	}
	return number(x), number(y), true
}

// looked keeps what a look showed.
func (w *writer) looked(result json.RawMessage) {
	type row struct { //nolint:govet // as the look writes it
		Label  string    `json:"label"`
		ID     string    `json:"id"`
		Ref    string    `json:"ref"`
		Role   string    `json:"role"`
		Frame  []float64 `json:"frame"`
		C      []float64 `json:"c"`
		X      float64   `json:"x"`
		Y      float64   `json:"y"`
		Button bool      `json:"button"`
	}
	var shown struct {
		Labels []row `json:"labels"`
		Rows   []row `json:"rows"`
		Alert  struct {
			Buttons []string `json:"buttons"`
		} `json:"system_alert"`
	}
	if json.Unmarshal(result, &shown) != nil || len(shown.Labels)+len(shown.Rows) == 0 {
		return
	}
	w.earlier, w.screen = w.screen, []seen{}
	w.answers = append(w.answers, shown.Alert.Buttons...)
	for _, r := range append(shown.Labels, shown.Rows...) { //nolint:gocritic // one list of both
		if len(w.screen) >= rowsMost {
			break
		}
		if masked.MatchString(r.Label) { // what we say in place of a secret is no name
			r.Label = ""
		}
		s := seen{label: r.Label, id: r.ID, ref: r.Ref, x: r.X, y: r.Y, taps: r.Button || r.Role == "button" || r.Role == "field"}
		if len(r.C) == 2 {
			s.x, s.y = r.C[0], r.C[1]
		}
		if len(r.Frame) == 4 {
			s.frame = [4]float64(r.Frame)
		}
		if same := slices.IndexFunc(w.screen, func(o seen) bool { return o.label == s.label && math.Hypot(o.x-s.x, o.y-s.y) <= near }); same >= 0 {
			w.screen[same].ref = cmp.Or(w.screen[same].ref, s.ref) // a look that has both lists names each thing twice
			continue
		}
		w.screen = append(w.screen, s)
	}
}

// came are up to three texts that the last look shows and the one before it does not.
func (w *writer) came() (out []string) {
	for _, s := range w.screen {
		known := slices.ContainsFunc(w.earlier, func(o seen) bool { return o.label == s.label })
		if s.label != "" && !known && s.y > 60 && len(out) < 3 && !slices.Contains(out, s.label) { // above it is the status bar
			out = append(out, s.label)
		}
	}
	return out
}

// pattern is a text that a flow shall find as it is: Maestro reads a selector as a regular expression.
func pattern(text string) string { return scalar(escape(text)) }

func escape(text string) string {
	var b strings.Builder
	for _, r := range cut(text) {
		if strings.ContainsRune(`\.+*?()|[]{}^$`, r) {
			b.WriteByte('\\')
		}
		b.WriteRune(r)
	}
	return b.String()
}

// literal is a text to type: ${ would begin an expression.
func literal(text string) string { return scalar(cut(text)) }

func scalar(text string) string { return quote(strings.ReplaceAll(text, "${", "${'$'}{")) }

// quote is a YAML double-quoted scalar: a JSON string is one.
func quote(text string) string {
	var b bytes.Buffer
	enc := json.NewEncoder(&b)
	enc.SetEscapeHTML(false)
	if enc.Encode(text) != nil {
		return `""`
	}
	var out strings.Builder
	for _, r := range strings.TrimRight(b.String(), "\n") {
		if r >= 0x7f && r < 0xa0 || r == 0xfeff || r == 0xfffe || r == 0xffff { // JSON lets these stand, and YAML does not
			fmt.Fprintf(&out, "\\u%04x", r)
			continue
		}
		out.WriteRune(r)
	}
	return out.String()
}

func cut(text string) string {
	if len(text) > textMost {
		return strings.ToValidUTF8(text[:textMost], "")
	}
	return text
}

// oneLine is a text for a comment.
func oneLine(text string) string {
	return strings.Map(func(r rune) rune {
		if r < ' ' || r == 0x85 || r == 0x2028 || r == 0x2029 || r == 0x7f {
			return ' '
		}
		return r
	}, cut(text))
}

func number(x float64) string { return strconv.FormatFloat(math.Round(x*1e6)/1e6, 'f', -1, 64) }
