package gesture

import (
	"cmp"
	"regexp"
	"slices"
	"strconv"
	"strings"
)

// Key is a key by its canonical name and HID keyboard usage.
type Key struct {
	Name  string
	Usage uint32
}

// keyUsages is frostline_core.KEYS: the named keys, every letter and digit.
func keyUsages() map[string]uint32 {
	keys := map[string]uint32{"return": 40, "enter": 40, "escape": 41, "backspace": 42, "tab": 43, "space": 44, "esc": 41,
		"delete": 42, "right": 79, "left": 80, "down": 81, "up": 82, "home": 74, "pageup": 75, "forwarddelete": 76, "end": 77,
		"pagedown": 78, "capslock": 57, "ctrl": 224, "control": 224, "shift": 225, "alt": 226, "option": 226, "cmd": 227,
		"command": 227, "rctrl": 228, "rshift": 229, "ralt": 230, "roption": 230, "rcmd": 231}
	for i := uint32(1); i <= 12; i++ {
		keys["f"+strconv.FormatUint(uint64(i), 10)] = 57 + i
	}
	for i, letter := range "abcdefghijklmnopqrstuvwxyz" {
		keys[string(letter)] = 4 + uint32(i) //nolint:gosec // 0..25
	}
	for i, digit := range "1234567890" {
		keys[string(digit)] = 30 + uint32(i) //nolint:gosec // 0..9
	}
	return keys
}

func keyAlias(name string) string {
	aliases := map[string]string{"arrowleft": "left", "arrowright": "right", "arrowup": "up", "arrowdown": "down",
		"leftarrow": "left", "rightarrow": "right", "uparrow": "up", "downarrow": "down", "spacebar": "space", "meta": "cmd",
		"super": "cmd", "lctrl": "ctrl", "lshift": "shift", "lalt": "alt", "lcmd": "cmd", "ret": "return"}
	if canonical, ok := aliases[name]; ok {
		return canonical
	}
	return name
}

// KeyNamed finds a key by name, in any case, or by an alias.
func KeyNamed(name string) (Key, error) {
	canonical := keyAlias(strings.ToLower(strings.TrimSpace(name)))
	keys := keyUsages()
	usage, ok := keys[canonical]
	if !ok {
		var long []string
		for key := range keys {
			if len(key) > 1 {
				long = append(long, key)
			}
		}
		slices.Sort(long)
		return Key{}, usagef("unknown key %s: one of %s (letters and digits by name; chords join keys with +)",
			pyRepr(name), strings.Join(long, ", "))
	}
	return Key{Name: canonical, Usage: usage}, nil
}

// Chord reads "ctrl+left": the keys in the order they are pressed; they are released in reverse. A lone '+' is no key.
func Chord(spec string) ([]Key, error) {
	var out []Key
	for part := range strings.SplitSeq(spec, "+") {
		if strings.TrimSpace(part) == "" {
			continue
		}
		key, err := KeyNamed(part)
		if err != nil {
			return nil, err
		}
		out = append(out, key)
	}
	if len(out) == 0 {
		return nil, usagef("empty key %s", pyRepr(spec))
	}
	return out, nil
}

// ChordName is the chord's canonical name.
func ChordName(chord []Key) string {
	names := make([]string, len(chord))
	for i, key := range chord {
		names[i] = key.Name
	}
	return strings.Join(names, "+")
}

// DefaultGapMS is the pause after each key-up.
const DefaultGapMS = 40

// Taps presses and releases each key in turn. The key-up goes right behind its key-down (holdMS 0): UIKit opens the
// press-and-hold accent popover when a letter's repeat timer fires before its key-up is handled.
func Taps(usages []uint32, holdMS, gapMS int64) []Step {
	out := make([]Step, 0, 2*len(usages))
	for _, usage := range usages {
		out = append(out, Step{Kind: KeyDown, Delay: ms(holdMS), Arg: keyboardPage, Reserved: usage},
			Step{Kind: KeyUp, Delay: ms(gapMS), Arg: keyboardPage, Reserved: usage})
	}
	return out
}

// ByPerson marks the keys of steps as a person's: iOS corrects what a person types as on a phone in the hand, and no word that a
// program types.
func ByPerson(steps []Step) []Step {
	out := slices.Clone(steps)
	for i := range out {
		if out[i].Kind == KeyDown || out[i].Kind == KeyUp {
			out[i].Arg |= personKey
		}
	}
	return out
}

// Presses sends one edge for each key: down in the chord's order, or up in reverse.
func Presses(usages []uint32, down bool) []Step {
	kind, order := KeyDown, slices.Clone(usages)
	if !down {
		kind = KeyUp
		slices.Reverse(order)
	}
	out := make([]Step, 0, len(order))
	for _, usage := range order {
		out = append(out, Step{Kind: kind, Arg: keyboardPage, Reserved: usage})
	}
	return out
}

// Edge is one key going down or up at TMS.
type Edge struct {
	TMS   int64
	Usage uint32
	Down  bool
}

