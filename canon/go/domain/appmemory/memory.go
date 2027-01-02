// Package appmemory turns what the app's observer saw in the app's memory (runtime/linux-ui-observer/app_memory.m) into an answer: which
// objects are lost and in which ring, what stays behind after each round, and who holds an object.
package appmemory

import (
	"cmp"
	"encoding/json"
	"errors"
	"fmt"
	"maps"
	"slices"
	"strconv"
	"strings"

	"frostline/domain/cpuprofile"
	"frostline/domain/lazyre"
)

// seen is the observer's answer as it writes it. A type is a number; 0 is memory without one.
type seen struct { //nolint:govet // wire order
	Classes map[string]class `json:"classes"`
	Held    []held           `json:"held"`
	Lost    []lost           `json:"lost"`
	Holds   []hold           `json:"holds"`
	Made    *struct {
		Ways map[string][]string `json:"ways"` // the app's own functions that led there, innermost first
		Lost [][2]int            `json:"lost"` // lost block, way
		Own  [][3]int            `json:"own"`  // type, way, how many
	} `json:"made"`
	Rounds  map[string][]int64 `json:"rounds"`
	Who     map[string][]way   `json:"who"`
	Like    []string           `json:"like"`
	Program string             `json:"program"`
	Blocks  int64              `json:"blocks"`
	Bytes   int64              `json:"bytes"`
	Unread  int64              `json:"unread"`
	StoodMS float64            `json:"stood_ms"`
	Cut     bool               `json:"cut"`
	Weak    bool               `json:"weak"`
}

type class struct {
	name, library string
	properties    []property
	own           bool
}

type property struct {
	name string
	at   int64
}

type held struct{ class, count, bytes int64 }

// lost is a block that nothing leads to; twice: in both looks.
type lost struct {
	library string // of a closure
	bytes   int64
	class   int64
	kind    int // 1 a closure, 2 a side table
	twice   bool
}

// hold says that the lost block from knows the lost block to: at is the place in from, into how far inside to it points.
type hold struct{ from, to, at, into int64 }

type step struct{ class, at, bytes int64 }

// way is one way that leads to an object, from the nearest holder up, and where it begins.
type way struct {
	kind  string // global, stack, thread, register, work, memory
	name  string
	from  string // the library of a global
	steps []step
}

// array reads a JSON array into places.
func array(data []byte, places ...any) error {
	return json.Unmarshal(data, &places) //nolint:wrapcheck // the decoder's own words
}

func (p *property) UnmarshalJSON(b []byte) error {
	err := array(b, &p.name, &p.at)
	p.name = short(p.name)
	return err
}
func (c *class) UnmarshalJSON(b []byte) error {
	err := array(b, &c.name, &c.library, &c.own, &c.properties)
	c.name, c.library, c.properties = short(c.name), short(c.library), c.properties[:min(len(c.properties), propertyMost)]
	return err
}

// What the observer sends at most of the lost blocks and of their pointers (runtime/linux-ui-observer/app_memory.m: LOST, EDGES), and more
// than there is of the rest. The answer comes from the app's process, and an app can write another: it is read in seconds all the same.
const (
	lostMost     = 12000
	holdsMost    = 60000
	classesMost  = 1 << 16
	propertyMost = 2000
	stepsMost    = 64
	nameMost     = 1000
)

// short is a name of the app's in one plain line, cut to what a reader can use of it: one name stands at thousands of blocks.
func short(name string) string {
	if len(name) > nameMost {
		name = strings.ToValidUTF8(name[:nameMost], "") + "…"
	}
	return cpuprofile.Clip(name)
}

func (s *seen) sane() bool {
	if s.Classes == nil || len(s.Classes) > classesMost || len(s.Lost) > lostMost || len(s.Holds) > holdsMost || s.Made != nil && len(s.Made.Lost) > lostMost {
		return false
	}
	n := int64(len(s.Lost))
	return !slices.ContainsFunc(s.Holds, func(h hold) bool { return min(h.from, h.to) < 0 || max(h.from, h.to) >= n })
}
func (h *held) UnmarshalJSON(b []byte) error { return array(b, &h.class, &h.count, &h.bytes) }
func (l *lost) UnmarshalJSON(b []byte) error {
	err := array(b, &l.bytes, &l.class, &l.kind, &l.library, &l.twice)
	l.library = short(l.library)
	return err
}
func (h *hold) UnmarshalJSON(b []byte) error { return array(b, &h.from, &h.to, &h.at, &h.into) }
func (s *step) UnmarshalJSON(b []byte) error { return array(b, &s.class, &s.at, &s.bytes) }
func (w *way) UnmarshalJSON(b []byte) error {
	var begins [4]json.RawMessage
	if err := array(b, &w.steps, &begins); err != nil {
		return err
	}
	err := errors.Join(json.Unmarshal(begins[0], &w.kind), json.Unmarshal(begins[1], &w.name), json.Unmarshal(begins[3], &w.from))
	w.name, w.from = short(w.name), short(w.from)
	return err
}

