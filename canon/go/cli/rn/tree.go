package rn

import (
	"cmp"
	"context"
	_ "embed"
	"encoding/json"
	"errors"
	"fmt"
	"maps"
	"net/url"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"time"

	"frostline/domain/observe"
)

// `rn tree`: which component of the project draws what the screen shows, and the line that wrote it. React keeps both for a development build;
// the app's own debugger works out tree.js, which reads and changes nothing, and Metro names the lines.

const (
	treeWait   = 8 * time.Second  // the app's answer, on its JavaScript thread
	treeAll    = 25 * time.Second // both questions and Metro's
	treeNodes  = 6000             // what tree.js sends at most (NODES), and more is no answer of its
	treeFrames = 20000
	treeWords  = 300 // characters of one name, text or value
	treeRows   = 400 // components of one answer
	treeAbove  = 3   // components around a thing that are told with what they were given
	treeValues = 40  // of one component
	treeAlike  = 3   // rows of a list
)

//go:embed tree.js
var treeScript string

// wordsScript stands inside tree.js and renders.js where they name it.
//
//go:embed words.js
var wordsScript string

// reactNode is one component as tree.js writes it, [parent, name, rect, text, id, label, owner, frames], and what is known of its lines.
type reactNode struct {
	rect        *[4]float64
	name, text  string
	id, label   string
	at          string // the line of the project that wrote it, "" when a library did
	defined     string // the file of the project that it is made in, "" for a library's
	frames      []int
	parent      int
	owner       int
	placed, own bool
}

func (n *reactNode) UnmarshalJSON(b []byte) error {
	err := json.Unmarshal(b, &[]any{&n.parent, &n.name, &n.rect, &n.text, &n.id, &n.label, &n.owner, &n.frames})
	for _, word := range []*string{&n.name, &n.text, &n.id, &n.label} {
		*word = treeWord(*word)
	}
	return err //nolint:wrapcheck // the decoder's own words
}

// treeWord is a word of the app in one line of a terminal.
func treeWord(said string) string {
	return cut(observe.TerminalText(strings.Join(strings.Fields(said), " ")), treeWords)
}

type reactTree struct { //nolint:govet // wire order
	Error  string      `json:"error"`
	Screen [2]float64  `json:"screen"`
	Stacks []string    `json:"stacks"` // lines of stacks, each once
	Nodes  []reactNode `json:"nodes"`
	Cut    bool        `json:"cut"`
	Hosts  int         `json:"hosts"`
	Placed int         `json:"placed"`
	Picked []struct {
		Props map[string]string `json:"props"`
		Name  string            `json:"name"`
		State []string          `json:"state"`
	} `json:"picked"`
}

var (
	errNoReact   = errors.New("the app that runs shows nothing that React drew, or is no development build")
	errOldReact  = errors.New("this app's React Native does not say where its views are: it needs the new architecture (React Native 0.76 or later)")
	errTreeShape = errors.New("the app's answer is no tree of components")
)

// sane says that every number of the tree leads somewhere: the answer comes from the app.
func (t *reactTree) sane() error {
	switch {
	case t.Error != "":
		return errNoReact
	case len(t.Nodes) > treeNodes || len(t.Stacks) > treeFrames:
		return errTreeShape
	case len(t.Nodes) == 0:
		return errNoReact
	case t.Hosts > 0 && t.Placed == 0:
		return errOldReact
	}
	for i := range t.Nodes {
		n := &t.Nodes[i]
		if n.parent < -1 || n.parent >= i || n.owner < -1 || n.owner >= len(t.Nodes) || slices.ContainsFunc(n.frames, func(f int) bool { return f < 0 || f >= len(t.Stacks) }) {
			return errTreeShape
		}
		n.placed = n.rect != nil && n.rect[2] > 0 && n.rect[3] > 0 && n.rect[0] < t.Screen[0] && n.rect[1] < t.Screen[1] && n.rect[0]+n.rect[2] > 0 && n.rect[1]+n.rect[3] > 0
	}
	return nil
}

