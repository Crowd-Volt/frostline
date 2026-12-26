package observeverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"slices"
	"strings"
	"syscall"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/domain/model"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

func TestHomeSendsTheAppToTheBackgroundAndNamesTheWayBack(t *testing.T) {
	t.Parallel()
	device := toolDevice(nil)
	got := newRig(device).serve(t, "device home", `{}`)
	if !got.flag("ok") || !got.flag("background") || got.str("next") != "frostline --device d1 device foreground" || got.code != 0 {
		t.Fatalf("answer %s", got.stdout)
	}
	if !slices.Equal(device.scenes, []bool{false}) || len(device.asked) != 0 {
		t.Fatalf("scene requests %v, observer asked %v", device.scenes, device.asked)
	}
}

// windowDevice is a device whose app names its key window's context, as it does once it is back in the foreground.
func windowDevice() *fakeDevice {
	return toolDevice(map[string]string{"window-context": `{"status":"ok","context":3939755087}`})
}

func TestHomeForBringsTheAppBackAndSaysAFrameReturned(t *testing.T) {
	t.Parallel()
	device := windowDevice()
	device.presented = []ports.Presented{{Count: 4}, {Count: 5}}
	got := newRig(device).serve(t, "device home", `{"seconds": 0.01}`)
	if !got.flag("ok") || !got.flag("background") || !got.flag("foreground") || !got.flag("frame_returned") || got.code != 0 {
		t.Fatalf("answer %s", got.stdout)
	}
	if !slices.Equal(device.scenes, []bool{false, true}) {
		t.Fatalf("scene requests %v, want background then foreground", device.scenes)
	}
	still := windowDevice()
	still.presented = []ports.Presented{{Count: 4}}
	if quiet := newRig(still).serve(t, "device home", `{"seconds": 0.01}`); !quiet.flag("ok") || quiet.flag("frame_returned") {
		t.Fatalf("no new frame: %s", quiet.stdout)
	}
}

func TestHomeForIsBounded(t *testing.T) {
	t.Parallel()
	for _, seconds := range []string{"0", "-1", "121"} {
		device := toolDevice(nil)
		got := newRig(device).serve(t, "device home", `{"seconds": `+seconds+`}`)
		if got.flag("ok") || got.str("error") != "usage" || len(device.scenes) != 0 {
			t.Errorf("--for %s: %s (scenes %v)", seconds, got.stdout, device.scenes)
		}
	}
}

func TestForegroundBringsTheAppBack(t *testing.T) {
	t.Parallel()
	device := windowDevice()
	device.presented = []ports.Presented{{Count: 9}, {Count: 10}}
	got := newRig(device).serve(t, "device foreground", `{}`)
	if !got.flag("ok") || !got.flag("foreground") || !got.flag("frame_returned") || !slices.Equal(device.scenes, []bool{true}) {
		t.Fatalf("answer %s scenes %v", got.stdout, device.scenes)
	}
	// UIKit gave the window a new context on the way back: input goes to it from now on
	if !slices.Equal(device.asked, []string{"window-context "}) || !slices.Equal(device.retargeted, []uint32{3939755087}) {
		t.Fatalf("asked %v, retargeted %v", device.asked, device.retargeted)
	}
}

// A frame can land before UIKit makes the returning scene's window key: the app is asked again until it names one.
func TestForegroundWaitsForTheKeyWindow(t *testing.T) {
	t.Parallel()
	device := windowDevice()
	none := `{"status":"none","context":0}`
	device.windows = []string{none, none, `{"status":"ok","context":3939755087}`}
	got := newRig(device).serve(t, "device foreground", `{}`)
	if !got.flag("ok") || len(device.asked) != 3 || !slices.Equal(device.retargeted, []uint32{3939755087}) {
		t.Fatalf("answer %s, asked %v, retargeted %v", got.stdout, device.asked, device.retargeted)
	}
}

