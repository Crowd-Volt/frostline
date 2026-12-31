package lifecycleverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"slices"
	"strings"
	"testing"

	"frostline/api/wire"
	"frostline/domain/lifecycle"
	"frostline/ports"
	"frostline/ports/fake"
	"frostline/service"
)

// specRecorder keeps the launch spec the runtime was handed.
type specRecorder struct {
	ports.Booter
	spec *ports.BootSpec
}

func (b *specRecorder) Boot(_ context.Context, _ ports.RunAs, spec *ports.BootSpec) (ports.Launch, error) {
	b.spec = spec
	return ports.Launch{}, stepErr("busy", "booted", nil)
}

// kitRuntimes is a kit with the 26.5 default, an opt-in 99.0 this box derived, an opt-in 98.0 it did not and a partial 27.2.
func kitRuntimes() ([]lifecycle.Runtime, error) {
	return []lifecycle.Runtime{
		{Key: "ios-26.5-23F77", SetupKey: "ios-26.5-23F77-arm64", Version: "26.5", Build: "23F77", Status: "complete", Default: true, Derived: true},
		{Key: "ios-99.0-99Z99", SetupKey: "ios-99.0-99Z99-arm64", Version: "99.0", Build: "99Z99", Status: "opt-in", Derived: true},
		{Key: "ios-98.0-98Z98", SetupKey: "ios-98.0-98Z98-arm64", Version: "98.0", Build: "98Z98", Status: "opt-in"},
		{Key: "ios-27.2-24B8117", SetupKey: "ios-27.2-24B8117-arm64", Version: "27.2", Build: "24B8117", Status: "partial"},
	}, nil
}

// kitTypes: the default phone runs any iOS; the fold needs iOS 99.0.
func kitTypes() ([]lifecycle.DeviceType, error) {
	return []lifecycle.DeviceType{
		{ID: "iphone-17-pro", Name: "iPhone 17 Pro", Default: true, Points: []int{402, 874}},
		{ID: "fold", Name: "Fold", Points: []int{600, 900}, Covers: []string{"Fold Ultra"}, RequiresRuntime: json.RawMessage(`"99.0"`)},
		{ID: "slim", Name: "Slim", Points: []int{420, 912}, RequiresRuntime: json.RawMessage(`"26.5"`)}, // the default iOS is just enough
	}, nil
}

func runtimeUp(t *testing.T, reads *Reads, args string) (service.Reply, map[string]any, *specRecorder) {
	t.Helper()
	boot := &specRecorder{}
	var out strings.Builder
	reply, err := (&Up{Runtime: boot, Reads: *reads}).Handle(t.Context(), requiresUp(t, args, &out))
	if err != nil {
		t.Fatalf("%s: %v", args, err)
	}
	obj := map[string]any{}
	if boot.spec == nil {
		if json.Unmarshal([]byte(out.String()), &obj) != nil {
			t.Fatalf("%s: %q", args, out.String())
		}
	}
	return reply, obj, boot
}

// up --runtime hands the launch the setup key of an opt-in runtime this box derived, by version, build or either key, and no
// key at all for the default runtime or a launch without --runtime: the default launch is the one it always was.
func TestUpRuntimeAdmitsByVersionBuildOrKey(t *testing.T) {
	t.Parallel()
	reads := Reads{Runtimes: kitRuntimes, Types: kitTypes}
	for _, want := range []string{"99.0", "99Z99", "ios-99.0-99Z99", "ios-99.0-99Z99-arm64"} {
		_, obj, boot := runtimeUp(t, &reads, fmt.Sprintf(`{"target":"Demo","runtime":%q}`, want))
		if boot.spec == nil || boot.spec.Runtime == nil || *boot.spec.Runtime != "ios-99.0-99Z99-arm64" {
			t.Fatalf("%s: %v %+v", want, obj, boot.spec)
		}
	}
	// a phone made ready ahead of its app (up --standby) has the runtime it is asked for, as any other launch
	if _, obj, boot := runtimeUp(t, &reads, `{"target":"Demo","runtime":"99.0","standby":true}`); boot.spec == nil || boot.spec.Runtime == nil ||
		*boot.spec.Runtime != "ios-99.0-99Z99-arm64" {
		t.Fatalf("standby: %v %+v", obj, boot.spec)
	}
	for _, args := range []string{`{"target":"Demo","runtime":"26.5"}`, `{"target":"Demo","runtime":"ios-26.5-23F77-arm64"}`, `{"target":"Demo"}`} {
		_, obj, boot := runtimeUp(t, &reads, args)
		if boot.spec == nil || boot.spec.Runtime != nil {
			t.Fatalf("%s: %v %+v", args, obj, boot.spec)
		}
	}
	// a core that reads no runtimes launches as before when no --runtime is given
	if _, obj, boot := runtimeUp(t, &Reads{}, `{"target":"Demo"}`); boot.spec == nil {
		t.Fatalf("no runtimes read: %v", obj)
	}
}

