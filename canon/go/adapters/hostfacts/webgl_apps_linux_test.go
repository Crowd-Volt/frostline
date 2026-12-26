package hostfacts

import (
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/domain/lifecycle"
)

func webGLBox(t *testing.T) (WebGLApps, string) {
	t.Helper()
	state := t.TempDir()
	agent := filepath.Join(state, "frostline-agent")
	if err := os.Mkdir(agent, 0o700); err != nil {
		t.Fatal(err)
	}
	return WebGLApps{State: state, UID: uint32(os.Getuid())}, filepath.Join(agent, "webgl-apps") //nolint:gosec // a test's own uid
}

func TestAWebGLAppIsFiledUnderItsBundleID(t *testing.T) {
	apps, folder := webGLBox(t)
	for range 2 {
		if takes, err := apps.AskedForWebGL(t.Context(), "com.example.Tee-1_a"); err != nil || !takes {
			t.Fatal(takes, err)
		}
	}
	if _, err := os.Stat(filepath.Join(folder, "com.example.Tee-1_a")); err != nil {
		t.Fatal(err)
	}
	for _, bad := range []string{"", ".", "..", "../x", "a/b", "-a", strings.Repeat("a", 300)} {
		if _, err := apps.AskedForWebGL(t.Context(), bad); err == nil {
			t.Fatalf("%q was filed", bad)
		}
	}
	if got, err := os.ReadDir(folder); err != nil || len(got) != 1 {
		t.Fatalf("the folder holds %v %v", got, err)
	}
}

