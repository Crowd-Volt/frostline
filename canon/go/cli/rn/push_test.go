package rn

import (
	"bytes"
	"encoding/binary"
	"encoding/json"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"slices"
	"strconv"
	"strings"
	"sync"
	"testing"
)

// fakeExporter stands in for `npx expo export:embed` and `npx react-native bundle`: it logs its words, writes FAKE_BUNDLE as
// the bundle, one loose image, and with --asset-catalog-dest one catalog image. FAKE_EXPORT_FILE adds a file of that name.
const fakeExporter = `#!/bin/sh
echo "$*" >> "$FAKE_LOG"
while [ $# -gt 0 ]; do
  case $1 in
    --bundle-output) bundle=$2; shift ;;
    --assets-dest) assets=$2; shift ;;
    --asset-catalog-dest) catalog=$2; shift ;;
  esac
  shift
done
[ -n "$FAKE_EXPORT_FAIL" ] && { echo "SyntaxError: App.tsx: Unexpected token (3:1)" >&2; exit 1; }
printf '%s' "${FAKE_BUNDLE-var a = 1;}" > "$bundle"
mkdir -p "$assets/assets/images" && printf 'png' > "$assets/assets/images/logo.png"
[ -n "$FAKE_EXPORT_FILE" ] && printf 'x' > "$assets/$FAKE_EXPORT_FILE"
if [ -n "$catalog" ]; then
  set="$catalog/RNAssets.xcassets/assets_images_photo.imageset"
  mkdir -p "$set" && printf 'jpeg' > "$set/photo.jpg"
  printf '{"images":[{"filename":"photo.jpg","scale":"2x","idiom":"universal"}]}' > "$set/Contents.json"
fi
exit 0
`

// fakeHermesc writes a Hermes header of bytecode FAKE_HBC (default 96) followed by the source.
const fakeHermesc = `#!/bin/sh
while [ $# -gt 0 ]; do [ "$1" = -out ] && out=$2; last=$1; shift; done
printf '\306\037\274\003\301\003\031\037' > "$out"
printf "$(printf '\\%03o' "${FAKE_HBC:-96}")\000\000\000" >> "$out"
cat "$last" >> "$out"
`

const testInfoPlist = `<?xml version="1.0" encoding="UTF-8"?>
<plist version="1.0"><dict><key>CFBundleExecutable</key><string>MyApp</string>%s</dict></plist>
`

type pushFixture struct {
	t        *testing.T
	e        *Env
	out, err *bytes.Buffer
	project  string
	shell    string
	front    string // the fake front's folder: app.log
}

func hermesHead(version uint32) []byte {
	head := append([]byte{}, hermesMagic...)
	return binary.LittleEndian.AppendUint32(head, version)
}

