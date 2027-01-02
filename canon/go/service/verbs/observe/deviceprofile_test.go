package observeverbs

import (
	"context"
	"io"
	"os"
	"regexp"
	"slices"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/domain/cpuprofile"
	"frostline/domain/model"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

const sampled = `{"status":"ok","ms":5000,"ticks":250,"looks":60,"spent_ms":4,"functions":[["Demo.Feed.decode(page: Swift.Int) -> ()",0],["memmove",1],["mach_msg2_trap",2]],
"libraries":[["Demo.debug.dylib",true],["libsystem_platform.dylib",false],["libsystem_kernel.dylib",false]],
"stacks":[[7,false,[1,0],60,[900,1000]],[7,true,[2,0],2,[2050,2100]]],"threads":{"7":["main",1200]},"main":"7","stalls":[[850,200],[2000,150]]}`

func profiled(status string) *fakeDevice {
	device := &fakeDevice{answers: map[string]string{
		"profile-start": `{"status":"ok"}`, "profile-stop": sampled, "profile-status": `{"status":"ok","running":true}`}}
	if status != "" {
		for verb := range device.answers {
			device.answers[verb] = `{"status":"` + status + `"}`
		}
	}
	return device
}

func TestAProfileLooksForItsSecondsAndNamesTheFunctions(t *testing.T) {
	t.Parallel()
	for args, asked := range map[string][]string{
		`{}`:                          {"profile-start 50 35", "profile-stop "},
		`{"change":"2"}`:              {"profile-start 50 32", "profile-stop "},
		`{"seconds":1.5,"rate":200}`:  {"profile-start 200 31.5", "profile-stop "},
		`{"change":"stop"}`:           {"profile-stop "},
		`{"change":"start"}`:          {"profile-start 50 600"},
		`{"change":"start","rate":9}`: {"profile-start 9 600"},
		`{"change":"status"}`:         {"profile-status "},
	} {
		device := profiled("")
		got := newRig(device).serve(t, "device profile", args)
		if !got.flag("ok") || !slices.Equal(device.asked, asked) || device.kept != 0 {
			t.Errorf("%s: asked %q, %d answers stay in the device's folder: %s", args, device.asked, device.kept, got.stdout)
		}
		if answers := slices.Contains(device.asked, "profile-stop "); strings.Contains(got.stdout, "Feed.decode(page:)") != answers {
			t.Errorf("%s: %s", args, got.stdout)
		}
	}
}

func TestAProfileRefusesWhatItCannotDo(t *testing.T) {
	t.Parallel()
	for _, args := range []string{`{"change":"begin"}`, `{"change":"0"}`, `{"change":"NaN"}`, `{"seconds":121}`, `{"change":"5","seconds":5}`, `{"rate":251}`, `{"rate":0}`,
		`{"change":"stop","seconds":3}`, `{"change":"start","out":"x"}`, `{"change":"start","seconds":601}`} {
		device := profiled("")
		if got := newRig(device).serve(t, "device profile", args); got.str("error") != "usage" || len(device.asked) != 0 {
			t.Errorf("%s: %s asked %q", args, got.stdout, device.asked)
		}
	}
	for status, want := range map[string]string{"running": "busy", "not-running": "not-found", "threads-unknown": "device-failed", "unsupported": "unsupported"} {
		if got := newRig(profiled(status)).serve(t, "device profile", `{}`); got.str("error") != want {
			t.Errorf("%s: %s", status, got.stdout)
		}
	}
	tested := profiled("")
	tested.session.UnderTest = true
	gone := profiled("")
	gone.exited = true
	for name, device := range map[string]*fakeDevice{"a UI test's device": tested, "an app that ended": gone} {
		if got := newRig(device).serve(t, "device profile", `{}`); got.flag("ok") || len(device.asked) != 0 {
			t.Errorf("%s: %s asked %q", name, got.stdout, device.asked)
		}
	}
}

// The looking ends with the call that wanted it: a sampler nobody reads would cost the app its time.
func TestAProfileThatIsCutOffStopsLooking(t *testing.T) {
	t.Parallel()
	device := profiled("")
	stop, cancel := context.WithCancel(t.Context())
	v := &Verbs{Clock: Clock{Now: time.Now, Wait: func(ctx context.Context, _ time.Duration) error { cancel(); return ctx.Err() }},
		URL: func(context.Context, model.DeviceID) (ports.URLDevice, error) { return device, nil }}
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	args, err := service.SchemaDecoder(&cat, "device profile")([]byte(`{}`))
	if err != nil {
		t.Fatal(err)
	}
	reply, err := v.cpuProfile(stop, &service.Request{Verb: "device profile", Args: args, Device: "d1", Commit: func() error { return nil }, Stdout: io.Discard, Stderr: io.Discard, Reply: wire.ReplyText})
	if err != nil || reply.Code == 0 || len(device.asked) != 2 || device.asked[1] != "profile-stop " {
		t.Errorf("%+v, %v, asked %q", reply, err, device.asked)
	}
}

func TestAProfilesChainsGoToTheCallersFile(t *testing.T) {
	t.Parallel()
	rig := newRig(profiled(""))
	var name string
	var body []byte
	rig.artifact = func(a wire.Artifact, f *os.File) error {
		name = string(a.Name)
		body, _ = io.ReadAll(f)
		return nil
	}
	if got := rig.serve(t, "device profile", `{"change":"stop","out":"app.folded"}`); got.str("out") != "app.folded" || name != "out" || string(body) != "main;Feed.decode(page:);memmove 1200\n" {
		t.Errorf("%s: %q %q", got.stdout, name, body)
	}
}

func TestAProfileInWords(t *testing.T) {
	t.Parallel()
	got := newRig(profiled("")).serveHuman(t, "device profile", `{}`)
	for _, want := range []string{"5 s, in which the app used 1.2 s of CPU (60 looks)", "100.0   100.0  Feed.decode(page:)", "stuck for 200 ms at 0.8 s: it worked in Feed.decode(page:)", "stuck for 150 ms at 2.0 s: it waited in Feed.decode(page:)"} {
		if !strings.Contains(got, want) {
			t.Errorf("%q is not in\n%s", want, got)
		}
	}
}

// Frostline's own functions that stand around the app's work are known to the profile by name. The names are C's: one that is renamed
// there would take the app's work out of every profile without a word, so they are read from there.
func TestProfileKnowsWhatHandsOnByItsNameInTheRuntime(t *testing.T) {
	found := func(file, pattern string) string {
		text, err := os.ReadFile("../../../../../runtime/app-runner/" + file) //nolint:gosec // a file of this tree
		if err != nil {
			t.Fatal(err)
		}
		m := regexp.MustCompile(pattern).FindSubmatch(text)
		if m == nil {
			t.Fatalf("%s is no more in %s: what stands under the app's work now?", pattern, file)
		}
		return string(m[1])
	}
	block := found("press_ledger.h", `void \*counted = (\w+)\(b\);`)
	found("press_answer.h", `(?s)static void \*`+block+`\(void \*block\) \{[^^}]*(\^)\{ work\(\);[^^]*?\n\}`) // the only block in it, or its name ends in a number
	for _, name := range []string{
		"__" + block + "_block_invoke",
		found("press_ledger.h", `\*run = \(uint64_t\)(\w+);`),
		found("press_ledger.h", `a\[2\] = \(uint64_t\)(\w+);`),
		found("text_input.m", `method_setImplementation\(appear, \(IMP\)(\w+)\)`),
	} {
		r, err := cpuprofile.Read([]byte(`{"ms":1000,"functions":[["Demo.Feed.decode() -> ()",0],["` + name + `",1],["_pthread_start",2]],"libraries":[["Demo",true],["LinuxUIObserver.dylib",false],` +
			`["libsystem_pthread.dylib",false]],"stacks":[[12,false,[0,1,2],60,[]]],"threads":{"12":["",600]},"main":"11","stalls":[]}`))
		if err != nil {
			t.Fatal(err)
		}
		if r.FrostlineSeconds != 0 || len(r.Functions) != 1 || r.Functions[0].Itself != 100 {
			t.Errorf("under %s the app's work is not the app's: %+v", name, r)
		}
	}
}