func TestForegroundSaysWhenInputCannotFollowTheApp(t *testing.T) {
	t.Parallel()
	for name, answer := range map[string]string{"no key window": `{"status":"none","context":0}`, "not json": `{`, "zero": `{"status":"ok","context":0}`} {
		device := toolDevice(map[string]string{"window-context": answer})
		got := newRig(device).serve(t, "device foreground", `{}`)
		if got.flag("ok") || got.str("error") != "device-failed" || got.str("next") != "frostline --device d1 device foreground" || len(device.retargeted) != 0 {
			t.Errorf("%s: %s (retargeted %v)", name, got.stdout, device.retargeted)
		}
		if asks := len(device.asked); name == "no key window" && asks != int(keyWindowWait/keyWindowPoll)+1 || name != "no key window" && asks != 1 {
			t.Errorf("%s: asked %d times", name, asks) // none is asked again for keyWindowWait; any other answer once
		}
	}
	device := windowDevice()
	device.retargetErr = errors.New("lock held")
	if got := newRig(device).serve(t, "device foreground", `{}`); got.flag("ok") || !strings.Contains(got.str("message"), "lock held") ||
		got.str("next") != "frostline --device d1 device foreground" {
		t.Fatalf("a failed rewrite: %s", got.stdout)
	}
}

func TestSceneRefusalsSayWhy(t *testing.T) {
	t.Parallel()
	cases := map[string]struct {
		err   error
		code  string
		says  string
		errno int
	}{
		"old kit, no follower": {err: &ports.ReadError{Kind: ports.ReadTimedOut}, code: "unsupported", says: "did not answer"},
		"no Home path":         {errno: int(syscall.ENOSYS), code: "unsupported", says: "no Home path"},
		"scene not up":         {errno: int(syscall.EAGAIN), code: "device-failed", says: "not up yet"},
		"other errno":          {errno: int(syscall.EPROTO), code: "device-failed", says: "errno"},
		"no session":           {err: &ports.ReadError{Kind: ports.ReadNoSession}, code: "no-session", says: "no current device session"},
		"plain failure":        {err: errors.New("boom"), code: "device-failed", says: "boom"},
	}
	for name, c := range cases {
		device := toolDevice(nil)
		device.sceneErr, device.errno = c.err, c.errno
		got := newRig(device).serve(t, "device home", `{}`)
		if got.flag("ok") || got.str("error") != c.code || !strings.Contains(got.str("message"), c.says) {
			t.Errorf("%s: %s, want %s naming %q", name, got.stdout, c.code, c.says)
		}
	}
}

// A device that was put away after its app had ended: every command that acts on the device says so, in the words of a tap.
func TestDeviceCommandsSayWhyNothingRuns(t *testing.T) {
	t.Parallel()
	w := olderWorld()
	w.Sessions["put away"] = json.RawMessage(`{"id": "s1", "state": "ended", "reason": "app exited", "ended": 1798182415.4, "run": "/r/s1", "app": {"display": "Hello"},
		"app_exit": {"pid": 7, "observed_at": "2026-12-25T07:05:48Z", "exit_signal": "SIGTRAP"}}`)
	for verb, args := range map[string]string{"device home": `{}`, "device open-url": `{"url":"hello://there"}`, "device lock": `{}`, "net": `{"action":"probe","url":"https://api.example.test"}`} {
		rig := newRig(nil)
		rig.down = &worldHost{w: w, session: "put away"}
		got := rig.serve(t, verb, args)
		if got.code != 3 || got.str("error") != "no-session" || got.str("why") != "app-ended" || got.str("next") != "frostline --device d1 autopsy" ||
			got.str("message") != "no app is running: Hello ended at 07:05:48 UTC (SIGTRAP); nobody started it again, and its device was put away 67 s later" {
			t.Errorf("%s: %d %s", verb, got.code, got.stdout)
		}
	}
}

