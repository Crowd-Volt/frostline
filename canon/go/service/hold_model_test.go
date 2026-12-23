package service

import (
	"fmt"
	"maps"
	"slices"
	"strings"
	"testing"
	"time"
)

// Every order of who drives one device: two people take it (the canvas's take, which replaces, and the panel's, which does not), renew,
// send lines and give it back, a shell gives it back for anyone, holds lapse, and an agent's ask waits for a note. The book is the real
// Holds; the model says who holds the device by the rules in its comments and compares after every step.

type holdWorld struct { //nolint:govet // read order
	book    *Holds
	flights []holdFlight // the lines being sent, by whom
	trace   []string
	holder  string // who holds it by the rules, "" for nobody
	left    int    // steps of time until the hold lapses
	now     int
	asked   bool // an ask is open
	notes   int  // the notes the ask got
}

type holdFlight struct {
	end   func()
	owner string
}

const holdFor = 2 // steps of time a hold lasts

func holdClock(step int) time.Time {
	return time.Unix(1_800_000_000, 0).Add(time.Duration(step) * time.Minute)
}

func (w *holdWorld) key() string {
	var by []string
	for _, f := range w.flights {
		by = append(by, f.owner)
	}
	lapsed, kept := w.book.held["d"] // a hold that lapsed stays in the book until something reads it
	return fmt.Sprint(w.holder, w.left, by, w.asked, w.notes, kept, lapsed.owner)
}

// again is w reached by the same steps in a book of its own (a book holds channels and closures, which cannot be copied).
func again(t *testing.T, trace []string) *holdWorld {
	t.Helper()
	w := &holdWorld{}
	w.book = &Holds{Now: func() time.Time { return holdClock(w.now) }}
	for _, name := range trace {
		w.step(t, name)
	}
	return w
}

func (w *holdWorld) names() []string {
	names := []string{"time passes", "shell gives back", "someone looks"}
	for _, who := range []string{"ann", "bob"} {
		names = append(names, who+" takes", who+" takes if free", who+" renews", who+" gives back")
		if len(w.flights) < 2 {
			names = append(names, who+" sends")
		}
	}
	for i := range w.flights {
		names = append(names, fmt.Sprintf("line %d lands", i))
	}
	if !w.asked && w.notes == 0 {
		names = append(names, "agent asks")
	}
	return append(names, "note")
}

func (w *holdWorld) step(t *testing.T, name string) {
	t.Helper()
	w.trace = append(w.trace, name)
	fail := func(format string, args ...any) {
		t.Helper()
		t.Fatalf("%s\n  order: %s", fmt.Sprintf(format, args...), strings.Join(w.trace, " → "))
	}
	who, what, _ := strings.Cut(name, " ")
	const lasts = holdFor * time.Minute
	switch what {
	case "passes":
		w.now++
		if w.left--; w.left <= 0 {
			w.holder, w.left = "", 0
		}
	case "takes":
		w.book.Hold("d", who, lasts)
		w.holder, w.left = who, holdFor
	case "takes if free":
		_, other := w.book.HoldIfFree("d", who, lasts)
		if want := w.holder != "" && w.holder != who; other != want {
			fail("a panel's take: another holds it %v, want %v", other, want)
		}
		if !other {
			w.holder, w.left = who, holdFor
		}
	case "renews":
		_, ok := w.book.Renew("d", who, lasts)
		if ok != (w.holder == who) {
			fail("%s's renewal: %v, and %q holds it", who, ok, w.holder)
		}
		if ok {
			w.left = holdFor
		}
	case "gives back":
		owner := map[string]string{"ann": "ann", "bob": "bob"}[who] // a shell names nobody
		got := w.book.Release("d", owner)
		other := owner != "" && w.holder != "" && w.holder != owner
		if got.Other != other || got.WasHeld != (w.holder != "" && !other) {
			fail("%s's give-back: %+v, and %q held it", who, got, w.holder)
		}
		if !other {
			w.holder, w.left = "", 0
		}
	case "sends":
		end, ok := w.book.Drive("d", who)
		if ok != (w.holder == who) {
			fail("%s's line goes to the device: %v, and %q holds it", who, ok, w.holder)
		}
		if ok {
			w.flights = append(w.flights, holdFlight{owner: who, end: end})
		}
	case "looks":
		if _, held := w.book.Held("d"); held != (w.holder != "") {
			fail("held %v, and %q holds it", held, w.holder)
		}
	case "asks":
		w.book.AskFor(t.Context(), "d", "s1", "help", 0)
		w.asked = true
	case "":
		answered, other := w.book.Answer("d", "s1", Note{Text: "done"})
		if other != (w.holder != "") || answered != (w.asked && w.holder == "") {
			fail("a note: answered %v, taken meanwhile %v; %q holds it, an ask is open %v", answered, other, w.holder, w.asked)
		}
		if answered {
			w.asked, w.notes = false, w.notes+1
		}
	default: // "N lands"
		var i int
		if _, err := fmt.Sscanf(what, "%d lands", &i); err != nil {
			fail("no such step %q", name)
		}
		w.flights[i].end()
		w.flights[i].end() // a second end of one line takes nobody else's off
		w.flights = slices.Delete(w.flights, i, i+1)
	}
	flying := map[string]int{}
	for _, f := range w.flights {
		flying[f.owner]++
	}
	if cur, kept := w.book.held["d"]; (kept && w.book.now().Before(cur.until)) != (w.holder != "") { // read, not asked: Held drops a lapsed hold
		fail("the book has %+v, and %q holds it", cur, w.holder)
	}
	if !maps.Equal(flying, w.book.flying["d"]) {
		fail("lines in flight %v, want %v", w.book.flying["d"], flying)
	}
	if open := w.book.Needs("d", "s1") != nil; open != w.asked || w.book.Needs("d", "s2") != nil {
		fail("an ask is open: %v, want %v", open, w.asked)
	}
}

func TestEveryOrderOfWhoDrivesADevice(t *testing.T) {
	t.Parallel()
	first := again(t, nil)
	seen, steps := map[string]bool{first.key(): true}, 0
	for queue := []*holdWorld{first}; len(queue) > 0; queue = queue[1:] {
		for _, name := range queue[0].names() {
			next := again(t, append(slices.Clone(queue[0].trace), name))
			if steps++; !seen[next.key()] {
				seen[next.key()] = true
				queue = append(queue, next)
			}
		}
	}
	t.Logf("%d states, %d steps", len(seen), steps)
	if len(seen) < 50 {
		t.Fatalf("%d states: the model stopped early", len(seen))
	}
}