// treePages are the pages of this phone's app that take a second caller, the newest first.
func (f *Front) treePages(ctx context.Context) ([]debuggerPage, error) {
	f.logMu.Lock()
	device := f.app.debugger
	f.logMu.Unlock()
	if device == "" {
		return nil, errors.New("the app has no debugger with this Metro: it is no development build, or has not loaded the project yet")
	}
	pages, err := f.debuggerPages(ctx)
	if err != nil {
		return nil, err
	}
	pages = slices.DeleteFunc(pages, func(page debuggerPage) bool {
		return !strings.HasPrefix(page.ID, device+"-") || !page.React.Can.Several
	})
	if len(pages) == 0 {
		return nil, errors.New("the app's debugger takes one caller alone: React Native 0.76 or later takes several")
	}
	slices.Reverse(pages)
	return pages[:min(len(pages), debuggerPages)], nil
}

// evaluate has one page work out tree.js with what is asked of it.
func (f *Front) evaluate(ctx context.Context, socket string, asked map[string]any) (*reactTree, error) {
	tree := &reactTree{}
	if err := f.work(ctx, socket, treeScript, asked, tree); err != nil {
		return nil, err
	}
	return tree, nil
}

// work has one page work out a script of ours with what is asked of it, and reads the JSON that it gives.
func (f *Front) work(ctx context.Context, socket, script string, asked map[string]any, into any) error {
	named, err := url.Parse(socket)
	if err != nil {
		return fmt.Errorf("rn: %w", err)
	}
	words, err := json.Marshal(asked)
	if err != nil {
		return fmt.Errorf("rn: %w", err)
	}
	script = strings.Replace(strings.TrimSpace(script), "  //words.js\n", wordsScript, 1)
	ctx, cancel := context.WithTimeout(ctx, treeWait)
	defer cancel()
	door, err := f.dialDebugger(ctx, named.RequestURI())
	if err != nil {
		return err
	}
	defer func() { _ = door.conn.Close() }()
	defer context.AfterFunc(ctx, func() { _ = door.conn.Close() })() // also for an app that never stops talking of other things
	_, raw, err := door.ask("Runtime.evaluate", map[string]any{"expression": script + "(" + string(words) + ")", "returnByValue": true})
	if err != nil {
		return err
	}
	var said struct {
		Wrong *struct {
			Text  string `json:"text"`
			Thing remote `json:"exception"`
		} `json:"exceptionDetails"`
		Result remote `json:"result"`
	}
	if err = json.Unmarshal(raw, &said); err != nil {
		return fmt.Errorf("rn: the app's debugger: %w", err)
	}
	if said.Wrong != nil {
		return fmt.Errorf("the app could not read its own tree: %s", treeWord(said.Wrong.Text+" "+errorText(said.Wrong.Thing.Description)))
	}
	text, _ := said.Result.Value.(string)
	if err = json.Unmarshal([]byte(text), into); err != nil {
		return fmt.Errorf("%w: %w", errTreeShape, err)
	}
	return nil
}

// readTree is the tree of the newest page that has one, with the project's own lines named, and the page it is of.
func (s *session) readTree(ctx context.Context) (tree *reactTree, socket string, err error) {
	pages, err := s.front.treePages(ctx)
	if err != nil {
		return nil, "", err
	}
	for _, page := range pages {
		if tree, err = s.front.evaluate(ctx, page.Socket, map[string]any{}); err != nil {
			continue
		}
		if err = tree.sane(); err != nil {
			continue
		}
		return tree, page.Socket, s.nameLines(ctx, tree)
	}
	return nil, "", err
}

// sourceLine is where one frame of a stack is written.
type sourceLine struct {
	method string
	file   string // relative to the project, "" for a library
	line   int
	skip   bool // the code that makes an element, and not who asked for it
}

// nameLines tells of each component which line of the project wrote it, and which file makes it.
func (s *session) nameLines(ctx context.Context, tree *reactTree) error {
	lines, err := s.sourceLines(ctx, tree.Stacks)
	if err == nil {
		tree.name(lines)
	}
	return err
}

