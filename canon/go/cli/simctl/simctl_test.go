package simctl

import (
	"bytes"
	"cmp"
	"context"
	"encoding/json"
	"maps"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"testing"
	"time"
)

// box answers as frostline does, and remembers which phones are up.
type box struct {
	up    map[string]string // device -> state
	fail  string            // the first word of a command that fails
	pid   string            // what status says of the app, else 4711
	calls []string
}

const (
	typesJSON = `{"ok":true,"types":[{"id":"iphone-17","name":"iPhone 17","model_identifier":"iPhone18,3","requires_runtime":null},
		{"id":"iphone-duo","name":"iPhone Duo (open)","model_identifier":"iPhone19,4","requires_runtime":"27.1"},{"id":"ipad-a16","name":"iPad (A16)","model_identifier":"iPad15,7","requires_runtime":null}]}`
	setupJSON = `{"b":{"version":"27.2","build":"24B8117","status":"complete","available":true},"a":{"version":"26.5","build":"23F77","status":"complete","available":true},
		"c":{"version":"27.3","build":"24C64","status":"partial","available":true}}`
	appsJSON = `{"ok":true,"apps":[{"bundle_id":"dev.example.Shop","up":"Shop"}]}`
	phone    = "sim-f8078eeadcf0"
	spare    = "spare" // the service's next phone of a name, which nobody has asked for yet
)

func sim(id, version string) string { return phoneName(kind{ID: id}, runtime{version: version}) }

func (b *box) call(_ context.Context, device string, args ...string) (int, []byte) {
	said := strings.Join(args, " ")
	if device != "" && !regexp.MustCompile(`^[0-9A-Za-z][0-9A-Za-z-]{0,15}$`).MatchString(device) { // the service's own rule (authz)
		return 2, []byte(`{"ok":false,"message":"device must match"}`)
	}
	switch said {
	case "device types":
		return 0, []byte(typesJSON)
	case "setup --list":
		return 0, []byte(setupJSON)
	case "app list":
		return 0, []byte(appsJSON)
	case "device list":
		list := []map[string]any{}
		for name, state := range b.up {
			if state == spare {
				list = append(list, map[string]any{"device": name, "state": "launching", "standby": true})
				continue
			}
			list = append(list, map[string]any{"device": name, "state": state, "device_type": map[string]any{"id": "iphone-17", "name": "iPhone 17"}})
		}
		data, _ := json.Marshal(map[string]any{"devices": list})
		return 0, data
	}
	b.calls = append(b.calls, strings.TrimSpace(device+" "+said))
	if len(args) == 0 {
		return 1, nil
	}
	if args[0] == b.fail {
		return 7, []byte(`{"ok":false,"message":"there is no room"}`)
	}
	switch args[0] {
	case "up":
		if state := b.up[device]; state != "" && state != spare {
			return 1, []byte(`{"ok":false,"message":"the device is up already"}`)
		}
		b.up[device] = "ready"
	case "down":
		b.up[device] = spare
	case "status":
		return 0, []byte(`{"ok":true,"app_pid":` + cmp.Or(b.pid, "4711") + `}`)
	case "look":
		_ = os.WriteFile(args[len(args)-1], []byte("PNG"), 0o600)
	}
	return 0, []byte(`{"ok":true}`)
}

type said struct {
	out, err string
	code     int
}

func (b *box) run(t *testing.T, line string) said {
	t.Helper()
	if b.up == nil {
		b.up = map[string]string{}
	}
	var out, problems bytes.Buffer
	code := Run(t.Context(), strings.Fields(line), &Env{Call: b.call, Now: func() time.Time { return time.Unix(1_798_706_931, 0) }, Stdout: &out, Stderr: &problems, Cwd: t.TempDir()})
	return said{out.String(), problems.String(), code}
}