// Each refusal comes before anything starts and names what to run next; no other runtime stands in for the one named.
func TestUpRuntimeRefusesWithNext(t *testing.T) {
	t.Parallel()
	reads := Reads{Runtimes: kitRuntimes, Types: kitTypes}
	for _, tc := range []struct {
		name, args string
		class      service.Class
		message    string
		next       string
		hint       string
	}{
		{"unknown", `{"target":"Demo","runtime":"27.3"}`, service.ClassUsage, `no iOS runtime "27.3"`, "frostline setup --list", ""},
		{"partial", `{"target":"Demo","runtime":"27.2"}`, service.ClassUnsupported, "iOS 27.2 (24B8117) is data only", "frostline setup --list", ""},
		{"not derived", `{"target":"Demo","runtime":"98.0"}`, service.ClassUnsupported, "iOS 98.0 (98Z98) is not set up",
			"frostline setup --runtime 98.0", "how much disk that takes"},
		{"device floor", `{"target":"Demo","runtime":"26.5","device_type":"fold"}`, service.ClassUnsupported,
			"The fold device type needs iOS 99.0 or later; --runtime 26.5 is iOS 26.5.", "frostline device types", "a --runtime of iOS 99.0 or later"},
		{"token", `{"target":"Demo","variant":"lean+runtime.ios-99.0-99Z99-arm64"}`, service.ClassUsage, "--variant takes no runtime. token",
			"frostline setup --list", "with --runtime"},
		{"types unreadable", `{"target":"Demo","runtime":"99.0"}`, service.ClassUnsupported, "The device types could not be read",
			"frostline doctor", ""},
		{"no reader", `{"target":"Demo","runtime":"99.0"}`, service.ClassUnsupported, "reads no iOS runtimes", "", ""},
	} {
		r := reads
		if tc.name == "no reader" {
			r = Reads{}
		}
		if tc.name == "types unreadable" { // the profiles folder cannot be read
			r.Types = func() ([]lifecycle.DeviceType, error) { return nil, errors.New("profiles folder unreadable") }
		}
		reply, obj, boot := runtimeUp(t, &r, tc.args)
		if boot.spec != nil || reply.Code != service.ExitFor(tc.class) || obj["error"] != string(tc.class) ||
			!strings.Contains(fmt.Sprint(obj["message"]), tc.message) || !strings.HasPrefix(fmt.Sprint(obj["next"]), tc.next) ||
			tc.next == "" && obj["next"] != nil && tc.hint != "" || !strings.Contains(fmt.Sprint(obj["hint"]), tc.hint) {
			t.Fatalf("%s: %+v %v", tc.name, reply, obj)
		}
	}
	// the fold runs on the runtime it needs
	if _, obj, boot := runtimeUp(t, &reads, `{"target":"Demo","runtime":"99.0","device_type":"Fold"}`); boot.spec == nil || *boot.spec.Runtime != "ios-99.0-99Z99-arm64" {
		t.Fatalf("fold on 99.0: %v", obj)
	}
}