// sourceLines has Metro say of each line of a stack where it is written.
func (s *session) sourceLines(ctx context.Context, stacks []string) ([]sourceLine, error) {
	root := s.opts.Project
	if root == "" {
		root, _ = metroAt(ctx, s.opts.Port)
	}
	lines := make([]sourceLine, len(stacks))
	asked, which := make([]jsFrame, 0, len(stacks)), make([]int, 0, len(stacks))
	for i, text := range stacks {
		if old, isFile := strings.CutPrefix(text, "= "); isFile { // React 18 says the file itself
			if parts := strings.Split(strings.Trim(old, "()"), ":"); len(parts) >= 3 {
				row, _ := strconv.Atoi(parts[len(parts)-2])
				lines[i] = sourceLine{file: ownFile(strings.Join(parts[:len(parts)-2], ":"), root), line: row}
			}
			continue
		}
		frames, ours := stackFrames(text, s.front.public())
		if !ours {
			return nil, errors.New("rn: that page is of another phone")
		}
		if len(frames) == 1 && bundleOf(frames[0].File) != "" {
			asked, which = append(asked, frames[0]), append(which, i)
		}
	}
	if len(asked) != 0 {
		named, _, err := s.front.symbolicate(ctx, asked)
		if err != nil {
			return nil, err
		}
		if len(named) != len(asked) {
			return nil, errors.New("rn: Metro named other lines than it was asked for")
		}
		for k, i := range which {
			lines[i] = lineOf(&named[k], root)
		}
	}
	return lines, nil
}

// makers are the packages whose functions make an element for whoever writes JSX.
var makers = []string{"/node_modules/react/", "/node_modules/nativewind/", "/node_modules/react-native-css-interop/", "/node_modules/@emotion/"}

func lineOf(frame *namedFrame, root string) sourceLine {
	return sourceLine{method: frame.Method, file: ownFile(frame.File, root), line: frame.Line,
		skip: slices.ContainsFunc(makers, func(part string) bool { return strings.Contains(frame.File, part) })}
}

// ownFile is a file of the project, relative to it; "" for a library's and for what is no file.
func ownFile(file, root string) string {
	if !filepath.IsAbs(file) || strings.Contains(file, "/node_modules/") {
		return ""
	}
	if rel, err := filepath.Rel(root, file); root != "" && err == nil && filepath.IsLocal(rel) {
		file = rel
	}
	return observe.TerminalText(file)
}

// name gives every component its line, and its file by what it drew itself: an element that it owns, written in a function of its name.
func (t *reactTree) name(lines []sourceLine) {
	for i := range t.Nodes {
		n := &t.Nodes[i]
		for _, f := range n.frames {
			line := &lines[f]
			if line.skip || line.line < 1 {
				continue
			}
			if line.file != "" {
				n.at = fmt.Sprintf("%s:%d", line.file, line.line)
				if n.owner >= 0 && t.Nodes[n.owner].defined == "" && madeIn(line.method, t.Nodes[n.owner].name) {
					t.Nodes[n.owner].defined = line.file
				}
			}
			break // who wrote it is the first that is no maker: what comes after called that one
		}
	}
	for i := range t.Nodes { // what memo or forwardRef lays around a component has its name, and the line: the two are one
		n := &t.Nodes[i]
		if n.defined != "" && n.at == "" && n.parent >= 0 && t.Nodes[n.parent].name == n.name && t.Nodes[n.parent].defined == "" {
			around := &t.Nodes[n.parent]
			n.at, around.at = around.at, ""
			n.id, n.label = cmp.Or(n.id, around.id), cmp.Or(n.label, around.label)
		}
		n.own = n.at != "" || n.defined != ""
		if n.parent >= 0 && t.Nodes[n.parent].at == "" {
			t.Nodes[n.parent].own = t.Nodes[n.parent].defined != ""
		}
	}
}

// madeIn says that a function, in Metro's words, is the one that a component is: LoginScreen, Card#render, or what forwardRef, memo or an
// observer was given.
func madeIn(method, component string) bool {
	method, _, _ = strings.Cut(method, "#")
	if method == component {
		return true
	}
	wrapper, _, wrapped := strings.Cut(method, "$argument_")
	return wrapped && slices.Contains([]string{"forwardRef", "memo", "observer", "React.forwardRef", "React.memo"}, wrapper)
}