func TestTheListOfDevicesAsText(t *testing.T) {
	b := &box{up: map[string]string{phone: "ready", "mine": "launching", "gone": "failed"}}
	got := b.run(t, "list devices")
	want := "== Devices ==\n-- iOS 26.5 --\n    iPhone 17 (" + udid(phone) + ") (Booted) \n    iPad (A16) (" + udid(sim("ipad-a16", "26.5")) + ") (Shutdown) \n    iPhone 17 (" + udid("mine") + ") (Booting) \n" +
		"-- iOS 27.2 --\n    iPhone 17 (" + udid(sim("iphone-17", "27.2")) + ") (Shutdown) \n    iPhone Duo (open) (" + udid(sim("iphone-duo", "27.2")) + ") (Shutdown) \n    iPad (A16) (" + udid(sim("ipad-a16", "27.2")) + ") (Shutdown) \n"
	if got.out != want || got.code != 0 || got.err != "" {
		t.Errorf("%+v\nwant %s", got, want)
	}
	// what scripts take out of a line: name, UDID, state
	line := regexp.MustCompile(`^\s+(.+?) \(([0-9A-F]{8}-[0-9A-F]{4}-5[0-9A-F]{3}-[89AB][0-9A-F]{3}-[0-9A-F]{12})\) \((Booted|Booting|Shutdown)\)`)
	n := 0
	for l := range strings.Lines(got.out) {
		if line.MatchString(l) {
			n++
		}
	}
	if n != 6 {
		t.Errorf("%d lines can be read", n)
	}
	if got := b.run(t, "list devices booted"); strings.Count(got.out, "(Booted)") != 1 || strings.Contains(got.out, "Shutdown") {
		t.Errorf("a search: %s", got.out)
	}
	if got := b.run(t, "list"); !strings.HasPrefix(got.out, "== Device Types ==\niPhone 17 (com.apple.CoreSimulator.SimDeviceType.iPhone-17)\n") ||
		!strings.Contains(got.out, "== Runtimes ==\niOS 26.5 (26.5 - 23F77) - com.apple.CoreSimulator.SimRuntime.iOS-26-5\niOS 27.2 ") || !strings.HasSuffix(got.out, "== Device Pairs ==\n") || strings.Contains(got.out, "27.3") {
		t.Errorf("%s", got.out)
	}
}

func TestTheListAsJSONHasApplesFormAndKeys(t *testing.T) {
	b := &box{up: map[string]string{phone: "ready"}}
	got := b.run(t, "list -j")
	var all struct {
		Devices map[string][]struct {
			Name, UDID, State, DeviceTypeIdentifier string
			IsAvailable                             bool
		}
		Pairs       map[string]any
		DeviceTypes []struct {
			Identifier, ModelIdentifier, ProductFamily, MinRuntimeVersionString string
			MinRuntimeVersion                                                   int
		}
		Runtimes []struct {
			Version, BuildVersion string
			SupportedDeviceTypes  []map[string]string
		}
	}
	if err := json.Unmarshal([]byte(got.out), &all); err != nil {
		t.Fatalf("%v: %s", err, got.out)
	}
	old := all.Devices["com.apple.CoreSimulator.SimRuntime.iOS-26-5"]
	if len(old) != 2 || old[0].State != "Booted" || !old[0].IsAvailable || old[0].DeviceTypeIdentifier != "com.apple.CoreSimulator.SimDeviceType.iPhone-17" {
		t.Errorf("%+v", old)
	}
	if len(all.DeviceTypes) != 3 || all.DeviceTypes[1].MinRuntimeVersionString != "27.1.0" || all.DeviceTypes[0].MinRuntimeVersion != 1705216 || all.DeviceTypes[2].ProductFamily != "iPad" {
		t.Errorf("%+v", all.DeviceTypes)
	}
	if len(all.Runtimes) != 2 || len(all.Runtimes[0].SupportedDeviceTypes) != 2 || len(all.Runtimes[1].SupportedDeviceTypes) != 3 || all.Runtimes[0].BuildVersion != "23F77" {
		t.Errorf("%+v", all.Runtimes)
	}
	for _, part := range []string{"{\n  \"devices\" : {\n    \"com.apple", "  \"pairs\" : {\n\n  },\n"} {
		if !strings.Contains(got.out, part) {
			t.Errorf("%q is not in %s", part, got.out)
		}
	}
	if got := b.run(t, "list devices available --json"); !strings.HasPrefix(got.out, "{\n  \"devices\" : {") || strings.Contains(got.out, "runtimes") {
		t.Errorf("%s", got.out)
	}
}