// newPushFixture is a project with one native package and a release shell. hermes makes the shell's bundle bytecode 96;
// catalog sets RCTUseAssetCatalog.
func newPushFixture(t *testing.T, hermes, catalog bool) *pushFixture {
	t.Helper()
	root := t.TempDir()
	bin := filepath.Join(root, "bin")
	write(t, filepath.Join(bin, "npx"), fakeExporter, 0o755)
	write(t, filepath.Join(bin, "hermesc"), fakeHermesc, 0o755)
	t.Setenv("PATH", bin+string(os.PathListSeparator)+os.Getenv("PATH"))
	t.Setenv("FAKE_LOG", filepath.Join(root, "export.log"))
	for _, name := range []string{"FAKE_BUNDLE", "FAKE_EXPORT_FILE", "FAKE_EXPORT_FAIL", "FAKE_HBC", "RN_FAKE_APP_REFUSE"} {
		t.Setenv(name, "")
		_ = os.Unsetenv(name)
	}

	project := filepath.Join(root, "MyApp")
	write(t, filepath.Join(project, "package.json"), `{"name":"my-app"}`, 0o644)
	write(t, filepath.Join(project, "app.json"), `{"expo":{"name":"MyApp","extra":{"api":"one"}}}`, 0o644)
	write(t, filepath.Join(project, "node_modules", "expo-image", "package.json"), `{"name":"expo-image","version":"1.0.0"}`, 0o644)
	write(t, filepath.Join(project, "node_modules", "expo-image", "ios", "Image.swift"), "", 0o644)
	write(t, filepath.Join(project, "node_modules", "left-pad", "package.json"), `{"name":"left-pad","version":"1.3.0"}`, 0o644)

	shell := filepath.Join(root, "build", "MyApp.app")
	keys := ""
	if catalog {
		keys = "<key>RCTUseAssetCatalog</key><true/>"
		write(t, filepath.Join(shell, imageBundle, "Assets.car"), "car", 0o644)
		write(t, filepath.Join(shell, imageBundle, "Info.plist"), "<plist/>", 0o644)
	}
	write(t, filepath.Join(shell, "Info.plist"), strings.Replace(testInfoPlist, "%s", keys, 1), 0o644)
	write(t, filepath.Join(shell, "MyApp"), string(machoMagics[3])+"binary", 0o644) // an archive dropped its execute bit
	write(t, filepath.Join(shell, "_CodeSignature", "CodeResources"), "sig", 0o644)
	write(t, filepath.Join(shell, "assets", "images", "old.png"), "old", 0o644)
	bundle := "var old = 1;"
	if hermes {
		bundle = string(hermesHead(96)) + bundle
	}
	write(t, filepath.Join(shell, bundleName), bundle, 0o644)

	front := t.TempDir()
	f := &pushFixture{t: t, out: &bytes.Buffer{}, err: &bytes.Buffer{}, project: project, shell: shell, front: front}
	f.e = &Env{JSON: true, Home: filepath.Join(root, "home"), Cwd: project, IO: IO{Stdout: f.out, Stderr: f.err},
		CLI: CLI{Argv: []string{os.Args[0]}, Env: append(os.Environ(), "RN_FAKE_FRONT=1", "RN_FAKE_DIR="+front)}}
	return f
}

func msgOf(value any) string {
	s, _ := value.(string)
	return s
}

func write(t *testing.T, path, body string, mode os.FileMode) {
	t.Helper()
	if err := os.MkdirAll(filepath.Dir(path), 0o750); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(body), mode); err != nil {
		t.Fatal(err)
	}
}

func read(t *testing.T, path string) string {
	t.Helper()
	data, err := os.ReadFile(path) //nolint:gosec // the test's own file
	if err != nil {
		t.Fatal(err)
	}
	return string(data)
}

// run is one `rn push` or `rn stamp`: its exit code and its one JSON answer.
func (f *pushFixture) run(args ...string) (int, map[string]any) {
	f.t.Helper()
	f.out.Reset()
	f.err.Reset()
	code, err := Run(f.t.Context(), f.e, args)
	if err != nil {
		f.t.Fatalf("%v: %v", args, err)
	}
	var answer map[string]any
	if jerr := json.Unmarshal(f.out.Bytes(), &answer); jerr != nil {
		f.t.Fatalf("%v answered %q (stderr %q): %v", args, f.out.String(), f.err.String(), jerr)
	}
	return code, answer
}

