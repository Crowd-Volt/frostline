package pyruntime

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"os"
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

// Detach records a job's start (Runtime.Start's launcher) as it does a step's.
func (r *recorder) Detach(_ context.Context, argv []string, env map[string]string) (ports.Started, error) {
	r.argv, r.env = append(r.argv, argv), append(r.env, env)
	return ports.Started{PID: 42}, r.err
}

func (r *recorder) CaptureStdin(_ context.Context, argv []string, env map[string]string, stdin io.Reader, _ func(string)) ([]byte, error) {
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
		{name: "a stop's job, no device", as: ports.RunAs{Solo: true}, want: "--solo _cache-kick --after-down",
			do: func(r Runtime, as ports.RunAs) { _, _ = r.Start(t.Context(), as, ports.JobAfterDown) }},
		{name: "a stop's job on a device", as: ports.RunAs{Device: "alice", Solo: true}, want: "--device alice _cache-kick --after-down",
			do: func(r Runtime, as ports.RunAs) { _, _ = r.Start(t.Context(), as, ports.JobAfterDown) }},
		{name: "a launch's retention pass", as: ports.RunAs{}, want: "_cache-kick --retention",
			do: func(r Runtime, as ports.RunAs) { _, _ = r.Start(t.Context(), as, ports.JobRetention) }},
		{name: "a cache-ready wait's build", as: ports.RunAs{}, want: "_cache-kick --build",
			do: func(r Runtime, as ports.RunAs) { _, _ = r.Start(t.Context(), as, ports.JobCacheBuild) }},
		{name: "a recording that is due", as: ports.RunAs{}, want: "_cache-kick --order-due",
			do: func(r Runtime, as ports.RunAs) { _, _ = r.Start(t.Context(), as, ports.JobOrderDue) }},
	} {
		t.Run(tc.name, func(t *testing.T) {
			cli := &recorder{}
			tc.do(Runtime{CLI: cli, Jobs: cli}, tc.as)
			if got := strings.Join(cli.argv[0], " "); got != tc.want {
				t.Fatalf("command line %q, want %q", got, tc.want)
			}
		})
	}
}

