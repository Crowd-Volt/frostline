package lifecycleverbs

import (
	"context"
	"encoding/json"
	"fmt"
	"slices"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/domain/lifecycle"
	"frostline/domain/status"
	"frostline/ports"
	"frostline/ports/fake"
	"frostline/schema"
	"frostline/service"
	agentsession "frostline/session"
)

// restartable is a ready device whose app was started without a WebGL setting.
const restartable = `{"id":"s1","state":"ready","run":"/s/runs/r1","app":{"bundle_id":"com.example.a","source":"/apps/A.app"},` +
	`"app_data":{"store":"/d"},"up_words":{"words":{"target":"Demo","variant":"lean+webgl","minutes":9},"bundle":"com.example.a","source":"/apps/A.app"}}`

type restarted struct {
	relaunch *Relaunch
	runtime  *fake.Runtime
	up       *schema.UpArgs
	stopped  *schema.DownArgs
	rows     map[string]bool
	downSays string
	steps    []string
	lineage  []string // the launches the up takes the place of, as its context says
	upSince  float64  // when the launch the up continues began, as its context says
	upFails  bool
	standsIn bool
}

// restartBox is a box whose app has WebGL saved on and whose running launch lacks it.
func restartBox(t *testing.T, record string) *restarted {
	t.Helper()
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	box := &restarted{runtime: &fake.Runtime{}, rows: map[string]bool{"com.example.a": true}, downSays: `{"ok":true}`}
	answer := func(body string) service.Reply { return service.Reply{Started: true, Result: json.RawMessage(body)} }
	box.relaunch = &Relaunch{Runtime: box.runtime, Down: &Down{Sessions: appRecord{doc: record}},
		DecodeUp: service.SchemaDecoder(&cat, "up"), DecodeDown: service.SchemaDecoder(&cat, "down"),
		Reads: Reads{WebGL: &savedWebGL{rows: box.rows, runs: map[string]bool{"/s/runs/r1": false}}},
		Stop: func(_ context.Context, c *service.Request) (service.Reply, error) {
			box.steps = append(box.steps, "down")
			box.stopped, _ = typedArgs[schema.DownArgs](c.Args)
			return answer(box.downSays), nil
		},
		Up: func(ctx context.Context, c *service.Request) (service.Reply, error) {
			box.steps = append(box.steps, "up")
			box.upSince, box.lineage = service.ContinuedOf(ctx).Since, service.ContinuedOf(ctx).Sessions
			box.up, _ = typedArgs[schema.UpArgs](c.Args)
			box.standsIn = c.StandsIn
			if box.upFails {
				return answer(`{"ok":false,"error":"launch-failed","message":"no frame"}`), nil
			}
			return answer(`{"ok":true,"session":"s2","state":"ready"}`), nil
		}}
	return box
}

func TestRelaunchStartsTheDeviceAgainForAWebGLSettingSavedSinceUp(t *testing.T) {
	t.Parallel()
	box := restartBox(t, restartable)
	out, answer := relaunched(t, box.relaunch)
	if strings.Join(box.steps, " ") != "down up" || len(box.runtime.Calls()) != 0 {
		t.Fatalf("steps %v, runtime %v: %s", box.steps, box.runtime.Calls(), out)
	}
	if deref(box.stopped.Session) != "s1" || !isSet(box.stopped.NoRefill) { // no standby takes the place the new launch needs
		t.Fatalf("the down was given %+v", box.stopped)
	}
	if deref(box.up.Target) != "Demo" || deref(box.up.Variant) != "lean" || box.up.Minutes == nil || *box.up.Minutes != 9 {
		t.Fatalf("the up was given %+v", box.up)
	}
	gl, _ := answer["webgl"].(map[string]any)
	if answer["replaced"] != "device" || !strings.Contains(str(answer, "why"), "WebGL") {
		t.Fatalf("the answer does not say what was replaced and why: %v", answer)
	}
	if answer["restarted"] != true || answer["session"] != "s2" || gl["on"] != true || !strings.Contains(out, "took longer") {
		t.Fatalf("answered %s", out)
	}
}