// The line that CI jobs have: each word does its part, and the list follows.
func TestAWholeLine(t *testing.T) {
	b := &box{}
	dir := t.TempDir()
	app, picture := filepath.Join(dir, "Shop.app"), filepath.Join(dir, "a.png")
	if err := os.Mkdir(app, 0o700); err != nil {
		t.Fatal(err)
	}
	id := udid(phone)
	date := "[2026-12-31 08:48:51 +0000] "
	for _, step := range []struct {
		line string
		want said
	}{
		{"boot " + id, said{}},
		{"bootstatus " + id + " -b", said{out: "Monitoring boot status for iPhone 17 (" + id + ").\nDevice already booted, nothing to do.\n"}},
		{"install booted " + app, said{}},
		{"launch booted dev.example.Shop", said{out: "dev.example.Shop: 4711\n"}},
		{"io booted screenshot " + picture, said{err: "Note: No display specified. Defaulting to display: " + udid("display "+phone) + " (screenID: 1, name: LCD)\nDetected file type from extension: PNG\nWrote screenshot to: " + picture + "\n"}},
		{"io booted screenshot --type=png --display=internal -", said{out: "PNG"}},
		{"shutdown " + strings.ToLower(id), said{}},
		{"bootstatus " + id + " -b", said{out: "Monitoring boot status for iPhone 17 (" + id + ").\n" + date + "Status=0, isTerminal=NO, Elapsed=00:00.\n\tBooting\n\n" + date + "Status=4294967295, isTerminal=YES, Elapsed=00:00.\n\tFinished\n\n"}},
		{"shutdown all", said{}},
	} {
		if got := b.run(t, step.line); got != step.want {
			t.Errorf("%s: %+v, not %+v", step.line, got, step.want)
		}
	}
	if len(b.up) != 1 || b.up[phone] != spare {
		t.Errorf("left: %v", b.up)
	}
	b.up = map[string]string{phone: "ready", "mine": "ready", "sim-mine": "ready"}
	if got := b.run(t, "shutdown all"); got != (said{}) || !maps.Equal(b.up, map[string]string{phone: spare, "mine": "ready", "sim-mine": "ready"}) {
		t.Errorf("a phone of other work: %+v, %v", got, b.up)
	}
	want := []string{phone + " up settings --dev --minutes 1440 --device-type iphone-17", "app add " + app + " --no-warm", phone + " down",
		phone + " up Shop --dev --minutes 1440 --device-type iphone-17", phone + " status", phone + " look --image --out " + picture}
	if got := b.calls[:len(want)]; !slices.Equal(got, want) {
		t.Errorf("%q", got)
	}
}

// A name that two iOS have means the phone that is up, else the one of Frostline's own iOS; the other one is started with its iOS.
func TestWhichPhoneANameMeans(t *testing.T) {
	b := &box{}
	b.run(t, "boot "+udid(sim("iphone-17", "27.2")))
	if len(b.calls) != 1 || !strings.HasSuffix(b.calls[0], " --runtime 27.2") {
		t.Errorf("%q", b.calls)
	}
	s := &simctl{&Env{Call: b.call, Stderr: &bytes.Buffer{}}}
	if d, _ := s.find(t.Context(), "iPhone 17", "device"); d == nil || d.name != sim("iphone-17", "27.2") {
		t.Errorf("%+v", d)
	}
	b.up = map[string]string{}
	if d, _ := s.find(t.Context(), "iPhone 17", "device"); d == nil || d.name != phone {
		t.Errorf("%+v", d)
	}
}

// Another command's phone is not what "booted" or the name of its type means, and no app of it is ended.
func TestAPhoneOfOtherWorkIsNeverMeantByChance(t *testing.T) {
	b := &box{up: map[string]string{"mine": "ready"}}
	for _, line := range []string{"launch booted dev.example.Shop", "shutdown booted", "io booted screenshot a.png"} {
		if got := b.run(t, line); got != (said{err: "No devices are booted.\n", code: 148}) {
			t.Errorf("%s: %+v", line, got)
		}
	}
	if got := b.run(t, "launch "+udid("mine")+" dev.example.Shop"); got.code != exitRefused || !strings.Contains(got.err, "started by frostline up") {
		t.Errorf("%+v", got)
	}
	if len(b.calls) != 0 {
		t.Errorf("%q", b.calls)
	}
	s := &simctl{&Env{Call: b.call, Stderr: &bytes.Buffer{}}}
	if d, _ := s.find(t.Context(), "iPhone 17", "device"); d == nil || d.name != phone {
		t.Errorf("%+v", d)
	}
}