// A device type that the default iOS cannot run is refused before anything starts, without --runtime too, and the command it prints starts the
// app on the device of the call, on an iOS that this box has set up.
func TestADeviceTypeOfALaterIOSIsRefusedAtOnce(t *testing.T) {
	t.Parallel()
	noneSetUp := func() ([]lifecycle.Runtime, error) {
		rts, err := kitRuntimes()
		rts[2].Version = "99.1" // new enough, and in the kit, but nobody set it up here
		return []lifecycle.Runtime{rts[0], rts[2], rts[3]}, err
	}
	partial := func() ([]lifecycle.Runtime, error) {
		rts, err := kitRuntimes()
		rts[1].Status = "partial"
		return rts, err
	}
	below := func() ([]lifecycle.Runtime, error) { // set up, but older than the type needs
		rts, err := kitRuntimes()
		rts[1].Version = "27.0"
		return rts, err
	}
	const list, setUp = "frostline setup --list", "frostline setup --runtime 98.0"
	for _, tc := range []struct {
		runtimes           func() ([]lifecycle.Runtime, error)
		args, device, next string
	}{
		{kitRuntimes, `{"target":"Demo","device_type":"fold"}`, "", "frostline up Demo --device-type fold --runtime 99.0"},
		{kitRuntimes, `{"target":"My App","device_type":" Fold "}`, "mia-1", "frostline --device mia-1 up 'My App' --device-type fold --runtime 99.0"},
		{kitRuntimes, `{"app":"/x/Probe.app","device_type":"Fold Ultra"}`, "", "frostline up /x/Probe.app --device-type fold --runtime 99.0"},
		{kitRuntimes, `{"target":"Demo","variant":"lean+devicetype.fold"}`, "", "frostline up Demo --device-type fold --runtime 99.0"},
		{noneSetUp, `{"target":"Demo","device_type":"fold"}`, "", setUp}, // the one that this kit has: its setup, then the same start
		{partial, `{"target":"Demo","device_type":"fold"}`, "", list},
		{below, `{"target":"Demo","device_type":"fold"}`, "", list},
	} {
		boot := &specRecorder{}
		var out strings.Builder
		c := requiresUp(t, tc.args, &out)
		c.Device = wire.DeviceID(tc.device)
		reply, err := (&Up{Runtime: boot, Reads: Reads{Runtimes: tc.runtimes, Types: kitTypes}}).Handle(t.Context(), c)
		obj := map[string]any{}
		if err != nil || json.Unmarshal([]byte(out.String()), &obj) != nil {
			t.Fatalf("%s: %v %q", tc.args, err, out.String())
		}
		if boot.spec != nil || reply.Code != service.ExitFor(service.ClassUnsupported) || obj["error"] != "unsupported" || obj["next"] != tc.next ||
			(obj["hint"] == "it names the runtimes: one of iOS 99.0 or later runs this type") != (tc.next == list) ||
			(obj["hint"] == "then the same start with --device-type fold --runtime 98.0") != (tc.next == setUp) ||
			obj["message"] != "The fold device type needs iOS 99.0 or later, and without --runtime a phone runs iOS 26.5. Nothing was started." {
			t.Errorf("%s: started %v, exit %d, %v", tc.args, boot.spec != nil, reply.Code, obj)
		}
	}
}

// A posture is for a phone that folds: a phone with one screen is refused before anything starts, with the same start on one that folds.
func TestAPostureNeedsAPhoneThatFolds(t *testing.T) {
	t.Parallel()
	const folding = "ios-99.0-folds-99Z9s-arm64"
	kit := func(set bool) func() ([]lifecycle.Runtime, error) {
		return func() ([]lifecycle.Runtime, error) {
			rts, err := kitRuntimes()
			return append(rts, lifecycle.Runtime{Key: "ios-99.0-folds-99Z9s", SetupKey: folding, Version: "99.0", Build: "99Z9s", Status: "opt-in",
				Derived: set, OnlyModels: []string{"iPhone19,4"}}), err
		}
	}
	types := func() ([]lifecycle.DeviceType, error) {
		all, err := kitTypes()
		return append(all, lifecycle.DeviceType{ID: "folds", Name: "Folds (open)", RequiresRuntime: json.RawMessage(`"27.1"`),
			ModelIdentifier: json.RawMessage(`"iPhone19,4"`), Posture: json.RawMessage(`"open"`)}), err
	}
	const say = "The %s device type has one screen: a posture is for a phone that folds. Nothing was started."
	for _, tc := range []struct {
		args, phone, next string
		set               bool
	}{
		{`{"target":"Demo","posture":"open"}`, "iphone-17-pro", "frostline up Demo --device-type folds --runtime 99.0-folds --posture open", true},
		{`{"target":"My App","posture":"half","device_type":"slim","runtime":"99.0"}`, "slim",
			"frostline up 'My App' --device-type folds --runtime 99.0-folds --posture half", true},
		{`{"target":"Demo","variant":"lean+posture.half"}`, "iphone-17-pro", "frostline up Demo --device-type folds --runtime 99.0-folds --posture half", true},
		{`{"target":"Demo","posture":"closed"}`, "iphone-17-pro", "frostline setup --runtime 99.0-folds", false},
	} {
		reply, obj, boot := runtimeUp(t, &Reads{Runtimes: kit(tc.set), Types: types}, tc.args)
		if boot.spec != nil || reply.Code != service.ExitFor(service.ClassUnsupported) || obj["message"] != fmt.Sprintf(say, tc.phone) || obj["next"] != tc.next {
			t.Errorf("%s: started %v, exit %d, %v", tc.args, boot.spec != nil, reply.Code, obj)
		}
	}
	noTypes := func() ([]lifecycle.DeviceType, error) { return nil, errors.New("profiles folder unreadable") }
	for args, reads := range map[string]*Reads{
		`{"target":"Demo","device_type":"folds","posture":"half","runtime":"99.0-folds"}`:    {Runtimes: kit(true), Types: types},
		`{"target":"Demo","variant":"devicetype.folds+posture.half","runtime":"99.0-folds"}`: {Runtimes: kit(true), Types: types},
		`{"target":"Demo","posture":"half"}`:                                                 {Runtimes: kit(true), Types: noTypes}, // the launch's to judge
		`{"target":"Demo","device_type":"nobody-knows","posture":"half"}`:                    {Runtimes: kit(true), Types: types},
	} {
		if _, obj, boot := runtimeUp(t, reads, args); boot.spec == nil {
			t.Errorf("%s: %v", args, obj)
		}
	}
}

