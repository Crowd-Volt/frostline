package lifecycleverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"maps"
	"slices"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/domain/lifecycle"
	"frostline/ports"
	"frostline/ports/fake"
	"frostline/service"
)

const (
	sigThen = "aaaaaaaaaaaaaaaa"
	sigNow  = "bbbbbbbbbbbbbbbb"
)

// filedAs is a registry that has an app of this bundle id at mine's path, filed at a unix time ("" for none).
func filedAs(bundle string, at int64) *fakeStore {
	s := &fakeStore{}
	if bundle != "" {
		s.now = map[string]*ports.AppAdded{mine.Path: {Info: &lifecycle.AppInfo{BundleID: &bundle}, Path: mine.Path, Build: "filed-now", At: time.Unix(at, 0),
			Release: func() { s.let = append(s.let, "filed-now") }}}
	}
	return s
}

func (s *fakeStore) CopyRuns(dir, _, runtime string, start ports.Starting) *ports.AppError {
	return s.CheckRuns(dir, runtime, start)
}

// buildWorld is a stateWorld whose run ran on mine, with the signature sigThen, and a registry.
func buildWorld(t *testing.T, store *fakeStore) (*stateWorld, *Up) {
	t.Helper()
	w := newStateWorld(t)
	doc, err := json.Marshal(map[string]any{"id": "0123456789ab", "file": "/home/mia/f/states.yaml", "root": "/home/mia/f", "app": "Runner", "steps": 7,
		"build": map[string]any{"source": mine.Path, "dir": mine.Copy, "receipt_sha256": mine.Receipt, "bundle_id": mine.Bundle, "signature": sigThen}})
	if err != nil {
		t.Fatal(err)
	}
	if err = w.runs.PutFlowRun(t.Context(), "0123456789ab", doc, flowTar(t)); err != nil {
		t.Fatal(err)
	}
	h := w.up()
	h.AppsDir, h.Add = "/state/apps", &Add{Store: store}
	return w, h
}

func appOf(bundle, signature string) map[string]any {
	return map[string]any{"source": mine.Path, "app_name": "Runner.app", "bundle_id": bundle, "signature": signature}
}

// People change their code and come back to the same place: an up --state on a device that runs nothing starts what is filed now under the
// run's app, and says when that is another build. Another app under the name is never started: the run's own copy is, while there is one.
func TestUpStateStartsWhatIsFiledNowOrTheRunsOwnBuild(t *testing.T) {
	left := map[string]string{mine.Copy: mine.Receipt}
	for name, tc := range map[string]struct {
		filed         string            // the bundle id under the name now
		copies        map[string]string // the copies that are left
		runs          string            // the signature of what the launch then runs
		build, copied string            // what the launch is given
		other         string            // reached.other_build
		own           string            // reached.own_copy
	}{
		"the build of the run":                {mine.Bundle, left, sigThen, "filed-now", "", "", ""},
		"built again":                         {mine.Bundle, left, sigNow, "filed-now", "", "not the build of the run: the run had aaaaaaaaaaaa, Runner.app is bbbbbbbbbbbb now", ""},
		"another app has the name":            {"dev.test.other", left, sigThen, "", mine.Copy, "", "dev.test.other is filed as Runner now; this is the run's own app, dev.test.mine, from its copy"},
		"no app has the name":                 {"", left, sigThen, "", mine.Copy, "", "nothing is filed as Runner now; this is the run's own app, dev.test.mine, from its copy"},
		"an older runtime names no signature": {mine.Bundle, nil, "", "filed-now", "", "", ""},
	} {
		t.Run(name, func(t *testing.T) {
			store := filedAs(tc.filed, 1)
			store.copies = tc.copies
			w, h := buildWorld(t, store)
			w.screens["mia-3"] = &fakeScreen{labels: []string{"Trail running shoes"}}
			var given []ports.BootSpec
			h.Runtime = &stateBoot{Runtime: &fake.Runtime{}, boot: func(spec *ports.BootSpec) {
				if given = append(given, *spec); slices.Contains(store.let, "filed-now") != (tc.build == "" && tc.filed != "") {
					t.Errorf("let go %v before the launch", store.let)
				}
				w.put("mia-3", rec("fresh", map[string]any{"device": "mia-3", "app": appOf(mine.Bundle, tc.runs)}))
			}}
			answer, reply := stateCall(t, h, "mia-3", `{"state":"0123456789ab:success"}`, nil)
			if reply.Err != nil || len(given) != 1 {
				t.Fatalf("%d launches, refused: %+v", len(given), reply.Err)
			}
			if got := given[0]; got.AppPath != mine.Path || got.AppBuild != tc.build || got.AppCopy != tc.copied || deref(got.Target) != "Runner" {
				t.Fatalf("started %q %q %q %q", got.AppPath, got.AppBuild, got.AppCopy, deref(got.Target))
			}
			if r := reachedOf(t, answer); str(r, "other_build") != tc.other || str(r, "own_copy") != tc.own {
				t.Fatalf("reached %v", r)
			}
			if len(store.let) == 0 { // the build it was given, let go once the launch had it
				t.Fatal("the build is held for good")
			}
			if slices.ContainsFunc(w.engine.got.Args, func(word string) bool { return strings.HasPrefix(word, "--app=") }) {
				t.Fatalf("the engine would look the name up: %q", w.engine.got.Args)
			}
		})
	}
}