// ChordEdges is a chord held holdMS and released in reverse, count times with gapMS between them.
func ChordEdges(usages []uint32, count, holdMS, gapMS int64) []Edge {
	var out []Edge
	for i := range count {
		t := i * (holdMS + gapMS)
		for _, usage := range usages {
			out = append(out, Edge{TMS: t, Usage: usage, Down: true})
		}
		for k := len(usages) - 1; k >= 0; k-- {
			out = append(out, Edge{TMS: t + holdMS, Usage: usages[k]})
		}
	}
	return out
}

// PlanEdges puts the edges on one schedule, so overlapping holds and chords keep their timing in one plan. It returns the
// steps and the time of the last edge. At one instant: first the ups of keys pressed earlier, then downs in the order given
// (a chord's modifier first), then the ups of keys pressed at that same instant, in the order given.
func PlanEdges(edges []Edge) (steps []Step, totalMS int64) {
	type ranked struct {
		Edge
		rank, index int
	}
	all := make([]ranked, len(edges))
	for i, edge := range edges {
		all[i] = ranked{Edge: edge, index: i}
	}
	slices.SortStableFunc(all, func(a, b ranked) int { return cmp.Compare(a.TMS, b.TMS) })
	pending := map[uint32][]int64{} // each key's press times not yet matched by a release, in time order
	for _, edge := range all {
		if edge.Down {
			pending[edge.Usage] = append(pending[edge.Usage], edge.TMS)
		}
	}
	for i := range all {
		edge := &all[i]
		if edge.Down {
			edge.rank = 1
			continue
		}
		var started []int64
		for _, at := range pending[edge.Usage] {
			if at <= edge.TMS {
				started = append(started, at)
			}
		}
		if len(started) == 0 {
			continue
		}
		if started[0] == edge.TMS { // every unmatched press is at this instant
			edge.rank = 2
		}
		if at := slices.Index(pending[edge.Usage], started[0]); at >= 0 {
			pending[edge.Usage] = slices.Delete(pending[edge.Usage], at, at+1)
		}
	}
	slices.SortStableFunc(all, func(a, b ranked) int {
		return cmp.Or(cmp.Compare(a.TMS, b.TMS), cmp.Compare(a.rank, b.rank), cmp.Compare(a.index, b.index))
	})
	steps = make([]Step, 0, len(all))
	for i, edge := range all {
		next := edge.TMS
		if i+1 < len(all) {
			next = all[i+1].TMS
		}
		kind := KeyUp
		if edge.Down {
			kind = KeyDown
		}
		steps = append(steps, Step{Kind: kind, Delay: ms(next - edge.TMS), Arg: keyboardPage, Reserved: edge.Usage})
		totalMS = edge.TMS
	}
	return steps, totalMS
}

// Held is one key's hold in a --timeline.
type Held struct {
	Key    string `json:"key"`
	FromMS int64  `json:"from_ms"`
	ToMS   int64  `json:"to_ms"`
}

var (
	timelineSplit = regexp.MustCompile(`[,\s]+`)
	timelineItem  = regexp.MustCompile(`^([^@]+)@([0-9.]+(?:ms|s)?)-([0-9.]+(?:ms|s)?)$`)
)

// Timeline reads 'up@0-3000,left@1000-1800' (key@start-end; durations take ms or s). parse resolves one duration to app
// milliseconds.
func Timeline(spec string, parse func(value, what string) (int64, error)) ([]Edge, []Held, error) {
	var edges []Edge
	var held []Held
	for _, item := range timelineSplit.Split(spec, -1) {
		if item == "" {
			continue
		}
		parts := timelineItem.FindStringSubmatch(item)
		if parts == nil {
			return nil, nil, usagef("timeline item %s: use KEY@START-END, for example up@0-3000 or ctrl+left@1s-1.8s", pyRepr(item))
		}
		from, err := parse(parts[2], "start")
		if err != nil {
			return nil, nil, err
		}
		to, err := parse(parts[3], "end")
		if err != nil {
			return nil, nil, err
		}
		if to <= from {
			return nil, nil, usagef("timeline item %s ends before it starts", pyRepr(item))
		}
		chord, err := Chord(parts[1])
		if err != nil {
			return nil, nil, err
		}
		for _, key := range chord {
			edges = append(edges, Edge{TMS: from, Usage: key.Usage, Down: true}, Edge{TMS: to, Usage: key.Usage})
		}
		held = append(held, Held{Key: ChordName(chord), FromMS: from, ToMS: to})
		if len(edges) > MaxSteps {
			return nil, nil, usagef("timeline: more than %d key edges; split it", MaxSteps)
		}
	}
	if len(edges) == 0 {
		return nil, nil, usagef("empty timeline")
	}
	return edges, held, nil
}

// Repr quotes text as Python's %r does.
func Repr(text string) string { return pyRepr(text) }

// pyRepr quotes text as Python's %r does.
func pyRepr(text string) string {
	quoted := strconv.Quote(text)
	if strings.ContainsRune(text, '\'') {
		return quoted
	}
	return "'" + strings.ReplaceAll(quoted[1:len(quoted)-1], `\"`, `"`) + "'"
}
