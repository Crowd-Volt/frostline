//go:build linux

package run

import (
	"bufio"
	"context"
	"encoding/json"
	"io"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"

	"frostline/codemode/runjson"
	"frostline/codemode/typecheck"
)

// test_run_broker.py, case for case: run policy, the broker's allowlist and journal, and a run's worker admission.

func TestBkCodeModeIsOnByDefault(t *testing.T) {
	ok, why := Policy(filepath.Join(t.TempDir(), "no-such-policy"))
	if !ok || !strings.Contains(why, "enabled by default") || !strings.Contains(why, "contained worker") {
		t.Fatalf("no policy file: %v %q", ok, why)
	}
}

// A file only root may hold decides: the checks of owner, mode and kind run against real root files of this host, the words
// against policyValue (a test cannot make a root-owned file).
func TestBkPolicyFileValidatesOwnerModeAndContent(t *testing.T) {
	own := filepath.Join(t.TempDir(), "run-policy")
	if err := os.WriteFile(own, []byte("on goru\n"), 0o644); err != nil { //nolint:gosec // the policy file's own mode
		t.Fatal(err)
	}
	if os.Geteuid() != 0 {
		if ok, why := Policy(own); ok || !strings.Contains(why, "root-owned") {
			t.Fatalf("an account's own policy file: %v %q", ok, why)
		}
	}
	for _, tc := range []struct {
		text string
		why  string
		ok   bool
	}{
		{"on goru\n", "enabled by /p", true},
		{"  ON GORU ", "enabled by /p", true},
		{"off\n", "disabled by /p", false},
		{"0", "disabled by /p", false},
		{"maybe\n", `unrecognized value "maybe" in /p (expected on goru or off)`, false},
		{"on", `unrecognized value "on" in /p`, false},
		{"on goru extra", `unrecognized value "on goru extra" in /p`, false},
	} {
		if ok, why := policyValue("/p", []byte(tc.text)); ok != tc.ok || !strings.HasPrefix(why, tc.why) {
			t.Errorf("policyValue(%q) = %v %q, want %v %q", tc.text, ok, why, tc.ok, tc.why)
		}
	}
	// a symlink, even root's in a root directory, fails closed
	if info, err := os.Lstat("/etc/mtab"); err == nil && info.Mode()&os.ModeSymlink != 0 && rootOwned(info) {
		if ok, why := Policy("/etc/mtab"); ok || !strings.Contains(why, "symlink") {
			t.Fatalf("a symlinked policy: %v %q", ok, why)
		}
	}
	// root's file with an off word, in a root directory, turns it off
	for _, off := range []string{"/proc/sys/vm/panic_on_oom", "/proc/sys/vm/oom_kill_allocating_task", "/proc/sys/kernel/panic_on_oops"} {
		info, err := os.Lstat(off)
		parent, perr := os.Lstat(filepath.Dir(off))
		if err != nil || perr != nil || !rootOwned(info) || !rootOwned(parent) { // seen from a user namespace: nobody's
			continue
		}
		raw, err := os.ReadFile(off) // #nosec G304 -- a fixed kernel file
		if err == nil && strings.TrimSpace(string(raw)) == "0" {
			if ok, why := Policy(off); ok || why != "disabled by "+off {
				t.Fatalf("root's off file: %v %q", ok, why)
			}
			break
		}
	}
}

// bkUnusedExec is the inner calls of a run that must make none.
func bkUnusedExec(t *testing.T) *Exec {
	t.Helper()
	return &Exec{Front: func(_ context.Context, argv, _ []string, _ []byte, _ io.Writer) int {
		t.Errorf("a refused run made an inner call: %q", argv)
		return 1
	}}
}