// Every other launch starts as before: a type that the default iOS runs, a type that nobody knows, one whose list cannot be read. One that
// names no type does not read the lists.
func TestADeviceTypeOfTheDefaultIOSStarts(t *testing.T) {
	t.Parallel()
	noTypes := func() ([]lifecycle.DeviceType, error) { return nil, errors.New("profiles folder unreadable") }
	noRuntimes := func() ([]lifecycle.Runtime, error) { return nil, errors.New("descriptors unreadable") }
	for _, tc := range []struct {
		args  string
		reads Reads
	}{
		{`{"target":"Demo","device_type":"iphone-17-pro"}`, Reads{Runtimes: kitRuntimes, Types: kitTypes}},
		{`{"target":"Demo","device_type":"slim"}`, Reads{Runtimes: kitRuntimes, Types: kitTypes}},
		{`{"target":"Demo","device_type":"nobody-knows"}`, Reads{Runtimes: kitRuntimes, Types: kitTypes}},
		{`{"target":"Demo","device_type":"fold"}`, Reads{Runtimes: kitRuntimes, Types: noTypes}},
		{`{"target":"Demo","device_type":"fold"}`, Reads{Runtimes: noRuntimes, Types: kitTypes}},
		{`{"target":"Demo","device_type":"fold"}`, Reads{Runtimes: kitRuntimes}},
		{`{"target":"Demo","device_type":"fold"}`, Reads{Types: kitTypes}},
	} {
		if _, obj, boot := runtimeUp(t, &tc.reads, tc.args); boot.spec == nil {
			t.Errorf("%s: %v", tc.args, obj)
		}
	}
	read := 0
	counted := Reads{
		Runtimes: func() ([]lifecycle.Runtime, error) { read++; return kitRuntimes() },
		Types:    func() ([]lifecycle.DeviceType, error) { read++; return kitTypes() },
	}
	if _, obj, boot := runtimeUp(t, &counted, `{"target":"Demo"}`); boot.spec == nil || read != 0 {
		t.Errorf("an ordinary launch read %d lists: %v", read, obj)
	}
	if _, obj, boot := runtimeUp(t, &counted, `{"target":"Demo","device_type":"iphone-17-pro"}`); boot.spec == nil || read != 1 {
		t.Errorf("a type that runs any iOS read %d lists, not the types alone: %v", read, obj)
	}
}

// Apple makes an iOS for one phone alone, and its ordinary one of the same version refuses that phone. Each start on the wrong one is
// refused at once, and the step it prints is the same start with what runs it.
func TestAnIOSForOnePhoneAlone(t *testing.T) {
	t.Parallel()
	const duo = "ios-99.0-duo-99Z9s-arm64"
	kit := func(set bool) func() ([]lifecycle.Runtime, error) {
		return func() ([]lifecycle.Runtime, error) {
			rts, err := kitRuntimes()
			rts[1].NotModels = []string{"iPhone19,4"}
			return append(rts, lifecycle.Runtime{Key: "ios-99.0-duo-99Z9s", SetupKey: duo, Version: "99.0", Build: "99Z9s", Status: "opt-in", Derived: set,
				OnlyModels: []string{"iPhone19,4"}}), err
		}
	}
	types := func() ([]lifecycle.DeviceType, error) {
		ts, err := kitTypes()
		ts[0].ModelIdentifier, ts[1].ModelIdentifier = json.RawMessage(`"iPhone18,1"`), json.RawMessage(`"iPhone19,4"`)
		ts[1].Name = "Fold (open)"
		closed := ts[1] // one phone with a type for each posture: the words name the phone, the step its plain type
		closed.ID, closed.Name, closed.Covers = "fold-closed", "Fold (closed)", nil
		return slices.Insert(ts, 1, closed), err
	}
	const wrong, alone = "Apple's iOS 99.0 (99Z99) does not run the fold device type. Nothing was started.",
		"Apple's iOS 99.0-duo (99Z9s) runs the Fold alone, not the iphone-17-pro device type. Nothing was started."
	for _, tc := range []struct {
		args, message, next string
		set                 bool
	}{
		{`{"target":"Demo","device_type":"fold","runtime":"99.0"}`, wrong, "frostline up Demo --device-type fold --runtime 99.0-duo", true},
		{`{"target":"Demo","device_type":"fold","runtime":"99.0"}`, wrong, "frostline setup --runtime 99.0-duo", false},
		{`{"target":"Demo","runtime":"99.0-duo"}`, alone, "frostline up Demo --device-type fold --runtime 99.0-duo", true},
		{`{"target":"Demo","device_type":"fold"}`, "The fold device type needs iOS 99.0 or later, and without --runtime a phone runs iOS 26.5. Nothing was started.",
			"frostline up Demo --device-type fold --runtime 99.0-duo", true},
		{`{"target":"Demo","device_type":"fold","runtime":"99.0-duo"}`, "iOS 99.0-duo (99Z9s) is not set up on this box for this kit.", "frostline setup --runtime 99.0-duo", false},
	} {
		_, obj, boot := runtimeUp(t, &Reads{Runtimes: kit(tc.set), Types: types}, tc.args)
		if boot.spec != nil || obj["message"] != tc.message || obj["next"] != tc.next {
			t.Errorf("%s: started %v, %v", tc.args, boot.spec != nil, obj)
		}
	}
	for args, want := range map[string]string{
		`{"target":"Demo","device_type":"fold","runtime":"99.0-duo"}`:           duo,
		`{"target":"Demo","device_type":"fold","runtime":"99Z9s"}`:              duo,
		`{"target":"Demo","variant":"devicetype.fold","runtime":"` + duo + `"}`: duo, // setup's own first start
		`{"target":"Demo","runtime":"99.0"}`:                                    "ios-99.0-99Z99-arm64",
	} {
		if _, obj, boot := runtimeUp(t, &Reads{Runtimes: kit(true), Types: types}, args); boot.spec == nil || *boot.spec.Runtime != want {
			t.Errorf("%s: %v", args, obj)
		}
	}
}