// A launch that went on to wait answers a continuation that Go hands back as it is; one that ended at the start answers whole.
func TestABootAnswersALaunchOrItsEnd(t *testing.T) {
	cli := &recorder{answers: []string{
		`{"launch":{"session":"s1","device":"u1-d1","pid":7,"wait_s":1.5,"standby":true,"uncached":true,"token":{"run":"/r/s1","k":1}}}`,
		`{"done":{"ok":true,"already":true,"state":"ready"}}`,
		`{"launch":{"device":"d"}}`,
	}}
	r := Runtime{CLI: cli}
	got, err := r.Boot(t.Context(), ports.RunAs{}, &ports.BootSpec{})
	if err != nil || got.Session != "s1" || got.Device != "u1-d1" || got.PID != 7 || got.WaitS != 1.5 || !got.Standby || !got.Uncached || string(got.Token) != `{"run":"/r/s1","k":1}` {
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

// A job is one of the runtime's own: an unknown one, or a runtime with no launcher, starts nothing; a caller's environment goes
// along as a step's does (the launcher drops what a caller may not set).
func TestAJobIsOneTheRuntimeNamesAndCarriesTheCallersEnvironment(t *testing.T) {
	cli := &recorder{}
	if _, err := (Runtime{CLI: cli, Jobs: cli}).Start(t.Context(), ports.RunAs{}, ports.Job("rm -rf")); err == nil || len(cli.argv) != 0 {
		t.Fatalf("an unknown job: %v %q", err, cli.argv)
	}
	if _, err := (Runtime{CLI: cli}).Start(t.Context(), ports.RunAs{}, ports.JobAfterDown); err == nil {
		t.Fatal("a runtime with no launcher started a job")
	}
	env := map[string]string{"LANG": "C"}
	got, err := (Runtime{CLI: cli, Jobs: cli}).Start(t.Context(), ports.RunAs{Device: "d1", Env: env}, ports.JobAfterDown)
	if err != nil || got.PID != 42 || cli.env[0]["LANG"] != "C" || len(cli.stdin) != 0 {
		t.Fatalf("%+v %v %v", got, err, cli.env)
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

// An up that waits in line says so while it waits (its launch step's standard error was kept for a failure and read by nobody), and
// nothing else of that standard error reaches the caller.
func TestALaunchStepsOwnLinesReachTheCallerWhileItRuns(t *testing.T) {
	r := wrapper(t, `cat >/dev/null; echo "some library: a warning" >&2; printf 'frostline up: waiting in ' >&2; echo 'line (starting), 2 s so far' >&2
head -c 5000 /dev/zero | tr '\0' x >&2; echo >&2
i=0; while [ ! -e "$0.heard" ]; do i=$((i+1)); [ $i -gt 200 ] && { echo '{"error":"timeout","message":"nobody heard it"}'; exit 5; }; sleep 0.05; done
echo 'frostline up: no end of line' | tr -d '\n' >&2; echo '{"launch":{"session":"s1","token":{}}}'`)
	var heard []string
	got, err := (Runtime{CLI: r}).Boot(t.Context(), ports.RunAs{}, &ports.BootSpec{Say: func(line string) {
		heard = append(heard, line)
		if err := os.WriteFile(r.Wrapper+".heard", nil, 0o600); err != nil {
			t.Error(err)
		}
	}})
	if err != nil || got.Session != "s1" {
		t.Fatalf("boot: %+v %v", got, err)
	}
	if want := []string{"frostline up: waiting in line (starting), 2 s so far"}; !slices.Equal(heard, want) {
		t.Fatalf("heard %q, want %q", heard, want)
	}
}

// REVIEW-1787 B1: a runtime request is the core's own child (it carries the marker), and a caller's own marker never reaches any
// process the core starts.
func TestRuntimeRequestsCarryTheCoresMarkerAndACallersNeverArrives(t *testing.T) {
	r := wrapper(t, `echo "{\"step\":\"${FROSTLINE_CORE_STEP:-none}\"}"`)
	out, err := r.CaptureStdin(t.Context(), []string{"_runtime", "up"}, map[string]string{CoreStepEnv: "forged"}, strings.NewReader(""), nil)
	if err != nil || strings.TrimSpace(string(out)) != `{"step":"1"}` {
		t.Fatalf("a step must carry the marker the core sets: %q, %v", out, err)
	}
	var plain bytes.Buffer
	if _, err := r.Run(t.Context(), &Request{Stdout: &plain, Env: map[string]string{CoreStepEnv: "1"}, Argv: []string{"look"}, Output: "json"}); err != nil {
		t.Fatal(err)
	}
	if strings.TrimSpace(plain.String()) != `{"step":"none"}` {
		t.Fatalf("a caller's marker reached an ordinary call: %q", plain.String())
	}
}

// A device a stop names is never also asked for as the solo session, and a launch is never the solo session's.
func TestADeviceIsNamedOnceAndAStopWithNoneNamesTheSoloSession(t *testing.T) {
	cli := &recorder{}
	r := Runtime{CLI: cli, Jobs: cli}
	_, _ = r.Start(t.Context(), ports.RunAs{Device: "d1", Solo: true}, ports.JobAfterDown)
	_, _ = r.Start(t.Context(), ports.RunAs{Solo: true}, ports.JobAfterDown)
	_, _ = r.Boot(t.Context(), ports.RunAs{}, &ports.BootSpec{})
	got := []string{strings.Join(cli.argv[0], " "), strings.Join(cli.argv[1], " "), strings.Join(cli.argv[2], " ")}
	want := []string{"--device d1 _cache-kick --after-down", "--solo _cache-kick --after-down", "_runtime up"}
	if !slices.Equal(got, want) {
		t.Fatalf("%q, want %q", got, want)
	}
}

// Which build a launch starts is in its request, beside the words: the one that the caller's folder was filed as, or a device's own copy.
func TestTheBuildOfALaunchIsInItsRequest(t *testing.T) {
	for _, tc := range []struct {
		want map[string]string
		spec ports.BootSpec
	}{
		{map[string]string{"app_path": "/a/Runner.app", "app_build": "b1"}, ports.BootSpec{AppPath: "/a/Runner.app", AppBuild: "b1"}},
		{map[string]string{"app_path": "/a/Runner.app", "app_copy": "/c", "app_receipt": "r1"}, ports.BootSpec{AppPath: "/a/Runner.app", AppCopy: "/c", AppReceipt: "r1"}},
	} {
		cli := &recorder{answers: []string{`{"launch":{"session":"s1","token":{}}}`}}
		if _, err := (Runtime{CLI: cli}).Boot(t.Context(), ports.RunAs{Device: "a1"}, &tc.spec); err != nil {
			t.Fatal(err)
		}
		_, sent := request(t, cli.stdin[0])
		for _, field := range []string{"app_path", "app_build", "app_copy", "app_receipt"} {
			got := ""
			if raw, there := sent[field]; there && json.Unmarshal(raw, &got) != nil || got != tc.want[field] {
				t.Errorf("%s = %q, want %q", field, got, tc.want[field])
			}
		}
	}
}

// SEC-2758 O4: a script's up is marked on its launch's and its settle's request (recipe_read_only), never as a word of the up and
// never on the command line, so no caller's words can set or clear it; the person's own up sends no mark.
// A launch in a device's place is marked the same way (stands_in).
func TestTheRecipeMarkIsAFieldOfTheLaunchRequestOnly(t *testing.T) {
	for _, marked := range []bool{false, true} {
		cli := &recorder{answers: []string{`{"launch":{"session":"s1","token":{}}}`}}
		r := Runtime{CLI: cli}
		spec := &ports.BootSpec{Target: text("Demo"), RecipeReadOnly: marked, StandsIn: marked}
		launch, err := r.Boot(t.Context(), ports.RunAs{Device: "a1"}, spec)
		if err != nil {
			t.Fatal(err)
		}
		if _, err := r.Settle(t.Context(), ports.RunAs{Device: "a1"}, spec, &launch, ports.Observed{}); err != nil {
			t.Fatal(err)
		}
		for i, raw := range cli.stdin {
			method, sent := request(t, raw)
			if method == "boot.settle" {
				var inner map[string]json.RawMessage
				if err := json.Unmarshal(sent["spec"], &inner); err != nil {
					t.Fatal(err)
				}
				sent = inner
			}
			if _, has := sent["stands_in"]; has != marked || marked && string(sent["stands_in"]) != "true" {
				t.Errorf("marked %v: %s request %v", marked, method, sent)
			}
			_, has := sent["recipe_read_only"]
			if has != marked || marked && string(sent["recipe_read_only"]) != "true" || string(sent["words"]) != `["--","Demo"]` {
				t.Errorf("marked %v: %s request %v", marked, method, sent)
			}
			if strings.Contains(strings.Join(cli.argv[i], " "), "recipe") {
				t.Errorf("marked %v: the mark is on the command line %q", marked, cli.argv[i])
			}
		}
	}
}

// Who asked for a launch is a field that the core sets, and no word of the up: a caller cannot give itself another name.
func TestTheStarterIsAFieldOfTheLaunchRequestOnly(t *testing.T) {
	for _, tc := range []struct {
		by   *ports.Starter
		want string
	}{
		{nil, ""},
		{&ports.Starter{Folder: "/home/me/shop"}, `{"folder":"/home/me/shop"}`},
		{&ports.Starter{Agent: "claude-code", Project: "fern", Folder: "/f"}, `{"agent":"claude-code","project":"fern","folder":"/f"}`},
	} {
		cli := &recorder{answers: []string{`{"launch":{"session":"s1","token":{}}}`}}
		if _, err := (Runtime{CLI: cli}).Boot(t.Context(), ports.RunAs{Device: "a1"}, &ports.BootSpec{Target: text("Demo"), StartedBy: tc.by}); err != nil {
			t.Fatal(err)
		}
		if _, sent := request(t, cli.stdin[0]); string(sent["started_by"]) != tc.want || string(sent["words"]) != `["--","Demo"]` {
			t.Errorf("%+v: %v", tc.by, sent)
		}
	}
}
