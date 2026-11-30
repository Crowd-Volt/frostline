package pyruntime

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"slices"
	"strings"
	"testing"

	"frostline/ports"
)

// recorder is the runner: it keeps the command line and the request of each call and answers what the test says.
type recorder struct {
	err     error
	env     []map[string]string
	answers []string
	stdin   []string
	argv    [][]string
}

func (r *recorder) CaptureStdin(_ context.Context, argv []string, env map[string]string, _ string, stdin io.Reader) ([]byte, error) {
	body, _ := io.ReadAll(stdin)
	r.argv, r.stdin, r.env = append(r.argv, argv), append(r.stdin, string(body)), append(r.env, env)
	answer := `{"ok":true}`
	if len(r.answers) > 0 {
		answer, r.answers = r.answers[0], r.answers[1:]
	}
	return []byte(answer + "\n"), r.err
}

func request(t *testing.T, raw string) (method string, spec map[string]json.RawMessage) {
	t.Helper()
	var req struct {
		Spec   map[string]json.RawMessage `json:"spec"`
		Method string                     `json:"method"`
		V      int                        `json:"v"`
	}
	if err := json.Unmarshal([]byte(raw), &req); err != nil || req.V != ProtocolVersion {
		t.Fatalf("the request %q: %v", raw, err)
	}
	return req.Method, req.Spec
}

// A request is the standard input and nothing else: the command line names the verb being served and the device, never a value
// of the request, and the secrets of a launch are in the request only.
func TestARequestIsOnStdinAndNoValueOfItIsOnTheCommandLine(t *testing.T) {
	cli := &recorder{}
	r := Runtime{CLI: cli}
	app := "Demo"
	spec := &ports.BootSpec{Target: &app, Secrets: map[string]string{"fixture.password": "never-log-me <&>"}}
	if err := r.Admit(t.Context(), ports.RunAs{Device: "a1"}, spec); err != nil {
		t.Fatal(err)
	}
	if got := strings.Join(cli.argv[0], " "); got != "--device a1 _runtime up" {
		t.Fatalf("command line %q", got)
	}
	method, sent := request(t, cli.stdin[0])
	if method != "boot.admit" || string(sent["words"]) != `["--","Demo"]` || !strings.Contains(string(sent["secrets"]), "never-log-me <&>") {
		t.Fatalf("request %s %v", method, sent)
	}
	if strings.Contains(strings.Join(cli.argv[0], " "), "never-log-me") {
		t.Fatal("a secret is on the command line")
	}
}

// REVIEW-1799 B1: a launch step with no device names none (the CLI means the caller's own default device), and a stop with no device
// names the solo session; N1: the launch of `auto` is settled on the device the verb says.
func TestSoloIsNamedOnlyForAStop(t *testing.T) {
	for _, tc := range []struct {
		do   func(r Runtime, as ports.RunAs)
		name string
		want string
		as   ports.RunAs
	}{
		{name: "launch, no device", as: ports.RunAs{}, want: "_runtime up", do: func(r Runtime, as ports.RunAs) { _, _ = r.Boot(t.Context(), as, &ports.BootSpec{}) }},
		{name: "launch on a device", as: ports.RunAs{Device: "alice"}, want: "--device alice _runtime up",
			do: func(r Runtime, as ports.RunAs) { _, _ = r.Boot(t.Context(), as, &ports.BootSpec{}) }},
		{name: "relaunch", as: ports.RunAs{Device: "alice", RunOwnerOnly: true}, want: "--run-owner-only --device alice _runtime relaunch",
			do: func(r Runtime, as ports.RunAs) { _, _ = r.Relaunch(t.Context(), as, &ports.RelaunchSpec{}) }},
		{name: "stop, no device", as: ports.RunAs{Solo: true}, want: "--solo _runtime down", do: func(r Runtime, as ports.RunAs) { _ = r.End(t.Context(), as) }},
		{name: "stop on a device", as: ports.RunAs{Device: "alice", Force: true, Solo: true}, want: "--device alice _runtime down --force",
			do: func(r Runtime, as ports.RunAs) { _ = r.End(t.Context(), as) }},
	} {
		t.Run(tc.name, func(t *testing.T) {
			cli := &recorder{}
			tc.do(Runtime{CLI: cli}, tc.as)
			if got := strings.Join(cli.argv[0], " "); got != tc.want {
				t.Fatalf("command line %q, want %q", got, tc.want)
			}
		})
	}
}

