//go:build linux

package run

import (
	"context"
	"slices"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"

	"frostline/codemode/runjson"
)

// d.wait({for}) is `frostline wait --for` (root 12-14): the CLI's host conditions by their names, its wall-second timeout, and a
// for that names no condition is a FrostlineError naming them, never a label wait (test_codemode_wait_for.py, ported).

var waitForConditions = []string{"first-ui", "ready", "device-gone", "cache-ready", "background-idle", "quiet"} //nolint:gochecknoglobals // a constant list

// waitForRecorder is the CLI: answers wait --for as the core does, and records each command line and its wall budget.
type waitForRecorder struct {
	argvs  [][]string
	limits []float64
	mu     sync.Mutex
}

func (r *waitForRecorder) Call(_ context.Context, argv []string, opts CallOptions) jsonValue {
	r.mu.Lock()
	r.argvs = append(r.argvs, slices.Clone(argv))
	r.limits = append(r.limits, opts.MaxSeconds)
	r.mu.Unlock()
	var cond any
	if at := slices.Index(argv, "--for"); at >= 0 && at+1 < len(argv) {
		cond = argv[at+1]
	}
	return runjson.Object{"ok": true, "cmd": argv[3], "for": cond, "waited_s": 1.5, "seen": runjson.Object{"busy": []any{}}}
}

func (r *waitForRecorder) words() [][]string {
	r.mu.Lock()
	defer r.mu.Unlock()
	out := make([][]string, len(r.argvs))
	for i, argv := range r.argvs {
		out[i] = argv[3:]
	}
	return out
}

func waitForRun(t *testing.T, script string, opts *BrokerOptions) (jsonValue, *waitForRecorder) {
	t.Helper()
	cli := &waitForRecorder{}
	run := runGuest(t, script, cli, &guestOptions{opts: opts})
	return run.value(t), cli
}

func TestGuestWaitForQuietIsNotALabelWait(t *testing.T) {
	reply, cli := waitForRun(t, `const r = d.wait({for: "quiet", hold: 2}); return {for: r.for, waited_s: r.waited_s}`, nil)
	if got := cli.words(); len(got) != 1 || !slices.Equal(got[0], []string{"wait", "--for", "quiet", "--hold", "2", "--timeout", "295"}) {
		t.Fatalf("words %q", got)
	}
	if slices.Contains(cli.argvs[0], "--") {
		t.Fatalf("a label after --: %q", cli.argvs[0])
	}
	if !jsonEqual(t, reply, runjson.Object{"for": "quiet", "waited_s": 1.5}) {
		t.Fatalf("reply %v", reply)
	}
	if cli.limits[0] != 300 { // the verb answers its own timeout first
		t.Fatalf("max seconds %v", cli.limits[0])
	}
}

func TestGuestWaitForEveryConditionAndTheTwoThatTakeAWord(t *testing.T) {
	var script strings.Builder
	want := [][]string{}
	for _, c := range waitForConditions {
		script.WriteString(`d.wait({for: "` + c + `", timeout: 7});`)
		want = append(want, []string{"wait", "--for", c, "--timeout", "7"})
	}
	script.WriteString(`d.wait({for: ["run-done", "agent-1"], timeout: 20}); d.wait({for: ["file", "/var/tmp/out/done.json"]}); return 1`)
	want = append(want, []string{"wait", "--for", "run-done", "agent-1", "--timeout", "20"},
		[]string{"wait", "--for", "file", "/var/tmp/out/done.json", "--timeout", "295"})
	_, cli := waitForRun(t, script.String(), nil)
	if got := cli.words(); !slices.EqualFunc(got, want, slices.Equal) {
		t.Fatalf("words %q, want %q", got, want)
	}
}