// SEC-2147 N1: a link planted on the way is refused, and a filed name that is a link is neither followed nor cut.
func TestAWebGLFilingFollowsNoLink(t *testing.T) {
	apps, folder := webGLBox(t)
	elsewhere := t.TempDir()
	victim := filepath.Join(elsewhere, "authorized_keys")
	if err := os.WriteFile(victim, []byte("kept"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(elsewhere, folder); err != nil {
		t.Fatal(err)
	}
	if _, err := apps.AskedForWebGL(t.Context(), "authorized_keys"); err == nil {
		t.Fatal("a linked folder was written into")
	}
	if err := os.Remove(folder); err != nil {
		t.Fatal(err)
	}
	if err := os.Mkdir(folder, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(victim, filepath.Join(folder, "com.example.a")); err != nil {
		t.Fatal(err)
	}
	if _, err := apps.AskedForWebGL(t.Context(), "com.example.a"); err == nil {
		t.Fatal("a linked row was followed")
	}
	if got, found := apps.WebGLSetting("com.example.a"); found {
		t.Fatalf("a linked row was read: %v", got)
	}
	if err := apps.SetWebGL("com.example.a", false); err != nil { // the link itself is replaced
		t.Fatal(err)
	}
	if got, err := os.ReadFile(victim); err != nil || string(got) != "kept" { //nolint:gosec // a test file
		t.Fatalf("the link's target holds %q %v", got, err)
	}
	if info, err := os.Lstat(filepath.Join(folder, "com.example.a")); err != nil || !info.Mode().IsRegular() {
		t.Fatalf("the row is %v %v", info, err)
	}
}

func TestTheSavedSettingOutlivesARequest(t *testing.T) {
	apps, folder := webGLBox(t)
	const id = "com.example.a"
	expect := func(want lifecycle.WebGLSetting, found bool) {
		t.Helper()
		if got, ok := apps.WebGLSetting(id); ok != found || got != want {
			t.Fatalf("the setting is %+v %v, want %+v %v", got, ok, want, found)
		}
	}
	asked := func(want bool) {
		t.Helper()
		if takes, err := apps.AskedForWebGL(t.Context(), id); err != nil || takes != want {
			t.Fatalf("takes=%v %v, want %v", takes, err, want)
		}
	}
	expect(lifecycle.WebGLSetting{}, false)
	asked(true)
	expect(lifecycle.WebGLSetting{On: true, By: lifecycle.WebGLLearned}, true)
	if err := apps.SetWebGL(id, false); err != nil {
		t.Fatal(err)
	}
	asked(false)
	expect(lifecycle.WebGLSetting{By: lifecycle.WebGLSet}, true)
	if err := apps.SetWebGL(id, true); err != nil {
		t.Fatal(err)
	}
	asked(true)
	expect(lifecycle.WebGLSetting{On: true, By: lifecycle.WebGLSet}, true)
	if got, err := os.ReadDir(folder); err != nil || len(got) != 1 {
		t.Fatalf("the folder holds %v %v", got, err)
	}
	if err := os.WriteFile(filepath.Join(folder, id), []byte("maybe"), 0o600); err != nil {
		t.Fatal(err)
	}
	expect(lifecycle.WebGLSetting{}, false)
}

// A launch loads web pages when the launcher said so, in a line of its own.
func TestALaunchLoadsPagesWhenTheLauncherSaidSo(t *testing.T) {
	apps, _ := webGLBox(t)
	run := filepath.Join(apps.State, "runs", "r1")
	if err := os.MkdirAll(filepath.Join(run, "run"), 0o700); err != nil {
		t.Fatal(err)
	}
	session := &ControlSession{Run: run, Endpoint: ControlEndpoint{Root: apps.State, UID: apps.UID}}
	if launchLoadsPages(session, apps.UID) {
		t.Fatal("a launch without a record")
	}
	for text, want := range map[string]bool{
		"canon3 webkit bridge on: variant\n{}\n":                                                true,
		"canon3 keyboard on\ncanon3 webkit bridge on: the app links WebKit.framework (Toy)\n":   true,
		"canon3 keyboard on\n{}\n":                                                              false,
		`{"app_args": "canon3 webkit bridge on"}` + "\n":                                        false,
		"frostline: variant webgl ignored: the WebKit bridge is off (the app links none)\n{}\n": false,
	} {
		if err := os.WriteFile(filepath.Join(run, "run", "launch.stdout"), []byte(text), 0o600); err != nil {
			t.Fatal(err)
		}
		if got := launchLoadsPages(session, apps.UID); got != want {
			t.Fatalf("%q: %v", text, got)
		}
	}
}

// The launch of a run has WebGL when the runner said so on its stdout; a record that is a link, or none, says nothing.
func TestALaunchHasWebGLWhenTheRunnerSaidSo(t *testing.T) {
	apps, _ := webGLBox(t)
	run := filepath.Join(apps.State, "runs", "r1")
	if err := os.MkdirAll(filepath.Join(run, "run"), 0o700); err != nil {
		t.Fatal(err)
	}
	record := filepath.Join(run, "run", "launch.stdout")
	expect := func(on, known bool) {
		t.Helper()
		if gotOn, gotKnown := apps.LaunchWebGL(run); gotOn != on || gotKnown != known {
			t.Fatalf("on=%v known=%v, want %v %v", gotOn, gotKnown, on, known)
		}
	}
	expect(false, false) // no record yet
	for text, on := range map[string]bool{
		"webgl: WKWebView WebGL on (Indium Metal layer)\n":                    true,
		"canon3 webkit bridge on\nwebgl: WKWebView WebGL on (x)\n{}\n":        true,
		"canon3 webkit bridge on\n":                                           false,
		`{"app_args": "webgl: WKWebView WebGL on"}` + "\n":                    false,
		"frostline: variant webgl ignored: the WebKit bridge is off\nready\n": false,
	} {
		if err := os.WriteFile(record, []byte(text), 0o600); err != nil {
			t.Fatal(err)
		}
		expect(on, true)
	}
	elsewhere := filepath.Join(t.TempDir(), "other")
	if err := os.WriteFile(elsewhere, []byte("webgl: WKWebView WebGL on\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Remove(record); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(elsewhere, record); err != nil {
		t.Fatal(err)
	}
	expect(false, false)
	if _, known := apps.LaunchWebGL(t.TempDir()); known {
		t.Fatal("a folder outside runs was read")
	}
}

// The launcher says on its stderr that it left WebGL out; the same words elsewhere in a line, a link or a folder outside runs say nothing.
func TestALaunchIgnoredWebGLWhenTheLauncherSaidSo(t *testing.T) {
	apps, _ := webGLBox(t)
	run := filepath.Join(apps.State, "runs", "r1")
	record := filepath.Join(run, "run", "launch.stderr")
	if err := os.MkdirAll(filepath.Dir(record), 0o700); err != nil {
		t.Fatal(err)
	}
	line := "frostline: variant webgl ignored: the WebKit bridge is off (the app does not link WebKit; add variant webkit)\n"
	if apps.LaunchIgnoredWebGL(run) {
		t.Error("a launch with no record")
	}
	for said, want := range map[string]bool{line: true, "a warning\n" + line: true, "app: " + line: false, "": false} {
		if err := os.WriteFile(record, []byte(said), 0o600); err != nil {
			t.Fatal(err)
		}
		if got := apps.LaunchIgnoredWebGL(run); got != want {
			t.Errorf("%q: %v, want %v", said, got, want)
		}
	}
	if err := os.WriteFile(record, []byte(line), 0o600); err != nil {
		t.Fatal(err)
	}
	link := filepath.Join(apps.State, "runs", "r2", "run")
	if err := os.MkdirAll(link, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(record, filepath.Join(link, "launch.stderr")); err != nil {
		t.Fatal(err)
	}
	if apps.LaunchIgnoredWebGL(filepath.Dir(link)) || apps.LaunchIgnoredWebGL(filepath.Join(apps.State, "elsewhere")) {
		t.Error("a link or a folder outside runs was read")
	}
}

// A launch runs without iOS's shared cache when the runner says what became of the cache and that is not "admitted".
func TestALaunchIsUncachedWhenTheRunnerSaysSo(t *testing.T) {
	apps, _ := webGLBox(t)
	const suffix = "20261214T000102Z-abcdef"
	unit, controller := launchUnitPrefix+suffix, filepath.Join(apps.State, "controller-runs", "app-h85-I-"+suffix)
	if err := os.MkdirAll(controller, 0o700); err != nil {
		t.Fatal(err)
	}
	mark := func(stage string) string {
		return `frostline-preparation {"stage": "` + stage + `", "elapsed_s": 1.555018}` + "\n"
	}
	if apps.LaunchUncached(unit) {
		t.Error("a launch that has said nothing yet")
	}
	for said, want := range map[string]bool{
		mark("prefix-created"): false,
		mark("prefix-created") + mark("dyld-cache-admitted") + mark("launch-ready"):     false,
		mark("prefix-created") + mark("dyld-cache-not-admitted") + mark("launch-ready"): true,
		mark("dyld-cache-carried-not-admitted"):                                         true,
		mark("dyld-cache-unavailable"):                                                  true,
	} {
		if err := os.WriteFile(filepath.Join(controller, "app.stderr"), []byte(said), 0o600); err != nil {
			t.Fatal(err)
		}
		if got := apps.LaunchUncached(unit); got != want {
			t.Errorf("%q: %v, want %v", said, got, want)
		}
	}
	if apps.LaunchUncached(launchUnitPrefix+"20261214T000102Z-000000") || apps.LaunchUncached("../"+unit) {
		t.Error("another launch, or no launch's name, was read")
	}
}
