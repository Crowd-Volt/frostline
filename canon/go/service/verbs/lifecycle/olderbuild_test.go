package lifecycleverbs

import (
	"cmp"
	"encoding/json"
	"io"
	"strings"
	"testing"

	"frostline/api/wire"
	domain "frostline/domain/lifecycle"
	"frostline/ports"
	"frostline/ports/fake"
	"frostline/service"
)

// Somebody changed the code, built it and calls up again while the device still runs the build of before. That up starts nothing, so it says
// which build is on the screen and how to get the other one: a person in the refusal, a script in the answer `already`.
func TestUpOnARunningDeviceSaysThatItsBuildIsOlder(t *testing.T) {
	const (
		runs  = "mia-1 runs build aaaaaaaaaaaa of Runner, and bbbbbbbbbbbb is filed now; to start that one"
		again = runs + ", take the device down if you started it, then give this up again"
		busy  = "Runner is already running on device mia-1."

		sigThird = "cccccccccccccccc"
		other    = "mia-1 runs build aaaaaaaaaaaa of Runner, and cccccccccccc is filed as Other now; to start that one"

		same = `{"runs":"` + sigThen + `","filed":"` + sigThen + `","same":true}`
	)
	for name, tc := range map[string]struct {
		device         string // "mia-1" for ""
		words          string // of the call, `{"target":"Runner"}` for ""
		filed, sig     string // what is filed now: mine, with sigNow, for ""
		state, variant string // of the session
		refused        string // the class of the refusal, "busy" for ""
		want           string
		differs        string // the signature that is filed, sigNow for "", in the field when want is given
		folder         string // what the folder was filed as, Runner for ""
		build          string // the answer's or refusal's field, `differ` when want is given, `same`, or none
		ownPath        string // where the app came from, the registry for ""
		listed         string // the registry's apps, name=display, "Runner=My Runner" for ""
		needs          string // the iOS that the filed build needs
		replaced       int    // so often another build is filed while the signature is read
		byFolder       bool   // the call gave a folder, which was filed at the app's path
		script         bool   // a script's call: it is answered `already`
	}{
		"by its name":                {want: again},
		"by its folder":              {words: `{"target":"/home/mia/build/App.app"}`, byFolder: true, want: again},
		"by its bundle id":           {words: `{"target":"dev.test.mine"}`, want: again},
		"by its name in lower case":  {words: `{"target":"runner.app"}`, want: again},
		"by its display name":        {words: `{"target":"my-runner"}`, want: again},
		"by its bundle id, shouted":  {words: `{"target":"DEV.TEST.MINE"}`, want: again},
		"by a part of its name":      {words: `{"target":"runn"}`, want: again},
		"by its name, spaced":        {words: `{"target":"Run ner"}`, script: true, want: runs + ": d.down(), then this up again"},
		"by a name two apps have":    {words: `{"target":"my runner"}`, listed: "Runner=My Runner,Other=My Runner", script: true, want: runs + ": d.down(), then this up again"},
		"by a name that is gone":     {words: `{"target":"runner"}`, listed: "Shop=Shop", want: again},
		"its other checkout":         {words: `{"target":"Other"}`, listed: "Runner=My Runner,Other=My Runner", script: true, want: other + ": d.down(), then this up again", differs: sigThird},
		"its other checkout, --dev":  {words: `{"target":"Other"}`, listed: "Runner=My Runner,Other=My Runner", variant: "device", want: other + ", if this device is yours: relaunch --app Other", differs: sigThird},
		"its other checkout, a path": {words: `{"target":"/home/mia/two/Other.app"}`, byFolder: true, folder: "Other", script: true, want: other + ": d.down(), then this up again", differs: sigThird},
		"replaced while it is read":  {replaced: 2, want: again},
		"replaced again and again":   {replaced: 3},
		"with --dev":                 {variant: "instantnav+device", want: runs + ", if this device is yours: relaunch --app Runner"},
		"--dev, for a later iOS":     {variant: "device", needs: later, want: again + " with --runtime " + later},
		"--dev, for its own iOS":     {variant: "device+runtime." + later, needs: later, want: runs + ", if this device is yours: relaunch --app Runner"},
		"without --device":           {device: soloKey, want: strings.Replace(again, "mia-1 runs", "the device runs", 1)},
		"a script":                   {script: true, want: runs + ": d.down(), then this up again"},
		"a script on a --dev device": {script: true, variant: "device", want: runs + ": d.down(), then this up again"},
		"the same build":             {sig: sigThen, build: same},
		"a script, the same build":   {script: true, sig: sigThen, build: same},
		"another app has the name":   {filed: "dev.test.other"},
		"another app was asked for":  {words: `{"target":"Shop"}`},
		"one that is filed too":      {words: `{"target":"Shop"}`, listed: "Runner=My Runner,Shop=Shop"},
		"Apple's own app":            {words: `{"target":"settings"}`},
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
			store.sig, store.replaced, store.needs = or(tc.sig, sigNow), tc.replaced, map[string]string{"Runner": tc.needs}
			w, h := buildWorld(t, store)
			var apps []domain.App
			for row := range strings.SplitSeq(or(tc.listed, "Runner=My Runner"), ",") {
				name, display, _ := strings.Cut(row, "=")
				bundle := map[bool]string{true: mine.Bundle, false: "dev.test." + strings.ToLower(name)}[display == "My Runner"]
				apps = append(apps, domain.App{Name: name, Display: display, BundleID: &bundle, Path: "/state/apps/" + name + ".app"})
			}
			h.Apps = func() ([]domain.App, error) { return apps, nil }
			if store.now != nil {
				for _, name := range []string{"Other", "Shop"} {
					at := *store.now[mine.Path]
					at.Path = "/state/apps/" + name + ".app"
					if name == "Shop" {
						shop := "dev.test.shop"
						at.Info = &domain.AppInfo{BundleID: &shop}
					}
					store.now[at.Path] = &at
				}
				store.sigs = map[string]string{"/state/apps/Other.app": sigThird}
			}
			key := or(tc.device, "mia-1")
			app := appOf(mine.Bundle, sigThen)
			app["dir"], app["receipt_sha256"], app["source"] = mine.Copy, mine.Receipt, or(tc.ownPath, mine.Path)
			app["display"] = "My Runner"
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
				own.Path = "/state/apps/" + cmp.Or(tc.folder, "Runner") + ".app"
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
				c.Reply = wire.ReplyTyped // what the script itself is given
				if reply, err = h.Handle(ctx, c); err != nil {
					t.Fatal(err)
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
			differ := `{"runs":"` + sigThen + `","filed":"` + cmp.Or(tc.differs, sigNow) + `","same":false}`
			field := cmp.Or(tc.build, map[bool]string{true: differ}[tc.want != ""])
			if got := saidBuild(t, &reply); got != field {
				t.Fatalf("build %s\nwant  %s", got, field)
			}
			if len(store.let) != store.held {
				t.Fatalf("held %d, let go %v", store.held, store.let)
			}
		})
	}
}

// saidBuild is the `build` a program reads: of the answer, or of the refusal.
func saidBuild(t *testing.T, reply *service.Reply) string {
	t.Helper()
	doc := reply.Result
	if reply.Err != nil {
		doc = reply.Err.Data
	}
	var said struct {
		Build json.RawMessage `json:"build"`
	}
	if err := json.Unmarshal(doc, &said); err != nil {
		t.Fatalf("%v: %s", err, doc)
	}
	return string(said.Build)
}