// After a phone ends, the service keeps one ready under its name. Nobody has started that one: for these words it is shut down.
func TestThePhoneThatIsKeptReadyIsShutDown(t *testing.T) {
	s := &simctl{&Env{Call: (&box{up: map[string]string{phone: spare}}).call, Stderr: &bytes.Buffer{}}}
	if d, _ := s.find(t.Context(), udid(phone), "device"); d == nil || d.state != shutdown {
		t.Errorf("%+v", d)
	}
}

// An app that is gone when its pid is asked for was not launched.
func TestAnAppThatEndsAtOnceIsNoLaunch(t *testing.T) {
	b := &box{up: map[string]string{phone: "ready"}, pid: "null"}
	if got := b.run(t, "launch booted dev.example.Shop"); got.code != 1 || got.out != "" || !strings.Contains(got.err, "runs no more") {
		t.Errorf("%+v", got)
	}
}

// A phone that another command brings up is waited for, and one that ends meanwhile is no success.
func TestBootstatusWaitsForAPhoneThatIsStarting(t *testing.T) {
	for last, want := range map[string]int{"ready": 0, "failed": 1} {
		b, looks := &box{up: map[string]string{phone: "launching"}}, 0
		var out, problems bytes.Buffer
		code := Run(t.Context(), []string{"bootstatus", udid(phone)}, &Env{Now: time.Now, Stdout: &out, Stderr: &problems, Call: func(ctx context.Context, device string, args ...string) (int, []byte) {
			if args[0] == "device" && args[1] == "list" {
				if looks++; looks > 2 {
					b.up[phone] = last
				}
			}
			return b.call(ctx, device, args...)
		}})
		if code != want || strings.Contains(out.String(), "Finished") != (want == 0) || len(b.calls) != 0 {
			t.Errorf("%s: %d %s %s", last, code, out.String(), problems.String())
		}
	}
}

func TestWrongUsesHaveApplesCodesAndTexts(t *testing.T) {
	const head = "An error was encountered processing the command (domain=com.apple.CoreSimulator.SimError, code=405):\n"
	for _, c := range []struct {
		line, err string
		code      int
		up        bool
	}{
		{"boot nobody", "Invalid device or device pair: nobody\n", 148, false},
		{"shutdown nobody", "Invalid device: nobody\n", 148, false},
		{"launch booted dev.example.Shop", "No devices are booted.\n", 148, false},
		{"bootstatus", "Missing device\n", 148, false},
		{"boot " + udid(phone), head + "Unable to boot device in current state: Booted\n", 149, true},
		{"shutdown " + udid(phone), head + "Unable to shutdown device in current state: Shutdown\n", 149, false},
		{"launch " + udid(phone) + " dev.example.Shop", head + "Unable to lookup in current state: Shutdown\n", 149, false},
		{"launch booted dev.example.None", "An error was encountered processing the command (domain=FBSOpenApplicationServiceErrorDomain, code=4):\nSimulator device failed to launch dev.example.None.\n" +
			"Underlying error (domain=FBSOpenApplicationServiceErrorDomain, code=4):\n\tThe request to open \"dev.example.None\" failed.\n", 4, true},
		{"install booted /nowhere.app", "An error was encountered processing the command (domain=NSPOSIXErrorDomain, code=2):\nThe operation couldn’t be completed. No such file or directory\nNo such file or directory\n", 2, true},
	} {
		b := &box{up: map[string]string{}}
		if c.up {
			b.up[phone] = "ready"
		}
		if got := b.run(t, c.line); got != (said{err: c.err, code: c.code}) {
			t.Errorf("%s: %+v", c.line, got)
		}
		if len(b.calls) != 0 {
			t.Errorf("%s did something: %q", c.line, b.calls)
		}
	}
	b := &box{}
	for _, line := range []string{"boot", "shutdown", "install booted", "launch booted", "io booted", "io booted screenshot", "list --frobnicate", "boot a b", "runtime", "runtime match list -x", "runtime match list -j --sdk-version", "runtime match list -j --sdk-version x/1"} {
		if got := b.run(t, line); got.code != 117 || !strings.Contains(got.err, "Usage: simctl "+strings.Fields(line)[0]+" ") || got.out != "" {
			t.Errorf("%s: %+v", line, got)
		}
	}
	for line, said := range map[string]string{"": "", "--help": "", "frobnicate": "Unrecognized subcommand: frobnicate\n"} {
		if got := b.run(t, line); got.code != 1 || got.err != said || !strings.HasPrefix(got.out, "usage: simctl ") {
			t.Errorf("%q: %+v", line, got)
		}
	}
}