// The device may have its localhost from the account's file or from an earlier launch, and not from the words of its up.
func TestADeviceThatIsStartedAgainHasTheSameLocalhost(t *testing.T) {
	t.Parallel()
	for variant, want := range map[string]string{"lean+ownlocalhost": "own", "lean+machinelocalhost": "machine", "lean": ""} {
		box := restartBox(t, strings.Replace(restartable, `{"id":"s1",`, `{"id":"s1","variant":"`+variant+`",`, 1))
		if out, _ := relaunched(t, box.relaunch); box.up == nil || localhostOf(box.up) != want || !box.standsIn {
			t.Errorf("%s: %+v %s", variant, box.up, out)
		}
	}
}

func TestRelaunchLeavesADeviceRunningWhenANewLaunchWouldEndSomething(t *testing.T) {
	t.Parallel()
	swap := func(old, with string) string { return strings.Replace(restartable, old, with, 1) }
	for name, c := range map[string]struct {
		set    func(*restarted)
		record string
		why    string
	}{
		"words not kept":  {nil, swap(`"up_words"`, `"other"`), "does not know what"},
		"a stop asked":    {nil, swap(`"app_data"`, `"stop_by":{"why":"down"},"app_data"`), "already asked"},
		"secrets":         {nil, swap(`"words":{"target":"Demo","variant":"lean+webgl","minutes":9},`, ``), "secrets"},
		"no app data":     {nil, swap(`"app_data":{"store":"/d"}`, `"app_data":{"why":"ephemeral"}`), "keeps no app data"},
		"an overlay":      {nil, swap(`"app_data"`, `"dev_overlay":{"requested":"x"},"app_data"`), "overlay"},
		"an exec host":    {nil, swap(`"app_data"`, `"exec_host":{"idle_s":1},"app_data"`), "exec host"},
		"another app now": {nil, swap(`"source":"/apps/A.app"},"app_data"`, `"source":"/apps/B.app"},"app_data"`), "switched"},
		"in use": {func(b *restarted) {
			b.relaunch.Down.InUse = func(context.Context, *service.Request) string { return "a take runs" }
		}, restartable, "a take runs"},
		"another's device": {func(b *restarted) {
			b.relaunch.Owners = func(context.Context) SessionOwners { return ownedBy("other") }
		}, restartable, "holds the device"},
		"the up had it": {nil, swap(`"bundle":`, `"webgl":"on","bundle":`), ""},
		"in the launch": {func(b *restarted) {
			b.relaunch.WebGL = &savedWebGL{rows: b.rows, runs: map[string]bool{"/s/runs/r1": true}}
		}, restartable, ""},
		"no setting": {func(b *restarted) { delete(b.rows, "com.example.a") }, restartable, ""},
	} {
		box := restartBox(t, c.record)
		if c.set != nil {
			c.set(box)
		}
		out, answer := relaunchedOn(t, box.relaunch, "d1")
		note, _ := answer["webgl_note"].(string)
		if len(box.steps) != 0 || len(box.runtime.Calls()) != 1 || !strings.Contains(note, c.why) {
			t.Fatalf("%s: steps %v, runtime %d: %s", name, box.steps, len(box.runtime.Calls()), out)
		}
	}
}

type ownedBy string

func (o ownedBy) Owners(string) []agentsession.ID                      { return []agentsession.ID{agentsession.ID(o)} }
func (ownedBy) AllStarted() map[agentsession.ID][]agentsession.Started { return nil }

func TestARestartWhoseUpFailsSaysTheDeviceIsDown(t *testing.T) {
	t.Parallel()
	box := restartBox(t, strings.Replace(restartable, `"target":"Demo"`, `"target":"My Demo"`, 1))
	box.upFails = true
	out, answer := relaunchedOn(t, box.relaunch, "phone2")
	next, _ := answer["next"].(string)
	if answer["ok"] != false || !strings.Contains(out, "the device is down") || !strings.Contains(next, "frostline --device phone2 up 'My Demo'") {
		t.Fatalf("answered %s", out)
	}
}