func TestGuestWaitForNamingNoConditionThrowsAFrostlineErrorNamingThem(t *testing.T) {
	bad := []string{`"Done"`, `"run-done"`, `["run-done"]`, `["file", "--help"]`, `["quiet", "x"]`, "3", `{label: "x"}`}
	script := "const out = []; for (const v of [" + strings.Join(bad, ", ") + "]) { try { d.wait({for: v}); out.push(null) }" +
		" catch (e) { out.push({name: e.name, code: e.code, message: e.message}) } } return out"
	reply, cli := waitForRun(t, script, nil)
	if len(cli.argvs) != 0 { // nothing was asked of the device: never a label wait
		t.Fatalf("calls %q", cli.argvs)
	}
	errs, _ := reply.([]any)
	if len(errs) != len(bad) {
		t.Fatalf("reply %v", reply)
	}
	for _, e := range errs {
		row, _ := e.(runjson.Object)
		if row["name"] != "FrostlineError" || row["code"] != "unsupported" {
			t.Fatalf("error %v", row)
		}
		message, _ := row["message"].(string)
		for _, name := range waitForConditions {
			if !strings.Contains(message, strconv.Quote(name)) {
				t.Fatalf("message %q lacks %q", message, name)
			}
		}
		if !strings.Contains(message, `["run-done", NAME] or ["file", PATH]`) {
			t.Fatalf("message %q", message)
		}
	}
}

func TestGuestWaitForHoldGoesWithQuietAndTakesNoLabel(t *testing.T) {
	reply, cli := waitForRun(t, `const out = []; for (const o of [{for: "ready", hold: 5}, {for: "quiet", label: "Home"}]) {`+
		` try { d.wait(o); out.push(null) } catch (e) { out.push(e.code) } } return out`, nil)
	if !jsonEqual(t, reply, []any{"usage", "usage"}) || len(cli.argvs) != 0 {
		t.Fatalf("reply %v calls %q", reply, cli.argvs)
	}
}

func TestGuestWaitForTheTimeoutFitsTheRun(t *testing.T) {
	reply, cli := waitForRun(t, `d.wait({for: "quiet"}); let code = null; try { d.wait({for: "quiet", timeout: 120}) } catch (e) { code = e.code }`+
		` return [code]`, &BrokerOptions{RunID: "r-wf", Deadline: time.Now().Add(40 * time.Second), Timeout: 60})
	if !jsonEqual(t, reply, []any{"timeout"}) { // past the run's end: refused at once, and the script caught it
		t.Fatalf("reply %v", reply)
	}
	words := cli.words()
	if len(words) != 1 {
		t.Fatalf("words %q", words)
	}
	given, err := strconv.ParseFloat(words[0][len(words[0])-1], 64)
	if err != nil || given < 30 || given > 40-waitForSpareS { // 300 s cut to what the run has left
		t.Fatalf("default timeout %q", words[0])
	}
}

func TestGuestWaitForLongerThanOneCallIsRefusedAtOnce(t *testing.T) {
	reply, cli := waitForRun(t, `try { d.wait({for: "quiet", timeout: 400}) } catch (e) { return [e.name, e.code, e.message] }`, nil)
	if len(cli.argvs) != 0 { // a call cut at its 300 s budget would end the run (lab 7, 12-14)
		t.Fatalf("calls %q", cli.argvs)
	}
	row, _ := reply.([]any)
	if len(row) != 3 || row[0] != "FrostlineError" || row[1] != "timeout" || !strings.Contains(row[2].(string), "at most 295 s") { //nolint:forcetypeassert // checked by the test
		t.Fatalf("reply %v", reply)
	}
}

func TestGuestWaitForPinnedTokenCannotWaitForAnotherRun(t *testing.T) {
	token := runjson.Object{"scopes": []any{"drive"}, "devices": []any{"d1"}, "name": "pin", "hash": strings.Repeat("d", 64)}
	reply, cli := waitForRun(t, `try { d.wait({for: ["run-done", "agent-1"]}) } catch (e) { return [e.name, e.code] }`, &BrokerOptions{Token: token})
	if !jsonEqual(t, reply, []any{"FrostlineError", "scope"}) || len(cli.argvs) != 0 {
		t.Fatalf("reply %v calls %q", reply, cli.argvs)
	}
}

func TestGuestWaitForOnlyAnUnpinnedAdminWaitsForAHostFile(t *testing.T) {
	token := runjson.Object{"scopes": []any{"drive"}, "devices": []any{}, "name": "member", "hash": strings.Repeat("e", 64)}
	reply, cli := waitForRun(t, `try { d.wait({for: ["file", "/var/tmp/out/done.json"]}) } catch (e) { return [e.name, e.code] }`, &BrokerOptions{Token: token})
	if !jsonEqual(t, reply, []any{"FrostlineError", "scope"}) || len(cli.argvs) != 0 {
		t.Fatalf("reply %v calls %q", reply, cli.argvs)
	}
}