// So do a wait and an expectation, which look at its screen.
func TestAWaitAndAnExpectationSayWhyNothingRuns(t *testing.T) {
	t.Parallel()
	w := olderWorld()
	w.Sessions["put away"] = json.RawMessage(`{"id": "s1", "state": "ended", "reason": "app exited", "app": {"display": "Hello"}, "app_exit": {"pid": 7, "exit_signal": "SIGTRAP"}}`)
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	for verb, c := range map[string][2]string{"wait-for": {"wait", `{"label":"Done","timeout":5}`}, "wait-stable": {"wait", `{"still":true,"timeout":5}`},
		"expect": {"expect", `{"visible":["Done"],"timeout":5}`}} {
		args, err := service.SchemaDecoder(&cat, c[0])([]byte(c[1]))
		if err != nil {
			t.Fatal(err)
		}
		verbs := &Verbs{Logs: &worldHost{w: w, session: "put away"}, Clock: (&fakeClock{now: time.Unix(1000, 0)}).Clock(),
			Open: func(context.Context, model.DeviceID) (ports.Observer, error) {
				return nil, &ports.ReadError{Kind: ports.ReadNoSession}
			}}
		var out bytes.Buffer
		reply, _ := verbs.handler(verb)(t.Context(), &service.Request{Verb: wire.VerbName(verb), Args: args, Stdout: &out, Stderr: &bytes.Buffer{},
			Reply: wire.ReplyText, Output: wire.OutputJSON, Commit: func() error { return nil }, Device: "d1"})
		var said map[string]any
		if json.Unmarshal(out.Bytes(), &said) != nil || reply.Code != 3 || said["error"] != "no-session" || said["why"] != "app-ended" ||
			said["message"] != "no app is running: Hello ended (SIGTRAP); nobody started it again, and its device was put away" {
			t.Errorf("%s: %d %s", verb, reply.Code, out.String())
		}
	}
}

func TestSceneVerbsLeaveAnExitedAppAlone(t *testing.T) {
	t.Parallel()
	for _, verb := range []string{"device home", "device foreground"} {
		device := toolDevice(nil)
		device.exited = true
		got := newRig(device).serve(t, verb, `{}`)
		if got.flag("ok") || len(device.scenes) != 0 || device.closed != 1 {
			t.Errorf("%s: %s (scenes %v, closed %d)", verb, got.stdout, device.scenes, device.closed)
		}
	}
}

// While `device home` holds the app in the background, a screen read, both waits and expect refuse before anything is asked of the app:
// the display does not show it, and an agent must not judge or tap a frame that is not the app's.
func TestReadsAndWaitsRefuseWhileTheAppIsInTheBackground(t *testing.T) {
	t.Parallel()
	o := &fakeObserver{background: true, screens: []ports.Screen{screenOf(on(1, "Done", 200, 300))}}
	for verb, args := range map[string]string{"wait-for": `{"label":"Done","timeout":5}`, "wait-stable": `{"timeout":5,}`,
		"expect": `{"visible":["Done"],"timeout":5}`} { // the app keeps drawing its tree in the background: expect would pass on it
		got := serve(t, o, verb, args)
		if got.flag("ok") || got.str("error") != "busy" || got.str("next") != "frostline device foreground" ||
			!strings.Contains(got.str("message"), "background") {
			t.Errorf("%s: %s", verb, got.stdout)
		}
	}
	verbs := &Verbs{Open: func(context.Context, model.DeviceID) (ports.Observer, error) { return o, nil }, Clock: (&fakeClock{}).Clock()}
	var out bytes.Buffer
	call := &service.Request{Verb: "look", Stdout: &out, Stderr: &bytes.Buffer{}, Reply: wire.ReplyText, Output: wire.OutputJSON,
		Commit: func() error { return nil }}
	if _, refused := verbs.AppGone(t.Context(), call, "look"); !refused || !strings.Contains(out.String(), "device foreground") {
		t.Fatalf("look: refused=%v %s", refused, out.String())
	}
	if o.reads != 0 {
		t.Fatalf("the app was read %d times", o.reads)
	}
	o.background = false
	if _, refused := verbs.AppGone(t.Context(), call, "look"); refused {
		t.Fatal("a foreground app's look was refused")
	}
}