func TestARestartWhoseUpFailsNamesTheIOSOfTheDevice(t *testing.T) {
	t.Parallel()
	box := restartBox(t, strings.Replace(restartable, `"target":"Demo"`, `"target":"Demo","runtime":"27.2"`, 1))
	box.upFails = true
	_, answer := relaunchedOn(t, box.relaunch, "phone2")
	if next, _ := answer["next"].(string); !strings.Contains(next, "frostline --device phone2 up Demo --runtime 27.2") {
		t.Fatalf("answered %v", answer)
	}
}

func TestRelaunchStartsTheDeviceAgainForAWebGLSetOffSinceUp(t *testing.T) {
	t.Parallel()
	box := restartBox(t, strings.Replace(restartable, `"bundle":`, `"webgl":"on","bundle":`, 1))
	box.rows["com.example.a"] = false
	box.relaunch.WebGL = &savedWebGL{rows: box.rows, runs: map[string]bool{"/s/runs/r1": true}}
	out, answer := relaunched(t, box.relaunch)
	gl, _ := answer["webgl"].(map[string]any)
	if strings.Join(box.steps, " ") != "down up" || gl["on"] != false {
		t.Fatalf("steps %v: %s", box.steps, out)
	}
}

// The down is of the launch that was judged: one another call already ended or replaced is not started again.
func TestARestartStartsNothingWhenAnotherCallStoppedTheDevice(t *testing.T) {
	t.Parallel()
	for _, says := range []string{`{"ok":true,"already":true}`, `{"ok":true,"already":true,"not_current":true}`} {
		box := restartBox(t, restartable)
		box.downSays = says
		out, answer := relaunched(t, box.relaunch)
		if strings.Join(box.steps, " ") != "down" || answer["ok"] != false || !strings.Contains(out, "nothing was started") {
			t.Fatalf("steps %v: %s", box.steps, out)
		}
	}
}

// A step of another command, and a relaunch that names an app or a point to return at, never takes the device down.
func TestOnlyAPlainRelaunchOfACallerRestartsTheDevice(t *testing.T) {
	t.Parallel()
	app, early, ready := "/apps/B.app", "first-ui", "ready"
	for name, c := range map[string]struct {
		args   schema.RelaunchArgs
		origin wire.Origin
	}{"a step": {schema.RelaunchArgs{}, wire.OriginGated}, "--app": {schema.RelaunchArgs{App: &app}, wire.OriginCLI},
		"--until first-ui": {schema.RelaunchArgs{Until: &early}, wire.OriginCLI}} {
		box := restartBox(t, restartable)
		request := &service.Request{}
		request.Origin = c.origin
		if plan, held := box.relaunch.restartFor(t.Context(), request, &c.args, "d1"); plan != nil || held == "" {
			t.Fatalf("%s: %+v %q", name, plan, held)
		}
	}
	cleared := true // and the front's own defaults (--until ready) are no flag of the caller's
	plan, _ := restartBox(t, restartable).relaunch.restartFor(t.Context(), &service.Request{}, &schema.RelaunchArgs{ClearState: &cleared, Until: &ready}, "d1")
	if plan == nil || plan.words["clear_state"] != true {
		t.Fatalf("--clear-state was not carried: %+v", plan)
	}
}

type keptSessions struct {
	merged *string
	appRecord
}

func (k keptSessions) Merge(_ context.Context, _ string, doc []byte, fields []string, expect map[string]json.RawMessage) (bool, error) {
	*k.merged = strings.Join(fields, ",") + " " + string(expect["id"]) + " " + string(doc)
	return true, nil
}