// Where root keeps the iOS files, `frostline setup` sets nothing up: it would only name root's command. So a refused start and a refused
// test name that command at once, for every iOS, and the hints stay.
func TestARefusalNamesTheSetupThatWorksHere(t *testing.T) {
	t.Parallel()
	const root = "sudo bash /opt/frostline/install/install.sh --runtime "
	kit := func() ([]lifecycle.Runtime, error) {
		rts, err := kitRuntimes()
		rts[1].Derived = false
		bare := rts[1] // set up, without XCTest's files, beside a default iOS that has them
		bare.Key, bare.Version, bare.Build, bare.Derived = "ios-97.0-97Z97", "97.0", "97Z97", true
		rts = append(rts, bare)
		for i := range rts {
			rts[i].Installer, rts[i].Tests = "/opt/frostline/install/install.sh", rts[i].Default
		}
		return rts, err
	}
	for args, want := range map[string]string{
		`{"target":"Demo","runtime":"99.0"}`:     root + "99.0",
		`{"target":"Demo","runtime":"98.0"}`:     root + "98.0",
		`{"target":"Demo","device_type":"fold"}`: root + "99.0",
	} {
		if _, obj, boot := runtimeUp(t, &Reads{Runtimes: kit, Types: kitTypes}, args); boot.spec != nil || obj["next"] != want {
			t.Errorf("up %s: started %v, %v", args, boot.spec != nil, obj)
		}
	}
	for args, want := range map[string]string{`"runtime":"99.0"`: root + "99.0", `"runtime":"97.0"`: root + "97.0"} {
		s := newTestStage(t)
		s.handle.Runtimes = kit
		req, out, _ := s.request(t, `{"target":"/home/a/Products/Demo.xctestrun",`+args+`}`, newArtifacts())
		if _, err := s.handle.Handle(t.Context(), req); err != nil {
			t.Fatalf("test %s: %v", args, err)
		}
		if obj := answerOf(t, out); obj["next"] != want {
			t.Errorf("test %s: %v", args, obj)
		}
	}
}

const later = "ios-99.0-99Z99-arm64" // the setup key of the opt-in runtime kitRuntimes has derived

// An app that an `up --runtime` of a later iOS filed is refused by a launch on the default one, by its name as by its folder, with the
// words of the install, before anything starts.
func TestAnAppOfALaterIOSRunsOnlyThere(t *testing.T) {
	t.Parallel()
	for _, tc := range []struct {
		args string
		boot bool
	}{
		{`{"target":"New","runtime":"99.0"}`, true},
		{`{"target":"New"}`, false},
		{`{"target":"New.app","runtime":"26.5"}`, false},
		{`{"target":"Old"}`, true},
		{`{"target":"Old","runtime":"99.0"}`, true},
		{`{"target":"new thing"}`, true},   // a loose name is the launch's to read
		{`{"target":"Preferences"}`, true}, // iOS's own app, whatever is filed under the name
		{`{"target":"Safari"}`, true},
		{`{"target":"Safari.app"}`, false}, // the filed one
	} {
		store := &fakeStore{existing: map[string]lifecycle.InstalledApp{"New": {}, "Old": {}, "Preferences": {}, "Safari": {}},
			needs: map[string]string{"New": later, "Preferences": later, "Safari": later}}
		boot := &specRecorder{}
		var out strings.Builder
		up := &Up{Runtime: boot, Add: (&addHarness{store: store}).handler(), Reads: Reads{Runtimes: kitRuntimes, Types: kitTypes}}
		if _, err := up.Handle(t.Context(), requiresUp(t, tc.args, &out)); err != nil {
			t.Fatal(err)
		}
		if (boot.spec != nil) != tc.boot {
			t.Fatalf("%s: booted %v: %s", tc.args, boot.spec != nil, out.String())
		}
		for _, said := range []string{" needs " + later, "it is too new", " --runtime " + later} {
			if !tc.boot && !strings.Contains(out.String(), said) {
				t.Fatalf("%s: no %q in %s", tc.args, said, out.String())
			}
		}
	}
}

