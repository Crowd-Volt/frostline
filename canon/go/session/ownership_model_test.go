package session

import (
	"errors"
	"fmt"
	"maps"
	"os"
	"slices"
	"strings"
	"testing"
	"time"
)

// Every order of what can happen to one device's ownership: two agent sessions launch it, a person's `up` takes the name, runs end, a
// person writes its data, a session ends, and the core ends mid-launch while the launch it started goes on. The Store is the real one
// on real record files; the model holds only what the Store asks the world (Current, Newest) and which launch made which run. A state is
// the record files, the core's memory and the world, so two orders that reach the same state are followed once.

const modelDevice = "d"

// modelLaunch is one launch of the device: by an agent session, under the claim's token.
type modelLaunch struct {
	by    ID
	token string
	run   string // the run it recorded, "" before
	dead  bool   // the core that made it ended: nothing calls Launched for it
}

// ownWorld is one state. It is copied before each step; the Store's files and memory are put back from it.
type ownWorld struct { //nolint:govet // read order
	files    map[ID]string
	marks    map[string]launchMark
	launches []modelLaunch
	trace    []string
	run      string // the device's newest run, "" for none yet
	runBy    ID     // whose launch made it, "" a person's
	runToken string
	made     int // runs made so far
	before   int // runs made before this core started
	live     bool
	crashed  bool
	owed     bool // the settle pass of this core left the device to a later pass
	unread   bool // endedUnsettled
	unmarked bool // devicesUnsettled does not hold the device
}

type ownModel struct {
	t     *testing.T
	store *Store
	world *ownWorld
}

func (m *ownModel) core() *Store { return m.store }

func (m *ownModel) newest(string) (NewestRun, bool) {
	w := m.world
	return NewestRun{ID: w.run, Launch: w.runToken, Before: w.made <= w.before}, w.run != ""
}

// put makes w the Store's state.
func (m *ownModel) put(w *ownWorld) {
	m.world = w
	for _, id := range []ID{"sa", "sb"} {
		if text, ok := w.files[id]; !ok {
			_ = os.Remove(m.store.path(id))
		} else if err := os.WriteFile(m.store.path(id), []byte(text), 0o600); err != nil {
			m.t.Fatal(err)
		}
	}
	m.store.launching.on = maps.Clone(w.marks)
	endedUnsettled.Store(w.unread)
	settledOn(modelDevice, w.unmarked)
}

// take reads the Store's state back into w.
func (m *ownModel) take(w *ownWorld) {
	w.files = map[ID]string{}
	for _, id := range []ID{"sa", "sb"} {
		if raw, err := os.ReadFile(m.store.path(id)); err == nil {
			w.files[id] = string(raw)
		}
	}
	w.marks, w.unread = maps.Clone(m.store.launching.on), endedUnsettled.Load()
	devicesUnsettled.mu.Lock()
	w.unmarked = !devicesUnsettled.on[modelDevice]
	devicesUnsettled.mu.Unlock()
}

func (w *ownWorld) key() string {
	marks := slices.Sorted(func(yield func(string) bool) {
		for k, v := range w.marks {
			if !yield(k + "=" + v.run) {
				return
			}
		}
	})
	text := fmt.Sprint(w.files, marks, w.launches, w.run, w.runBy, w.runToken, w.made, w.before, w.live, w.crashed, w.owed, w.unread, w.unmarked)
	for i, l := range w.launches { // the tokens are random: a launch is known by its place
		text = strings.ReplaceAll(text, l.token, fmt.Sprintf("T%d", i))
	}
	return text
}

func (m *ownModel) fail(format string, args ...any) {
	m.t.Helper()
	m.t.Fatalf("%s\n  order: %s", fmt.Sprintf(format, args...), strings.Join(m.world.trace, " → "))
}

func (w *ownWorld) underWay() bool {
	return slices.ContainsFunc(w.launches, func(l modelLaunch) bool { return !l.dead })
}

type ownStep struct {
	do   func(w *ownWorld)
	name string
}

// record is a launch's run becoming the device's: the record's own rule refuses it over a live run (lifecycle.Replace).
func (w *ownWorld) record(by ID, token string) string {
	w.made++
	w.run, w.runBy, w.runToken, w.live = fmt.Sprintf("r%d", w.made), by, token, true
	return w.run
}