func TestUpKeepsItsWordsForARelaunchAndNeverASecret(t *testing.T) {
	t.Parallel()
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	const record = `{"id":"s1","app":{"bundle_id":"com.example.a","source":"/apps/A.app"}}`
	decode := service.SchemaDecoder(&cat, "up")
	for name, c := range map[string]struct {
		words, want, never string
	}{
		"words": {`{"target":"Demo","name":"n1","from_device":"x","clear_state":true,"minutes":9,"app_arg":["--a"]}`,
			`"words":{"app_arg":["--a"],"minutes":9,"target":"Demo"}`, "from_device"},
		"a private device":   {`{"target":"Demo","private":"/home/mia/key"}`, `"words":{"target":"Demo"}`, "/home/mia/key"}, // it is private by then
		"instant navigation": {`{"target":"Demo","instant_navigation":true}`, `"words":{"instant_navigation":true,"target":"Demo"}`, "name"},
		"a secret":           {`{"target":"Demo","app_arg":[{"secret":"TOKEN"}]}`, `{"up_words":{"webgl":"on"`, `"words":`},
	} {
		args, err := decode(json.RawMessage(c.words))
		if err != nil {
			t.Fatal(name, err)
		}
		typed, _ := typedArgs[schema.UpArgs](args)
		merged := ""
		h := &Up{Sessions: keptSessions{&merged, appRecord{doc: record}}, Reads: Reads{WebGL: &savedWebGL{rows: map[string]bool{"com.example.a": true}}}}
		h.keepUp(t.Context(), "d1", "s1", typed, "", 0)
		if !strings.HasPrefix(merged, `up_words "s1" `) || !strings.Contains(merged, c.want) || strings.Contains(merged, c.never) {
			t.Fatalf("%s kept %s", name, merged)
		}
		merged = ""
		h.keepUp(t.Context(), "d1", "another", typed, "", 0)
		if merged != "" {
			t.Fatalf("%s wrote on another session: %s", name, merged)
		}
	}
	if _, ok := upWords(&schema.UpArgs{}, "", 1); ok {
		t.Fatal("a launch given secret values kept its words")
	}
}

// downable is restartable as a record a `down` can stop.
const downable = `{"id":"s1","device":"d1","state":"ready","run":"/s/runs/r1","t_up":1000,"supervisor_pid":4242,"supervisor_t":1099.5,` +
	`"app":{"bundle_id":"com.example.a","source":"/apps/A.app"},"app_data":{"store":"/d"},` +
	`"up_words":{"words":{"target":"Demo"},"bundle":"com.example.a","source":"/apps/A.app"}}`

// besideADown is a restart box whose `down` verb is the core's own, and that sends it one more, someone else's, with raw's words.
func besideADown(t *testing.T) (*restarted, *downHarness, func(device, raw string)) {
	t.Helper()
	box := restartBox(t, downable)
	h := newDown(t, map[string]string{"d1": downable})
	d := h.down()
	d.ups = &launches{}
	box.relaunch.Down = d
	return box, h, func(device, raw string) {
		var out strings.Builder
		c := &service.Request{Caller: service.Caller{Principal: member}, Stdout: &out, Output: wire.OutputJSON, Args: downArgs(t, raw), Device: wire.DeviceID(device)}
		if _, err := d.Handle(t.Context(), c); err != nil {
			t.Fatal(err)
		}
		box.steps = append(box.steps, "their-down")
	}
}