// Lost is one kind of loss of the app's own.
type Lost struct { //nolint:govet // wire order
	Type  string `json:"type"`
	Count int    `json:"count"`
	Bytes int64  `json:"bytes"`
	// Ring is how the objects hold each other, property by property; empty when nobody holds them.
	Ring []string `json:"ring,omitempty"`
	// With is what hangs on them, and how often.
	With map[string]int `json:"with,omitempty"`
	// Made is the app's function that made them, and who called it.
	Made []string `json:"made,omitempty"`
}

// Stayed is a type of the app's own of which every round leaves more.
type Stayed struct {
	Type   string   `json:"type"`
	Counts []int64  `json:"counts"`
	Made   []string `json:"made,omitempty"`
}

// Kind is how much there is of a type.
type Kind struct {
	Type  string `json:"type"`
	Count int64  `json:"count"`
	Bytes int64  `json:"bytes"`
}

// Holder is a way that leads to objects of the type that was asked for.
type Holder struct { //nolint:govet // wire order
	Type   string   `json:"type"`
	By     []string `json:"held_by"` // from the nearest holder up
	Begins string   `json:"begins"`  // where the way begins: what keeps it all
	Count  int      `json:"count"`
}

// Report is the answer.
type Report struct { //nolint:govet // wire order
	Bytes   int64    `json:"bytes"`
	Blocks  int64    `json:"blocks"`
	StoodMS int64    `json:"stood_still_ms"`
	Lost    []Lost   `json:"lost"`
	Stayed  []Stayed `json:"stayed,omitempty"`
	// Own are the app's own types, Largest all others, the largest first.
	Own     []Kind `json:"own"`
	Largest []Kind `json:"largest"`
	// SystemLost is what iOS itself lost: its faults and ours, not the app's.
	SystemLost Kind     `json:"system_lost"`
	Holders    []Holder `json:"holders,omitempty"`
	Like       []string `json:"like,omitempty"` // types whose name holds what was asked for, when none has it
	Rounds     int      `json:"rounds,omitempty"`
	Notes      []string `json:"notes,omitempty"`
}

// ErrNoLook is an answer that is none of the observer's.
var ErrNoLook = errors.New("the app's answer is no look at its memory")

const (
	attached = 0xfffffff0 // the place of an object that is attached, not a property
	shown    = 40
)

// backwards are pointers of UIKit that lead back to a holder and hold nobody: a view and its layer, a subview and the view around it.
var backwards = []string{"_superview", "_viewDelegate", "_window", "_nextResponder", "_parentViewController", "_parentModalViewController", "_firstResponder", "__navigationController"}

var lazy = lazyre.New(`^\$__lazy_storage_\$_`)

type judge struct {
	*seen
	names     map[int64]string
	out, into [][]hold // among the lost
	group     []int    // the first of the blocks that hang together
}

// Read judges an answer of the observer.
func Read(raw []byte) (*Report, error) {
	j := &judge{seen: &seen{}, names: map[int64]string{}}
	if err := json.Unmarshal(raw, j.seen); err != nil {
		return nil, fmt.Errorf("%w: %w", ErrNoLook, err)
	}
	if !j.sane() {
		return nil, ErrNoLook
	}
	for i, name := range j.Like {
		j.Like[i] = short(name)
	}
	r := &Report{Bytes: j.Bytes, Blocks: j.Blocks, StoodMS: int64(j.StoodMS), Lost: []Lost{}, Own: []Kind{}, Largest: []Kind{}, Like: j.Like}
	j.hangTogether()
	j.losses(r)
	for _, h := range j.Held {
		if h.class == 0 {
			continue
		}
		kind, list := Kind{j.name(h.class), h.count, h.bytes}, &r.Largest
		if j.own(h.class) {
			list = &r.Own
		}
		if len(*list) < shown {
			*list = append(*list, kind)
		}
	}
	j.stayed(r)
	j.holders(r)
	if len(r.Holders) != 0 {
		r.Like = nil
	}
	if j.Cut {
		r.Notes = append(r.Notes, "too much for one look: the numbers are not complete")
	}
	if j.Unread > 0 {
		r.Notes = append(r.Notes, fmt.Sprintf("%d bytes could not be read: something that is called lost may be held from there", j.Unread))
	}
	if !j.Weak {
		r.Notes = append(r.Notes, "weak references could not be told from others: a lost object that somebody looks at weakly may be missing")
	}
	if j.Made != nil && len(j.Made.Ways) == 0 && len(r.Lost) != 0 {
		r.Notes = append(r.Notes, "where something was made is known for what was made after device memory start")
	}
	return r, nil
}