// The command that a refusal for a later iOS prints starts the app on the device of the call: without its name it is an up without a
// device, which a machine with devices refuses as busy.
func TestTheStepForALaterIOSNamesTheDevice(t *testing.T) {
	t.Parallel()
	for device, up := range map[wire.DeviceID]string{"": "frostline up ", "mia-1": "frostline --device mia-1 up ", "auto": "frostline --device auto up "} {
		store := &fakeStore{existing: map[string]lifecycle.InstalledApp{"New": {}}, needs: map[string]string{"New": later, "Probe": later},
			same: map[string]*ports.AppAdded{"Probe": {Path: "/state/apps/Probe.app"}}}
		var out strings.Builder
		call := func(c *service.Request, args string) {
			out.Reset()
			asked := requiresUp(t, args, &out)
			c.Device, c.Args, c.Stdout, c.Output = device, asked.Args, &out, wire.OutputJSON
			if _, err := (&Up{Runtime: &fake.Runtime{}, Add: (&addHarness{store: store}).handler(), Reads: Reads{Runtimes: kitRuntimes, Types: kitTypes}}).Handle(t.Context(), c); err != nil {
				t.Fatal(err)
			}
		}
		call(&service.Request{Stderr: io.Discard}, `{"target":"New"}`)
		if next := up + "New --runtime " + later; !strings.Contains(out.String(), `"`+next+`"`) {
			t.Errorf("by its name on %q: no %q in %s", device, next, out.String())
		}
		c, _ := folderCall(t, 1<<20)
		call(c, `{"app":"/x/Probe.app"}`)
		if next := up + "Probe --runtime " + later; !strings.Contains(out.String(), `"`+next+`"`) {
			t.Errorf("its folder on %q: no %q in %s", device, next, out.String())
		}
	}
}

// The folder a launch sends is measured against the runtime of that launch, also when the same build is filed already.
func TestAnUploadIsForTheRuntimeOfItsLaunch(t *testing.T) {
	key := later
	for name, tc := range map[string]struct { //nolint:govet // a test table
		spec    ports.BootSpec
		filed   bool
		refused bool
	}{
		"new, on the runtime asked":             {ports.BootSpec{Runtime: &key}, false, false},
		"new, on the default":                   {ports.BootSpec{}, false, false}, // the install itself refuses it (adapters/appstore)
		"filed already, on the runtime asked":   {ports.BootSpec{Runtime: &key}, true, false},
		"filed already, on the default runtime": {ports.BootSpec{}, true, true},
	} {
		t.Run(name, func(t *testing.T) {
			store := &fakeStore{needs: map[string]string{"Probe": later}}
			let := false
			if tc.filed {
				store.same = map[string]*ports.AppAdded{"Probe": {Path: "/state/apps/Probe.app", Release: func() { let = true }}}
			}
			h := &addHarness{store: store}
			c, _ := folderCall(t, 1<<20)
			filed, failed := h.handler().installUpload(t.Context(), c, ports.RunAs{}, &fake.Runtime{}, &tc.spec, "/x/Probe.app", "", startsUp)
			if (failed != nil) != tc.refused || (filed == nil) != tc.refused {
				t.Fatalf("%+v %+v", filed, failed)
			}
			if tc.refused && (failed.Class != service.ClassUsage || !strings.Contains(failed.Message, "Probe needs "+later) || failed.For("mia-1").Next != "frostline --device mia-1 up Probe --runtime "+later) {
				t.Fatalf("%+v", failed)
			}
			if let != (tc.filed && tc.refused) {
				t.Fatalf("let go of the filed build: %v", let)
			}
			if tc.filed {
				return
			}
			if store.plan == nil || store.plan.Runtime != deref(tc.spec.Runtime) || store.plan.Source != "/x/Probe.app" || store.plan.Start("/x/Probe.app", "--runtime", "9").Said("").Next != "frostline up /x/Probe.app --runtime 9" {
				t.Fatalf("installed with %+v", store.plan)
			}
			// the LaunchServices prep starts the app on the default runtime: only for one that was brought there
			if want := tc.spec.Runtime == nil; (len(h.warmed) == 1) != want {
				t.Fatalf("prepared %+v", h.warmed)
			}
		})
	}
}

