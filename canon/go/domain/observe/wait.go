package observe

import (
	"bytes"
	"fmt"
	"regexp"
	"slices"
	"strings"
	"unicode"
	"unicode/utf8"
)

// What a wait reads of a tree (the Python CLI's match, WaitWatch, screen_alerts and wait_label_hints): which nodes carry a label,
// what else came on screen while it waited, the alerts on screen, and the labels to offer when the one asked for never came.

// SubstringMin is the shortest label that may match inside another name without --contains (a key letter or a digit never does).
const SubstringMin = 3

// NodeName is the name a selector sees: the label, else the text, else the identifier.
func NodeName(n *Node) string {
	switch {
	case n.Label != "":
		return n.Label
	case n.Text != "":
		return n.Text
	}
	return n.Identifier
}

// on says the node is listed on screen: visible, with a centre.
func on(n *Node) bool { return n.Visible != nil && *n.Visible && len(n.Center) != 0 }

func shown(n *Node) bool { return n.Visible != nil && *n.Visible }

// MatchNodes returns the indexes of the visible nodes that carry label: its name, text or identifier folded equal to it, or
// containing it with contains. "<secure field>" names the secure fields.
func MatchNodes(nodes []Node, label string, contains bool) []int {
	return matchNodes(nodes, label, func(raw, want string, _ bool) bool {
		name := FoldLabel(raw)
		return name == want || contains && strings.Contains(name, want)
	})
}

// matchNodes returns the indexes of the visible nodes whose name, text or identifier (id true) carries the folded label.
func matchNodes(nodes []Node, label string, carries func(raw, want string, id bool) bool) []int {
	want := FoldLabel(label)
	var hits []int
	for i := range nodes {
		n := &nodes[i]
		if !on(n) {
			continue
		}
		if want == SecureFieldLabel {
			if n.Secure || n.IsSecure {
				hits = append(hits, i)
			}
			continue
		}
		for k, name := range [...]string{n.Label, n.Text, n.Identifier} {
			if name == "" {
				continue
			}
			if carries(name, want, k == 2) {
				hits = append(hits, i)
				break
			}
		}
	}
	return hits
}

// MatchWithSubstring is MatchNodes, then, when nothing matched and the label is long enough, the label as whole words inside a
// longer name (find and the selectors that search a screen): "Play" finds "Play button" but never "SyncPlay" or "Display", which
// only --contains reaches. A tap on "Play" before the item's Play button loaded used to press the header's SyncPlay. An identifier's
// camel-case humps are words too: "Settings" finds an icon button identified only as "settingsButton".
func MatchWithSubstring(nodes []Node, label string, contains bool) []int {
	hits := MatchNodes(nodes, label, contains)
	if len(hits) == 0 && !contains && utf8.RuneCountInString(FoldLabel(label)) >= SubstringMin {
		hits = matchNodes(nodes, label, func(raw, want string, id bool) bool {
			if id {
				raw = humps(raw)
			}
			return containsWords(FoldLabel(raw), want)
		})
	}
	return hits
}

// humps spaces an identifier's camel case into words: "settingsButton" is "settings Button".
func humps(id string) string {
	var out strings.Builder
	var prev rune
	for _, r := range id {
		if unicode.IsUpper(r) && (unicode.IsLower(prev) || unicode.IsDigit(prev)) {
			out.WriteByte(' ')
		}
		out.WriteRune(r)
		prev = r
	}
	return out.String()
}

// containsWords says want stands in name as whole words: no letter or digit runs on into it at either end.
func containsWords(name, want string) bool {
	first, size := utf8.DecodeRuneInString(want)
	last, _ := utf8.DecodeLastRuneInString(want)
	for from := 0; from <= len(name)-len(want); {
		i := strings.Index(name[from:], want)
		if i < 0 {
			return false
		}
		start, end := from+i, from+i+len(want)
		before, _ := utf8.DecodeLastRuneInString(name[:start])
		after, _ := utf8.DecodeRuneInString(name[end:])
		if (start == 0 || !wordRune(before) || !wordRune(first)) && (end == len(name) || !wordRune(after) || !wordRune(last)) {
			return true
		}
		from = start + size
	}
	return false
}

// wordRune is a rune a word is made of: a letter or a digit.
func wordRune(r rune) bool { return unicode.IsLetter(r) || unicode.IsDigit(r) }

