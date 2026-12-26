package rn

import (
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
	"time"
)

// plainShell is the box as a person's shell sees it, or a script on a server.
func plainShell(t *testing.T) *fakeBox {
	t.Helper()
	box := newFakeBox(t, false)
	box.env.AgentShell = false
	return box
}

// A script made for 0.2.0 counts on 60 s for its label, whatever the screen does meanwhile (READ in v0.2.0, `wait LABEL --timeout 60`): it
// cannot read why a wait ended early and go on. Only an app that has ended ends the wait before.
func TestOutsideAnAgentsShellAWaitGoesToItsEnd(t *testing.T) {
	quick(t)
	limit := labelWait
	labelWait = 2 * time.Second
	t.Cleanup(func() { labelWait = limit })
	const noNear = `{"ok":false,"error":"timeout"}`
	for _, tc := range []struct {
		files map[string]string
		name  string
		error string // what the answer says when the label never comes
	}{
		{name: "a screen that stands still", files: map[string]string{"wait-miss": noNear}, error: "not-ready"},
		{name: "a near label on it", files: map[string]string{"wait-miss": ""}, error: "not-ready"},
		{name: "an error page", files: map[string]string{"wait-miss": noNear, "look": redPage, "logs": redLog}, error: "js-error"},
		{name: "an alert that answers at once", files: map[string]string{"wait-miss": `{"ok":false,"error":"expectation","stopped_early":true}`}, error: "not-ready"},
	} {
		for _, comes := range []bool{true, false} {
			t.Run(tc.name+map[bool]string{true: ", the label comes", false: ", it never comes"}[comes], func(t *testing.T) {
				box := plainShell(t)
				for name, content := range tc.files {
					box.put(t, name, content)
				}
				if comes {
					time.AfterFunc(1200*time.Millisecond, func() { _ = os.Remove(filepath.Join(box.dir, "wait-miss")) })
				}
				o := &Options{WaitFor: "Sign in", Port: 8081}
				if !box.env.patientUp(o) {
					t.Fatal("the errors of the screen would be looked at before the wait")
				}
				began := time.Now()
				seen := box.env.awaitLabel(t.Context(), &labelAsk{label: "Sign in"})
				took, answer := time.Since(began), box.env.labelTrouble(o, seen)
				if seen.found != comes || comes && (took < 1200*time.Millisecond || answer != nil) || !comes && (took < labelWait || text(answer, "error") != tc.error) {
					t.Errorf("after %s: %+v, %v", took, seen, answer)
				}
				if strings.Contains(text(answer, "message"), "The wait ended") || readAll(filepath.Join(box.dir, "still.log")) != "" {
					t.Errorf("the screen was asked whether it stands still: %v", answer)
				}
				if first, _, _ := strings.Cut(readAll(filepath.Join(box.dir, "wait.log")), "\n"); first != "Sign in --timeout 2 --json" {
					t.Errorf("one question for the whole time: %q", first)
				}
			})
		}
	}
}

// With --timeout, which 0.2.0 did not have, the early end holds for everybody.
func TestATimeEndsAWaitEarlyInEveryShell(t *testing.T) {
	quick(t)
	box := plainShell(t)
	box.put(t, "wait-miss", "")
	if box.env.patientUp(&Options{WaitFor: "Sign in", LabelWait: time.Minute}) || box.env.patientUp(&Options{}) {
		t.Error("patient with a time, or without a label")
	}
	if seen := box.env.awaitLabel(t.Context(), &labelAsk{label: "Sign in", given: time.Minute}); !seen.early || seen.waited > 10*time.Second {
		t.Errorf("%+v", seen)
	}
}

// The process that waits is not the one that was typed: whose shell it was goes with it. The screen stands still for 5 s with a near label on
// it, and then the label comes: an agent has read its answer before, a script finds the label. So on a session that runs already.
func TestRnUpWaitsAsItsShellDoes(t *testing.T) {
	for _, agent := range []bool{true, false} {
		box := newFakeBox(t, false)
		box.env.AgentShell = agent
		port := strconv.Itoa(box.metroTCP)
		for _, round := range []string{"the first start", "the session runs"} {
			box.put(t, "wait-miss", "")
			later := time.AfterFunc(5*time.Second, func() { _ = os.Remove(filepath.Join(box.dir, "wait-miss")) })
			began := time.Now()
			result, code := box.run(t, "up", "MyApp", "--port", port, "--wait-for", "Welcome")
			later.Stop()
			if ok(result) == agent || (code == 0) == agent || agent == (time.Since(began) >= 5*time.Second) {
				t.Errorf("%s, agent %v: after %s %v (%d)", round, agent, time.Since(began), result, code)
			}
		}
		box.run(t, "down")
	}
}