func TestPushOutWritesTheAppWithTheNewJavaScriptAndLeavesTheNativeFilesAlone(t *testing.T) {
	f := newPushFixture(t, true, false)
	out := filepath.Join(t.TempDir(), "dist", "MyApp.app")
	code, answer := f.run("push", "--shell", f.shell, "--out", out, "--hermesc", "hermesc-not-a-path-here")
	if code != 1 || !strings.Contains(msgOf(answer["message"]), "no Hermes compiler at") {
		t.Fatalf("a missing --hermesc: %d %v", code, answer)
	}
	hermesc, err := exec.LookPath("hermesc")
	if err != nil {
		t.Fatal(err)
	}
	t.Setenv("FAKE_BUNDLE", "var shown = 'Push 1';")
	code, answer = f.run("push", "--shell", f.shell, "--out", out, "--hermesc", hermesc, "--exporter", "expo")
	if code != 0 || answer["ok"] != true || answer["native"] != nativeRecorded || answer["app"] != out {
		t.Fatalf("push --out: %d %v %s", code, answer, f.err)
	}
	if got := read(t, filepath.Join(out, bundleName)); got != string(hermesHead(96))+"var shown = 'Push 1';" {
		t.Errorf("the bundle is %q", got)
	}
	if _, err := os.Stat(filepath.Join(out, "assets", "images", "old.png")); err == nil {
		t.Error("the shell's old assets folder survived: it is replaced whole")
	}
	if read(t, filepath.Join(out, "assets", "images", "logo.png")) != "png" || read(t, filepath.Join(out, "MyApp")) != string(machoMagics[3])+"binary" {
		t.Error("the new image or the executable is wrong")
	}
	if info, err := os.Stat(filepath.Join(out, "MyApp")); err != nil || info.Mode()&0o100 == 0 {
		t.Errorf("the executable lost its execute bit: %v %v", info, err)
	}
	if stamp, err := readStamp(out); err != nil || stamp == nil || stamp.Inputs["package expo-image"] != "1.0.0" || stamp.Inputs["package left-pad"] != "" {
		t.Errorf("the stamp: %+v %v", stamp, err)
	}
	if read(t, filepath.Join(f.shell, bundleName)) != string(hermesHead(96))+"var old = 1;" {
		t.Error("the push changed the shell it was given")
	}
	logged := read(t, os.Getenv("FAKE_LOG"))
	for _, want := range []string{"--no-install expo export:embed --platform ios --dev false --minify false --bundle-output"} {
		if !strings.Contains(logged, want) {
			t.Errorf("the export ran %q, without %q", logged, want)
		}
	}
	if _, err := os.Stat(filepath.Join(f.front, "app.log")); err == nil {
		t.Error("push --out added an app")
	}
	// A second push to the same --out replaces the first; a folder no push wrote is never replaced.
	if code, answer = f.run("push", "--shell", f.shell, "--out", out, "--hermesc", hermesc, "--exporter", "expo"); code != 0 {
		t.Fatalf("push --out again: %v", answer)
	}
	mine := filepath.Join(t.TempDir(), "Mine.app")
	write(t, filepath.Join(mine, "keep"), "mine", 0o644)
	code, answer = f.run("push", "--shell", f.shell, "--out", mine, "--hermesc", hermesc)
	if code != 1 || !strings.Contains(msgOf(answer["message"]), "no push made it") || read(t, filepath.Join(mine, "keep")) != "mine" {
		t.Errorf("an --out no push wrote: %d %v", code, answer)
	}
}

func TestPushRefusesBytecodeTheShellCannotRun(t *testing.T) {
	f := newPushFixture(t, true, false)
	t.Setenv("FAKE_HBC", "98")
	code, answer := f.run("push", "--shell", f.shell, "--out", filepath.Join(t.TempDir(), "MyApp.app"), "--hermesc", filepath.Join(filepath.Dir(f.project), "bin", "hermesc"))
	if code != 1 || answer["message"] != "the project compiles to Hermes bytecode 98 and the shell runs 96: the shell was built with another React Native version. Build a new shell" {
		t.Errorf("%d %v", code, answer)
	}
}