// Another app has the name and the run's own build is gone: nothing is started, and the refusal names what lies there.
func TestUpStateRefusesAnotherAppUnderTheRunsName(t *testing.T) {
	for filed, want := range map[string]string{
		"dev.test.other": "flow run 0123456789ab ran dev.test.mine, but dev.test.other is filed as Runner now, and the build of the run is not on this machine any more; nothing was started",
		"":               "flow run 0123456789ab ran dev.test.mine, but nothing is filed as Runner now, and the build of the run is not on this machine any more; nothing was started",
	} {
		_, h := buildWorld(t, filedAs(filed, 1))
		h.Runtime = &stateBoot{Runtime: &fake.Runtime{}, boot: func(*ports.BootSpec) { t.Error("started") }}
		var out strings.Builder
		_, reply := stateCall(t, h, "mia-3", `{"state":"0123456789ab:success"}`, func(c *service.Request) { c.Stdout = &out })
		if reply.Err == nil || reply.Err.Message != want || strings.Contains(out.String(), `"filed_now":"dev.test.other"`) != (filed != "") {
			t.Fatalf("%+v %s", reply.Err, out.String())
		}
	}
}

// The run was on a later iOS, and another app has its name by now: its own copy is asked which iOS it needs before anything starts.
func TestUpStateAsksWhichIOSTheRunsCopyNeeds(t *testing.T) {
	for words, boots := range map[string]bool{"": false, `,"runtime":"26.5"`: false, `,"runtime":"99.0"`: true} {
		store := filedAs("dev.test.other", 1)
		store.copies, store.needs = map[string]string{mine.Copy: mine.Receipt}, map[string]string{mine.Copy: later}
		w, h := buildWorld(t, store)
		w.screens["mia-3"] = &fakeScreen{labels: []string{"Trail running shoes"}}
		h.Runtimes, h.Types = kitRuntimes, kitTypes
		booted := false
		h.Runtime = &stateBoot{Runtime: &fake.Runtime{}, boot: func(spec *ports.BootSpec) {
			if booted = true; deref(spec.Runtime) != later {
				t.Errorf("started on %q", deref(spec.Runtime))
			}
			w.put("mia-3", rec("fresh", map[string]any{"device": "mia-3", "app": appOf(mine.Bundle, sigThen)}))
		}}
		var out bytes.Buffer
		_, reply := stateCall(t, h, "mia-3", `{"state":"0123456789ab:success"`+words+`}`, func(c *service.Request) { c.Stdout = io.MultiWriter(c.Stdout, &out) })
		if booted != boots || (reply.Err == nil) != boots || !slices.Contains(store.let, mine.Copy) {
			t.Fatalf("%s: started %v, let go %v, %+v", words, booted, store.let, reply.Err)
		}
		if next := `"frostline --device mia-3 up --state 0123456789ab:success --runtime ` + later + `"`; !boots &&
			(reply.Err.Message != mine.Copy+" needs "+later+"." || !strings.Contains(out.String(), next)) {
			t.Fatalf("%s: %s", words, out.String())
		}
	}
}