// `down` waits for no relaunch: one that arrives while a restart runs wins, whether the restart is still stopping the device or
// already starting it again.
func TestADownThatArrivesDuringARestartLeavesTheDeviceDown(t *testing.T) {
	t.Parallel()
	for name, c := range map[string]struct {
		during, device, words string
		steps                 string
	}{
		"while it stops":                                      {"down", "d1", `{}`, "down their-down"},
		"while it starts":                                     {"up", "d1", `{}`, "down up their-down down"},
		"of the old session, as a keeper":                     {"up", "d1", `{"session":"s1"}`, "down up their-down down"},
		"of all devices":                                      {"down", "", `{"all":true}`, "down their-down"},
		"of all devices, none listed":                         {"ended", "", `{"all":true}`, "down their-down"},
		"started before a time after it":                      {"down", "d1", `{"started_before":99999999999}`, "down their-down"},
		"of another device":                                   {"down", "d2", `{}`, "down their-down up"},
		"of another session":                                  {"down", "d1", `{"session":"s0"}`, "down their-down up"},
		"of an unclaimed standby":                             {"down", "d1", `{"unclaimed":true}`, "down their-down up"},
		"started before a time before it":                     {"down", "d1", `{"started_before":999}`, "down their-down up"},
		"started after the launch began, before the relaunch": {"down", "d1", `{"started_before":1500}`, "down their-down"},
	} {
		t.Run(name, func(t *testing.T) {
			t.Parallel()
			box, h, theirs := besideADown(t)
			stop, up := box.relaunch.Stop, box.relaunch.Up
			stops := []string{}
			box.relaunch.Stop = func(ctx context.Context, r *service.Request) (service.Reply, error) {
				reply, err := stop(ctx, r)
				stops = append(stops, deref(box.stopped.Session))
				if c.during == "ended" { // the restart's own down has ended the record: `down --all` lists nothing of this device
					h.docs["d1"] = endedDoc
				}
				if c.during != "up" && len(stops) == 1 {
					theirs(c.device, c.words)
				}
				return reply, err
			}
			box.relaunch.Up = func(ctx context.Context, r *service.Request) (service.Reply, error) {
				reply, err := up(ctx, r)
				if c.during == "up" {
					theirs(c.device, c.words)
				}
				return reply, err
			}
			out, answer := relaunchedOn(t, box.relaunch, "d1")
			if got := strings.Join(box.steps, " "); got != c.steps {
				t.Fatalf("steps %q, want %q: %s", got, c.steps, out)
			}
			if strings.HasSuffix(c.steps, " up") {
				if answer["restarted"] != true {
					t.Fatalf("answered %s", out)
				}
				return
			}
			next, _ := answer["next"].(string)
			if answer["ok"] != false || !strings.Contains(out, "a `down` of this device arrived") || !strings.Contains(next, "frostline --device d1 up Demo") {
				t.Fatalf("answered %s", out)
			}
			if c.during == "up" && stops[len(stops)-1] != "s2" {
				t.Fatalf("the launch the restart made was not the one stopped: %q", stops)
			}
		})
	}
}

// A launch that took a warm standby began when it claimed it, not when the standby booted: a stop meant for an earlier session
// leaves it alone, and it must not call the restart of it off either.
func TestAStopMeantForAnEarlierSessionDoesNotCallOffTheRestartOfAClaimedStandby(t *testing.T) {
	t.Parallel()
	claimed := strings.Replace(downable, `"t_up":1000`, `"t_up":1000,"standby":{"claimed_at":1800,"claim_bundle_id":"com.example.a"}`, 1)
	box := restartBox(t, claimed)
	d := newDown(t, map[string]string{"d1": claimed}).down()
	d.ups = &launches{}
	box.relaunch.Down = d
	stop := box.relaunch.Stop
	box.relaunch.Stop = func(ctx context.Context, r *service.Request) (service.Reply, error) {
		reply, err := stop(ctx, r)
		var out strings.Builder
		c := &service.Request{Caller: service.Caller{Principal: member}, Stdout: &out, Output: wire.OutputJSON, Args: downArgs(t, `{"started_before":1500}`), Device: "d1"}
		if _, derr := d.Handle(ctx, c); derr != nil {
			t.Fatal(derr)
		}
		return reply, err
	}
	out, answer := relaunchedOn(t, box.relaunch, "d1")
	if strings.Join(box.steps, " ") != "down up" || answer["restarted"] != true {
		t.Fatalf("steps %v: %s", box.steps, out)
	}
}

// The restart's own down is the core's `down` verb: it must not call off the restart that sent it.
func TestARestartsOwnDownCallsNothingOff(t *testing.T) {
	t.Parallel()
	box, _, _ := besideADown(t)
	stop := box.relaunch.Down.Handle
	box.relaunch.Stop = func(ctx context.Context, r *service.Request) (service.Reply, error) {
		box.steps = append(box.steps, "down")
		return stop(ctx, r)
	}
	out, answer := relaunchedOn(t, box.relaunch, "d1")
	if strings.Join(box.steps, " ") != "down up" || answer["restarted"] != true {
		t.Fatalf("steps %v: %s", box.steps, out)
	}
}