func TestPushAddsTheAppAndRefusesANativeChange(t *testing.T) {
	f := newPushFixture(t, false, false)
	code, answer := f.run("push", "MyRelease", "--shell", f.shell, "--exporter", "react-native", "--no-warm")
	if code != 0 || answer["name"] != "MyRelease" || answer["native"] != nativeRecorded {
		t.Fatalf("first push: %d %v %s", code, answer, f.err)
	}
	if added, _ := answer["add"].(map[string]any); added["ok"] != true || added["js_loop"] != nil {
		t.Errorf("the front's answer: %v", answer["add"])
	}
	logged := read(t, filepath.Join(f.front, "app.log"))
	if !strings.Contains(logged, "app add "+filepath.Join(f.e.Home, ".cache", "frostline", "rn-shells")) || !strings.Contains(logged, "--name MyRelease --no-warm --json") {
		t.Errorf("app add ran %q", logged)
	}
	if !strings.Contains(f.err.String(), "first launch of this build") {
		t.Errorf("the front's progress did not reach stderr: %q", f.err)
	}
	if exported := read(t, os.Getenv("FAKE_LOG")); !strings.Contains(exported, "react-native bundle --entry-file index.js --platform ios --dev false --minify true") {
		t.Errorf("the plain-JavaScript export ran %q", exported)
	}

	// The next push needs no --shell. JavaScript and app.json's extra are no native change.
	write(t, filepath.Join(f.project, "app.json"), `{"expo":{"extra":{"api":"two"},"name":"MyApp"}}`, 0o644)
	if code, answer = f.run("push", "MyRelease", "--exporter", "react-native"); code != 0 || answer["native"] != nativeUnchanged {
		t.Fatalf("second push: %d %v", code, answer)
	}

	write(t, filepath.Join(f.project, "node_modules", "expo-image", "package.json"), `{"name":"expo-image","version":"2.0.0"}`, 0o644)
	write(t, filepath.Join(f.project, "node_modules", "expo-camera", "expo-module.config.json"), "{}", 0o644)
	write(t, filepath.Join(f.project, "node_modules", "expo-camera", "package.json"), `{"name":"expo-camera","version":"3.0.0"}`, 0o644)
	code, answer = f.run("push", "MyRelease", "--exporter", "react-native")
	if code != 1 || answer["error"] != "native-changed" || !reflect.DeepEqual(answer["changes"], []any{"expo-camera 3.0.0 added", "expo-image 1.0.0 → 2.0.0"}) ||
		!strings.Contains(msgOf(answer["message"]), "build a new shell on a Mac") || answer["next"] != nil || !strings.Contains(msgOf(answer["hint"]), "with rn stamp ") {
		t.Fatalf("a native change: %d %v", code, answer)
	}
	// The same shell passed again is still the shell of the record. The Mac's new shell carries no record: it is taken as it
	// is. So is a shell the caller stamps.
	if code, answer = f.run("push", "MyRelease", "--shell", f.shell, "--exporter", "react-native"); code != 1 || answer["error"] != "native-changed" {
		t.Fatalf("the same shell: %d %v", code, answer)
	}
	write(t, filepath.Join(f.shell, "MyApp"), string(machoMagics[3])+"rebuilt", 0o755)
	if code, answer = f.run("push", "MyRelease", "--shell", f.shell, "--exporter", "react-native"); code != 0 || answer["native"] != nativeRecorded {
		t.Fatalf("a new shell: %d %v", code, answer)
	}
	if code, answer = f.run("stamp", f.shell); code != 0 || answer["inputs"] != float64(3) {
		t.Fatalf("stamp: %d %v", code, answer)
	}
	if code, answer = f.run("push", "MyRelease", "--shell", f.shell, "--exporter", "react-native"); code != 0 || answer["native"] != nativeUnchanged {
		t.Fatalf("a stamped shell: %d %v", code, answer)
	}

	// The front's refusal is the answer, and the kept shell stays the one that worked.
	t.Setenv("RN_FAKE_APP_REFUSE", "1")
	f.e.CLI.Env = append(f.e.CLI.Env, "RN_FAKE_APP_REFUSE=1")
	if code, answer = f.run("push", "MyRelease", "--exporter", "react-native"); code != 1 || answer["error"] != "refused" || answer["message"] != "the app is running: stop it first" {
		t.Errorf("a refused add: %d %v", code, answer)
	}
}

