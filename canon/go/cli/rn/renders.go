package rn

import (
	"cmp"
	"context"
	_ "embed"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"slices"
	"strings"
	"time"
)

// `rn renders start|stop`: which components of the project render again, how often, and why. React tells its own tools of each commit in a
// development build; renders.js listens there, in the app, and compares what a component had before with what it has after. Nothing of the
// app is called, and after stop nothing of it is left.

const (
	rendersParts = 1500 // what renders.js sends at most (PARTS)
	rendersRows  = 40   // components of one answer
	rendersWhys  = 4    // reasons of one component
)

//go:embed renders.js
var rendersScript string

// whyState is a state that changed: its hook, how often, and the last change.
type whyState struct {
	name, from, to string
	times          int
}

func (w *whyState) UnmarshalJSON(b []byte) error {
	err := json.Unmarshal(b, &[]any{&w.name, &w.times, &w.from, &w.to})
	w.name, w.from, w.to = treeWord(w.name), treeWord(w.from), treeWord(w.to)
	return err //nolint:wrapcheck // the decoder's own words
}

// whyProp is a prop that was another one: with other contents, with the same contents, a function made anew, an element made anew.
type whyProp struct {
	name                            string
	other, same, function, elements int
}

func (w *whyProp) UnmarshalJSON(b []byte) error {
	err := json.Unmarshal(b, &[]any{&w.name, &w.other, &w.same, &w.function, &w.elements})
	w.name = treeWord(w.name)
	return err //nolint:wrapcheck // the decoder's own words
}

type whyContext struct {
	name  string
	times int
}

func (w *whyContext) UnmarshalJSON(b []byte) error {
	err := json.Unmarshal(b, &[]any{&w.name, &w.times})
	w.name = treeWord(w.name)
	return err //nolint:wrapcheck // the decoder's own words
}

// renderPart is one component as renders.js writes it.
type renderPart struct {
	name                                      string
	at, defined                               string
	states                                    []whyState
	props                                     []whyProp
	contexts                                  []whyContext
	written, inner                            []int
	ms                                        float64
	renders, mounts, unneeded, follow, parent int
	memo                                      bool
	library                                   bool // what it is made of was written in a library
}

func (p *renderPart) UnmarshalJSON(b []byte) error {
	err := json.Unmarshal(b, &[]any{&p.name, &p.renders, &p.mounts, &p.unneeded, &p.follow, &p.ms, &p.memo, &p.written, &p.inner, &p.parent, &p.states, &p.props, &p.contexts})
	p.name = treeWord(p.name)
	return err //nolint:wrapcheck // the decoder's own words
}

type renderBook struct { //nolint:govet // wire order
	Error   string       `json:"error"`
	Started bool         `json:"started"`
	Commits int          `json:"commits"`
	Cut     bool         `json:"cut"`
	Secure  bool         `json:"secure"`
	MS      float64      `json:"ms"`
	Stacks  []string     `json:"stacks"`
	Parts   []renderPart `json:"parts"`
}

var (
	errNotCounting = errors.New("nobody counts renders in this app: rn renders start, then do what is slow, then rn renders stop (a reload ends the counting too)")
	errNoCommits   = errors.New("this app's React tells nobody of what it draws: it is no development build")
	errRenderShape = errors.New("the app's answer is no count of renders")
)

// sane says that the answer, which comes from the app, leads nowhere outside its lists.
func (b *renderBook) sane() error {
	switch b.Error {
	case "":
	case "not-running":
		return errNotCounting
	case "no-hook":
		return errNoCommits
	default:
		return errNoReact
	}
	if len(b.Parts) > rendersParts || len(b.Stacks) > treeFrames {
		return errRenderShape
	}
	for i := range b.Parts {
		for _, f := range slices.Concat(b.Parts[i].written, b.Parts[i].inner) {
			if f < 0 || f >= len(b.Stacks) {
				return errRenderShape
			}
		}
	}
	return nil
}

// name gives each component the line of the project that wrote it and the file that makes it.
func (b *renderBook) name(lines []sourceLine) {
	first := func(frames []int) *sourceLine { // who wrote it is the first that is no maker
		for _, f := range frames {
			if line := &lines[f]; !line.skip && line.line > 0 {
				return line
			}
		}
		return &sourceLine{}
	}
	for i := range b.Parts {
		p := &b.Parts[i]
		if line := first(p.written); line.file != "" {
			p.at = fmt.Sprintf("%s:%d", line.file, line.line)
		}
		if line := first(p.inner); line.file != "" && madeIn(line.method, p.name) {
			p.defined = line.file
		} else {
			p.library = line.line > 0 && line.file == ""
		}
	}
}