// An agent's relaunch of a device its session does not hold starts it again without taking it: the new launch claims nothing,
// so the session's end does not stop a device a person started. A device the session holds renews its claim.
func TestARestartLeavesCustodyAsItWas(t *testing.T) {
	t.Parallel()
	for role, want := range map[string]int{"": 0, "started": 1} {
		box := restartBox(t, restartable)
		claims, up := 0, box.relaunch.Up
		box.relaunch.Up = func(ctx context.Context, r *service.Request) (service.Reply, error) {
			if _, f := r.ClaimStarted(string(r.Device), true); f != nil { // as `up` does for a stopped device
				t.Fatal(f)
			}
			return up(ctx, r)
		}
		c := relaunchCall(t, "d1")
		c.RunOwnerOnly, c.Session = true, "agent1"
		c.SetCustody(func(string, string) (string, string, bool) { return role, "", true },
			func(string, *agentsession.Started) error { claims++; return nil }, nil, nil)
		if _, err := box.relaunch.Handle(t.Context(), c); err != nil {
			t.Fatal(err)
		}
		if strings.Join(box.steps, " ") != "down up" || claims != want {
			t.Fatalf("role %q: steps %v, %d claims, want %d", role, box.steps, claims, want)
		}
	}
}

func relaunchCall(t *testing.T, device string) *service.Request {
	t.Helper()
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	args, err := service.NativeDecoders(&cat)["relaunch"]([]byte(`{}`))
	if err != nil {
		t.Fatal(err)
	}
	return &service.Request{Output: wire.OutputJSON, Stdout: &strings.Builder{}, Stderr: &strings.Builder{}, Args: args, Device: wire.DeviceID(device)}
}

// A caller that goes before the stop changes nothing; one that goes once it was asked still gets its device back.
func TestACallerThatGoesDoesNotLeaveARestartHalfDone(t *testing.T) {
	t.Parallel()
	for _, early := range []bool{true, false} {
		box := restartBox(t, restartable)
		ctx, cancel := context.WithCancel(t.Context())
		t.Cleanup(cancel)
		stop, up := box.relaunch.Stop, box.relaunch.Up
		box.relaunch.Stop = func(inner context.Context, r *service.Request) (service.Reply, error) {
			cancel()
			if inner.Err() != nil {
				return service.Reply{}, inner.Err()
			}
			return stop(inner, r)
		}
		box.relaunch.Up = func(inner context.Context, r *service.Request) (service.Reply, error) {
			if inner.Err() != nil {
				return service.Reply{}, inner.Err()
			}
			return up(inner, r)
		}
		want := "down up"
		if early {
			cancel()
			want = ""
		}
		if _, err := box.relaunch.Handle(ctx, relaunchCall(t, "d1")); err != nil {
			t.Fatal(err)
		}
		if got := strings.Join(box.steps, " "); got != want {
			t.Fatalf("early %v: steps %q, want %q", early, got, want)
		}
	}
}

// A stop that does not finish goes on by itself: the answer says how to get the device back.
func TestARestartWhoseDownDoesNotFinishSaysHowToRecover(t *testing.T) {
	t.Parallel()
	box := restartBox(t, restartable)
	box.downSays = `{"ok":false,"error":"timeout","message":"still tearing down"}`
	out, answer := relaunchedOn(t, box.relaunch, "phone2")
	next, _ := answer["next"].(string)
	if strings.Join(box.steps, " ") != "down" || !strings.Contains(out, "goes on by itself") ||
		next != "frostline --device phone2 status" || fmt.Sprint(answer["or"]) != "[frostline --device phone2 up Demo]" {
		t.Fatalf("steps %v: %s", box.steps, out)
	}
}