// A relaunch brings its app to the runtime the device runs.
func TestARelaunchIsForTheRuntimeOfItsDevice(t *testing.T) {
	t.Parallel()
	for doc, want := range map[string]string{
		`{"id":"s1","variant":"lean+webgl+runtime.` + later + `"}`: later,
		`{"id":"s1","variant":"lean+webgl"}`:                       "",
		`{"id":"s1"}`:                                              "",
		`{`:                                                        "",
		"":                                                         "",
	} {
		h := &Relaunch{Down: &Down{Sessions: appRecord{doc: doc}}}
		if got := deref(h.runningOn(t.Context(), "")); got != want {
			t.Fatalf("%s: %q, want %q", doc, got, want)
		}
	}
	if got := (&Relaunch{}).runningOn(t.Context(), "a"); got != nil {
		t.Fatalf("without sessions: %q", *got)
	}
}

// A device that starts again starts the copy it ran: what an `up --runtime` of a later iOS filed under its name since does not stop it.
func TestAnOwnBuildIsNotMeasuredByWhatHasItsName(t *testing.T) {
	store := &fakeStore{existing: map[string]lifecycle.InstalledApp{"Runner": {}}, needs: map[string]string{"Runner": later}}
	boot := &specRecorder{}
	var out strings.Builder
	up := &Up{Runtime: boot, Add: (&addHarness{store: store}).handler(), Reads: Reads{Runtimes: kitRuntimes, Types: kitTypes}}
	if _, err := up.Handle(startingOwn(t.Context(), &mine), requiresUp(t, `{"target":"Runner"}`, &out)); err != nil || boot.spec == nil ||
		boot.spec.AppCopy != mine.Copy {
		t.Fatalf("%v, booted %+v: %s", err, boot.spec, out.String())
	}
}

// A device that is up is not given an app that needs a later iOS than it runs: the app on it goes on, and the refusal says how the other one
// is started. What nobody can measure by its name is left to the launch.
func TestARelaunchRefusesABuildForALaterIOS(t *testing.T) {
	const other = "Runner needs " + later + "."
	for name, tc := range map[string]struct {
		args, device, variant, next string
	}{
		"on the default iOS":    {args: `{"app":"Runner"}`, device: "mia-1", next: "frostline --device mia-1 status"},
		"as a bundle's name":    {args: `{"app":"Runner.app"}`, variant: "+device", next: "frostline status"},
		"on the iOS it needs":   {args: `{"app":"Runner"}`, variant: "+device+runtime." + later},
		"the app that runs":     {args: `{}`},
		"another app":           {args: `{"app":"Probe"}`},
		"a name nobody filed":   {args: `{"app":"run"}`},
		"the path of an app":    {args: `{"app":"/state/apps/Runner.app"}`},
		"one of iOS's own":      {args: `{"app":"settings"}`},
		"up to the same iOS":    {args: `{"app":"Runner"}`, variant: "+runtime." + later, device: "mia-1"},
		"out of the registry":   {args: `{"app":"../Runner"}`},
		"without a name at all": {args: `{"app":""}`},
	} {
		t.Run(name, func(t *testing.T) {
			store := &fakeStore{existing: map[string]lifecycle.InstalledApp{"Runner": {}, "Probe": {}}, needs: map[string]string{"Runner": later, "settings": later}}
			given := 0
			runtime := &fake.Runtime{RelaunchFn: func(ports.RunAs, *ports.RelaunchSpec) (ports.Report, error) {
				given++
				return fake.ReportOf(`{"ok":true,"session":"s1","device":"d1","state":"ready"}`), nil
			}}
			h := &Relaunch{Runtime: runtime, Add: (&addHarness{store: store}).handler(), Down: &Down{Sessions: appRecord{doc: `{"id":"s1","variant":"lean` + tc.variant + `"}`}}}
			c := &service.Request{Output: wire.OutputJSON, Stdout: io.Discard, Stderr: io.Discard, Args: folderArgs(t, "relaunch", tc.args), Device: wire.DeviceID(tc.device)}
			reply, err := h.Handle(t.Context(), c)
			if err != nil {
				t.Fatal(err)
			}
			if tc.next == "" {
				if reply.Err != nil || given != 1 {
					t.Fatalf("%+v, given %d times", reply.Err, given)
				}
				return
			}
			if reply.Err == nil || given != 0 {
				t.Fatalf("%+v, given %d times", reply.Err, given)
			}
			if f := service.FailureOf("relaunch", reply.Err); f.Message != other || f.Next != tc.next || !strings.HasSuffix(f.Said().Hint, "then start the app again with --runtime "+later) || f.Class != service.ClassUsage {
				t.Fatalf("%+v", f)
			}
		})
	}
	if f := (*Add)(nil).runsThere("Runner", "", startsUp); f != nil {
		t.Fatalf("without a registry: %+v", f)
	}
}