// VisibleNames is the names of the visible named nodes in tree order (Python's [x['label'] for x in compact(nodes)]), at most limit.
func VisibleNames(nodes []Node, limit int) []string {
	out := []string{}
	for i := range nodes {
		n := &nodes[i]
		if !shown(n) {
			continue
		}
		if name := NodeName(n); name != "" {
			out = append(out, name)
			if len(out) == limit {
				break
			}
		}
	}
	return out
}

var (
	alertClass = regexp.MustCompile(`AlertController|FrostlineSystemAlert|OverlayView`)
	alertWords = regexp.MustCompile(`(?i)\b(error|errors|failed|failure|fatal|unable to|could ?n[o']t|couldn’t|can ?not|can['’]t|not found|` +
		`timed out|went wrong|try again|denied|invalid|no (?:internet|connection|network)|offline|crashed)\b`)
	failurePrefix = regexp.MustCompile(`(?i)^(?:error loading app\b|failed to connect\b|couldn['’]t load your feed\b)`)
)

// IsErrorWords says a label reads like an error ("failed", "try again", "no connection").
func IsErrorWords(label string) bool { return alertWords.MatchString(label) }

// IsFailureLabel says a label is one a wait gives up on at once.
func IsFailureLabel(label string) bool { return failurePrefix.MatchString(label) }

// Alert is an alert on screen: an alert container's labelled views, its buttons apart.
type Alert struct {
	Title   *string  `json:"title"`
	Text    []string `json:"text"`
	Buttons []string `json:"buttons"`
	Error   bool     `json:"error"`
}

// ScreenAlerts is the alerts in a tree, the topmost last: a visible named view under an alert container (an alert controller's
// views, the system alert, an in-app error overlay).
func ScreenAlerts(nodes []Node) []Alert {
	byID := make(map[NodeID]*Node, len(nodes))
	for i := range nodes {
		byID[nodes[i].ID] = &nodes[i]
	}
	type group struct{ text, buttons []string }
	groups := map[any]*group{}
	var order []*group
	for i := range nodes {
		n := &nodes[i]
		name := NodeName(n)
		if !shown(n) || name == "" {
			continue
		}
		var root *Node
		cur := n
		for hops := 0; cur != nil && hops < 200; hops++ {
			if alertClass.MatchString(cur.Class) {
				root = cur
			}
			if cur.Parent >= 0 {
				cur = byID[cur.Parent]
			} else {
				cur = nil
			}
		}
		if root == nil {
			continue
		}
		var key any = root.ID
		if n.Synthetic == "system-alert" {
			key = "system"
		}
		g := groups[key]
		if g == nil {
			g = &group{}
			groups[key] = g
			order = append(order, g)
		}
		name = truncateRunes(name, 200)
		if n.Button || strings.Contains(n.Class, "ActionView") {
			if !slices.Contains(g.buttons, name) {
				g.buttons = append(g.buttons, name)
			}
		} else if !slices.Contains(g.text, name) {
			g.text = append(g.text, name)
		}
	}
	out := make([]Alert, 0, len(order))
	for _, g := range order {
		text := []string{}
		for _, t := range g.text {
			if !slices.Contains(g.buttons, t) {
				text = append(text, t)
			}
		}
		text = text[:min(len(text), 6)]
		var title *string
		if len(text) != 0 {
			title = &text[0]
		}
		buttons := g.buttons
		if buttons == nil {
			buttons = []string{}
		}
		out = append(out, Alert{Title: title, Text: text, Buttons: buttons, Error: alertWords.MatchString(strings.Join(text, " "))})
	}
	return out
}

func truncateRunes(s string, n int) string {
	if utf8.RuneCountInString(s) <= n {
		return s
	}
	return string([]rune(s)[:n])
}

// AlertLine is the sentence for the topmost alert: its first three texts and its first four buttons.
func AlertLine(alerts []Alert) string {
	top := alerts[len(alerts)-1]
	var parts []string
	for _, t := range top.Text[:min(len(top.Text), 3)] {
		var quoted bytes.Buffer
		WritePyString(&quoted, t)
		parts = append(parts, quoted.String())
	}
	line := strings.Join(parts, " / ")
	if line == "" {
		line = "no text"
	}
	if len(top.Buttons) != 0 {
		line += " [" + strings.Join(top.Buttons[:min(len(top.Buttons), 4)], ", ") + "]"
	}
	return line
}

// AlertHint is what marks an alert on a screen: a visible node's class and name.
type AlertHint struct{ Class, Name string }

// Appeared is a label that came on screen while a wait ran.
type Appeared struct {
	Label  string  `json:"label"`
	AfterS float64 `json:"after_s"`
}