// A restart that finds the stop did not save the app's data starts nothing: the new launch would run on an older copy, and the
// answer would still say the app's data is the same.
func TestARestartDoesNotStartOnDataTheStopCouldNotSave(t *testing.T) {
	t.Parallel()
	for name, c := range map[string]struct {
		want, why, says     string
		saved, clear, unset bool
	}{
		"saved":           {saved: true, want: "down up"},
		"not saved":       {want: "down", why: "no space left on device", says: "last save is lost"},
		"restore skipped": {want: "down", why: "the restore was skipped (it did not fit)", says: "started without all of the app's saved data"},
		"not asked":       {unset: true, want: "down up"},
		"a clear anyway":  {clear: true, want: "down up"},
	} {
		box := restartBox(t, restartable)
		var asked []string
		if !c.unset {
			box.relaunch.Down.FinalSave = func(_ context.Context, run string) (bool, string) {
				asked = append(asked, run)
				return c.saved, c.why
			}
		}
		request := relaunchCall(t, "d1")
		if c.clear {
			cat, err := schema.Commands()
			if err != nil {
				t.Fatal(err)
			}
			args, err := service.NativeDecoders(&cat)["relaunch"]([]byte(`{"clear_state":true}`))
			if err != nil {
				t.Fatal(err)
			}
			request.Args = args
		}
		var out strings.Builder
		request.Stdout = &out
		if _, err := box.relaunch.Handle(t.Context(), request); err != nil {
			t.Fatal(err)
		}
		if got := strings.Join(box.steps, " "); got != c.want {
			t.Fatalf("%s: steps %q, want %q: %s", name, got, c.want, out.String())
		}
		if c.want == "down" && (!strings.Contains(out.String(), c.why) || !strings.Contains(out.String(), c.says) || !strings.Contains(out.String(), "nothing was started") ||
			!strings.Contains(out.String(), "frostline --device d1 up Demo") || len(asked) != 1 || asked[0] != "/s/runs/r1") {
			t.Fatalf("%s: asked %v: %s", name, asked, out.String())
		}
		if c.clear && len(asked) != 0 {
			t.Fatalf("%s: the save of data about to be erased was asked", name)
		}
	}
}

// mergeLog is a session store that keeps every merge and how many launch steps were still pending when it came.
type mergeLog struct {
	appRecord
	up      *Up
	merges  []string
	pending []int
}

func (m *mergeLog) Merge(_ context.Context, _ string, doc []byte, fields []string, _ map[string]json.RawMessage) (bool, error) {
	m.merges = append(m.merges, strings.Join(fields, ",")+" "+string(doc))
	m.pending = append(m.pending, len(m.up.ups.pending))
	return true, nil
}

type bootProbe struct {
	*fake.Runtime
	during func()
}

func (b *bootProbe) Boot(context.Context, ports.RunAs, *ports.BootSpec) (ports.Launch, error) {
	b.during()
	return ports.Launch{Session: "s2", Done: ports.Report{"ok": json.RawMessage(`true`), "session": json.RawMessage(`"s2"`)}}, nil
}

// The up of a restart is the launch it replaced, continued: a stop meant for that one (a session's keeper, --started-before) must
// cancel it while it starts and find the new record saying so, or the session's end leaves the device running.
func TestTheUpOfARestartContinuesTheLaunchItReplaced(t *testing.T) {
	t.Parallel()
	log := &mergeLog{appRecord: appRecord{doc: `{"id":"s2","app":{"bundle_id":"com.example.a","source":"/apps/A.app"}}`}}
	var began time.Time
	h := &Up{Sessions: log, Reads: Reads{WebGL: &savedWebGL{rows: map[string]bool{"com.example.a": true}}}, ups: &launches{}}
	log.up = h
	h.Runtime = &bootProbe{Runtime: &fake.Runtime{}, during: func() { began = h.ups.pending[0].began }}
	c := &service.Request{Output: wire.OutputJSON, Stdout: &strings.Builder{}, Stderr: &strings.Builder{}, Args: upArgs(t), Device: "d1"}
	if _, err := h.Handle(service.Continuing(t.Context(), service.Continued{Since: 1000, Sessions: []string{"s1", "s0"}}), c); err != nil {
		t.Fatal(err)
	}
	if !began.Equal(time.Unix(1000, 0)) {
		t.Fatalf("the launch was pending since %v", began)
	}
	if len(log.merges) == 0 || !strings.Contains(log.merges[0], `"continues_t_up":1000`) || !strings.Contains(log.merges[0], `"continues_sessions":["s1","s0"]`) || !strings.Contains(log.merges[0], `"id":"s2"`) || log.pending[0] != 1 {
		t.Fatalf("merges %q, pending then %v", log.merges, log.pending)
	}
	if last := log.merges[len(log.merges)-1]; len(log.merges) < 3 || !strings.Contains(last, "continues_t_up") { // again after what the launch itself wrote
		t.Fatalf("the record was not written again after the launch's own writes: %q", log.merges)
	}
	log.merges = nil
	if _, err := h.Handle(t.Context(), c); err != nil {
		t.Fatal(err)
	}
	for _, m := range log.merges {
		if strings.Contains(m, "continues_t_up") || strings.Contains(m, "continues_sessions") {
			t.Fatalf("an ordinary up said it continues a launch: %q", m)
		}
	}
}