// A parked runner is told before the runtime's step starts, and only for a relaunch that goes to the step.
func TestARelaunchWakesTheRunnerBeforeItsStep(t *testing.T) {
	var did []string
	h := &Relaunch{Wake: func(_ context.Context, device string) { did = append(did, "wake "+device) },
		Runtime: &fake.Runtime{RelaunchFn: func(ports.RunAs, *ports.RelaunchSpec) (ports.Report, error) {
			did = append(did, "step")
			return fake.ReportOf(`{"ok":true,"session":"s1","device":"mia-1","state":"ready"}`), nil
		}},
		Add: (&addHarness{store: &fakeStore{existing: map[string]lifecycle.InstalledApp{"Runner": {}}, needs: map[string]string{"Runner": later}}}).handler()}
	for args, want := range map[string]string{`{}`: "wake mia-1,step", `{"app":"Runner"}`: ""} { // the second needs a later iOS
		did = nil
		c := &service.Request{Output: wire.OutputJSON, Stdout: io.Discard, Stderr: io.Discard, Args: folderArgs(t, "relaunch", args), Device: "mia-1"}
		if _, err := h.Handle(t.Context(), c); err != nil {
			t.Fatal(err)
		}
		if got := strings.Join(did, ","); got != want {
			t.Errorf("%s did %q, want %q", args, got, want)
		}
	}
}

// The folder that `relaunch --app` brings is filed for the runtime its device runs.
func TestARelaunchFilesItsFolderForTheRuntimeOfItsDevice(t *testing.T) {
	store := &oneName{fakeStore: &fakeStore{}}
	add := (&addHarness{store: store.fakeStore}).handler()
	add.Store = store
	launches := 0
	runtime := &fake.Runtime{RelaunchFn: func(_ ports.RunAs, spec *ports.RelaunchSpec) (ports.Report, error) {
		launches++
		if store.plan == nil || store.plan.Runtime != later || !strings.HasSuffix(store.plan.Start("/x/Probe.app", "--runtime", "9").Said("").Hint, "then start the app again with --runtime 9") {
			t.Errorf("filed with %+v", store.plan)
		}
		if refused := store.copies(spec.AppBuild); refused != nil {
			return nil, refused
		}
		return fake.ReportOf(`{"ok":true,"session":"s1","device":"d1","state":"ready"}`), nil
	}}
	c, out := folderCall(t, 4<<20)
	c.Args, c.Device = folderArgs(t, "relaunch", `{"app":"/x/Probe.app"}`), "mia-1"
	h := &Relaunch{Runtime: runtime, Add: add, Down: &Down{Sessions: appRecord{doc: `{"id":"s1","variant":"lean+runtime.` + later + `"}`}}}
	if reply, err := h.Handle(t.Context(), c); err != nil || reply.Code != 0 || launches != 1 {
		t.Fatalf("%+v %v after %d launches: %s", reply, err, launches, out)
	}
}

// The row of a device on another iOS than the default one names it; a device on the default iOS has no such field.
func TestDeviceListNamesAnotherIOS(t *testing.T) {
	t.Parallel()
	record := `{"id":"s1","device":"d1","state":"ready","prefix":"/s/dn-aaaaaa/p","t_up":1000,"bound_end":1300,"supervisor_pid":4242,"supervisor_t":1099.5,"variant":"lean%s"}`
	for variant, want := range map[string]any{"+runtime.ios-99.0-99Z99-arm64": "99.0", "": nil} {
		reads := psReads(t, map[string]string{"d1": fmt.Sprintf(record, variant)})
		reads.BgFrozen = func() *lifecycle.BgPause { return nil }
		reads.HostCPUs = func() []int { return []int{0} }
		reads.Paused = func(context.Context, string) bool { return false }
		h := &Devices{Reads: reads}
		var buf bytes.Buffer
		c := call(&buf)
		c.Args = decoded(t, "device list", `{"all":true}`)
		if out, err := h.Handle(t.Context(), c); err != nil || out.Err != nil {
			t.Fatalf("%v %v", err, out.Err)
		}
		var reply struct {
			Devices []map[string]any `json:"devices"`
		}
		if err := json.Unmarshal(buf.Bytes(), &reply); err != nil || len(reply.Devices) != 1 || reply.Devices[0]["runtime"] != want {
			t.Fatalf("%q: %v %s", variant, err, buf.String())
		}
	}
}