func (j *judge) class(n int64) *class {
	if c, ok := j.Classes[strconv.FormatInt(n, 10)]; ok && n != 0 {
		return &c
	}
	return nil
}

// own says that a type is the app's: its code, or a type of the system's made of one of the app's (a hosting view of its page).
func (j *judge) own(n int64) bool {
	c := j.class(n)
	return c != nil && (c.own || j.Program != "" && strings.Contains(c.name, j.Program+"."))
}

func (j *judge) name(n int64) string {
	if name, known := j.names[n]; known {
		return name
	}
	name := "memory without a type"
	if c := j.class(n); c != nil {
		name = cpuprofile.Types(c.name, j.Program)
	}
	j.names[n] = name // one type's name stands at thousands of blocks
	return name
}

// what names a lost block.
func (j *judge) what(i int64) string {
	l := &j.Lost[i]
	switch {
	case l.class != 0:
		return j.name(l.class)
	case l.kind == 1 && j.ours(i):
		return "a closure"
	case l.kind == 1:
		return "a closure of " + l.library
	}
	return "memory without a type"
}

func (j *judge) ours(i int64) bool {
	l := &j.Lost[i]
	return j.own(l.class) || l.kind == 1 && l.library != "" && (l.library == j.Program || strings.HasPrefix(l.library, j.Program+"."))
}

// place names the property at a place of an object, "" without one.
func (j *judge) place(class, at int64) string {
	if at == attached {
		return "an associated object"
	}
	c := j.class(class)
	if c == nil {
		return ""
	}
	best := property{at: -1}
	for _, p := range c.properties {
		if p.at <= at && p.at > best.at {
			best = p
		}
	}
	if best.name == "isa" {
		return ""
	}
	return lazy.ReplaceAllString(best.name, "")
}

func (j *judge) layers(i int64) bool { return strings.HasPrefix(j.what(i), "CA") }

// hangTogether sorts the lost blocks into groups, and keeps which of their pointers hold: what a layer knows of its view does not.
func (j *judge) hangTogether() {
	j.out, j.into, j.group = make([][]hold, len(j.Lost)), make([][]hold, len(j.Lost)), make([]int, len(j.Lost))
	for i := range j.group {
		j.group[i] = i
	}
	layers := map[int64]bool{} // what a layer keeps for itself has no type of its own
	for range 2 {
		for _, h := range j.Holds {
			if (layers[h.from] || j.Lost[h.from].class != 0 && j.layers(h.from)) && j.Lost[h.to].class == 0 {
				layers[h.to] = true
			}
		}
	}
	for _, h := range j.Holds {
		if !j.Lost[h.from].twice || !j.Lost[h.to].twice {
			continue
		}
		j.group[j.top(int(h.from))] = j.top(int(h.to))
		typed := j.Lost[h.to].class != 0
		switch {
		case layers[h.from] && typed && !j.layers(h.to),
			j.Lost[h.from].class != 0 && j.layers(h.from) && h.at < attached,
			j.Lost[h.from].class != 0 && slices.Contains(backwards, j.place(j.Lost[h.from].class, h.at)):
			continue
		}
		j.out[h.from], j.into[h.to] = append(j.out[h.from], h), append(j.into[h.to], h)
	}
}

func (j *judge) top(i int) int {
	for j.group[i] != i {
		j.group[i] = j.group[j.group[i]]
		i = j.group[i]
	}
	return i
}