// So is the build that is filed now, when it is still the same app: built again for a later iOS than the run's.
func TestUpStateAsksWhichIOSTheFiledBuildNeeds(t *testing.T) {
	for words, boots := range map[string]bool{"": false, `,"runtime":"99.0"`: true} {
		store := filedAs(mine.Bundle, 200)
		store.existing, store.needs = map[string]lifecycle.InstalledApp{"Runner": {}}, map[string]string{"Runner": later}
		w, h := buildWorld(t, store)
		w.screens["mia-3"] = &fakeScreen{labels: []string{"Trail running shoes"}}
		h.Runtimes, h.Types = kitRuntimes, kitTypes
		booted := false
		h.Runtime = &stateBoot{Runtime: &fake.Runtime{}, boot: func(*ports.BootSpec) {
			booted = true
			w.put("mia-3", rec("fresh", map[string]any{"device": "mia-3", "app": appOf(mine.Bundle, sigThen)}))
		}}
		var out bytes.Buffer
		_, reply := stateCall(t, h, "mia-3", `{"state":"0123456789ab:success"`+words+`}`, func(c *service.Request) { c.Stdout = io.MultiWriter(c.Stdout, &out) })
		if booted != boots || (reply.Err == nil) != boots || !slices.Contains(store.let, "filed-now") {
			t.Fatalf("%s: started %v, let go %v, %+v", words, booted, store.let, reply.Err)
		}
		if next := `"frostline --device mia-3 up --state 0123456789ab:success --runtime ` + later + `"`; !boots &&
			(reply.Err.Message != "Runner needs "+later+"." || !strings.Contains(out.String(), next)) {
			t.Fatalf("%s: %s", words, out.String())
		}
	}
}

// A device that runs already keeps its app: one that runs another app is refused, one that runs another build of it is told.
func TestUpStateOnARunningDeviceGoesByItsApp(t *testing.T) {
	w, h := buildWorld(t, filedAs(mine.Bundle, 1))
	w.screens["mia-1"] = &fakeScreen{labels: []string{"Trail running shoes"}}
	w.put("mia-1", rec("live", map[string]any{"device": "mia-1", "app": appOf("dev.test.other", sigNow)}))
	_, reply := stateCall(t, h, "mia-1", `{"state":"0123456789ab:success"}`, nil)
	if reply.Err == nil || reply.Err.Message != "device mia-1 runs dev.test.other, and flow run 0123456789ab ran dev.test.mine" {
		t.Fatalf("%+v", reply.Err)
	}
	w.put("mia-1", rec("live", map[string]any{"device": "mia-1", "app": appOf(mine.Bundle, sigNow)}))
	answer, reply := stateCall(t, h, "mia-1", `{"state":"0123456789ab:success"}`, nil)
	if reply.Err != nil || !strings.HasPrefix(str(reachedOf(t, answer), "other_build"), "not the build of the run: ") {
		t.Fatalf("%+v %v", reply.Err, answer)
	}
	// and when the flow does not get there with the changed app, the sentence says that too
	w.screens["mia-1"] = &fakeScreen{labels: []string{"Another screen"}}
	_, reply = stateCall(t, h, "mia-1", `{"state":"0123456789ab:success"}`, nil)
	if reply.Err == nil || !strings.HasSuffix(reply.Err.Message, "(not the build of the run: the run had aaaaaaaaaaaa, Runner.app is bbbbbbbbbbbb now)") {
		t.Fatalf("%+v", reply.Err)
	}
}

// A paused copy of the state runs the build it was launched with. When the app was filed again since, the caller may just have changed
// the code: the copy goes down and the flow replays on the new build. Another app under the name says nothing about the copy.
func TestUpStateTakesNoCopyOfAnOlderBuild(t *testing.T) {
	for name, tc := range map[string]struct {
		filed, via string
		own        string // reached.own_copy
		sig        string // of what is filed
		at         int64
	}{
		"filed again since":       {mine.Bundle, "replay", "", sigNow, 101},
		"filed before its launch": {mine.Bundle, "copy", "", sigNow, 99},
		"the same build since":    {mine.Bundle, "copy", "", sigThen, 101},
		"another app since":       {"dev.test.other", "copy", "dev.test.other is filed as Runner now; this is the run's own app, dev.test.mine, from its copy", sigNow, 101},
		"none under the name":     {"", "copy", "nothing is filed as Runner now; this is the run's own app, dev.test.mine, from its copy", "", 0},
	} {
		t.Run(name, func(t *testing.T) {
			store := filedAs(tc.filed, tc.at)
			store.sig = tc.sig
			w, h := buildWorld(t, store)
			w.screens["mia-1"] = &fakeScreen{labels: []string{"Trail running shoes"}}
			w.put("mia-1", rec("live", map[string]any{"device": "mia-1", "app": appOf(mine.Bundle, sigNow)}))
			w.copyAt("mia-1-c1", "copy1", "success", 6, "", rampHash(false))
			old := appOf(mine.Bundle, sigThen)
			maps.Copy(old, map[string]any{"dir": mine.Copy, "receipt_sha256": mine.Receipt})
			w.docs["mia-1-c1"]["app"], w.docs["mia-1-c1"]["t_up"] = old, 100.0
			answer, reply := stateCall(t, h, "mia-1", `{"state":"0123456789ab:success"}`, nil)
			if reply.Err != nil {
				t.Fatalf("refused: %+v", reply.Err)
			}
			r := reachedOf(t, answer)
			if r["via"] != tc.via || str(r, "own_copy") != tc.own {
				t.Fatalf("answer: %v", answer)
			}
			if tc.via == "copy" {
				if r["other_build"] != nil {
					t.Fatalf("the copy runs the run's build: %v", r)
				}
				return
			}
			if str(r, "fallback") != "copy mia-1-c1 was not taken: Runner was filed again since it was launched" || w.nextDown(t) != "mia-1-c1 copy1" {
				t.Fatalf("answer: %v", answer)
			}
		})
	}
}

