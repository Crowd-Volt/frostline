package hostfacts

import (
	"context"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"testing/synctest"
	"time"

	"frostline/ports"
)

// Every order of freezing and thawing one unit, up to a length: `device pause` and `device resume` by a person, a fork that holds the unit
// for its copy, and the warm pool's freeze of a free standby and the claim that takes it. Each systemctl call may answer, or run out of
// time and take effect later, before systemd's next call at the latest (it keeps their order). The code is the real Pauser, fork hold and
// StandbyFreezer on a real folder; the model is systemd and a kernel that confirms at once. Each of the steps runs whole: the code holds
// the unit's lock (lockUnit) from its read of the unit to its last call. A fork's end takes no lock: it is stepped while a resume waits
// for it, not between a pause's read and its freeze. A thaw a fork tries again in the background is not in the model
// (TestAThawRetryLeavesAPauseAndWaitsForTheUnitLock).

type freezeModel struct {
	pauser  *Pauser
	freezer *StandbyFreezer
	hold    *held // the fork's, while its copy runs
	dir     string
	state   string
	late    []string // the calls that ran out of time and have not taken effect
	answers []bool   // for the calls of this step: true answers, false runs out of time; past the end: answers
	calls   int
	torn    bool // a late thaw landed under the copy that runs
	slow    bool // systemd cannot say how the unit is
	free    bool // the standby is unclaimed
	claims  bool // a claim is written while the standby's freeze runs
}

const freezeModelUnit = "ios-linux-app-h85-I-model"

func newFreezeModel(t *testing.T) *freezeModel {
	t.Helper()
	m := &freezeModel{state: systemdRunning, free: true}
	m.pauser, m.dir = pauserFor(t, &fakeSystemd{}, freezeModelUnit)
	silenceKernel(t, m.dir, "populated 1\nfrozen 0\nfrozen 1\n") // the kernel confirms either at once
	m.pauser.proc = t.TempDir()
	m.pauser.Fork.State = t.TempDir()
	m.pauser.Fork.freezerState = func(string) string {
		if m.slow {
			return systemdUnknown
		}
		return m.state
	}
	m.pauser.systemctl = func(_ context.Context, verb, _ string) error {
		m.calls++
		if m.calls <= len(m.answers) && !m.answers[m.calls-1] {
			m.late = append(m.late, verb)
			return &ports.ErrPause{Why: "ran out of time", Acted: true}
		}
		m.land()
		m.apply(verb)
		return nil
	}
	m.freezer = NewStandbyFreezer(m.pauser, func(context.Context, string, string) bool {
		free := m.free
		if m.claims {
			m.free = false
		}
		return free
	})
	return m
}

func (m *freezeModel) apply(verb string) {
	value := "0"
	m.state = systemdRunning
	if verb == "freeze" {
		value, m.state = "1", systemdFrozen
	}
	if err := os.WriteFile(filepath.Join(m.dir, "cgroup.freeze"), []byte(value), 0o600); err != nil {
		panic(err)
	}
}

func (m *freezeModel) land() {
	for _, verb := range m.late {
		m.torn = m.torn || m.hold != nil && verb == "thaw"
		m.apply(verb)
	}
	m.late = nil
}

func (m *freezeModel) reset(t *testing.T) {
	t.Helper()
	m.release(t)
	m.late, m.torn, m.free, m.claims = nil, false, true, false
	m.apply("thaw")
}

// fork begins a hold, or ends the one there is. A fork of a stopped unit is refused.
func (m *freezeModel) fork(t *testing.T) {
	t.Helper()
	if m.hold != nil {
		m.release(t)
		return
	}
	defer lockUnit(m.dir)()
	stopped := freezeValue(t, m.dir) != "0" || m.state != systemdRunning
	hold, err := m.pauser.Fork.freeze(t.Context(), m.dir, time.Hour)
	if (err != nil) != stopped {
		t.Fatalf("a fork of a unit that is stopped (%v): %v", stopped, err)
	}
	m.hold = hold
}

func (m *freezeModel) release(t *testing.T) {
	t.Helper()
	hold := m.hold
	if hold == nil {
		return
	}
	m.hold, m.torn = nil, false
	if _, _, err := hold.Release(); err != nil {
		t.Fatal(err)
	}
}

// resume is the person's; during a copy it must wait, with the unit untouched, and the copy then ends.
func (m *freezeModel) resume(t *testing.T) error {
	t.Helper()
	before, done := freezeValue(t, m.dir), make(chan error, 1)
	go func() {
		_, err := m.pauser.Resume(t.Context(), "d1")
		done <- err
	}()
	if m.hold != nil {
		synctest.Wait() // the resume waits, or has answered
		if now := freezeValue(t, m.dir); len(done) > 0 || m.calls > 0 || now != before {
			return fmt.Errorf("%w: it answered (%v) or sent its thaw (%d calls); cgroup.freeze %s, then %s", errUnderCopy, len(done) > 0, m.calls, before, now)
		}
		m.release(t)
	}
	return <-done
}

var errUnderCopy = errors.New("a resume did not wait for the copy")

// each runs do once for every way its systemctl calls can answer, at most three of them running out of time.
func (m *freezeModel) each(do func()) {
	for _, answers := range [][]bool{nil, {false}, {true, false}, {false, false}, {true, true, false}} {
		m.answers, m.calls = answers, 0
		do()
	}
	m.answers = nil
}