func TestBkPreflightErrorsShareTheResultBudget(t *testing.T) {
	dir := t.TempDir()
	for range 8 { // the refusal names the policy's folder: a long one
		dir = filepath.Join(dir, strings.Repeat("Ω", 100))
	}
	if err := os.MkdirAll(dir, 0o700); err != nil {
		t.Fatal(err)
	}
	policy := filepath.Join(dir, "run")
	if err := os.WriteFile(policy, []byte("on goru\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	if _, why := Policy(policy); len(why) < 1000 {
		t.Fatalf("the refusal is short: %q", why)
	}
	env := &Env{Policy: policy, Exec: bkUnusedExec(t), State: t.TempDir()}
	result := Run(context.Background(), env, &Request{Script: "console.log(1)", Lang: "js", Timeout: 30, OutTokens: 256})
	if result["error"] != "disabled" || result["truncated"] != true || runjson.Size(result) > 256 {
		t.Fatalf("result %s (%d bytes)", runjson.Encode(result), runjson.Size(result))
	}
}

func TestBkMinimumBudgetCoversTheFullFailureRecord(t *testing.T) {
	trace := make([]any, 2000)
	for i := range trace {
		trace[i] = runjson.Object{"verb": "rows", "ms": json.Number("98")}
	}
	result := CapResult(runjson.Object{"ok": false, "cmd": "run", "run_id": "r-0123456789ab", "stdout": strings.Repeat("Ω", 200),
		"calls": 2000, "trace": trace, "truncated": false, "wall_ms": json.Number("123456.7"), "error": strings.Repeat("E", 40),
		"message": strings.Repeat("Ω", 2500), "line": 10}, 256)
	kept, _ := result["trace"].([]any)
	omitted, _ := result["trace_omitted"].(int)
	if result["ok"] != false || result["truncated"] != true || result["error"] != strings.Repeat("E", 40) || omitted+len(kept) != 2000 ||
		runjson.Size(result) > 256 {
		t.Fatalf("result %s (%d bytes)", runjson.Encode(result), runjson.Size(result))
	}
}

func bkJournalRows(t *testing.T, path string) []runjson.Object {
	t.Helper()
	file, err := os.Open(path) // #nosec G304 -- the test's own journal
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = file.Close() }()
	var rows []runjson.Object
	lines := bufio.NewScanner(file)
	for lines.Scan() {
		row, ok := runjson.DecodeObject(lines.Bytes())
		if !ok {
			t.Fatalf("journal line %q", lines.Text())
		}
		rows = append(rows, row)
	}
	return rows
}

func TestBkBrokerRefusesDisallowedOpsAndPathsAndLogsJournal(t *testing.T) {
	state := t.TempDir()
	journal := filepath.Join(state, "journal.jsonl")
	t.Setenv("FROSTLINE_JOURNAL", journal)
	caller := &fakeCaller{reply: func(argv []string) jsonValue {
		if slices.Contains(argv, "look") {
			return runjson.Object{"ok": true, "rows": []any{runjson.Object{"ref": "@e1~s1", "role": "button", "label": "Past",
				"c": []any{json.Number("201.0"), json.Number("822.0")}}}}
		}
		return runjson.Object{"ok": true, "settled": true, "settle_ms": json.Number("120")}
	}}
	open := func() *Broker {
		b, err := NewBroker(&BrokerOptions{Caller: caller, RunID: "r-test1", Device: "d1", MaxCalls: 10, Journal: true, State: state})
		if err != nil {
			t.Fatal(err)
		}
		return b
	}
	for _, bad := range []string{
		`{"op": "exec", "args": {"argv": ["id"]}}`,
		`{"op": "add", "args": {"source": "/etc/passwd"}}`,
		`{"op": "flow", "args": {"file": "/tmp/x.yaml"}}`,
		`{"op": "recipe", "args": {"name": "../secret"}}`,
		`{"op": "recipe", "args": {"name": "/etc/passwd"}}`,
		`{"op": "svc", "args": {"action": "up", "name": "two words"}}`,
		`{"op": "take", "args": {"action": "stop", "dir": "/tmp/not-mine"}}`,
	} {
		b := open()
		if r := handled(t, b, bad); r["ok"] != false || r["error"] != "usage" {
			t.Errorf("%s: %s", bad, runjson.Encode(r))
		}
		if r := handled(t, b, `{"op": "rows"}`); r["error"] != "run-stopped" {
			t.Errorf("after %s: %s", bad, runjson.Encode(r))
		}
	}
	if made := caller.made(); len(made) != 0 {
		t.Fatalf("a hostile call reached the CLI: %q", made)
	}
	b := open()
	if r := handled(t, b, `{"op": "look", "args": {}}`); r["ok"] != true {
		t.Fatalf("look: %s", runjson.Encode(r))
	}
	if made := caller.made(); len(made) != 1 || !slices.Equal(made[0], []string{"--json", "--device", "d1", "look", "--broker-frame"}) {
		t.Fatalf("calls %q", made)
	}
	rows := bkJournalRows(t, journal)
	if len(rows) != 8 { // 7 refused + 1 ok
		t.Fatalf("journal has %d rows: %v", len(rows), rows)
	}
	for _, row := range rows {
		if row["kind"] != "run_call" || row["run_id"] != "r-test1" {
			t.Fatalf("journal row %v", row)
		}
	}
}