// Somebody changed the code, built it and added it while the device of before still runs: a flow that starts the app anyway starts the new
// build, any other leaves the device as it is, and the answer says which build is on it and how to get the other one.
func TestUpStateGivesARunningDeviceTheBuildThatIsFiledNow(t *testing.T) {
	const runs = "mia-1 runs build aaaaaaaaaaaa of Runner, and bbbbbbbbbbbb is filed now"
	noLaunch := strings.Replace(parityFlow, "- launchApp\n", "- waitForAnimationToEnd\n", 1)
	other := strings.Replace(parityFlow, "- launchApp\n", "- launchApp: com.apple.Preferences\n", 1)
	cleared := strings.Replace(parityFlow, "- launchApp\n", "- launchApp:\n    clearState: true\n", 1)
	for name, tc := range map[string]struct {
		flow, filed, sig string // the flow, and what is filed now
		refuses, class   string // why the relaunch does not work
		want             string // reached.newer_build
		variant          string // what the device was started with
		needs            string // the iOS that the build needs
		started, dropped bool   // the new build was started; the flow is run without its own launch
		script           bool   // a script's call
	}{
		"built again":                    {flow: parityFlow, filed: mine.Bundle, sig: sigNow, started: true, dropped: true, want: "mia-1 ran build aaaaaaaaaaaa of Runner; started bbbbbbbbbbbb, which is filed now"},
		"a launch with words of its own": {flow: cleared, filed: mine.Bundle, sig: sigNow, started: true, want: "mia-1 ran build aaaaaaaaaaaa of Runner; started bbbbbbbbbbbb, which is filed now"},
		"the flow starts nothing":        {flow: noLaunch, filed: mine.Bundle, sig: sigNow, want: runs + "; to start that one, take the device down if you started it, then give this up again"},
		"the same with --dev":            {flow: noLaunch, filed: mine.Bundle, sig: sigNow, variant: "instantnav+device", want: runs + "; to start that one, if this device is yours: relaunch --app Runner"},
		"a script, on one with --dev":    {flow: noLaunch, filed: mine.Bundle, sig: sigNow, variant: "device", script: true, want: runs + "; to start that one: d.down(), then this up again"},
		"a script, no device host":       {flow: parityFlow, filed: mine.Bundle, sig: sigNow, script: true, refuses: "no device host", class: "usage", want: runs + "; a device takes a new build while it is up only when it was started with --dev; to start that one: d.down(), then this up again"},
		"the flow starts another app":    {flow: other, filed: mine.Bundle, sig: sigNow, variant: "services", want: runs + "; to start that one, if this device is yours: relaunch --app Runner"},
		"the device cannot be given it":  {flow: parityFlow, filed: mine.Bundle, sig: sigNow, refuses: "no device host", class: "usage", want: runs + "; a device takes a new build while it is up only when it was started with --dev; to start that one, take the device down if you started it, then give this up again"},
		"the build cannot be read":       {flow: parityFlow, filed: mine.Bundle, sig: sigNow, variant: "device", refuses: "no executable", class: "usage", want: runs + ", which this device cannot be given (no executable); to start that one, take the device down if you started it, then give this up again"},
		"a Metal app beside no Metal":    {flow: parityFlow, filed: mine.Bundle, sig: sigNow, refuses: "no Metal", class: "metal-mismatch", want: runs + ", which this device cannot be given (no Metal); to start that one, take the device down if you started it, then give this up again"},
		"it is for a later iOS": {flow: parityFlow, filed: mine.Bundle, sig: sigNow, variant: "device", needs: later, want: runs + ", which this device cannot be given (Runner needs " + later +
			"); to start that one, take the device down if you started it, then give this up again with --runtime " + later},
		"for a later iOS, no device host": {flow: parityFlow, filed: mine.Bundle, sig: sigNow, needs: later, script: true, want: runs + ", which this device cannot be given (Runner needs " + later +
			"); to start that one: d.down(), then this up again with --runtime " + later},
		"for a later iOS, starts nothing": {flow: noLaunch, filed: mine.Bundle, sig: sigNow, variant: "device", needs: later, want: runs + "; to start that one, take the device down if you started it, then give this up again with --runtime " + later},
		"for an iOS nothing here runs":    {flow: noLaunch, filed: mine.Bundle, sig: sigNow, variant: "device", needs: notSetUp, want: runs + "; to start that one: " + rebuildLower},
		"for the iOS of the device":       {flow: parityFlow, filed: mine.Bundle, sig: sigNow, variant: "device+runtime." + later, needs: later, started: true, dropped: true, want: "mia-1 ran build aaaaaaaaaaaa of Runner; started bbbbbbbbbbbb, which is filed now"},
		"the new build does not start":    {flow: parityFlow, filed: mine.Bundle, sig: sigNow, refuses: "the app crashed", class: "launch-failed", want: "build bbbbbbbbbbbb of Runner, which is filed now, did not start on mia-1: the app crashed"},
		"the same build, filed once more": {flow: parityFlow, filed: mine.Bundle, sig: sigThen},
		"another app has the name":        {flow: parityFlow, filed: "dev.test.other", sig: sigNow},
		"no app has the name":             {flow: parityFlow},
		"replaced while it is read":       {flow: parityFlow, filed: mine.Bundle},
	} {
		t.Run(name, func(t *testing.T) {
			store := filedAs(tc.filed, 200)
			store.sig, store.needs = tc.sig, map[string]string{"Runner": tc.needs}
			w, h := buildWorld(t, store)
			doc := w.runs.docs["0123456789ab"]
			if err := w.runs.PutFlowRun(t.Context(), "0123456789ab", doc, tarOfFlow(t, tc.flow)); err != nil {
				t.Fatal(err)
			}
			w.screens["mia-1"] = &fakeScreen{labels: []string{"Trail running shoes"}}
			app := appOf(mine.Bundle, sigThen)
			maps.Copy(app, map[string]any{"dir": mine.Copy, "receipt_sha256": mine.Receipt})
			w.put("mia-1", rec("live", map[string]any{"device": "mia-1", "app": app, "t_up": 100.0, "variant": tc.variant}))
			started := false
			relaunch := &Relaunch{Runtime: &fake.Runtime{RelaunchFn: func(as ports.RunAs, spec *ports.RelaunchSpec) (ports.Report, error) {
				if len(store.let) != 0 || w.engine.got != nil {
					t.Error("the build was let go, or the flow ran, before the launch")
				}
				if !tc.started && tc.needs != "" {
					t.Error("the device was given a build it cannot run")
				}
				if as.Device != "mia-1" || deref(spec.App) != "Runner" || spec.AppPath != mine.Path || spec.AppBuild != "filed-now" {
					t.Errorf("relaunched %+v %s", spec, as.Device)
				}
				if tc.refuses != "" {
					return fake.ReportOf(`{"ok":false,"error":"` + tc.class + `","message":"` + tc.refuses + `"}`), nil
				}
				started = true
				app["signature"] = tc.sig
				w.put("mia-1", rec("live", map[string]any{"device": "mia-1", "app": app, "t_up": 100.0}))
				return fake.ReportOf(`{"ok":true}`), nil
			}}}
			h.State.Relaunch, h.State.DecodeRelaunch = relaunch.Handle, w.up().State.DecodeRelaunch
			answer, reply := stateCall(t, h, "mia-1", `{"state":"0123456789ab:success"}`, func(c *service.Request) { c.RunOwnerOnly = tc.script })
			if tc.class == "launch-failed" {
				if reply.Err == nil || reply.Err.Message != tc.want || w.engine.got != nil || len(store.let) != 1 {
					t.Fatalf("%+v, let go %v", reply.Err, store.let)
				}
				return
			}
			if reply.Err != nil {
				t.Fatalf("refused: %+v", reply.Err)
			}
			r := reachedOf(t, answer)
			if str(r, "newer_build") != tc.want || started != tc.started {
				t.Fatalf("started %v, reached %v", started, r)
			}
			known := tc.filed == mine.Bundle && tc.sig != ""
			on := map[bool]string{true: tc.sig, false: sigThen}[tc.started]
			if got, _ := answer["build"].(map[string]any); (got != nil) != known ||
				known && (got["runs"] != on || got["filed"] != tc.sig || got["same"] != (on == tc.sig)) {
				t.Fatalf("build %v", got)
			}
			if (str(r, "other_build") != "") != tc.started {
				t.Fatalf("the run's build: %v", r)
			}
			if ran := tarFile(t, []byte(w.engine.tree), "states.yaml"); strings.Contains(ran, "- launchApp") == (tc.dropped || tc.flow == noLaunch) {
				t.Fatalf("the flow that ran: %s", ran)
			}
			if len(store.let) != store.held {
				t.Fatalf("let go: %v", store.let)
			}
		})
	}
}