func TestPushCopiesCatalogImagesBesideTheCatalog(t *testing.T) {
	f := newPushFixture(t, false, true)
	out := filepath.Join(t.TempDir(), "MyApp.app")
	if code, answer := f.run("push", "--shell", f.shell, "--out", out, "--exporter", "react-native"); code != 0 {
		t.Fatalf("%v %s", answer, f.err)
	}
	images := filepath.Join(out, imageBundle)
	if read(t, filepath.Join(images, "assets_images_photo@2x.png")) != "jpeg" {
		t.Error("the catalog image is not in RNAssets.bundle under its catalog name")
	}
	if _, err := os.Stat(filepath.Join(images, "Assets.car")); err == nil {
		t.Error("the compiled catalog, which would answer first, is still there")
	}
	if read(t, filepath.Join(images, "Info.plist")) != "<plist/>" {
		t.Error("the bundle's own Info.plist was replaced")
	}
	if !strings.Contains(read(t, os.Getenv("FAKE_LOG")), "--asset-catalog-dest") {
		t.Error("the export was not asked for the catalog")
	}
}

// Two pushes of two projects to one --out share no lock. Each puts its whole app there, and the last one stays.
func TestPushesToOnePathAtOnceEachPutAWholeAppThere(t *testing.T) {
	folder := t.TempDir()
	dst, apps := filepath.Join(folder, "MyApp.app"), make([]string, 8)
	for i := range apps {
		apps[i] = filepath.Join(t.TempDir(), "app")
		for _, name := range []string{"MyApp", "main.jsbundle", "Info.plist"} {
			write(t, filepath.Join(apps[i], name), strconv.Itoa(i), 0o644)
		}
	}
	for round := range 40 {
		var all sync.WaitGroup
		failed := make([]error, len(apps))
		for i, app := range apps {
			all.Go(func() { failed[i] = replaceTree(app, dst) })
		}
		all.Wait()
		if err := errors.Join(failed...); err != nil {
			t.Fatalf("round %d: %v", round, err)
		}
		whose := read(t, filepath.Join(dst, "MyApp"))
		for _, name := range []string{"main.jsbundle", "Info.plist"} {
			if got := read(t, filepath.Join(dst, name)); got != whose {
				t.Fatalf("round %d: %s is of push %s, the program of push %s", round, name, got, whose)
			}
		}
	}
	if left, err := os.ReadDir(folder); err != nil || len(left) != 1 {
		t.Fatalf("beside the app: %v %v", left, err)
	}
}

func TestPushRefusesAnExportOverNativeFiles(t *testing.T) {
	f := newPushFixture(t, false, false)
	t.Setenv("FAKE_EXPORT_FILE", "MyApp")
	code, answer := f.run("push", "--shell", f.shell, "--out", filepath.Join(t.TempDir(), "MyApp.app"), "--exporter", "react-native")
	if code != 1 || answer["message"] != "the export would replace native or signed files of the shell: build a new shell" {
		t.Errorf("%d %v", code, answer)
	}
	t.Setenv("FAKE_EXPORT_FILE", "")
	t.Setenv("FAKE_EXPORT_FAIL", "1")
	code, answer = f.run("push", "--shell", f.shell, "--out", filepath.Join(t.TempDir(), "MyApp.app"), "--exporter", "react-native")
	if code != 1 || !strings.Contains(msgOf(answer["message"]), "npx --no-install react-native bundle failed") || !strings.Contains(f.err.String(), "Unexpected token") {
		t.Errorf("a failed export: %d %v %q", code, answer, f.err)
	}
}