// What fastlane does before it takes a simulator by its name: it looks for the words in the help, finds its SDK in the list and the build's version among the runtimes.
func TestTheRuntimeOfAnSDK(t *testing.T) {
	b := &box{}
	if got := b.run(t, "runtime -h"); got.code != 0 || got.out != "" || !strings.Contains(got.err, "Usage: simctl runtime <operation> <arguments>") || !strings.Contains(got.err, "match list") {
		t.Errorf("%+v", got)
	}
	type match struct{ ChosenRuntimeBuild, Platform, SDKVersion string }
	for sdk, want := range map[string]map[string]string{"": {"26.5": "23F77", "27.2": "24B8117"}, "27.3": {"26.5": "23F77", "27.2": "24B8117", "27.3": "23F77"}, "27.2": {"26.5": "23F77", "27.2": "24B8117"}} {
		got := b.run(t, strings.TrimSuffix("runtime match list -j --sdk-version "+sdk, " --sdk-version "))
		var all map[string]match
		if err := json.Unmarshal([]byte(got.out), &all); err != nil || got.code != 0 {
			t.Fatalf("%v: %+v", err, got)
		}
		found := map[string]string{}
		for name, one := range all {
			if name != "iphoneos"+one.SDKVersion || one.Platform != "com.apple.platform.iphoneos" {
				t.Errorf("%s: %+v", name, one)
			}
			found[one.SDKVersion] = one.ChosenRuntimeBuild
		}
		if !maps.Equal(found, want) {
			t.Errorf("SDK %q: %v, not %v", sdk, found, want)
		}
	}
	if got := b.run(t, "runtime match list"); got.code != exitRefused || !strings.Contains(got.err, "add -j") {
		t.Errorf("%+v", got)
	}
}

// What Apple's tool does and this one does not is refused by its name, and nothing happens.
func TestEveryOtherWordIsRefusedByName(t *testing.T) {
	b := &box{up: map[string]string{phone: "ready"}}
	lines := []string{"io booted recordVideo a.mov", "io booted screenshot --type=jpeg a.jpg", "runtime list", "runtime delete all", "launch --console booted dev.example.Shop", "launch booted dev.example.Shop -flag"}
	for word := range others() {
		lines = append(lines, word+" booted")
	}
	for _, line := range lines {
		if got := b.run(t, line); got.code != exitRefused || got.out != "" || !strings.Contains(got.err, "not done here") && !strings.Contains(got.err, "no arguments for the app") {
			t.Errorf("%s: %+v", line, got)
		}
	}
	if len(b.calls) != 0 {
		t.Errorf("%q", b.calls)
	}
}

func TestACommandThatFailsIsToldAndKeepsItsExitCode(t *testing.T) {
	for line, word := range map[string]string{"boot " + udid(phone): "up", "shutdown all": "down", "launch booted dev.example.Shop": "up", "io booted screenshot a.png": "look"} {
		b := &box{up: map[string]string{}, fail: word}
		if !strings.HasPrefix(line, "boot ") {
			b.up[phone] = "ready"
		}
		if got := b.run(t, line); got.code != 7 || !strings.Contains(got.err, "there is no room") || got.out != "" {
			t.Errorf("%s: %+v", line, got)
		}
	}
}

func TestACommandThatFailsWithoutAWordIsToldToo(t *testing.T) {
	var stderr bytes.Buffer
	s := &simctl{Env: &Env{Stderr: &stderr}}
	if code := s.failed("list", 125, nil); code != 125 || !strings.Contains(stderr.String(), "simctl list: frostline ended with status 125 and gave no reason") {
		t.Errorf("%d %q", code, stderr.String())
	}
}