// A cut-off `home --for` (Ctrl-C, an MCP cancel, --deadline) brings the app back with its input retargeted, as the timer's end
// does: the stale window context is the bug the return fixes. When the return fails, the answer names it.
func TestCutOffHomeForBringsTheAppBackWithItsInput(t *testing.T) {
	t.Parallel()
	device := windowDevice()
	device.presented = []ports.Presented{{Count: 4}, {Count: 5}}
	rig := newRig(device)
	ctx, cancel := context.WithCancel(t.Context())
	rig.ctx = ctx
	time.AfterFunc(50*time.Millisecond, cancel)
	got := rig.serve(t, "device home", `{"seconds": 60}`)
	if got.flag("ok") || got.str("error") != "timeout" || got.str("next") != "frostline --device d1 device foreground" ||
		!strings.Contains(got.str("message"), "brought back") {
		t.Fatalf("answer %s", got.stdout)
	}
	if !slices.Equal(device.scenes, []bool{false, true}) || !slices.Equal(device.retargeted, []uint32{3939755087}) {
		t.Fatalf("scenes %v, retargeted %v: the app came back with its input on the old window", device.scenes, device.retargeted)
	}

	stuck := windowDevice()
	stuck.retargetErr = errors.New("lock held")
	rig = newRig(stuck)
	ctx, cancel = context.WithCancel(t.Context())
	rig.ctx = ctx
	time.AfterFunc(50*time.Millisecond, cancel)
	if got = rig.serve(t, "device home", `{"seconds": 60}`); got.flag("ok") || got.str("next") != "frostline --device d1 device foreground" ||
		!strings.Contains(got.str("message"), "bringing the app back failed") {
		t.Fatalf("a failed return: %s", got.stdout)
	}
}

// A cancel once the scene request is out does not stop the return: the frame wait and the retarget run on their own bound.
func TestCancelDuringTheReturnStillRetargetsTheInput(t *testing.T) {
	t.Parallel()
	device := windowDevice()
	device.presented = []ports.Presented{{Count: 4}, {Count: 5}}
	device.awaitBlock = 500 * time.Millisecond
	rig := newRig(device)
	ctx, cancel := context.WithCancel(t.Context())
	rig.ctx = ctx
	time.AfterFunc(200*time.Millisecond, cancel) // --for is over at 50 ms; this lands in the frame wait
	rig.serve(t, "device home", `{"seconds": 0.05}`)
	if !slices.Equal(device.scenes, []bool{false, true}) || !slices.Equal(device.retargeted, []uint32{3939755087}) {
		t.Fatalf("scenes %v, retargeted %v: a cancel in the frame wait left the input on the old window", device.scenes, device.retargeted)
	}
}

// A frame wait that fails still retargets the input first, and names the way back.
func TestFailedFrameWaitRetargetsBeforeItAnswers(t *testing.T) {
	t.Parallel()
	device := windowDevice()
	device.awaitErr = &ports.ReadError{Kind: ports.ReadTimedOut}
	got := newRig(device).serve(t, "device foreground", `{}`)
	if got.flag("ok") || got.str("next") != "frostline --device d1 device foreground" {
		t.Fatalf("answer %s", got.stdout)
	}
	if !slices.Equal(device.retargeted, []uint32{3939755087}) {
		t.Fatalf("retargeted %v: the frame wait's failure skipped the retarget", device.retargeted)
	}
}

// A cancel while the background request waits for its answer says the app may be in the background, and how to bring it back.
func TestCancelDuringTheHomeRequestNamesTheWayBack(t *testing.T) {
	t.Parallel()
	device := windowDevice()
	device.sceneBlock = true
	rig := newRig(device)
	ctx, cancel := context.WithCancel(t.Context())
	rig.ctx = ctx
	time.AfterFunc(50*time.Millisecond, cancel)
	got := rig.serve(t, "device home", `{}`)
	if got.flag("ok") || got.str("error") != "timeout" || got.str("next") != "frostline --device d1 device foreground" ||
		!strings.Contains(got.str("message"), "may be in the background") {
		t.Fatalf("answer %s", got.stdout)
	}
}