// A launch that went on to wait answers a continuation that Go hands back as it is; one that ended at the start answers whole.
func TestABootAnswersALaunchOrItsEnd(t *testing.T) {
	cli := &recorder{answers: []string{
		`{"launch":{"session":"s1","device":"u1-d1","pid":7,"wait_s":1.5,"standby":true,"token":{"run":"/r/s1","k":1}}}`,
		`{"done":{"ok":true,"already":true,"state":"ready"}}`,
		`{"launch":{"device":"d"}}`,
	}}
	r := Runtime{CLI: cli}
	got, err := r.Boot(t.Context(), ports.RunAs{}, &ports.BootSpec{})
	if err != nil || got.Session != "s1" || got.Device != "u1-d1" || got.PID != 7 || got.WaitS != 1.5 || !got.Standby || string(got.Token) != `{"run":"/r/s1","k":1}` {
		t.Fatalf("launch %+v, %v", got, err)
	}
	done, err := r.Boot(t.Context(), ports.RunAs{}, &ports.BootSpec{})
	if err != nil || done.Done["already"] == nil || done.Session != "" {
		t.Fatalf("end %+v, %v", done, err)
	}
	if _, bad := r.Boot(t.Context(), ports.RunAs{}, &ports.BootSpec{}); bad == nil {
		t.Fatal("a launch with no session and no continuation was accepted")
	}
	settled, err := r.Settle(t.Context(), ports.RunAs{}, &ports.BootSpec{}, &got, ports.Observed{Running: true, Transient: map[string]int{"orphan_reads": 2}})
	if err != nil || settled == nil {
		t.Fatalf("settle %v %v", settled, err)
	}
	method, sent := request(t, cli.stdin[3])
	var inner struct {
		Words []string `json:"words"`
	}
	if json.Unmarshal(sent["spec"], &inner) != nil || inner.Words == nil {
		t.Fatalf("the settle carries the launch's own words: %s", sent["spec"])
	}
	if method != "boot.settle" || string(sent["token"]) != `{"run":"/r/s1","k":1}` || string(sent["running"]) != "true" || string(sent["transient"]) != `{"orphan_reads":2}` {
		t.Fatalf("settle request %s %v", method, sent)
	}
}

// A step the runtime refused is its refusal, with its class, words and the other fields it answered; its own clock is not the
// verb's.
func TestARefusalIsTheRuntimesOwnClassAndWords(t *testing.T) {
	cli := &recorder{answers: []string{`{"ok":false,"cmd":"_runtime","error":"busy","message":"in use","next":"frostline down","ms":3}`}, err: errors.New("exit 4")}
	err := Runtime{CLI: cli}.Admit(t.Context(), ports.RunAs{}, &ports.BootSpec{})
	var f *ports.StopFailure
	if !errors.As(err, &f) || f.Class != "busy" || f.Message != "in use" || string(f.Fields["next"]) != `"frostline down"` || f.Fields["cmd"] != nil || f.Fields["ms"] != nil {
		t.Fatalf("%#v (%v)", f, err)
	}
}

// The step reads prefixes and meant as lists: nil is [] (lab 5 r17: `null` was a TypeError that failed every `down --all`).
func TestAllEndPassesNoLaunchesAndNoDevicesAsEmptyLists(t *testing.T) {
	cli := &recorder{answers: []string{`{"ok":true,"settled":true,"live":["d1"],"waited":1.5}`}}
	got, err := Runtime{CLI: cli}.AllEnd(t.Context(), ports.RunAs{}, ports.AllEnd{Timeout: 240})
	if err != nil || !got.Settled || !slices.Equal(got.Live, []string{"d1"}) || got.Waited != 1.5 {
		t.Fatalf("%+v %v", got, err)
	}
	_, sent := request(t, cli.stdin[0])
	if string(sent["prefixes"]) != "[]" || string(sent["meant"]) != "[]" {
		t.Fatalf("lists %s %s", sent["prefixes"], sent["meant"])
	}
}

// The finish phase is told when the stop began and when it must end, never `deadline` (the guard takes that as the step's own
// wall limit: lab 5 r17), and no record or scope (REVIEW-1787 B1: the runtime reads the record and takes who may be stopped from
// the caller it runs as).
func TestAFinishNamesNoDeadlineNoRecordAndNoScope(t *testing.T) {
	cli := &recorder{answers: []string{`{"ok":true,"session":"s1","state":"ended","already":false,"remaining_resources":[{"kind":"exec","pid":9}],"down_s":2.5}`}}
	epoch := 4
	got, err := Runtime{CLI: cli}.Finish(t.Context(), ports.RunAs{}, ports.StopSpec{Timeout: 240, Why: "--force", Session: "-x"}, "s1",
		&ports.StopFinish{Started: 1, Deadline: 2, PoolEpoch: &epoch, Execs: json.RawMessage(`[{"pid":9}]`), Audio: json.RawMessage(`null`)})
	if err != nil || !got.OK || got.Session != "s1" || got.State != "ended" || len(got.Remaining) != 1 || got.Remaining[0].Kind != "exec" || string(got.Report["down_s"]) != "2.5" {
		t.Fatalf("%+v %v", got, err)
	}
	_, sent := request(t, cli.stdin[0])
	for _, bad := range []string{"deadline", "record", "member", "team", "superseded_by", "audio"} {
		if _, ok := sent[bad]; ok {
			t.Errorf("%s is sent: %v", bad, sent)
		}
	}
	if string(sent["finish_by"]) != "2" || string(sent["started"]) != "1" || string(sent["why"]) != `"--force"` || string(sent["session"]) != `"-x"` || string(sent["pool_epoch"]) != "4" {
		t.Errorf("finish request %v", sent)
	}
}

