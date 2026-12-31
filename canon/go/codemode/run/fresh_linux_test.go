//go:build linux

package run

import (
	"context"
	"io"
	"slices"
	"strings"
	"testing"
	"time"

	"frostline/codemode/runjson"
)

// saidBy runs the steps on a broker of the check (or, "", a free script) and answers, call for call, verb, device and whether the call
// said that a test begins.
func saidBy(t *testing.T, check string, steps ...string) []string {
	t.Helper()
	var calls []string
	answer := `{"ok": true, "cmd": "relaunch"}`
	front := func(_ context.Context, argv, environ []string, _ []byte, stdout io.Writer) int {
		device, verb := "", ""
		for i := 0; i < len(argv); i++ {
			switch {
			case argv[i] == "--device":
				i++
				device = argv[i]
			case verb == "" && slices.Contains([]string{"up", "relaunch", "tap", "down"}, argv[i]):
				verb = argv[i]
			}
		}
		calls = append(calls, strings.TrimSpace(verb+" "+device+" "+strings.Join(slices.DeleteFunc(slices.Clone(environ), func(entry string) bool { return !strings.HasPrefix(entry, "FROSTLINE_KEPT_SCENE=") }), " ")))
		_, _ = io.WriteString(stdout, answer+"\n")
		return 0
	}
	exec := &Exec{Front: front, Base: []string{"USER=alice"}}
	exec.Start(time.Now().Add(time.Minute), "r-fresh")
	b, err := NewBroker(&BrokerOptions{Caller: exec, RunID: "r-fresh", Device: "mine", Check: check,
		Project: func(_ context.Context, device, _ string, _, says []string) runjson.Object {
			calls = append(calls, strings.TrimSpace("project "+device+" "+strings.Join(says, " ")))
			return runjson.Object{"ok": true}
		}})
	if err != nil {
		t.Fatal(err)
	}
	for _, step := range steps {
		if reply, isReply := strings.CutPrefix(step, "answer "); isReply {
			answer = reply
			continue
		}
		b.runCLIOrProject(t, step)
	}
	return calls
}

// runCLIOrProject makes one step as the guest would: VERB, VERB@DEVICE, or project.
func (b *Broker) runCLIOrProject(t *testing.T, step string) {
	t.Helper()
	if step == "project" {
		handled(t, b, `{"op": "device", "args": {"path": "up", "options": {"project": "."}}}`)
		return
	}
	verb, device, _ := strings.Cut(step, "@")
	b.runCLI(t.Context(), &call{device: device}, []string{verb}, CallOptions{})
}

// A saved check is a test: however often it is run, the first start that it makes itself gives the app nothing back of its scene. What it
// starts later is as on a simulator, and a free script's starts always are.
func TestASavedChecksFirstStartOfAnAppBeginsFresh(t *testing.T) {
	const fresh = " FROSTLINE_KEPT_SCENE=0"
	for name, c := range map[string]struct {
		check       string
		steps, want []string
	}{
		"a free script":           {"", []string{"relaunch", "up"}, []string{"relaunch mine", "up mine"}},
		"a check":                 {"sign-in.ts", []string{"tap", "relaunch", "tap", "relaunch", "up"}, []string{"tap mine", "relaunch mine" + fresh, "tap mine", "relaunch mine", "up mine"}},
		"each device":             {"two.ts", []string{"relaunch", "relaunch@b", "relaunch@b"}, []string{"relaunch mine" + fresh, "relaunch b" + fresh, "relaunch b"}},
		"an app that runs":        {"join.ts", []string{`answer {"ok": true, "already": true}`, "up", "relaunch"}, []string{"up mine" + fresh, "relaunch mine" + fresh}},
		"a start that failed":     {"late.ts", []string{`answer {"ok": false, "error": "busy"}`, "up", `answer {"ok": true}`, "up", "relaunch"}, []string{"up mine" + fresh, "up mine" + fresh, "relaunch mine"}},
		"a project":               {"rn.ts", []string{"project", "relaunch"}, []string{"project mine" + fresh, "relaunch mine"}},
		"a free script's project": {"", []string{"project"}, []string{"project mine"}},
	} {
		if got := saidBy(t, c.check, c.steps...); !slices.Equal(got, c.want) {
			t.Errorf("%s: %q, want %q", name, got, c.want)
		}
	}
}

// What a call says itself wins over the caller's environment, once.
func TestWhatACallSaysReplacesTheCallersWord(t *testing.T) {
	exec := &Exec{Base: []string{noKeptScene[:len(noKeptScene)-1] + "1", "USER=alice"}}
	if got := exec.Environ("", noKeptScene); !slices.Equal(got, []string{"USER=alice", noKeptScene}) {
		t.Errorf("%q", got)
	}
}

// A check and its children in fl.each are one test: whoever starts the app first on a device begins there, and nobody after it.
func TestACheckAndItsChildrenBeginOnceOnADevice(t *testing.T) {
	reply := runjson.Object{"ok": true, "failed": []any{}, "call_ms": 1, "calls": 2, "begun": []any{"b"}, "devices": []any{
		runjson.Object{"device": "d1", "ok": true, "value": 1, "calls": 1}, runjson.Object{"device": "b", "ok": true, "value": 1, "calls": 1}}}
	out, b, front := eachScript(t, `d.relaunch();
return JSON.stringify(fl.each([d, "b"], () => 1));`, reply, &BrokerOptions{Check: "two.ts"})
	request := front.request(t)
	groupsWant(t, []any{request["check"], request["begun"]}, []any{"two.ts", []any{"d1"}})
	if strings.Contains(out, "begun") {
		t.Errorf("the script reads it: %s", out)
	}
	for device, first := range map[string]bool{"d1": false, "b": false, "c": true} {
		if said := b.begins("relaunch", device); (len(said) != 0) != first {
			t.Errorf("%s: %q", device, said)
		}
	}
}

// The child of fl.each says in its reply that it began, for the run that called it; a run of its own says nothing of it.
func TestAChildSaysThatItBegan(t *testing.T) {
	for _, child := range []bool{true, false} {
		caller := &fakeCaller{reply: func([]string) jsonValue { return map[string]any{"ok": true} }}
		b, err := NewBroker(&BrokerOptions{Caller: caller, RunID: "r-child", Device: "ada", Check: "two.ts", Each: child})
		if err != nil {
			t.Fatal(err)
		}
		said := func() bool {
			got := finish(t.Context(), &Env{}, b, &finished{started: time.Now(), req: &Request{Device: "ada", Each: child}, runID: "r-child", outCap: 4096, maxCalls: 10})
			return runjson.Truthy(got["check_begun"])
		}
		if said() {
			t.Error("before a start")
		}
		b.runCLI(t.Context(), &call{}, []string{"relaunch"}, CallOptions{})
		if said() != child {
			t.Errorf("after a start, child %v: %v", child, said())
		}
	}
}