// renderRow is one component of an answer.
type renderRow struct { //nolint:govet // wire order
	Name     string   `json:"name"`
	At       string   `json:"at,omitempty"`
	Defined  string   `json:"defined,omitempty"`
	Renders  int      `json:"renders"`
	Unneeded int      `json:"unneeded,omitempty"` // of these with the same state, context and contents of its props
	Causes   int      `json:"causes,omitempty"`   // renders of others that came with a change of its own
	Mounts   int      `json:"mounts,omitempty"`
	MS       float64  `json:"ms,omitempty"` // its own work, without what lies in it
	Why      []string `json:"why,omitempty"`
}

func times(n int) string {
	if n == 1 {
		return "once"
	}
	return fmt.Sprintf("%d times", n)
}

// why is what made a component render again, the most frequent first.
func (p *renderPart) why() []string {
	type reason struct {
		words string
		n     int
	}
	all := []reason{}
	add := func(n int, words string, args ...any) {
		if n > 0 {
			all = append(all, reason{fmt.Sprintf(words, args...) + ", " + times(n), n})
		}
	}
	for i := range p.states {
		s := &p.states[i]
		add(s.times, "its %s changed (last from %s to %s)", s.name, cmp.Or(s.from, "nothing"), cmp.Or(s.to, "nothing"))
	}
	for i := range p.contexts {
		add(p.contexts[i].times, "the context %s changed", p.contexts[i].name)
	}
	for i := range p.props {
		w := &p.props[i]
		add(w.other, "prop %s changed", w.name)
		add(w.same, "prop %s was made anew with the same contents", w.name)
		add(w.function, "prop %s is a function that was made anew", w.name)
		add(w.elements, "prop %s is an element that was made anew", w.name)
	}
	add(p.parent, "nothing of its own changed: what it lies in rendered")
	slices.SortStableFunc(all, func(a, b reason) int { return b.n - a.n })
	out := make([]string, 0, rendersWhys)
	for _, one := range all[:min(len(all), rendersWhys)] {
		out = append(out, one.words)
	}
	return out
}

// advice is what would have spared the most renders: one sentence, for the component that was drawn in vain most often.
func (b *renderBook) advice(parts []*renderPart) string {
	var most *renderPart
	for _, p := range parts {
		if p.unneeded > 1 && (most == nil || p.unneeded > most.unneeded) {
			most = p
		}
	}
	if most == nil {
		return ""
	}
	var fresh []string
	for i := range most.props {
		if w := &most.props[i]; w.same+w.function > 0 {
			fresh = append(fresh, w.name)
		}
	}
	said := fmt.Sprintf("%s rendered %s without a change that shows", most.name, times(most.unneeded))
	switch {
	case len(fresh) == 0 && most.memo:
		return said
	case len(fresh) == 0:
		return said + ": React.memo around it would spare that"
	}
	keep := "keep " + strings.Join(fresh[:min(len(fresh), 3)], ", ") + " between renders (useMemo, useCallback, or outside the component)"
	if most.memo {
		return said + ": it is in React.memo already, so " + keep
	}
	return said + ": React.memo around it, and " + keep + ", would spare that"
}

// own are the project's components that rendered again, or all with all; those with the most renders first. The others are counted.
func (b *renderBook) own(all bool) (out []*renderPart, others int) {
	out = make([]*renderPart, 0, len(b.Parts))
	for i := range b.Parts {
		switch p := &b.Parts[i]; {
		case p.renders == 0:
		case all || p.defined != "" || !p.library && (p.at != "" || p.follow > 0):
			out = append(out, p)
		default:
			others += p.renders
		}
	}
	slices.SortStableFunc(out, func(a, b *renderPart) int { return cmp.Or(b.renders-a.renders, cmp.Compare(b.ms, a.ms)) })
	return out, others
}

type rendersAsk struct {
	Do  string `json:"do"`
	All bool   `json:"all,omitempty"`
}

// rendersReply is the control verb "renders ASK".
func (s *session) rendersReply(ctx context.Context, asked string) map[string]any {
	var ask rendersAsk
	if json.Unmarshal([]byte(asked), &ask) != nil || !slices.Contains([]string{"start", "look", "stop"}, ask.Do) {
		return map[string]any{"ok": false, "error": "usage"}
	}
	ctx, cancel := context.WithTimeout(ctx, treeAll)
	defer cancel()
	book, err := s.readRenders(ctx, ask.Do)
	if err != nil {
		return map[string]any{"ok": false, "error": "rn", "message": err.Error()}
	}
	if ask.Do == "start" {
		return map[string]any{"ok": true, "counting": true}
	}
	parts, others := book.own(ask.All)
	rows := make([]renderRow, 0, min(len(parts), rendersRows))
	for _, p := range parts[:min(len(parts), rendersRows)] {
		rows = append(rows, renderRow{Name: p.name, At: p.at, Defined: p.defined, Renders: p.renders, Unneeded: p.unneeded, Causes: p.follow, Mounts: p.mounts, MS: p.ms, Why: p.why()})
	}
	out := map[string]any{"ok": true, "commits": book.Commits, "components": rows, "counting_ms": math.Round(book.MS*10) / 10}
	if others > 0 {
		out["library_renders"] = others
	}
	var notes []string
	if words := book.advice(parts); words != "" {
		out["advice"] = words
	}
	if left := len(parts) - len(rows); left > 0 {
		notes = append(notes, fmt.Sprintf("%d more components rendered again", left))
	}
	if book.Cut {
		notes = append(notes, "the app drew more than is counted here: the numbers are a part")
	}
	if book.Secure {
		notes = append(notes, "a field that hides what is typed was on the screen: no text of a state is told")
	}
	if len(notes) != 0 {
		out["notes"] = notes
	}
	return out
}

