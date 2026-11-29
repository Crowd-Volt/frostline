package lifecycleverbs

import (
	"context"
	"encoding/json"
	"io"
	"slices"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/domain/status"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
	"frostline/service/authz"
)

func TestPollVerdictIsUpPollVerdict(t *testing.T) {
	t.Parallel()
	for name, tc := range map[string]struct {
		doc     map[string]any
		want    string
		running bool
	}{
		"booting and running":      {map[string]any{"id": "s", "state": "booting"}, "wait", true},
		"ready":                    {map[string]any{"id": "s", "state": "ready"}, "stop", true},
		"failed":                   {map[string]any{"id": "s", "state": "failed"}, "stop", true},
		"supervisor gone":          {map[string]any{"id": "s", "state": "booting"}, "stop", false},
		"gone but ready":           {map[string]any{"id": "s", "state": "ready"}, "stop", false},
		"another session's record": {map[string]any{"id": "other", "state": "ready"}, "foreign_reads", true},
		"standby with its record":  {map[string]any{"id": "s", "state": "standby", "standby": map[string]any{"idle_s": 1}}, "stop", true},
		"standby with no record":   {map[string]any{"id": "s", "state": "standby"}, "wait", true},
		"no record, running":       {map[string]any{}, "wait", true},
	} {
		if got := pollVerdict(tc.doc, "s", tc.running); got != tc.want {
			t.Errorf("%s: %s, want %s", name, got, tc.want)
		}
	}
}

type fakeArgs struct{ argv []string }

func (a fakeArgs) Argv() []string   { return a.argv }
func (fakeArgs) Force() bool        { return true }
func (fakeArgs) Sub() string        { return "" }
func (fakeArgs) Flags() []string    { return nil }
func (fakeArgs) Argument() struct{} { return struct{}{} }

func TestForceIsTheOwnerGatesUnlessClearStateTakesIt(t *testing.T) {
	t.Parallel()
	a := fakeArgs{argv: []string{"--force", "--minutes", "5", "Demo"}}
	if got := strings.Join(stepArgv(a, false, false), " "); got != "--minutes 5 Demo" {
		t.Fatalf("owner force left in the verb's own words: %q", got)
	}
	if got := strings.Join(stepArgv(a, true, true), " "); got != "--secrets=- --force --minutes 5 Demo" {
		t.Fatalf("the keychain's own --force or the secrets marker lost: %q", got)
	}
}

func TestEveryLaunchClassHasAnExitAndOnlyTheStepsAreInternal(t *testing.T) {
	t.Parallel()
	for class, want := range map[string]int{"usage": 2, "permission": 2, "busy": 4, "timeout": 5, "not-found": 7, "launch-failed": 8, "stage": 125, "weird": 1} {
		if got, _ := launchExit(class); got != want {
			t.Errorf("%s exits %d, want %d", class, got, want)
		}
	}
	for _, v := range []string{"_up-step", "_relaunch-step"} {
		if !authz.InternalStep(v) {
			t.Errorf("%s is reachable by a caller", v)
		}
		if d := authz.Hidden(authz.Caller{Account: "alice", Team: true}, v, nil); d == nil {
			t.Errorf("a member may call %s", v)
		}
	}
	if authz.InternalStep("up") || authz.InternalStep("relaunch") || authz.InternalStep("add") || !authz.InternalStep("_warm-app") {
		t.Error("InternalStep names more than the steps of the core's own verbs")
	}
}

func TestUpAndRelaunchAreLateWriteNativesThatShareTheirDevice(t *testing.T) {
	t.Parallel()
	for _, n := range []service.Native{(&Up{}).Native(), (&Relaunch{}).Native()} {
		if n.Gate != service.LateWrite || !n.Concurrent {
			t.Errorf("%s: gate %s concurrent %t", n.Name, n.Gate, n.Concurrent)
		}
	}
}

type launcherStub struct {
	err       error
	finish    ports.StopAnswer
	transient map[string]int
	started   ports.LaunchStarted
	running   bool
}

