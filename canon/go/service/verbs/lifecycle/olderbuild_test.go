package lifecycleverbs

import (
	"io"
	"strings"
	"testing"

	"frostline/api/wire"
	"frostline/ports"
	"frostline/ports/fake"
	"frostline/service"
)

// Somebody changed the code, built it and calls up again while the device still runs the build of before. That up starts nothing, so it says
// which build is on the screen and how to get the other one: a person in the refusal, a script in the answer `already`.
func TestUpOnARunningDeviceSaysThatItsBuildIsOlder(t *testing.T) {
	const (
		runs  = "mia-1 runs build aaaaaaaaaaaa of Runner, and bbbbbbbbbbbb is filed now; to start that one: "
		again = runs + "frostline --device mia-1 down, then this up again"
		busy  = "Runner is already running on device mia-1."
	)
	for name, tc := range map[string]struct {
		device         string // "mia-1" for ""
		words          string // of the call, `{"target":"Runner"}` for ""
		filed, sig     string // what is filed now: mine, with sigNow, for ""
		state, variant string // of the session
		refused        string // the class of the refusal, "busy" for ""
		want           string
		ownPath        string // where the app came from, the registry for ""
		byFolder       bool   // the call gave a folder, which was filed at the app's path
		script         bool   // a script's call: it is answered `already`
	}{
		"by its name":                {want: again},
		"by its folder":              {words: `{"target":"/home/mia/build/App.app"}`, byFolder: true, want: again},
		"by its bundle id":           {words: `{"target":"dev.test.mine"}`, want: again},
		"by its name in lower case":  {words: `{"target":"runner.app"}`, want: again},
		"with --dev":                 {variant: "instantnav+device", want: runs + "frostline --device mia-1 relaunch --app Runner"},
		"without --device":           {device: soloKey, want: strings.NewReplacer("mia-1 runs", "the device runs", "--device mia-1 ", "").Replace(again)},
		"a script":                   {script: true, want: runs + "d.down(), then this up again"},
		"a script on a --dev device": {script: true, variant: "device", want: runs + "d.down(), then this up again"},
		"the same build":             {sig: sigThen},
		"a script, the same build":   {script: true, sig: sigThen},
		"another app has the name":   {filed: "dev.test.other"},
		"another app was asked for":  {words: `{"target":"Shop"}`},
		"the session has ended":      {state: "ended"},
		"refused for something else": {refused: "usage"},
		"no copy is recorded":        {ownPath: "/usr/lib/Preferences.app"},
	} {
		t.Run(name, func(t *testing.T) {
			or := func(value, otherwise string) string {
				if value == "" {
					return otherwise
				}
				return value
			}
			store := filedAs(or(tc.filed, mine.Bundle), 200)
			store.sig = or(tc.sig, sigNow)
			w, h := buildWorld(t, store)
			key := or(tc.device, "mia-1")
			app := appOf(mine.Bundle, sigThen)
			app["dir"], app["receipt_sha256"], app["source"] = mine.Copy, mine.Receipt, or(tc.ownPath, mine.Path)
			w.put(key, rec("live", map[string]any{"device": key, "app": app, "state": or(tc.state, "ready"), "variant": tc.variant}))
			h.Runtime = &fake.Runtime{BootFn: func(ports.RunAs, *ports.BootSpec) (ports.Launch, error) {
				if tc.script {
					return ports.Launch{Done: fake.ReportOf(`{"ok":true,"already":true,"state":"ready","device":"` + key + `"}`)}, nil
				}
				return ports.Launch{}, &ports.StopFailure{Class: or(tc.refused, "busy"), Message: busy}
			}}
			ctx := t.Context()
			if tc.byFolder {
				own := mine
				own.Filed = "filed-now"
				ctx = startingOwn(ctx, &own)
			}
			var out strings.Builder
			c := &service.Request{Caller: service.Caller{Principal: member}, Args: addArgs0(t, "up", or(tc.words, `{"target":"Runner"}`)), Stdout: &out,
				Stderr: io.Discard, Output: wire.OutputHuman}
			c.RunOwnerOnly = tc.script
			if key != soloKey {
				c.Device = wire.DeviceID(key)
			}
			reply, err := h.Handle(ctx, c)
			if err != nil {
				t.Fatal(err)
			}
			if tc.script {
				if said := strings.Contains(out.String(), "\n  Build       "); reply.Err != nil || said != (tc.want != "") || !strings.Contains(out.String(), tc.want) {
					t.Fatalf("%+v\n%s", reply.Err, out.String())
				}
			} else {
				want := busy
				if tc.want != "" {
					want += " " + tc.want + "."
				}
				if reply.Err == nil || reply.Err.Message != want {
					t.Fatalf("%+v", reply.Err)
				}
			}
			if len(store.let) != store.held {
				t.Fatalf("held %d, let go %v", store.held, store.let)
			}
		})
	}
}