// WaitWatch is what else came on screen while a wait ran: labels that were not there at the first read, the --fail-if label, the
// alerts, and how long the labels and the screen stood still.
type WaitWatch struct {
	clock        func() float64
	first        map[string]bool
	arrivals     map[string]float64
	stillSig     string
	failIf       []string
	arrived      []string
	CheckedAlert []AlertHint
	t0           float64
	stillSince   float64
	haveFirst    bool
	stillSet     bool
}

// NewWaitWatch starts a watch. clock gives seconds.
func NewWaitWatch(failIf []string, clock func() float64) *WaitWatch {
	w := &WaitWatch{clock: clock, arrivals: map[string]float64{}}
	for _, label := range failIf {
		if label != "" {
			w.failIf = append(w.failIf, label)
		}
	}
	w.t0 = clock()
	return w
}

// See notes the visible names and returns the --fail-if label that is on screen and the name it matched.
func (w *WaitWatch) See(nodes []Node) (label, name string, found bool) {
	now := w.clock()
	var names []string
	for i := range nodes {
		if n := &nodes[i]; shown(n) && NodeName(n) != "" {
			names = append(names, NodeName(n))
		}
	}
	if !w.haveFirst {
		w.first, w.haveFirst = map[string]bool{}, true
		for _, name := range names {
			w.first[name] = true
		}
	} else {
		for _, name := range names {
			if _, seen := w.arrivals[name]; !w.first[name] && !seen {
				w.arrivals[name] = float64(int64((now-w.t0)*10+0.5)) / 10
				w.arrived = append(w.arrived, name)
			}
		}
	}
	for _, want := range w.failIf {
		if hits := MatchNodes(nodes, want, true); len(hits) != 0 && hits[0] < len(nodes) {
			return want, NodeName(&nodes[hits[0]]), true
		}
	}
	return "", "", false
}

// AlertHints are the visible nodes whose class is an alert's or whose name reads like an error.
func (w *WaitWatch) AlertHints(nodes []Node) []AlertHint {
	var out []AlertHint
	for i := range nodes {
		n := &nodes[i]
		if !shown(n) {
			continue
		}
		if name := NodeName(n); alertClass.MatchString(n.Class) || alertWords.MatchString(name) {
			out = append(out, AlertHint{n.Class, name})
		}
	}
	return out
}

// StillFor is the seconds the labels and the screen have stood still. screen is the display's activity count; nil (unknown) restarts it.
func (w *WaitWatch) StillFor(nodes []Node, screen *int64) float64 {
	now := w.clock()
	var sig strings.Builder
	if screen != nil {
		fmt.Fprintf(&sig, "%d;", *screen)
	}
	for i := range nodes {
		if n := &nodes[i]; shown(n) && NodeName(n) != "" {
			fmt.Fprintf(&sig, "%q%v;", NodeName(n), n.Frame)
		}
	}
	if screen == nil || !w.stillSet || sig.String() != w.stillSig {
		w.stillSig, w.stillSince, w.stillSet = sig.String(), now, true
	}
	return now - w.stillSince
}

// Appeared is the labels that came during the wait and are on screen now, error-like ones first, at most 20.
func (w *WaitWatch) Appeared(nodes []Node) []Appeared {
	on := map[string]bool{}
	for i := range nodes {
		if n := &nodes[i]; shown(n) && NodeName(n) != "" {
			on[NodeName(n)] = true
		}
	}
	rows := []Appeared{}
	for _, label := range w.arrived {
		if on[label] {
			rows = append(rows, Appeared{Label: truncateRunes(label, 200), AfterS: w.arrivals[label]})
		}
	}
	slices.SortStableFunc(rows, func(a, b Appeared) int {
		ea, eb := alertWords.MatchString(a.Label), alertWords.MatchString(b.Label)
		switch {
		case ea != eb && ea:
			return -1
		case ea != eb:
			return 1
		case a.AfterS < b.AfterS:
			return -1
		case a.AfterS > b.AfterS:
			return 1
		}
		return 0
	})
	return rows[:min(len(rows), 20)]
}