func TestAnAskThatFoundANewerSessionAnswersItsRecord(t *testing.T) {
	cli := &recorder{answers: []string{`{"changed":true,"current":"s2"}`, `{"session":{"id":"s1"},"by":{"why":"x"},"execs_stopped":[],"alive_at_down":true,"audio":null}`}}
	r := Runtime{CLI: cli}
	got, err := r.Ask(t.Context(), ports.RunAs{Device: "d1"}, ports.StopSpec{Timeout: 5}, "s1")
	if err != nil || !got.Changed || got.Current != "s2" {
		t.Fatalf("%+v %v", got, err)
	}
	got, err = r.Ask(t.Context(), ports.RunAs{Device: "d1"}, ports.StopSpec{Timeout: 5}, "s1")
	if err != nil || got.Changed || !got.AliveAtDown || string(got.By) != `{"why":"x"}` {
		t.Fatalf("%+v %v", got, err)
	}
}

// A launch's secret values reach the runtime on its private standard input, once, and nowhere a process listing, the process's
// environment or its parent's can show them.
func TestLaunchSecretsReachTheRuntimeOnPrivateStdinOnly(t *testing.T) {
	r := wrapper(t, `case "$*" in *never-log-me*) echo '{"error":"usage","message":"a secret in the arguments"}'; exit 3;; esac
env | grep -q never-log-me && { echo '{"error":"usage","message":"a secret in the environment"}'; exit 3; }
grep -aq never-log-me /proc/$$/cmdline /proc/$PPID/cmdline /proc/$$/environ /proc/$PPID/environ && { echo '{"error":"usage","message":"a secret in /proc"}'; exit 3; }
body=$(cat)
printf '{"launch":{"session":"s1","wait_s":1.5,"pid":7,"token":{"stdin":%s}}}\n' "$body"`)
	got, err := (Runtime{CLI: r}).Boot(t.Context(), ports.RunAs{Device: "a1"},
		&ports.BootSpec{Secrets: map[string]string{"fixture.password": "never-log-me\nsecond line"}})
	if err != nil {
		t.Fatalf("boot: %v", err)
	}
	if got.Session != "s1" || got.PID != 7 || !strings.Contains(string(got.Token), `never-log-me\nsecond line`) {
		t.Fatalf("boot answered %+v", got)
	}
}

// REVIEW-1787 B1: a runtime request is the core's own child (it carries the marker), and a caller's own marker never reaches any
// process the core starts.
func TestRuntimeRequestsCarryTheCoresMarkerAndACallersNeverArrives(t *testing.T) {
	r := wrapper(t, `echo "{\"step\":\"${FROSTLINE_CORE_STEP:-none}\"}"`)
	out, err := r.CaptureStdin(t.Context(), []string{"_runtime", "up"}, map[string]string{CoreStepEnv: "forged"}, "alice", strings.NewReader(""))
	if err != nil || strings.TrimSpace(string(out)) != `{"step":"1"}` {
		t.Fatalf("a step must carry the marker the core sets: %q, %v", out, err)
	}
	var plain bytes.Buffer
	if _, err := r.Run(t.Context(), &Request{Stdout: &plain, Env: map[string]string{CoreStepEnv: "1"}, Argv: []string{"look"}, Account: "alice", Output: "json"}); err != nil {
		t.Fatal(err)
	}
	if strings.TrimSpace(plain.String()) != `{"step":"none"}` {
		t.Fatalf("a caller's marker reached an ordinary call: %q", plain.String())
	}
}

// A device a stop names is never also asked for as the solo session, and a launch is never the solo session's.
func TestADeviceIsNamedOnceAndAStopWithNoneNamesTheSoloSession(t *testing.T) {
	cli := &recorder{}
	r := Runtime{CLI: cli}
	_ = r.End(t.Context(), ports.RunAs{Account: "rowan", Device: "d1", Solo: true})
	_ = r.End(t.Context(), ports.RunAs{Account: "rowan", Solo: true})
	_, _ = r.Boot(t.Context(), ports.RunAs{Account: "rowan"}, &ports.BootSpec{})
	got := []string{strings.Join(cli.argv[0], " "), strings.Join(cli.argv[1], " "), strings.Join(cli.argv[2], " ")}
	want := []string{"--device d1 _runtime down", "--solo _runtime down", "_runtime up"}
	if !slices.Equal(got, want) {
		t.Fatalf("%q, want %q", got, want)
	}
}