func TestPushRefusesWhatIsNoReleaseShellOrProject(t *testing.T) {
	f := newPushFixture(t, false, false)
	out := filepath.Join(t.TempDir(), "MyApp.app")
	if err := os.Remove(filepath.Join(f.shell, bundleName)); err != nil {
		t.Fatal(err)
	}
	if code, answer := f.run("push", "--shell", f.shell, "--out", out); code != 1 || !strings.Contains(msgOf(answer["message"]), "so it is a development build") {
		t.Errorf("a development build: %d %v", code, answer)
	}
	if code, answer := f.run("push", "--shell", f.project, "--out", out); code != 1 || !strings.Contains(msgOf(answer["message"]), "is not a simulator build") {
		t.Errorf("a folder: %d %v", code, answer)
	}
	if code, answer := f.run("push", "Never Built"); code != 1 || !strings.Contains(msgOf(answer["message"]), "no native build of Never Built yet") ||
		!strings.Contains(msgOf(answer["message"]), "frostline rn push 'Never Built' --shell") {
		t.Errorf("no shell: %d %v", code, answer)
	}
	write(t, filepath.Join(f.shell, bundleName), "var a;", 0o644)
	if err := os.RemoveAll(filepath.Join(f.project, "node_modules")); err != nil {
		t.Fatal(err)
	}
	if code, answer := f.run("push", "--shell", f.shell, "--out", out); code != 1 || !strings.Contains(msgOf(answer["message"]), "has no node_modules") {
		t.Errorf("no dependencies: %d %v", code, answer)
	}
	if code, answer := f.run("push", "--shell", f.shell, "--out", out, "--project", t.TempDir()); code != 1 || !strings.Contains(msgOf(answer["message"]), "is no React Native project") {
		t.Errorf("no project: %d %v", code, answer)
	}
}

func TestPushUsage(t *testing.T) {
	for _, tc := range []struct {
		want string
		args []string
	}{
		{"rn push takes one app name", []string{"push"}},
		{"rn push takes one app name", []string{"push", "A", "B"}},
		{"is not an app name", []string{"push", "../A"}},
		{"--exporter is expo or react-native", []string{"push", "A", "--exporter", "metro"}},
		{"rn push --out needs --shell", []string{"push", "--out", "A.app"}},
		{"a path that ends in .app", []string{"push", "A", "--shell", "S.app", "--out", "dist"}},
		{"rn stamp takes the app it records", []string{"stamp"}},
	} {
		if _, err := Run(t.Context(), &Env{}, tc.args); !errors.Is(err, ErrUsage) || !strings.Contains(err.Error(), tc.want) {
			t.Errorf("%v: %v", tc.args, err)
		}
	}
}

func TestLocalOnly(t *testing.T) {
	for args, want := range map[string]bool{
		"stamp X.app": true, "--json stamp X.app": true, "push --shell S.app --out=A.app": true, "push A --out A.app": true,
		"push A": false, "push A --shell S.app": false, "up A": false, "": false,
	} {
		if got := LocalOnly(strings.Fields(args)); got != want {
			t.Errorf("%q: %v", args, got)
		}
	}
}