// row is one component of an answer.
type treeRow struct { //nolint:govet // wire order
	Name    string            `json:"name"`
	At      string            `json:"at,omitempty"`      // the line that wrote it
	Defined string            `json:"defined,omitempty"` // the file that makes it
	Text    string            `json:"text,omitempty"`
	Label   string            `json:"label,omitempty"`
	ID      string            `json:"id,omitempty"`
	Frame   []float64         `json:"frame,omitempty"`
	Depth   int               `json:"depth,omitempty"`
	More    int               `json:"more,omitempty"` // as many again were written by the same line, in the same place
	Props   map[string]string `json:"props,omitempty"`
	State   []string          `json:"state,omitempty"`
}

func (t *reactTree) row(i int) treeRow {
	n := &t.Nodes[i]
	out := treeRow{Name: n.name, At: n.at, Defined: n.defined, Text: n.text, Label: n.label, ID: n.id}
	if n.rect != nil {
		out.Frame = n.rect[:]
	}
	return out
}

// shown are the components on the screen that the project made, and those of a library that it wrote a text, a label or an identifier for; all
// takes every component that the project wrote. Each with how deep it lies under the others. Of the rows of a list the first few stand for all.
func (t *reactTree) shown(all bool) (rows []treeRow, left int) {
	type line struct {
		name, at string
		under    int
	}
	type above struct {
		said         string
		depth, under int // how deep what lies here is told, and under which row
		skip         bool
	}
	over, alike := make([]above, len(t.Nodes)), map[line][]int{}
	rows = make([]treeRow, 0, min(len(t.Nodes), treeRows))
	for i := range t.Nodes {
		n, here := &t.Nodes[i], &over[i]
		here.under = -1
		if n.parent >= 0 {
			*here = over[n.parent]
		}
		words := n.text + "\x00" + n.label + "\x00" + n.id
		if here.skip || !n.placed || !n.own || !all && n.defined == "" && (words == "\x00\x00" || words == here.said || t.holds(i, "")) {
			continue
		}
		key := line{n.name, n.at, here.under}
		if same := alike[key]; n.at != "" && len(same) == treeAlike {
			rows[same[treeAlike-1]].More++
			here.skip = true
			continue
		}
		if len(rows) == treeRows {
			left++
			continue
		}
		row := t.row(i)
		row.Depth = here.depth
		if t.holds(i, n.text) { // its texts stand below it
			row.Text = ""
		}
		alike[key] = append(alike[key], len(rows))
		here.said, here.under = words, len(rows)
		here.depth++
		rows = append(rows, row)
	}
	return rows, left
}

// holds says that a component of the project with a text of its own, and not that one, lies under i.
func (t *reactTree) holds(i int, but string) bool {
	for k := i + 1; k < len(t.Nodes) && t.Nodes[k].parent >= i; k++ {
		if n := &t.Nodes[k]; n.own && n.placed && n.text != "" && n.text != but {
			return true
		}
	}
	return false
}

// under is the component at a point of the screen: of those that hold it the smallest, and of two in one place the one drawn last.
func (t *reactTree) under(x, y float64) int {
	best, size := -1, 0.0
	for i := range t.Nodes {
		n := &t.Nodes[i]
		if !n.placed || !n.own || x < n.rect[0] || y < n.rect[1] || x > n.rect[0]+n.rect[2] || y > n.rect[1]+n.rect[3] {
			continue
		}
		if area := n.rect[2] * n.rect[3]; best < 0 || area <= size {
			best, size = i, area
		}
	}
	return best
}