// losses tells the groups that have something of the app's in them, equal ones together.
func (j *judge) losses(r *Report) {
	groups := map[int][]int64{}
	for i := range j.Lost {
		if j.Lost[i].twice {
			groups[j.top(i)] = append(groups[j.top(i)], int64(i))
		}
	}
	by := map[string]*Lost{}
	r.SystemLost.Type = "iOS"
	for _, top := range slices.Sorted(maps.Keys(groups)) {
		members := groups[top]
		var bytes int64
		for _, i := range members {
			bytes += j.Lost[i].bytes
		}
		var mine []int64
		for _, i := range members {
			if j.ours(i) {
				mine = append(mine, i)
			}
		}
		if len(mine) == 0 {
			r.SystemLost.Count += int64(len(members))
			r.SystemLost.Bytes += bytes
			continue
		}
		one := j.loss(mine)
		one.Bytes = bytes
		key := one.Type + "\n" + strings.Join(one.Ring, "\n")
		if same := by[key]; same != nil {
			same.Count += one.Count
			same.Bytes += bytes
			for name, n := range one.With {
				same.With[name] += n
			}
			if len(same.Made) == 0 {
				same.Made = one.Made
			}
			continue
		}
		by[key] = one
	}
	for _, key := range slices.Sorted(maps.Keys(by)) {
		if one := by[key]; one != nil {
			r.Lost = append(r.Lost, *one)
		}
	}
	slices.SortStableFunc(r.Lost, func(a, b Lost) int { return cmp.Compare(b.Bytes, a.Bytes) })
	r.Lost = r.Lost[:min(len(r.Lost), shown)]
}

// loss judges one group by the app's own in it: the cause is one of them that nobody holds, or the shortest ring.
func (j *judge) loss(mine []int64) *Lost {
	slices.SortStableFunc(mine, func(a, b int64) int { return cmp.Compare(j.rank(a), j.rank(b)) })
	kinds := map[string]int{}
	for _, i := range mine {
		kinds[j.what(i)]++
	}
	out := &Lost{With: map[string]int{}}
	heads := mine
	if free := slices.IndexFunc(mine, func(i int64) bool { return len(j.into[i]) == 0 }); free >= 0 {
		out.Type = j.what(mine[free])
	} else {
		var ring []hold
		for _, i := range mine[:min(len(mine), 50)] {
			if found := j.ring(i); found != nil && (ring == nil || len(found) < len(ring)) {
				ring = found
			}
		}
		out.Type = j.what(mine[0])
		if ring != nil {
			first := 0 // the ring is told from one of the app's own types, always the same
			for k := range ring {
				if a, b := j.turn(ring[k].from), j.turn(ring[first].from); a < b {
					first = k
				}
			}
			ring = append(slices.Clone(ring[first:]), ring[:first]...)
			out.Type = j.what(ring[0].from)
			for _, h := range ring {
				name := j.what(h.from)
				if p := j.place(j.Lost[h.from].class, h.at); p != "" {
					name += "." + p
				}
				out.Ring = append(out.Ring, name)
			}
		}
	}
	out.Count = kinds[out.Type]
	delete(kinds, out.Type)
	out.With = kinds
	out.Made = j.madeOf(func(i int64) bool { return slices.Contains(heads, i) && j.what(i) == out.Type })
	return out
}

func (j *judge) rank(i int64) int {
	if j.Lost[i].class != 0 {
		return 0
	}
	return 1
}

// turn orders a ring's members: the app's types, then closures, then the system's.
func (j *judge) turn(i int64) string {
	switch {
	case j.ours(i) && j.Lost[i].class != 0:
		return "0" + j.what(i)
	case j.ours(i):
		return "1"
	}
	return "2" + j.what(i)
}

// ring is the shortest way from a lost block back to itself, over pointers to the beginning of a block: one into its middle holds nobody.
func (j *judge) ring(start int64) []hold {
	came, todo := map[int64]hold{}, []int64{start}
	for len(todo) > 0 {
		i := todo[0]
		todo = todo[1:]
		for _, h := range j.out[i] {
			if h.into != 0 {
				continue
			}
			if h.to == start {
				out := []hold{h}
				for at := i; at != start; {
					step, known := came[at]
					if !known {
						return nil
					}
					out = append(out, step)
					at = step.from
				}
				slices.Reverse(out)
				return out
			}
			if _, known := came[h.to]; !known {
				came[h.to] = h
				todo = append(todo, h.to)
			}
		}
	}
	return nil
}