func TestBkNamedOperationsRejectTrailingNewlines(t *testing.T) {
	caller := &fakeCaller{reply: func([]string) jsonValue { return runjson.Object{"ok": true} }}
	for _, envelope := range []string{
		`{"op": "recipe", "args": {"name": "ok\n"}}`,
		`{"op": "svc", "args": {"action": "up", "name": "a\n"}}`,
		`{"op": "key", "args": {"name": "a\n"}}`,
	} {
		b := newTestBroker(t, caller, nil)
		if r := handled(t, b, envelope); r["error"] != "usage" {
			t.Errorf("%s: %s", envelope, runjson.Encode(r))
		}
	}
	if made := caller.made(); len(made) != 0 {
		t.Fatalf("calls %q", made)
	}
}

func TestBkDeepBrokerFrameIsAValidationError(t *testing.T) {
	b := newTestBroker(t, &fakeCaller{reply: func([]string) jsonValue { return runjson.Object{"ok": true} }}, nil)
	frame := strings.Repeat("[", 30000) + strings.Repeat("]", 30000)
	reply, _ := b.Handle(context.Background(), json.RawMessage(frame))
	answer, ok := reply.(runjson.Object)
	if !ok || answer["ok"] != false || answer["error"] != "usage" {
		t.Fatalf("a deep frame: %v", reply)
	}
}

// bkRunEnv is a run's caller with a worker that cannot start: no inner call, no front.
func bkRunEnv(t *testing.T, policy string, take func(context.Context, string) (*Worker, error)) *Env {
	t.Helper()
	return &Env{Policy: policy, Exec: bkUnusedExec(t), State: t.TempDir(), DevicesUp: func() int { return 1 }, Take: take,
		Checked: NewChecked(func(context.Context, *typecheck.Request) ([]byte, error) { return []byte(`{"reply": {}}`), nil })}
}

func TestBkGoruRequiresTheWorkerOnEveryLayoutByDefault(t *testing.T) {
	root := t.TempDir()
	missing := filepath.Join(root, "missing-worker")
	env := bkRunEnv(t, filepath.Join(root, "policy"), func(_ context.Context, prelude string) (*Worker, error) { return Start(missing, prelude) })
	for range 2 {
		if got := Run(context.Background(), env, &Request{Script: "0", Lang: "js", Device: "fake", Timeout: 30, OutTokens: DefaultOutTokens}); got["error"] != "sandbox-unavailable" {
			t.Fatalf("a missing worker: %s", runjson.Encode(got))
		}
	}
}