// The red page is up when the phone is, somebody mends the file, and the label comes: 0.2.0 found it, on a session that runs already too.
func TestAPatientRnUpLooksPastTheRedPage(t *testing.T) {
	box := newFakeBox(t, true)
	box.env.AgentShell = false
	box.put(t, "look", redPage)
	box.put(t, "logs", redLog)
	for _, round := range []string{"the first start", "the session runs"} {
		box.put(t, "wait-miss", `{"ok":false,"error":"timeout"}`)
		later := time.AfterFunc(3*time.Second, func() { _ = os.Remove(filepath.Join(box.dir, "wait-miss")) })
		if result, code := box.run(t, "up", "MyApp", "--port", strconv.Itoa(box.metroTCP), "--wait-for", "Continue"); code != 0 || !ok(result) {
			t.Errorf("%s: %v (%d)", round, result, code)
		}
		later.Stop()
	}
	box.run(t, "down")
}

// 0.2.0's `rn reload --expect` waited 120 s for the bundle, 15 s when the label was there before, and for the label what was left (READ).
func TestOutsideAnAgentsShellAReloadWaitsAsBefore(t *testing.T) {
	quick(t)
	there := reloadOnScreenWait
	reloadOnScreenWait = 1200 * time.Millisecond
	t.Cleanup(func() { reloadOnScreenWait = there })
	const miss = `{"ok":false,"error":"timeout"}`
	after := func(began time.Time, d time.Duration, before, then string) string {
		if time.Since(began) < d {
			return before
		}
		return then
	}
	for _, tc := range []struct {
		bundle      func(began time.Time) string
		label       func(*testing.T, *fakeBox)
		name        string
		error       string
		agent       string // what the answer is in an agent's shell
		least, most time.Duration
	}{
		{name: "the bundle comes late", bundle: func(b time.Time) string { return after(b, 2*time.Second, "", "loaded") }, agent: "no-bundle", least: 2 * time.Second, most: 4 * time.Second,
			label: func(t *testing.T, box *fakeBox) {
				t.Helper()
				box.put(t, "wait-miss", miss)
				time.AfterFunc(2*time.Second, func() { _ = os.Remove(filepath.Join(box.dir, "wait-miss")) })
			}},
		{name: "the label comes late", bundle: func(time.Time) string { return "loaded" }, agent: "not-ready", least: 2 * time.Second, most: 4 * time.Second,
			label: func(t *testing.T, box *fakeBox) {
				t.Helper()
				box.put(t, "wait-miss", miss)
				time.AfterFunc(2*time.Second, func() { _ = os.Remove(filepath.Join(box.dir, "wait-miss")) })
			}},
		{name: "no bundle, the label was there", bundle: func(time.Time) string { return "" }, label: func(*testing.T, *fakeBox) {}, error: notReloaded, agent: notReloaded,
			least: 1200 * time.Millisecond, most: 4 * time.Second},
		{name: "no bundle at all", bundle: func(time.Time) string { return "" }, error: "no-bundle", agent: "no-bundle", least: 5 * time.Second, most: 8 * time.Second,
			label: func(t *testing.T, box *fakeBox) { t.Helper(); box.put(t, "wait-miss", miss) }},
	} {
		for _, agent := range []bool{false, true} {
			t.Run(tc.name+map[bool]string{true: ", an agent", false: ""}[agent], func(t *testing.T) {
				box := newFakeBox(t, false)
				box.env.AgentShell = agent
				tc.label(t, box)
				began := time.Now()
				keeper := &fakeKeeper{box: box, app: "MyApp", bundle: func(*fakeKeeper) string { return tc.bundle(began) }}
				result, err := box.env.reloadWithProof(t.Context(), keeper.serve(t), "Continue", 0, 5*time.Second)
				took, want := time.Since(began), map[bool]string{false: tc.error, true: tc.agent}[agent]
				if err != nil || text(result, "error") != want || ok(result) != (want == "") {
					t.Fatalf("after %s: %v, %v; want %q", took, result, err, want)
				}
				if !agent && (took < tc.least || took > tc.most) || agent && took > 1900*time.Millisecond {
					t.Errorf("after %s: %v", took, result)
				}
				if early := strings.Contains(text(result, "message"), " The wait ended after "); early != (agent && want == "not-ready") ||
					early && text(result, "next") != "frostline --device d1 wait --timeout 60 Continue" {
					t.Errorf("%v", result)
				}
			})
		}
	}
}