// freezeState is all that what comes next depends on: the unit, systemd, and what the calls so far promised.
type freezeState struct {
	frozen, systemd, late string
	want                  string // cgroup.freeze as the last call that answered promised it
	held, torn            bool
	unsure                bool // the last call ran out of time, which promises nothing
	known                 bool // a known gap can break the promise
}

// promised runs one order and checks what its calls promised: a call that answered, holds until the next one that did something; one that
// ran out of time promises nothing; one that was refused with nothing done changes no promise. It answers the state the order came to, and
// whether the promise was kept once everything late had landed.
func (m *freezeModel) promised(t *testing.T, order []string) (came freezeState, kept bool) {
	t.Helper()
	m.reset(t)
	s := freezeState{want: "0"}
	for _, step := range order {
		verb, cut := strings.CutSuffix(step, " cut")
		verb, m.slow = strings.CutSuffix(verb, " slow")
		m.answers, m.calls = nil, 0
		if cut {
			m.answers = []bool{false}
		}
		pending, held, promise := len(m.late) > 0, m.hold != nil, "0"
		var err error
		switch verb {
		case "pause":
			promise = "1"
			_, err = m.pauser.Pause(t.Context(), "d1")
		case "resume":
			err = m.resume(t)
		case "fork":
			m.fork(t)
		default:
			m.land()
		}
		m.slow = false
		if m.hold != nil && !m.torn && freezeValue(t, m.dir) != "1" {
			t.Fatalf("the device runs while its data is copied\n  order: %s", strings.Join(order, " → "))
		}
		if verb != "pause" && verb != "resume" {
			continue
		}
		var refused *ports.ErrPause
		switch {
		case err == nil:
			s.want, s.unsure, s.known = promise, false, pending && m.calls == 0 || m.torn
		case errors.As(err, &refused) && !refused.Acted && verb == "pause" && held:
		case errors.Is(err, errUnderCopy), !cut && !pending:
			t.Fatalf("%s: %v\n  order: %s", verb, err, strings.Join(order, " → "))
		default:
			s.want, s.unsure, s.known = "", true, false
		}
	}
	s.frozen, s.systemd, s.late = freezeValue(t, m.dir), m.state, strings.Join(m.late, " ")
	s.held, s.torn = m.hold != nil, m.torn
	m.release(t)
	m.land() // whatever is still to come has come
	got := freezeValue(t, m.dir)
	if s.unsure || got == s.want {
		return s, true
	}
	if s.want == "0" || !s.known {
		t.Fatalf("the last call that answered promised cgroup.freeze %s, and it is %s\n  order: %s", s.want, got, strings.Join(order, " → "))
	}
	return s, false
}

func TestEveryOrderOfPauseResumeAndFork(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		m := newFreezeModel(t)
		steps := []string{"pause", "resume", "resume slow", "pause cut", "resume cut", "fork", "late calls land"}
		seen, orders, running, torn := map[freezeState]bool{}, [][]string{nil}, 0, 0
		checked := 0
		for len(orders) > 0 { // the shortest order to each state first; what follows a state is stepped once
			order := orders[0]
			orders = orders[1:]
			state, kept := m.promised(t, order)
			checked++
			if seen[state] || strings.Count(state.late, " ") > 1 { // at most two calls still to land
				continue
			}
			seen[state] = true
			if !kept {
				running++
			}
			if state.torn {
				torn++
			}
			for _, step := range steps {
				orders = append(orders, append(slices.Clone(order), step))
			}
		}
		m.release(t)
		// KNOWN GAPS, both of a resume's thaw that ran out of time and lands later. A pause that finds the unit frozen sends no freeze, so the
		// thaw undoes it: the device runs, and nothing is stranded. A fork begun meanwhile cannot see it coming (systemd says "running"), and
		// the device runs under the copy. When one is closed, it must go from this test.
		if running == 0 || torn == 0 {
			t.Fatalf("a known gap is closed (%d, %d), so drop it from this test", running, torn)
		}
		t.Logf("%d orders to %d states; the known gaps: %d leave a paused device running, %d let a device run during a copy", checked, len(seen), running, torn)
	})
}

func TestEveryOrderOfAStandbysFreezeAndItsClaim(t *testing.T) {
	m := newFreezeModel(t)
	orders := 0
	for _, during := range []bool{false, true} { // the claim's record is written while the freeze runs, or after it
		for _, landsFirst := range []bool{false, true} {
			m.each(func() {
				frozeWith := slices.Clone(m.answers)
				m.each(func() {
					claimWith := slices.Clone(m.answers)
					m.reset(t)
					m.claims, m.answers, m.calls = during, frozeWith, 0
					w := &standbyWatch{unit: freezeModelUnit, cancel: func() {}, done: make(chan struct{})}
					close(w.done) // the claim's Release waits for the freeze to end
					w.tried.Store(true)
					m.freezer.watches["k"] = w
					m.freezer.freeze(t.Context(), "k", freezeModelUnit, m.dir, freezeModelUnit+".service")
					if landsFirst {
						m.land()
					}
					m.free, m.answers, m.calls = false, claimWith, 0
					err := m.freezer.Release(t.Context(), "k", freezeModelUnit)
					m.land()
					orders++
					if got := freezeValue(t, m.dir); err == nil && got != "0" {
						t.Fatalf("a claimed standby is left stopped: %s", fmt.Sprint("claim during the freeze ", during, ", late calls land first ", landsFirst,
							", the freeze's calls ", frozeWith, ", the claim's ", claimWith))
					}
				})
				m.answers = frozeWith
			})
		}
	}
	t.Logf("%d orders", orders)
}