// called is the component that words name, and how many others they name as well: by its text, label or identifier, then by its own name,
// then by a part of its text. Of those that lie in each other it is the innermost.
func (t *reactTree) called(words string) (at, others int) {
	lower := strings.ToLower(words)
	for _, fits := range []func(*reactNode) bool{
		func(n *reactNode) bool { return n.text == words || n.label == words || n.id == words },
		func(n *reactNode) bool { return n.name == words },
		func(n *reactNode) bool { return strings.Contains(strings.ToLower(n.text+"\x00"+n.label), lower) },
	} {
		var found []int
		for i := range t.Nodes {
			n := &t.Nodes[i]
			if !n.placed || !n.own || !fits(n) {
				continue
			}
			if len(found) != 0 && t.inside(i, found[len(found)-1]) {
				found = found[:len(found)-1]
			}
			found = append(found, i)
		}
		if len(found) != 0 {
			return found[0], len(found) - 1
		}
	}
	return -1, 0
}

func (t *reactTree) inside(i, above int) bool {
	for i > above {
		i = t.Nodes[i].parent
	}
	return i == above
}

// around are i and the components of the project that it lies in, the nearest first.
func (t *reactTree) around(i int) []int {
	out := []int{i}
	for k := t.Nodes[i].parent; k >= 0; k = t.Nodes[k].parent {
		if t.Nodes[k].defined != "" {
			out = append(out, k)
		}
	}
	return out
}

// treeAsk is what `rn tree` asks the session for.
type treeAsk struct {
	Point *[2]float64 `json:"point,omitempty"`
	Words string      `json:"words,omitempty"`
	All   bool        `json:"all,omitempty"`
}

// treeReply is the control verb "tree ASK", ASK a treeAsk as JSON.
func (s *session) treeReply(ctx context.Context, asked string) map[string]any {
	var ask treeAsk
	if json.Unmarshal([]byte(asked), &ask) != nil {
		return map[string]any{"ok": false, "error": "usage"}
	}
	ctx, cancel := context.WithTimeout(ctx, treeAll)
	defer cancel()
	tree, socket, err := s.readTree(ctx)
	if err != nil {
		return map[string]any{"ok": false, "error": "rn", "message": err.Error()}
	}
	if ask.Point == nil && ask.Words == "" {
		rows, left := tree.shown(ask.All)
		out := map[string]any{"ok": true, "components": rows}
		if left > 0 || tree.Cut {
			out["notes"] = []string{fmt.Sprintf("the screen has more than is told here (%d components left out): name one by its text, or give a point", left)}
		}
		return out
	}
	at, others := tree.called(ask.Words)
	if ask.Point != nil {
		at, others = tree.under(ask.Point[0], ask.Point[1]), 0
	}
	if at < 0 {
		return map[string]any{"ok": false, "error": "not-found", "message": "no component of the project on this screen is " + ask.what(), "screen": tree.Screen}
	}
	chain := tree.around(at)
	rows := make([]treeRow, len(chain))
	for k, i := range chain {
		rows[k] = tree.row(i)
		if k > 0 {
			rows[k].Text = "" // what it holds is the thing that was asked for
		}
	}
	first := chain[:min(len(chain), treeAbove)]
	if given, gerr := s.front.evaluate(ctx, socket, map[string]any{"props": first}); gerr == nil && len(given.Picked) == len(first) {
		for k := range first {
			if given.Picked[k].Name != tree.Nodes[first[k]].name { // the screen changed since
				break
			}
			rows[k].Props, rows[k].State = values(given.Picked[k].Props), given.Picked[k].State[:min(len(given.Picked[k].State), treeValues)]
			for n := range rows[k].State {
				rows[k].State[n] = treeWord(rows[k].State[n])
			}
		}
	}
	out := map[string]any{"ok": true, "component": rows[0], "inside": rows[1:]}
	if others > 0 {
		out["others"] = others
	}
	return out
}

func (a *treeAsk) what() string {
	if a.Point != nil {
		return fmt.Sprintf("at %g, %g", a.Point[0], a.Point[1])
	}
	return strconv.Quote(a.Words)
}

func values(given map[string]string) map[string]string {
	out := make(map[string]string, len(given))
	for key, value := range given {
		if len(out) == treeValues {
			break
		}
		out[treeWord(key)] = treeWord(value)
	}
	return out
}