// Security review of the goru stack, finding 1: a staged executable at the worker path is not run.
func TestBkGoruNeverLaunchesAnUnverifiedExecutable(t *testing.T) {
	root := t.TempDir()
	marker := filepath.Join(root, "ran")
	worker := filepath.Join(root, "frostline-goru")
	written := os.WriteFile(worker, []byte("#!/bin/sh\ntouch "+marker+"\n"), 0o700) // #nosec G306 -- an executable test file
	if written != nil {
		t.Fatal(written)
	}
	env := bkRunEnv(t, filepath.Join(root, "policy"), func(_ context.Context, prelude string) (*Worker, error) { return Start(worker, prelude) })
	got := Run(context.Background(), env, &Request{Script: "console.log(1)", Lang: "js", Device: "fake", Timeout: 30, OutTokens: DefaultOutTokens})
	if got["error"] != "sandbox-unavailable" || got["next"] != "frostline doctor" || got["hint"] == nil { // onboarding 12-16: it named no next step
		t.Fatalf("an unverified worker: %s", runjson.Encode(got))
	}
	if _, err := os.Stat(marker); !os.IsNotExist(err) {
		t.Fatalf("the staged executable ran: %v", err)
	}
}

// A team policy of `on` alone does not turn the worker on: only `on goru` does (policyValue; the run of a refused policy is
// disabled before any worker or inner call).
func TestBkTeamPolicyOnDoesNotEnableGoruWithoutItsOwnWord(t *testing.T) {
	for text, want := range map[string]bool{"on": false, "on goru": true, "off goru": false, "on goru extra": false} {
		if ok, _ := policyValue("/etc/frostline/run", []byte(text+"\n")); ok != want {
			t.Errorf("%q: %v, want %v", text, ok, want)
		}
	}
	root := t.TempDir()
	policy := filepath.Join(root, "policy")
	if err := os.WriteFile(policy, []byte("on goru\n"), 0o600); err != nil { // not root's: refused as any other word
		t.Fatal(err)
	}
	env := bkRunEnv(t, policy, func(context.Context, string) (*Worker, error) {
		t.Error("a disabled run took a worker")
		return nil, ErrUnavailable
	})
	if got := Run(context.Background(), env, &Request{Script: "0", Lang: "js", Device: "fake", Timeout: 30, OutTokens: DefaultOutTokens}); got["error"] != "disabled" {
		t.Fatalf("a refused policy: %s", runjson.Encode(got))
	}
}

// A run that waits for its slot asks the devices up within the run's own time, then starts its inner calls' clock again when
// the run starts (run_as_caller's on_start).
func TestBkRunWaitRestartsTheInnerCallDeadlineWhenTheRunStarts(t *testing.T) {
	root := t.TempDir()
	env := bkRunEnv(t, filepath.Join(root, "policy"), nil)
	held, _ := Acquire(context.Background(), &Admission{State: env.State, Device: "other", RunID: "r-0", DevicesUp: func() int { return 1 }})
	if held == nil {
		t.Fatal("the first run was refused")
	}
	defer held.Release()
	deadline := func() time.Time {
		env.Exec.mu.Lock()
		defer env.Exec.mu.Unlock()
		return env.Exec.deadline
	}
	var admitted, started time.Time
	env.DevicesUp = func() int {
		admitted = deadline()
		time.Sleep(30 * time.Millisecond)
		return 1
	}
	env.Take = func(context.Context, string) (*Worker, error) {
		started = deadline()
		return nil, ErrUnavailable
	}
	got := Run(context.Background(), env, &Request{Script: "0", Lang: "js", Device: "fake", Timeout: 5, Wait: 7, OutTokens: DefaultOutTokens})
	if got["error"] != "sandbox-unavailable" {
		t.Fatalf("run: %s", runjson.Encode(got))
	}
	if admitted.IsZero() || !started.After(admitted.Add(20*time.Millisecond)) {
		t.Fatalf("the inner calls' deadline was %v while admitted and %v once started: not restarted", admitted, started)
	}
}