func TestNativeInputsCountWhatABuildReads(t *testing.T) {
	project := t.TempDir()
	write(t, filepath.Join(project, "app.json"), `{"expo":{"name":"A","plugins":["expo-router"],"extra":{"x":1}}}`, 0o644)
	write(t, filepath.Join(project, "node_modules", "@scope", "native", "package.json"), `{"name":"@scope/native","version":"2.1.0"}`, 0o644)
	write(t, filepath.Join(project, "node_modules", "@scope", "native", "native.podspec"), "", 0o644)
	write(t, filepath.Join(project, "node_modules", "@scope", "native", "node_modules", "inner", "package.json"), `{"name":"inner","version":"0.1.0"}`, 0o644)
	write(t, filepath.Join(project, "node_modules", "@scope", "native", "node_modules", "inner", "ios", "x.m"), "", 0o644)
	write(t, filepath.Join(project, "ios", "App", "AppDelegate.swift"), "one", 0o644)
	write(t, filepath.Join(project, "ios", "Pods", "Manifest.lock"), "made", 0o644)
	write(t, filepath.Join(project, "ios", "build", "x.o"), "made", 0o644)
	write(t, filepath.Join(project, "patches", "native+2.1.0.patch"), "--- a/node_modules/@scope/native/ios/A.m\n+++ b/node_modules/@scope/native/ios/A.m\n", 0o644)
	write(t, filepath.Join(project, "patches", "js+1.0.0.patch"), "--- a/node_modules/js/index.js\n+++ b/node_modules/js/index.js\n", 0o644)
	write(t, filepath.Join(project, ".git", "HEAD"), "", 0o644) // the workspace's top; not a repository git reads
	t.Setenv("GIT_DIR", filepath.Join(project, "no-such-git"))
	before, err := nativeInputs(t.Context(), project, nil)
	if err != nil {
		t.Fatal(err)
	}
	var names []string
	for name := range before {
		names = append(names, name)
	}
	want := []string{"app.json", "ios/App/AppDelegate.swift", "package @scope/native", "package inner", "patch native+2.1.0.patch"}
	if got := strings.Join(slices.Sorted(slices.Values(names)), ","); got != strings.Join(want, ",") {
		t.Fatalf("inputs %s", got)
	}
	// With plugins, a config plugin may read any field: extra counts.
	write(t, filepath.Join(project, "app.json"), `{"expo":{"name":"A","plugins":["expo-router"],"extra":{"x":2}}}`, 0o644)
	write(t, filepath.Join(project, "ios", "App", "AppDelegate.swift"), "two", 0o644)
	after, err := nativeInputs(t.Context(), project, nil)
	if err != nil {
		t.Fatal(err)
	}
	if got := nativeChanges(before, after); !reflect.DeepEqual(got, []string{"app.json changed", "ios/App/AppDelegate.swift changed"}) {
		t.Errorf("changes %v", got)
	}
	if _, err = nativeInputs(t.Context(), project, []string{"no-such-file"}); err == nil || !strings.Contains(err.Error(), "the native input no-such-file is not a file") {
		t.Errorf("a missing --native-input: %v", err)
	}
	if got := nativeChanges(map[string]string{"package a": "1", "x": "1"}, map[string]string{}); !reflect.DeepEqual(got, []string{"a 1 removed", "x removed"}) {
		t.Errorf("removed %v", got)
	}
}

// x86ELF writes the smallest ELF header of an x86-64 Linux program.
func x86ELF(t *testing.T) string {
	t.Helper()
	head := make([]byte, 64)
	copy(head, "\x7fELF\x02\x01\x01")
	binary.LittleEndian.PutUint16(head[16:], 2)  // an executable
	binary.LittleEndian.PutUint16(head[18:], 62) // x86-64
	binary.LittleEndian.PutUint32(head[20:], 1)
	binary.LittleEndian.PutUint16(head[52:], 64)
	path := filepath.Join(t.TempDir(), "hermesc")
	write(t, path, string(head), 0o755)
	return path
}

func TestTheCompilerOnArm64LinuxRunsUnderQemuOrSaysWhatToInstall(t *testing.T) {
	x86 := x86ELF(t)
	none := func(string) (string, error) { return "", exec.ErrNotFound }
	qemu := func(name string) (string, error) {
		if name == "qemu-x86_64" {
			return "/usr/bin/qemu-x86_64", nil
		}
		return "", exec.ErrNotFound
	}
	if got, err := hostCompiler(x86, "amd64", none); err != nil || !reflect.DeepEqual(got, hermesCompiler{program: x86, path: x86}) {
		t.Errorf("x86-64: %v %v", got, err)
	}
	if got, err := hostCompiler(x86, "arm64", qemu); err != nil || !reflect.DeepEqual(got, hermesCompiler{program: "/usr/bin/qemu-x86_64", path: x86, lead: []string{x86}}) {
		t.Errorf("arm64 with qemu: %v %v", got, err)
	}
	if _, err := hostCompiler(x86, "arm64", none); err == nil || !strings.Contains(err.Error(), "sudo apt-get install -y qemu-user-static") {
		t.Errorf("arm64 without qemu: %v", err)
	}
	native := filepath.Join(t.TempDir(), "hermesc")
	write(t, native, "#!/bin/sh\n", 0o755)
	if got, err := hostCompiler(native, "arm64", none); err != nil || !reflect.DeepEqual(got, hermesCompiler{program: native, path: native}) {
		t.Errorf("a compiler built here: %v %v", got, err)
	}
}