// runTree is `rn tree [TEXT | X Y] [--all]`.
func (e *Env) runTree(ctx context.Context, args []string) (int, error) {
	flags, err := parseWords(args, nil, []string{"--all"})
	if err != nil {
		return 0, err
	}
	ask := treeAsk{All: flags.on["--all"]}
	switch words := flags.words; len(words) {
	case 0:
	case 2:
		x, xerr := strconv.ParseFloat(words[0], 64)
		y, yerr := strconv.ParseFloat(words[1], 64)
		if xerr == nil && yerr == nil {
			ask.Point = &[2]float64{x, y}
			break
		}
		fallthrough
	default:
		if len(words) > 1 {
			return 0, fmt.Errorf("%w: rn tree takes one TEXT, in quotation marks, or X and Y", ErrUsage)
		}
		ask.Words = words[0]
	}
	if ask.All && (ask.Point != nil || ask.Words != "") {
		return 0, fmt.Errorf("%w: --all is for the whole screen", ErrUsage)
	}
	dir, err := e.stateDirectory()
	if err != nil {
		return failure(e.IO.Stdout, err), nil
	}
	line, err := json.Marshal(ask)
	if err != nil || len(line) > controlLineMax/2 {
		return 0, fmt.Errorf("%w: that TEXT is too long", ErrUsage)
	}
	reply, err := e.controlWithin(ctx, dir, "tree "+string(line), treeAll+5*time.Second)
	if err != nil {
		return failure(e.IO.Stdout, err), nil
	}
	if text(reply, "error") == "usage" {
		return failure(e.IO.Stdout, errors.New("the session that runs is of an earlier Frostline, which knows no tree: frostline rn down, then rn up")), nil
	}
	printJSON(e.IO.Stdout, reply)
	return exitFor(reply), nil
}

// treeLines is the answer of `rn tree` for a person.
func treeLines(raw []byte) (string, bool) {
	var said struct {
		Component  *treeRow  `json:"component"`
		Components []treeRow `json:"components"`
		Inside     []treeRow `json:"inside"`
		Notes      []string  `json:"notes"`
		Others     int       `json:"others"`
	}
	if json.Unmarshal(raw, &said) != nil || said.Component == nil && said.Components == nil {
		return "", false
	}
	var out strings.Builder
	line := func(row *treeRow, pad string) {
		out.WriteString(pad + row.Name)
		for _, word := range []string{row.Text, row.Label} {
			if word != "" {
				fmt.Fprintf(&out, " %q", word)
				break
			}
		}
		if row.ID != "" {
			out.WriteString(" #" + row.ID)
		}
		switch {
		case row.At != "" && row.Defined != "" && !strings.HasPrefix(row.At, row.Defined+":"):
			out.WriteString("  " + row.At + ", made in " + row.Defined)
		case row.At != "" || row.Defined != "":
			out.WriteString("  " + cmp.Or(row.At, row.Defined))
		}
		if len(row.Frame) == 4 {
			fmt.Fprintf(&out, "  [%g, %g, %g, %g]", row.Frame[0], row.Frame[1], row.Frame[2], row.Frame[3])
		}
		if row.More > 0 {
			fmt.Fprintf(&out, "  and %d more", row.More)
		}
		out.WriteString("\n")
		pad = strings.Repeat(" ", len(pad))
		for _, key := range slices.Sorted(maps.Keys(row.Props)) {
			fmt.Fprintf(&out, "%s    %s = %s\n", pad, key, row.Props[key])
		}
		for _, value := range row.State {
			fmt.Fprintf(&out, "%s    state %s\n", pad, value)
		}
	}
	for i := range said.Components {
		line(&said.Components[i], strings.Repeat("  ", min(said.Components[i].Depth, 20)))
	}
	if said.Component != nil {
		line(said.Component, "")
		for i := range said.Inside {
			line(&said.Inside[i], "in ")
		}
	}
	if said.Others > 0 {
		fmt.Fprintf(&out, "%d more on this screen fit: give X and Y for another\n", said.Others)
	}
	for _, note := range said.Notes {
		out.WriteString(note + "\n")
	}
	return out.String(), true
}
