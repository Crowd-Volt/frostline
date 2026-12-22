package hostfacts

import (
	"context"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"

	"frostline/ports"
)

// Every order of freezing and thawing one unit, up to a length: `device pause` and `device resume` by a person, and the warm pool's freeze
// of a free standby and the claim that takes it. Each systemctl call may answer, or run out of time and take effect later, before
// systemd's next call at the latest (it keeps their order). The code is the real Pauser and StandbyFreezer on a real folder; the model is
// systemd. Each of the steps runs whole: the code holds the unit's lock (lockUnit) from its read of the unit to its last call.

type freezeModel struct {
	pauser  *Pauser
	freezer *StandbyFreezer
	dir     string
	state   string
	late    []string // the calls that ran out of time and have not taken effect
	answers []bool   // for the calls of this step: true answers, false runs out of time; past the end: answers
	calls   int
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
	m.pauser.Fork.freezerState = func(string) string { return m.state }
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
		m.apply(verb)
	}
	m.late = nil
}

func (m *freezeModel) reset() {
	m.late, m.free, m.claims = nil, true, false
	m.apply("thaw")
}

// each runs do once for every way its systemctl calls can answer, at most three of them running out of time.
func (m *freezeModel) each(do func()) {
	for _, answers := range [][]bool{nil, {false}, {true, false}, {false, false}, {true, true, false}} {
		m.answers, m.calls = answers, 0
		do()
	}
	m.answers = nil
}

func TestEveryOrderOfPauseAndResume(t *testing.T) {
	m := newFreezeModel(t)
	steps := []string{"pause", "resume", "pause cut", "resume cut", "late calls land"}
	orders, stopped, running := 0, 0, 0
	var walk func(order []string)
	walk = func(order []string) {
		if len(order) > 0 {
			m.reset()
			want, unsure, known := "0", false, false // what the last call that answered promised; a call that failed promises nothing
			for _, step := range order {
				m.answers, m.calls = nil, 0
				verb, cut := strings.CutSuffix(step, " cut")
				if cut {
					m.answers = []bool{false}
				}
				pending := len(m.late) > 0
				var err error
				switch verb {
				case "pause":
					if _, err = m.pauser.Pause(t.Context(), "d1"); err == nil {
						want, known = "1", pending && m.calls == 0
					}
				case "resume":
					if _, err = m.pauser.Resume(t.Context(), "d1"); err == nil {
						want, known = "0", pending && m.calls == 0
					}
				default:
					m.land()
					continue
				}
				if unsure = err != nil; unsure && !cut && !pending {
					t.Fatalf("%s failed though systemd answered: %v\n  order: %s", verb, err, strings.Join(order, " → "))
				}
			}
			m.land() // whatever is still to come has come
			orders++
			if got := freezeValue(t, m.dir); !unsure && got != want {
				if !known {
					t.Fatalf("the last call that answered promised cgroup.freeze %s, and it is %s\n  order: %s", want, got, strings.Join(order, " → "))
				}
				if want == "0" {
					stopped++
				} else {
					running++
				}
			}
		}
		if len(order) < 5 {
			for _, step := range steps {
				walk(append(slices.Clone(order), step))
			}
		}
	}
	walk(nil)
	// KNOWN GAP, not fixed here: a resume that finds systemd's record "running" sends no thaw, so a pause's freeze that ran out of time and
	// lands after it leaves the device stopped behind an answer that said it runs (and a pause that finds the unit frozen sends no
	// freeze, so a late thaw undoes it). StandbyFreezer.thaw sends its thaw whenever a freeze was tried, for this reason (SEC-3471-delta D2).
	// When Pause and Resume do too, both counts are 0 and this must go.
	if stopped == 0 || running == 0 {
		t.Fatalf("the known gap has closed (%d orders leave a resumed device stopped, %d a paused one running): drop it from this test", stopped, running)
	}
	t.Logf("%d orders; the known gap: %d leave a resumed device stopped, %d a paused one running", orders, stopped, running)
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
					m.reset()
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