// madeOf is the way of calls that made most of the lost blocks that are meant.
func (j *judge) madeOf(meant func(int64) bool) []string {
	if j.Made == nil {
		return nil
	}
	ways := map[int]int{}
	for _, l := range j.Made.Lost {
		if l[0] >= 0 && l[0] < len(j.Lost) && meant(int64(l[0])) {
			ways[l[1]]++
		}
	}
	return j.calls(ways)
}

func (j *judge) calls(ways map[int]int) []string {
	best := 0
	for _, w := range slices.Sorted(maps.Keys(ways)) {
		if best == 0 || ways[w] > ways[best] {
			best = w
		}
	}
	var out, all []string
	for _, f := range j.Made.Ways[strconv.Itoa(best)] {
		name := cpuprofile.Short(f, j.Program)
		if slices.Contains(all, name) || strings.HasPrefix(name, "glue ") {
			continue
		}
		all = append(all, name)
		if !strings.Contains(name, "__allocating_init") && !strings.Contains(name, "__deallocating_deinit") { // a type's own init says little
			out = append(out, name)
		}
	}
	if len(out) == 0 {
		out = all
	}
	if len(out) > 4 {
		out = out[:4]
	}
	return out
}

// stayed are the app's types of which each round left more than the one before.
func (j *judge) stayed(r *Report) {
	ways := map[int64]map[int]int{} // of a type's objects: how many each way made
	if j.Made != nil {
		for _, m := range j.Made.Own {
			of := ways[int64(m[0])]
			if of == nil {
				of = map[int]int{}
				ways[int64(m[0])] = of
			}
			of[m[1]] += m[2]
		}
	}
	for _, key := range slices.Sorted(maps.Keys(j.Rounds)) {
		counts := j.Rounds[key]
		r.Rounds = max(r.Rounds, len(counts)-1)
		if len(counts) < 3 || !slices.IsSorted(counts) || counts[len(counts)-1]-counts[0] < int64(len(counts)-1) {
			continue
		}
		n, _ := strconv.ParseInt(key, 10, 64)
		one := Stayed{Type: j.name(n), Counts: counts}
		if j.Made != nil {
			one.Made = j.calls(ways[n])
		}
		r.Stayed = append(r.Stayed, one)
	}
	slices.SortStableFunc(r.Stayed, func(a, b Stayed) int {
		return cmp.Or(cmp.Compare(b.Counts[len(b.Counts)-1]-b.Counts[0], a.Counts[len(a.Counts)-1]-a.Counts[0]), strings.Compare(a.Type, b.Type))
	})
	r.Stayed = r.Stayed[:min(len(r.Stayed), shown)]
}

// holders are the ways to the objects that were asked for; those over the same types and properties are one.
func (j *judge) holders(r *Report) {
	by := map[string]*Holder{}
	for _, key := range slices.Sorted(maps.Keys(j.Who)) {
		n, _ := strconv.ParseInt(key, 10, 64)
		for _, w := range j.Who[key] {
			one := &Holder{Type: j.name(n), By: []string{}, Begins: begins(&w), Count: 1}
			for _, s := range w.steps[:min(len(w.steps), stepsMost)] {
				name := j.name(s.class)
				if p := j.place(s.class, s.at); p != "" {
					name += "." + p
				}
				if last := len(one.By) - 1; last < 0 || one.By[last] != name {
					one.By = append(one.By, name)
				}
			}
			id := one.Type + "\n" + strings.Join(one.By, "\n") + "\n" + one.Begins
			if same := by[id]; same != nil {
				same.Count++
				continue
			}
			by[id] = one
		}
	}
	for _, id := range slices.Sorted(maps.Keys(by)) {
		if one := by[id]; one != nil {
			r.Holders = append(r.Holders, *one)
		}
	}
	slices.SortStableFunc(r.Holders, func(a, b Holder) int { return cmp.Compare(b.Count, a.Count) })
	r.Holders = r.Holders[:min(len(r.Holders), 12)]
}

func begins(w *way) string {
	switch w.kind {
	case "global":
		if w.name != "" {
			return "the global " + w.name + " in " + w.from
		}
		return "a global of " + w.from
	case "stack":
		if w.name == "main" {
			return "a variable on the stack of the main thread"
		}
		return "a variable on the stack of a thread"
	case "thread":
		return "what a thread keeps for itself"
	case "register":
		return "a variable in use right now"
	case "work":
		return "work that waits: a dispatch queue, a timer or a task"
	}
	return "memory outside the allocator (SwiftUI, JavaScript, a thread)"
}