func (*launcherStub) Check(context.Context, ports.StopTarget, *ports.LaunchIn) error { return nil }
func (l *launcherStub) Launch(context.Context, ports.StopTarget, *ports.LaunchIn) (ports.LaunchStarted, error) {
	return l.started, l.err
}
func (l *launcherStub) Finish(_ context.Context, _ ports.StopTarget, _ *ports.LaunchIn, _ json.RawMessage, running bool, transient map[string]int) (ports.StopAnswer, error) {
	l.running, l.transient = running, transient
	return l.finish, nil
}
func (*launcherStub) Relaunch(context.Context, ports.StopTarget, *ports.LaunchIn) (ports.StopAnswer, error) {
	return nil, nil //nolint:nilnil // unused here
}

func TestARefusedLaunchAnswersOneJSONObjectWithItsClassExit(t *testing.T) {
	t.Parallel()
	var out, errOut strings.Builder
	h := &Up{Launcher: &launcherStub{err: stopFailure("busy", "Demo is already running on this device.", nil)}}
	c := &service.Request{Output: wire.OutputJSON, Stdout: &out, Stderr: &errOut, Args: upArgs(t)}
	reply, err := h.Handle(t.Context(), c)
	if err != nil || reply.Code != 4 {
		t.Fatalf("reply %+v, %v", reply, err)
	}
	var obj map[string]any
	if json.Unmarshal([]byte(out.String()), &obj) != nil || obj["error"] != "busy" || obj["cmd"] != "up" || obj["ok"] != false || obj["next"] == "" {
		t.Fatalf("answer %q", out.String())
	}
}

func TestAnEarlyReplyIsTheAnswerAndNothingWaits(t *testing.T) {
	t.Parallel()
	var out strings.Builder
	reply := ports.StopAnswer{"ok": json.RawMessage(`true`), "already": json.RawMessage(`true`), "state": json.RawMessage(`"ready"`)}
	h := &Up{Launcher: &launcherStub{started: ports.LaunchStarted{Reply: reply}}}
	c := &service.Request{Output: wire.OutputJSON, Stdout: &out, Stderr: &strings.Builder{}, Args: upArgs(t)}
	if r, err := h.Handle(t.Context(), c); err != nil || r.Code != 0 || !strings.Contains(out.String(), `"already":true`) {
		t.Fatalf("%+v %v %q", r, err, out.String())
	}
}

func TestUpLinesSayTheLifeOfASlowedClock(t *testing.T) {
	t.Parallel()
	o := map[string]any{"app": map[string]any{"display": "Settings"}, "boot": map[string]any{"first_frame": 5.0},
		"lifetime": map[string]any{"time_scale": 6.0, "host_minutes": 240.0, "app_minutes": 40.0}}
	text := strings.Join(upLines(status.UnicodeMarks, o), "\n")
	if !strings.Contains(text, "Lives       240 host min = 40 app min at --time-scale 6") || !strings.Contains(text, "Settings is on screen") {
		t.Fatal(text)
	}
	o["lifetime"] = map[string]any{"time_scale": 1.0}
	if strings.Contains(strings.Join(upLines(status.UnicodeMarks, o), "\n"), "Lives") {
		t.Fatal("a plain clock has no Lives line")
	}
}

func TestTheWaitEndsAtItsDeadlineWhenNothingChanges(t *testing.T) {
	t.Parallel()
	h := &Up{Sessions: emptySessions{}}
	h.Now = time.Now
	h.Judge = func() service.Judge { return service.Judge{Procfs: "/proc", Now: time.Now()} }
	started := time.Now()
	running, _ := h.wait(t.Context(), "d", ports.LaunchStarted{Session: "s", WaitS: 0.3}, nil)
	if running || time.Since(started) > 5*time.Second {
		t.Fatalf("running %t after %s", running, time.Since(started))
	}
}

type emptySessions struct{ DownSessions }

func (emptySessions) Get(context.Context, string) ([]byte, bool, error) { return nil, false, nil }

func upArgs(t *testing.T) service.Args {
	t.Helper()
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	args, err := service.NativeDecoders(&cat)["up"](json.RawMessage(`{"target":"Demo"}`))
	if err != nil {
		t.Fatal(err)
	}
	return args
}

func TestSecretsInputRevalidatesTheValues(t *testing.T) {
	t.Parallel()
	if _, err := secretsInput(map[string]string{"key": "invalid\x00value"}); err == nil {
		t.Fatal("the private stdin encoder accepts a NUL value")
	}
	if in, err := secretsInput(nil); in != nil || err != nil {
		t.Fatalf("no secrets must be no input: %v %v", in, err)
	}
}

