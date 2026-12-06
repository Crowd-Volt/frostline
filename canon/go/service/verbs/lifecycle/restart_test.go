package lifecycleverbs

import (
	"context"
	"encoding/json"
	"strings"
	"testing"

	"frostline/api/wire"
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
	upFails  bool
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
		Up: func(_ context.Context, c *service.Request) (service.Reply, error) {
			box.steps = append(box.steps, "up")
			box.up, _ = typedArgs[schema.UpArgs](c.Args)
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
	if answer["restarted"] != true || answer["session"] != "s2" || gl["on"] != true || !strings.Contains(out, "took longer") {
		t.Fatalf("answered %s", out)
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
	box := restartBox(t, restartable)
	box.upFails = true
	out, answer := relaunchedOn(t, box.relaunch, "phone2")
	next, _ := answer["next"].(string)
	if answer["ok"] != false || !strings.Contains(out, "the device is down") || !strings.Contains(next, "frostline --device phone2 up Demo") {
		t.Fatalf("answered %s", out)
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
		"a secret": {`{"target":"Demo","app_arg":[{"secret":"TOKEN"}]}`, `{"up_words":{"webgl":"on"`, `"words":`},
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
		"while it stops":                  {"down", "d1", `{}`, "down their-down"},
		"while it starts":                 {"up", "d1", `{}`, "down up their-down down"},
		"of the old session, as a keeper": {"up", "d1", `{"session":"s1"}`, "down up their-down down"},
		"of all devices":                  {"down", "", `{"all":true}`, "down their-down"},
		"of all devices, none listed":     {"ended", "", `{"all":true}`, "down their-down"},
		"started before a time after it":  {"down", "d1", `{"started_before":99999999999}`, "down their-down"},
		"of another device":               {"down", "d2", `{}`, "down their-down up"},
		"of another session":              {"down", "d1", `{"session":"s0"}`, "down their-down up"},
		"of an unclaimed standby":         {"down", "d1", `{"unclaimed":true}`, "down their-down up"},
		"started before a time before it": {"down", "d1", `{"started_before":1000}`, "down their-down up"},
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
		!strings.Contains(next, "frostline --device phone2 status") || !strings.Contains(next, "frostline --device phone2 up Demo") {
		t.Fatalf("steps %v: %s", box.steps, out)
	}
}