// LabelHints suggests spellings of a label that never came: visible names that extend it, else the closest three, with the retry
// to run. It offers nothing for a label shorter than three characters.
func LabelHints(nodes []Node, label string, contains bool) (near []string, next string) {
	wanted := FoldLabel(label)
	if utf8.RuneCountInString(wanted) < 3 {
		return nil, ""
	}
	names := map[string]string{}
	var folded []string
	for i := range nodes {
		n := &nodes[i]
		if !on(n) || n.Secure || n.IsSecure {
			continue
		}
		for _, name := range [...]string{n.Label, n.Text, n.Identifier} {
			if name == "" {
				continue
			}
			key := FoldLabel(name)
			if _, seen := names[key]; key != wanted && !seen {
				names[key] = name
				folded = append(folded, key)
			}
		}
	}
	var extensions []string
	if !contains {
		for _, key := range folded {
			if strings.Contains(key, wanted) {
				extensions = append(extensions, key)
			}
		}
	}
	matches := extensions
	if len(matches) == 0 {
		matches = closeMatches(wanted, folded, 3, 0.74)
	}
	if len(matches) == 0 {
		return nil, ""
	}
	matches = matches[:min(len(matches), 3)]
	near = make([]string, 0, len(matches))
	for _, key := range matches {
		near = append(near, PlainSpaces(names[key]))
	}
	if len(near) == 0 {
		return nil, ""
	}
	var quoted, first bytes.Buffer
	WritePyString(&quoted, label)
	WritePyString(&first, near[0])
	if len(extensions) != 0 {
		return near, "frostline wait " + quoted.String() + " --contains"
	}
	return near, "frostline wait " + first.String()
}

// PlainSpaces is a label as a person types it: the spaces FoldLabel reads as a space (no-break, figure, thin and narrow
// no-break) become plain spaces. A hint offers this spelling, so a copied "Welcome to Expo" matches the app's
// "Welcome to\u00a0Expo" instead of carrying an escape into the shell.
func PlainSpaces(label string) string {
	return strings.Map(func(r rune) rune {
		if foldSpace(r) {
			return ' '
		}
		return r
	}, label)
}

// ClosestLabels are the on-screen labels nearest to a wanted one: those that contain it or that it contains first, then close
// spellings, at most limit, each cut to 60 characters.
func ClosestLabels(label string, labels []string, limit int) []string {
	wanted := FoldLabel(label)
	names := map[string]string{}
	var keys []string
	for _, name := range labels {
		if key := FoldLabel(name); name != "" && key != "" && key != wanted {
			if _, seen := names[key]; !seen {
				names[key] = name
				keys = append(keys, key)
			}
		}
	}
	overlap := make([]string, 0, len(keys))
	for _, key := range keys {
		if wanted != "" && (strings.Contains(key, wanted) || strings.Contains(wanted, key)) {
			overlap = append(overlap, key)
		}
	}
	near := overlap
	for _, key := range closeMatches(wanted, keys, limit, 0.6) {
		if !slices.Contains(overlap, key) {
			near = append(near, key)
		}
	}
	out := []string{}
	for _, key := range near[:min(len(near), limit)] {
		out = append(out, truncateRunes(names[key], 60))
	}
	return out
}

// ExpectationMessage says what an unmet expectation wanted, what the screen had nearest to each missing label, and the screen.
func ExpectationMessage(step string, wanted []string, timeout string, unmet, visible, labels []string, cut *TreeCut) string {
	shownItems := make([]string, 0, len(unmet))
	for _, item := range unmet {
		missing, found := "", false
		for _, v := range visible {
			if item == "visible "+PyRepr(v) {
				missing, found = v, true
				break
			}
		}
		unread := cut.Unread()
		switch {
		case found:
			if near := ClosestLabels(missing, labels, 3); len(near) != 0 {
				if unread != "" {
					unread = "; " + unread
				}
				quoted := make([]string, len(near))
				for i, name := range near {
					quoted[i] = PyRepr(name)
				}
				item += " (closest on screen: " + strings.Join(quoted, ", ") + unread + ")"
			} else if unread != "" {
				item += " (not found, and " + unread + ")"
			} else {
				item += " (nothing close on screen)"
			}
		case strings.HasPrefix(item, "gone ") && !strings.Contains(item, notProven):
			item += " (still on screen)"
		}
		shownItems = append(shownItems, item)
	}
	more := ""
	if len(labels) > 8 {
		more = fmt.Sprintf(" (+%d more)", len(labels)-8)
	}
	screen := "no readable labels"
	if len(labels) != 0 {
		cut := make([]string, 0, 8)
		for _, label := range labels[:min(len(labels), 8)] {
			cut = append(cut, truncateRunes(label, 60))
		}
		screen = strings.Join(cut, " | ") + more
	}
	return fmt.Sprintf("step %s: expected %s within %s s of app time; not met: %s. Screen shows: %s",
		PyRepr(step), strings.Join(wanted, " and "), timeout, strings.Join(shownItems, ", "), screen)
}