// The payload is as large as the values the budget measured: HTML characters are not escaped six bytes each (REVIEW-1561-r1
// nit 4), and the Python reader still gets the same object back.
func TestSecretsInputMatchesTheMeasuredBudget(t *testing.T) {
	t.Parallel()
	value := strings.Repeat("<>&", 1000)
	in, err := secretsInput(map[string]string{"key": value})
	if err != nil {
		t.Fatal(err)
	}
	body, err := io.ReadAll(in)
	if err != nil {
		t.Fatal(err)
	}
	if len(body) > len(value)+len(`{"key":""}`)+1 || strings.Contains(string(body), "\\u003c") {
		t.Fatalf("%d bytes for a %d-byte value", len(body), len(value))
	}
	var back map[string]string
	if err := json.Unmarshal(body, &back); err != nil || back["key"] != value {
		t.Fatalf("round trip: %v", err)
	}
}

// lab 5 r19: the human text of a refused launch dropped the error's own why ("One app runs per device ..."), the other ways out
// and the log that stock's failure() printed.
func TestALaunchRefusalSaysWhyTheOtherWaysOutAndTheLog(t *testing.T) {
	t.Parallel()
	m := status.UnicodeMarks
	busy := stopFailure("busy", "Demo is already running on device a1.", map[string]any{
		"why": "One app runs per device (or in the solo session) at a time.", "next_options": []string{"frostline down", "frostline --device d2 up Demo"},
		"log": "/var/lib/frostline/runs/r1/launch.log"})
	want := []string{m.Fail + " Demo is already running on device a1.", "  One app runs per device (or in the solo session) at a time.", "  Next:  frostline down",
		"  Or:    frostline --device d2 up Demo", "  Log:   /var/lib/frostline/runs/r1/launch.log"}
	if got := launchFailureLines(m, busy, "frostline down"); !slices.Equal(got, want) {
		t.Fatalf("got %q\nwant %q", got, want)
	}
	if got := launchFailureLines(m, stopFailure("busy", "Another launch.", nil), "frostline devices"); len(got) != 3 || got[1] != "  Another launch is using this box or device." {
		t.Fatalf("a class's own why: %q", got)
	}
	if got := launchFailureLines(m, stopFailure("launch-failed", "app exited", nil), "frostline doctor --last"); len(got) != 2 {
		t.Fatalf("a class with no why says none: %q", got)
	}
	if got := launchFailureLines(m, stopFailure("busy", "Another launch is using this box or device", nil), "x"); len(got) != 2 {
		t.Fatalf("a why the message already says is not said twice: %q", got)
	}
}

// lab 5 r19: the Go `up` waited in silence (stock drew a spinner on a terminal and said where it was every 10 s off one).
func TestProgressDrawsOneLineOnATerminalAndSpeaksRarelyOffOne(t *testing.T) {
	t.Parallel()
	t0 := time.Unix(1_800_000_000, 0)
	var tty strings.Builder
	p := newLaunchProgress(&tty, true, "Demo", t0)
	p.look(t0.Add(2*time.Second), "booting")
	p.look(t0.Add(3*time.Second), "launching")
	p.done()
	want := "\r\x1b[K  ⠙ Launching Demo  Preparing the runtime · 2 s\r\x1b[K  ⠹ Launching Demo  Starting iOS · 3 s\r\x1b[K"
	if tty.String() != want {
		t.Fatalf("terminal: %q\nwant %q", tty.String(), want)
	}
	var plain strings.Builder
	q := newLaunchProgress(&plain, false, "Demo", t0)
	for _, sec := range []int{1, 14, 15, 20, 24, 25, 40} {
		q.look(t0.Add(time.Duration(sec)*time.Second), "launching")
	}
	q.done()
	if want := "frostline up: starting ios, 15 s so far\nfrostline up: starting ios, 25 s so far\nfrostline up: starting ios, 40 s so far\n"; plain.String() != want {
		t.Fatalf("not a terminal: %q\nwant %q", plain.String(), want)
	}
	var none *launchProgress
	none.look(t0, "booting") // a call with nowhere to say it
	none.done()
	if newLaunchProgress(nil, true, "Demo", t0) != nil {
		t.Fatal("no stderr, no progress")
	}
}