// readRenders has the app's newest page that draws something count, tell, or end.
func (s *session) readRenders(ctx context.Context, word string) (*renderBook, error) {
	pages, err := s.front.treePages(ctx)
	if err != nil {
		return nil, err
	}
	for _, page := range pages {
		book := &renderBook{}
		if err = s.front.work(ctx, page.Socket, rendersScript, map[string]any{"do": word}, book); err != nil {
			continue
		}
		if err = book.sane(); err != nil {
			continue
		}
		if len(book.Stacks) != 0 {
			lines, lerr := s.sourceLines(ctx, book.Stacks)
			if lerr != nil {
				return nil, lerr
			}
			book.name(lines)
		}
		return book, nil
	}
	return nil, err
}

// runRenders is `rn renders [start|stop] [--all]`.
func (e *Env) runRenders(ctx context.Context, args []string) (int, error) {
	flags, err := parseWords(args, nil, []string{"--all"})
	if err != nil {
		return 0, err
	}
	ask := rendersAsk{Do: "look", All: flags.on["--all"]}
	switch words := flags.words; {
	case len(words) == 0:
	case len(words) == 1 && (words[0] == "start" && !ask.All || words[0] == "stop"):
		ask.Do = words[0]
	default:
		return 0, fmt.Errorf("%w: rn renders takes start, stop or nothing (what was counted so far); --all goes with the last two", ErrUsage)
	}
	dir, err := e.stateDirectory()
	if err != nil {
		return failure(e.IO.Stdout, err), nil
	}
	line, err := json.Marshal(ask)
	if err != nil {
		return 0, fmt.Errorf("rn: %w", err)
	}
	reply, err := e.controlWithin(ctx, dir, "renders "+string(line), treeAll+5*time.Second)
	if err != nil {
		return failure(e.IO.Stdout, err), nil
	}
	if text(reply, "error") == "usage" {
		return failure(e.IO.Stdout, errors.New("the session that runs is of an earlier Frostline, which counts no renders: frostline rn down, then rn up")), nil
	}
	printJSON(e.IO.Stdout, reply)
	return exitFor(reply), nil
}

// renderLines is the answer of `rn renders` for a person.
func renderLines(raw []byte) (string, bool) {
	var said struct {
		Advice     string      `json:"advice"`
		Components []renderRow `json:"components"`
		Notes      []string    `json:"notes"`
		Commits    int         `json:"commits"`
		Library    int         `json:"library_renders"`
		Counting   bool        `json:"counting"`
	}
	if json.Unmarshal(raw, &said) != nil || !said.Counting && said.Components == nil {
		return "", false
	}
	if said.Counting {
		return "counting: do what is slow, then frostline rn renders stop\n", true
	}
	var out strings.Builder
	fmt.Fprintf(&out, "React drew %s\n", times(said.Commits))
	if len(said.Components) == 0 {
		out.WriteString("no component of the project rendered again\n")
	}
	for i := range said.Components {
		row := &said.Components[i]
		out.WriteString(row.Name)
		if at := cmp.Or(row.At, row.Defined); at != "" {
			out.WriteString("  " + at)
			if row.Defined != "" && !strings.HasPrefix(at, row.Defined+":") && at != row.Defined {
				out.WriteString(", made in " + row.Defined)
			}
		}
		fmt.Fprintf(&out, "  rendered again %s", times(row.Renders))
		if row.Unneeded > 0 {
			fmt.Fprintf(&out, ", %d in vain", row.Unneeded)
		}
		if row.MS > 0 {
			fmt.Fprintf(&out, ", %g ms", row.MS)
		}
		out.WriteString("\n")
		for _, why := range row.Why {
			out.WriteString("    " + why + "\n")
		}
		if row.Causes > 0 {
			fmt.Fprintf(&out, "    %d renders of others came with its changes\n", row.Causes)
		}
	}
	if said.Library > 0 {
		fmt.Fprintf(&out, "components of libraries rendered %s (--all tells of them)\n", times(said.Library))
	}
	if said.Advice != "" {
		out.WriteString(said.Advice + "\n")
	}
	for _, note := range said.Notes {
		out.WriteString(note + "\n")
	}
	return out.String(), true
}