// A reload whose app ends says that, before its bundle and after it, and not that a label is missing on its screen.
func TestAReloadSaysThatTheAppEnded(t *testing.T) {
	quick(t)
	wait := reloadLook
	reloadLook = 100 * time.Millisecond
	t.Cleanup(func() { reloadLook = wait })
	for _, agent := range []bool{true, false} {
		for state, waited := range map[string]string{"loaded": `"Continue"`, "": "its new JavaScript"} {
			box := newFakeBox(t, false)
			box.env.AgentShell = agent
			box.endsAfter(t, 0)
			box.put(t, "wait-takes", "1s")
			keeper := &fakeKeeper{box: box, app: "MyApp", bundle: func(*fakeKeeper) string { return state }}
			began := time.Now()
			result, err := box.env.reloadWithProof(t.Context(), keeper.serve(t), "Continue", 0, 20*time.Second)
			if err != nil || ok(result) || text(result, "error") != "gone" || text(result, "next") != "frostline autopsy" || time.Since(began) > 10*time.Second ||
				!strings.HasPrefix(text(result, "message"), "The app ended while "+waited+" was waited for") {
				t.Errorf("agent %v, bundle %q: after %s: %v, %v", agent, state, time.Since(began), result, err)
			}
		}
	}
}

// All of a wait together asks the phone at most ten times a second, also when each answer comes at once.
func TestAWaitAsksThePhoneTenTimesASecond(t *testing.T) {
	quick(t)
	stillAgain, askEvery = time.Millisecond, 100*time.Millisecond
	box := newFakeBox(t, false)
	box.put(t, "moving", "")
	box.put(t, "wait-miss", `{"ok":false,"error":"expectation","stopped_early":true}`)
	const given = 3 * time.Second
	seen := box.env.awaitLabel(t.Context(), &labelAsk{label: "Sign in", given: given})
	asked := readAll(filepath.Join(box.dir, "asked.log"))
	if n := strings.Count(asked, "\n"); n < 10 || float64(n) > 10*seen.waited.Seconds()+1 {
		t.Errorf("asked %d times in %s", n, seen.waited)
	}
	if !strings.HasPrefix(asked, "wait\n") {
		t.Error("the first question is for the label")
	}
}

// "Welcome to Fern" is the splash of the app, "Fern" the label that comes after it: the first command waits for the label that was asked for. A
// near label that is another spelling of it comes first.
func TestTheFirstCommandWaitsForTheLabelAskedFor(t *testing.T) {
	for _, tc := range []struct {
		label, near string
		first       bool // the label asked for stands first
	}{
		{"Fern", "Welcome to Fern", true},
		{"fern", "Welcome to Fern", true},
		{"to  Fern", "Welcome to\u00a0Fern", true},
		{"Sign in", "Sign In", false},
		{"Welcome to Expo", "Welcome to\u00a0Expo", false},
		{"Sing in", "Sign in", false},
		{"Fern app", "Fern", false},
	} {
		for _, given := range []time.Duration{0, 90 * time.Second} {
			missed := &labelAnswer{early: true, standing: true, waited: 2 * time.Second, box: map[string]any{"near_matches": []any{tc.near}}}
			answer := missed.notReady(&Options{App: "MyApp", WaitFor: tc.label, LabelWait: given, Port: 8081})
			(&Env{}).settle(answer, nil)
			said := nextIn(answer)
			if len(said.Or) != 1 {
				t.Fatalf("%q beside %q: %+v", tc.label, tc.near, said)
			}
			on, there := said.Next, said.Or[0]
			if !tc.first {
				on, there = there, on
			}
			if !strings.HasPrefix(on, "frostline wait --timeout ") || !strings.HasPrefix(there, "frostline rn up MyApp ") || !strings.Contains(there, "--wait-for ") {
				t.Errorf("%q beside %q: %+v", tc.label, tc.near, said)
			}
		}
	}
}