// A kept run names the build its device ran when it ended.
func TestAFlowRunKeepsTheBuildItRanOn(t *testing.T) {
	kept := &memRuns{}
	engine := &engineAnswers{fakeFlows: fakeFlows{ran: ports.FlowRan{Started: true}}, answer: `{"ok": true}` + "\n"}
	_, _, err := keptFlowOf(t, kept, engine, flowFile+`}`, func(_ context.Context, device string) ([]byte, bool, error) {
		if device != "mia-1" || engine.got == nil {
			t.Errorf("read %s before the flow ran", device)
		}
		return []byte(`{` + runsMine + `}`), true, nil
	}, nil)
	if err != nil {
		t.Fatal(err)
	}
	for _, raw := range kept.docs {
		var run flowRun
		if json.Unmarshal(raw, &run) != nil || run.Build != mine {
			t.Fatalf("kept %s", raw)
		}
		return
	}
	t.Fatal("no run was kept")
}

// A person reads it too.
func TestUpSaysWhichBuildOfTheRunItStarted(t *testing.T) {
	for want, now := range map[string]struct{ filed, runs, on string }{
		"not the build of the run: the run had aaaaaaaaaaaa, Runner.app is bbbbbbbbbbbb now":             {mine.Bundle, sigNow, "mia-3"},
		"dev.test.other is filed as Runner now; this is the run's own app, dev.test.mine, from its copy": {"dev.test.other", sigThen, "mia-3"},
		"mia-1 runs build aaaaaaaaaaaa of Runner, and bbbbbbbbbbbb is filed now; to start that one, take the device down if you started it, then give this up again": {
			mine.Bundle, sigThen, "mia-1"},
	} {
		store := filedAs(now.filed, 1)
		store.copies, store.sig = map[string]string{mine.Copy: mine.Receipt}, sigNow
		w, h := buildWorld(t, store)
		w.screens[now.on] = &fakeScreen{labels: []string{"Trail running shoes"}}
		app := appOf(mine.Bundle, now.runs)
		maps.Copy(app, map[string]any{"dir": mine.Copy, "receipt_sha256": mine.Receipt})
		h.Runtime = &stateBoot{Runtime: &fake.Runtime{}, boot: func(*ports.BootSpec) {
			w.put(now.on, rec("fresh", map[string]any{"device": now.on, "app": app}))
		}}
		if now.on == "mia-1" { // it is up already
			w.put("mia-1", rec("live", map[string]any{"device": "mia-1", "app": app}))
		}
		var out strings.Builder
		reply, err := h.Handle(t.Context(), &service.Request{Caller: service.Caller{Principal: member}, Args: addArgs0(t, "up", `{"state":"0123456789ab:success"}`),
			Stdout: &out, Stderr: io.Discard, Output: wire.OutputHuman, Device: wire.DeviceID(now.on)})
		if err != nil || reply.Err != nil {
			t.Fatalf("%v %+v", err, reply.Err)
		}
		if !strings.Contains(out.String(), "\n  Build       "+want+"\n") {
			t.Fatalf("%s", out.String())
		}
	}
}
