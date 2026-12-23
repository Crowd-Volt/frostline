package lifecycleverbs

import (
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
		at         int64
	}{
		"filed again since":       {mine.Bundle, "replay", "", 101},
		"filed before its launch": {mine.Bundle, "copy", "", 99},
		"another app since":       {"dev.test.other", "copy", "dev.test.other is filed as Runner now; this is the run's own app, dev.test.mine, from its copy", 101},
		"none under the name":     {"", "copy", "nothing is filed as Runner now; this is the run's own app, dev.test.mine, from its copy", 0},
	} {
		t.Run(name, func(t *testing.T) {
			w, h := buildWorld(t, filedAs(tc.filed, tc.at))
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
	for want, now := range map[string]struct{ filed, runs string }{
		"\n  Build       not the build of the run: the run had aaaaaaaaaaaa, Runner.app is bbbbbbbbbbbb now\n":             {mine.Bundle, sigNow},
		"\n  Build       dev.test.other is filed as Runner now; this is the run's own app, dev.test.mine, from its copy\n": {"dev.test.other", sigThen},
	} {
		store := filedAs(now.filed, 1)
		store.copies = map[string]string{mine.Copy: mine.Receipt}
		w, h := buildWorld(t, store)
		w.screens["mia-3"] = &fakeScreen{labels: []string{"Trail running shoes"}}
		h.Runtime = &stateBoot{Runtime: &fake.Runtime{}, boot: func(*ports.BootSpec) {
			w.put("mia-3", rec("fresh", map[string]any{"device": "mia-3", "app": appOf(mine.Bundle, now.runs)}))
		}}
		var out strings.Builder
		reply, err := h.Handle(t.Context(), &service.Request{Caller: service.Caller{Principal: member}, Args: addArgs0(t, "up", `{"state":"0123456789ab:success"}`),
			Stdout: &out, Stderr: io.Discard, Output: wire.OutputHuman, Device: "mia-3"})
		if err != nil || reply.Err != nil {
			t.Fatalf("%v %+v", err, reply.Err)
		}
		if !strings.Contains(out.String(), want) {
			t.Fatalf("%s", out.String())
		}
	}
}