func (m *ownModel) steps(w *ownWorld, launches int) []ownStep {
	var out []ownStep
	add := func(name string, do func(w *ownWorld)) { out = append(out, ownStep{name: name, do: do}) }
	settle := func(w *ownWorld, i int, run string) {
		l := w.launches[i]
		w.launches = slices.Delete(w.launches, i, i+1)
		if err := m.core().Launched(l.by, modelDevice, run); err != nil {
			m.fail("%s's launch could not be settled: %v", l.by, err)
		}
	}
	for _, id := range []ID{"sa", "sb"} {
		if _, there := w.files[id]; !there {
			continue
		}
		if len(w.launches) < 2 && w.made+len(w.launches) < launches && !w.live {
			add(string(id)+" claims", func(w *ownWorld) {
				s := &Started{Name: modelDevice, Ends: EndsSession}
				err := m.core().ClaimStarted(id, s)
				if err != nil && !errors.Is(err, ErrOwned) && !errors.Is(err, ErrLaunching) && !errors.Is(err, ErrUnreadable) {
					m.fail("%s's claim: %v", id, err)
				}
				if err == nil {
					w.launches = append(w.launches, modelLaunch{by: id, token: s.Launch})
				}
			})
		}
		if !slices.ContainsFunc(w.launches, func(l modelLaunch) bool { return l.by == id && !l.dead }) {
			add(string(id)+" ends", func(w *ownWorld) { // the keeper: `down --session RUN` for the run each claim names (Teardown.DownStarted)
				record := m.core().Read(id)
				for i := range record.Devices {
					if d := &record.Devices[i]; d.Run != "" && d.Run == w.run && w.live {
						if w.runBy != id {
							m.fail("%s's end stops run %s, which %q started", id, w.run, w.runBy)
						}
						w.live = false
					}
				}
				m.core().End(id)
			})
		}
	}
	for i, l := range w.launches {
		switch {
		case l.run == "" && !w.live && (!l.dead || w.made == w.before):
			// Assumed, not checked: an ended core's launch records its run, if ever, before another run of the name does. One that did so
			// after another's run had come and gone would be no session's: the settle pass drops its claim at that other run.
			add(fmt.Sprintf("%s's launch records its run (core ended: %v)", l.by, l.dead), func(w *ownWorld) {
				run := w.record(l.by, l.token)
				if l.dead {
					w.launches = slices.Delete(w.launches, i, i+1)
				} else {
					w.launches[i].run = run
				}
			})
			fallthrough
		case l.run == "":
			add(string(l.by)+"'s launch makes no run", func(w *ownWorld) {
				if l.dead {
					w.launches = slices.Delete(w.launches, i, i+1)
				} else {
					settle(w, i, "")
				}
			})
		case !l.dead:
			add(string(l.by)+"'s launch is settled", func(w *ownWorld) { settle(w, i, l.run) })
		}
	}
	if !w.live && !w.underWay() && w.made < launches { // the device's own queue keeps a person's up out of a launch under way
		add("a person's up", func(w *ownWorld) { w.record("", "") })
	}
	if w.live {
		add("the run ends", func(w *ownWorld) { w.live = false })
	}
	if !w.live && !w.underWay() && w.run != "" {
		add("a person writes the data", func(w *ownWorld) {
			if err := m.core().Release(modelDevice); err != nil {
				m.fail("release: %v", err)
			}
		})
	}
	if !w.crashed {
		add("the core ends and another starts", func(w *ownWorld) {
			w.crashed, w.before = true, w.made
			w.launches = slices.DeleteFunc(slices.Clone(w.launches), func(l modelLaunch) bool { return l.run != "" })
			for i := range w.launches {
				w.launches[i].dead = true
			}
			m.store.launching.on = map[string]launchMark{}
			_, _, waiting, err := m.core().SettleUnbound("", false, m.newest)
			if err != nil {
				m.fail("the start's settle pass: %v", err)
			}
			w.owed = len(waiting) > 0
		})
	}
	if w.owed {
		add("the device's settle pass", func(w *ownWorld) {
			final := !slices.ContainsFunc(w.launches, func(l modelLaunch) bool { return l.dead }) // the caller's bound: nothing more can come
			_, _, waiting, err := m.core().SettleUnbound(modelDevice, final, m.newest)
			if err != nil {
				m.fail("a settle pass: %v", err)
			}
			if w.owed = len(waiting) > 0 && !final; final && len(waiting) > 0 {
				m.fail("the last settle pass left %v waiting", waiting)
			}
		})
	}
	return out
}

// check is what must hold in every state.
func (m *ownModel) check(w *ownWorld) {
	owners := m.core().Owners(modelDevice)
	unreadable := slices.ContainsFunc(owners, IsUnreadable)
	if len(owners) > 1 {
		m.fail("the device has %d owners: %v", len(owners), owners)
	}
	if unreadable && !w.owed {
		m.fail("who owns the device is not known, and no settle pass is to come")
	}
	if !w.live || unreadable {
		return
	}
	_, runsOwner := w.files[w.runBy]
	switch {
	case w.runBy != "" && runsOwner && !slices.Equal(owners, []ID{w.runBy}): // stranded: nothing would stop it, and anyone may take it
		m.fail("%s started live run %s, and the owners are %v", w.runBy, w.run, owners)
	case w.runBy != "" && runsOwner:
	case len(owners) > 0 && !slices.ContainsFunc(w.launches, func(l modelLaunch) bool { return l.by == owners[0] && !l.dead }):
		// stolen: a person's run would be an agent's to use and to stop. A session whose own launch is under way holds the name until
		// that launch answers (Store.holds), which it does with no run while another runs
		m.fail("live run %s is of %q, and the owners are %v", w.run, w.runBy, owners)
	}
}

func TestEveryOrderOfADevicesOwnership(t *testing.T) {
	store := testStore(t)
	now := time.Unix(1_800_000_000, 0)
	store.now = func() time.Time { return now }
	t.Cleanup(func() { endedUnsettled.Store(false); settledOn(modelDevice, true) })
	for _, id := range []ID{"sa", "sb"} {
		if _, err := store.Start(id, StartOptions{Kind: KindMCP, Keep: id == "sa"}); err != nil {
			t.Fatal(err)
		}
	}
	m := &ownModel{t: t}
	m.store = store.WithCurrent(func(string) (string, bool) { return m.world.run, m.world.live })
	first := &ownWorld{unmarked: true}
	m.world = first
	m.take(first)
	seen, steps := map[string]bool{first.key(): true}, 0
	for queue := []*ownWorld{first}; len(queue) > 0; queue = queue[1:] {
		w := queue[0]
		for _, s := range m.steps(w, 3) {
			next := *w
			next.launches, next.trace = slices.Clone(w.launches), append(slices.Clone(w.trace), s.name)
			m.put(&next)
			s.do(&next)
			m.take(&next)
			m.check(&next)
			steps++
			if k := next.key(); !seen[k] {
				seen[k] = true
				queue = append(queue, &next)
			}
		}
	}
	t.Logf("%d states, %d steps", len(seen), steps)
	if len(seen) < 100 {
		t.Fatalf("%d states: the model stopped early", len(seen))
	}
}