// The up of a restart is told when the launch it continues began: the record's up, or what that one itself continued.
func TestARestartTellsItsUpWhenTheLaunchItContinuesBegan(t *testing.T) {
	t.Parallel()
	for name, c := range map[string]struct {
		record  string
		lineage []string
		want    float64
	}{
		"a launch":           {downable, []string{"s1"}, 1000},
		"a claimed standby":  {strings.Replace(downable, `"t_up":1000`, `"t_up":1000,"standby":{"claimed_at":1800}`, 1), []string{"s1"}, 1800},
		"an unclaimed one":   {strings.Replace(downable, `"t_up":1000`, `"t_up":1000,"standby":false`, 1), []string{"s1"}, 1000},
		"a restarted launch": {strings.Replace(downable, `"t_up":1000`, `"t_up":1800,"continues_t_up":500,"continues_sessions":["s0"]`, 1), []string{"s1", "s0"}, 500},
	} {
		box := restartBox(t, c.record)
		out, _ := relaunchedOn(t, box.relaunch, "d1")
		if box.upSince != c.want || !slices.Equal(box.lineage, c.lineage) {
			t.Fatalf("%s: the up was told %v %v, want %v %v: %s", name, box.upSince, box.lineage, c.want, c.lineage, out)
		}
	}
}

// A down that names a launch the relaunched one took the place of (open-url's switch, an earlier restart) calls the restart
// off, as it would stop that launch (DownMismatch); one that names another session does not.
func TestADownNamingALaunchItTookThePlaceOfCallsTheRestartOff(t *testing.T) {
	t.Parallel()
	l := &launches{}
	r := l.restarting("d1")
	l.callOff(lifecycle.DownAsk{Session: "ou-T"}, func(string) bool { return true })
	if l.calledOff(r, []string{"s2"}) {
		t.Fatal("a down of another session called the restart off")
	}
	if !l.calledOff(r, []string{"s2", "s1", "ou-T"}) || !l.restarted(r, []string{"s2", "s1", "ou-T"}) {
		t.Fatal("a down of the launch it took the place of did not call the restart off")
	}
}

func TestARelaunchSaysWhatItReplaced(t *testing.T) {
	t.Parallel()
	for _, c := range []struct {
		answer map[string]any
		want   string
	}{
		{map[string]any{"relaunch_s": 2.0}, " Relaunched  (2 s)"},
		{map[string]any{"relaunch_s": 2.0, "replaced": "app", "why": "same"}, " Relaunched the app  (2 s)"},
		{map[string]any{"relaunch_s": 2.0, "replaced": "services", "why": "Info.plist or a translation of it changed"},
			" Relaunched the app and the device's services  (2 s)\n  Info.plist or a translation of it changed"},
		{map[string]any{"relaunch_s": 9.0, "replaced": "device", "restarted": true, "why": "WebGL"}, " Restarted the device  (9 s)"},
		{map[string]any{"relaunch_s": 5.0, "replaced": "app", "app_ended": "the app (pid 7) exited at its start (SIGTRAP); it runs again"},
			" Relaunched the app  (5 s)\n  the app (pid 7) exited at its start (SIGTRAP); it runs again\n  Next:  frostline logs --native\n  Hint:  what the first one said"},
	} {
		if got := strings.Join(relaunchLines(status.Marks{}, c.answer), "\n"); got != c.want {
			t.Errorf("got %q, want %q", got, c.want)
		}
	}
}
