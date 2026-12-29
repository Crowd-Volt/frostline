package rn

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"testing"
	"time"

	"frostline/domain/nextstep"
	"frostline/internal/metrolog"
	"frostline/internal/sampler"
)

// fakeNode is the `node` of the fake Expo project: Expo's linking tool answers from fixed text, `expo start` is a small Metro.
func fakeNode(dir string, args []string) int {
	switch filepath.Base(args[0]) {
	case "--version":
		_ = appendFile(filepath.Join(dir, "asked.log"), args[0]+"\n")
		_, _ = os.Stdout.WriteString("v24.1.0\n")
		return 0
	case "autolinking":
		_ = appendFile(filepath.Join(dir, "asked.log"), args[1]+"\n")
		if together := os.Getenv("RN_FAKE_LINKING_TOGETHER"); together != "" && !askedWithin(dir, 10*time.Second, strings.Fields(together)...) {
			return 1
		}
		_, _ = os.Stdout.WriteString(map[string]string{
			"resolve": `{"modules":[{"packageName":"expo-symbols","pods":[{"podName":"ExpoSymbols"}]},` +
				`{"packageName":"expo-splash-screen","pods":[{"podName":"ExpoSplashScreen"}]},{"packageName":"expo-dev-client","pods":[{"podName":"expo-dev-client"}]}]}`,
			"react-native-config": `{"dependencies":{"react-native-svg":{"platforms":{"ios":{"podspecPath":"/p/RNSVG.podspec"}}}` + os.Getenv("RN_FAKE_NATIVE") + `}}`,
		}[args[1]])
		return 0
	case "cli":
		_ = os.WriteFile(filepath.Join(dir, "metro.pid"), []byte(strconv.Itoa(os.Getpid())), 0o600)
		_ = os.WriteFile(filepath.Join(dir, "metro.args"), []byte(strings.Join(args[1:], " ")), 0o600)
		_ = os.WriteFile(filepath.Join(dir, "metro.env"), []byte(strings.Join(os.Environ(), "\n")), 0o600)
		if os.Getenv("RN_FAKE_METRO_FAILS") != "" {
			_, _ = os.Stderr.WriteString("ConfigError: Cannot parse app.json\n")
			return 1
		}
		_, _ = os.Stdout.WriteString(os.Getenv("RN_FAKE_METRO_SAYS"))
		if os.Getenv("RN_FAKE_METRO_AFTER_QUESTIONS") != "" && !askedWithin(dir, 10*time.Second, "status", "net") {
			_, _ = os.Stderr.WriteString("ConfigError: nobody asked the device while Metro started\n")
			return 1
		}
		root, _ := os.Getwd()
		server := &http.Server{Addr: "127.0.0.1:" + args[len(args)-1], ReadHeaderTimeout: time.Second, Handler: fakeProjectMetro(root)}
		_ = server.ListenAndServe()
		return 1
	}
	return 2
}

// askedWithin is whether the box heard each of these verbs before the time was up.
func askedWithin(dir string, limit time.Duration, verbs ...string) bool {
	for until := time.Now().Add(limit); time.Now().Before(until); time.Sleep(20 * time.Millisecond) {
		data, _ := os.ReadFile(filepath.Join(dir, "asked.log")) //nolint:gosec // the test's own file
		asked := strings.Fields(string(data))
		if !slices.ContainsFunc(verbs, func(verb string) bool { return !slices.Contains(asked, verb) }) {
			return true
		}
	}
	return false
}

func fakeProjectMetro(root string) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.RawQuery == "broken" {
			http.Error(w, "JsonFileError: Error parsing\n app.json", http.StatusInternalServerError)
			return
		}
		if r.URL.Path == "/status" {
			w.Header().Set("X-React-Native-Project-Root", root)
			_, _ = io.WriteString(w, "packager-status:running")
			return
		}
		_, _ = io.WriteString(w, "{}")
	})
}

type fakeExpo struct {
	*fakeBox
	archive []byte
	missing int // bytes the server announces and never sends
	fetched int
	port    int
}

// newFakeExpo is a fake box whose caller stands in an installed Expo SDK 58 project, with Expo's servers and node faked.
func newFakeExpo(t *testing.T) *fakeExpo {
	t.Helper()
	x := &fakeExpo{fakeBox: newFakeBox(t, false)}
	x.metro.Close()
	x.port = freePort(t)
	project := x.env.Cwd
	writeFile(t, filepath.Join(project, "package.json"), `{"dependencies":{"expo":"~58.1.5","react-native-svg":"1"}}`)
	plantFile(t, filepath.Join(project, "node_modules", "expo", "package.json"), `{"version":"58.1.5"}`)
	bin := t.TempDir()
	writeFile(t, filepath.Join(bin, "node"), "#!/bin/sh\nRN_FAKE_FRONT=1 exec '"+os.Args[0]+"' fake-node \"$@\"\n")
	if err := os.Chmod(filepath.Join(bin, "node"), 0o700); err != nil { //nolint:gosec // a program
		t.Fatal(err)
	}
	t.Setenv("PATH", bin+":"+os.Getenv("PATH"))
	t.Setenv("RN_FAKE_DIR", x.dir)
	t.Setenv("CI", "true")
	x.env.CLI.Env = append(x.env.CLI.Env, "PATH="+os.Getenv("PATH"), "CI=true", "RN_FAKE_PROBE=1", "RN_FAKE_METRO=any", "RN_FAKE_ASKS="+goodBundle)
	x.archive = tarGz(t, map[string]string{"Info.plist": "<plist/>", "Expo Go": "binary"})
	server := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_ = appendFile(filepath.Join(x.dir, "asked.log"), r.URL.Path+"\n")
		switch r.URL.Path {
		case "/versions":
			_, _ = fmt.Fprintf(w, `{"data":{"sdkVersions":{"58.0.0":{"iosClientVersion":"58.0.9","iosClientUrl":"https://%s/go.tar.gz"}}}}`, r.Host)
		case "/sdk-58/ios/Podfile.lock":
			_, _ = io.WriteString(w, "PODS:\n  - ExpoSymbols (58.0.5):\n    - ExpoModulesCore\n  - RNSVG/common (15.1.0)\n\nDEPENDENCIES:\n  - NitroMmkv (from `x`)\n")
		case "/sdk-58/package.json":
			_, _ = io.WriteString(w, `{"dependencies":{"expo-splash-screen":"1"}}`)
		case "/go.tar.gz":
			x.fetched++
			w.Header().Set("Content-Length", strconv.Itoa(len(x.archive)+x.missing))
			_, _ = w.Write(x.archive)
		default:
			http.NotFound(w, r)
		}
	}))
	t.Cleanup(server.Close)
	oldVersions, oldSource, oldClient := expoVersionsURL, expoGoSourceURL, expoClient
	expoVersionsURL, expoGoSourceURL, expoClient = server.URL+"/versions", server.URL+"/sdk-%s/", server.Client()
	t.Cleanup(func() { expoVersionsURL, expoGoSourceURL, expoClient = oldVersions, oldSource, oldClient })
	return x
}

const goodBundle = "/index.bundle?platform=ios&dev=true" // what Expo Go asks Metro for

func plantFile(t *testing.T, path, text string) {
	t.Helper()
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		t.Fatal(err)
	}
	writeFile(t, path, text)
}

func (x *fakeExpo) up(t *testing.T, args ...string) (map[string]any, int) {
	t.Helper()
	return x.run(t, append([]string{"up", "--port", strconv.Itoa(x.port)}, args...)...)
}

func (x *fakeExpo) file(name string) string {
	data, _ := os.ReadFile(filepath.Join(x.dir, name)) //nolint:gosec // the test's own file
	return string(data)
}

func freePort(t *testing.T) int {
	t.Helper()
	listener, err := new(net.ListenConfig).Listen(t.Context(), "tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = listener.Close() }()
	return portOf(t, listener.Addr())
}

// An app that died of a JavaScript error at its start is up all the same: the answer names the error, also when the session runs already, and
// a person reads it.
func TestRnUpNamesTheErrorThatMetroWasTold(t *testing.T) {
	x := withExpoGo(t)
	t.Setenv("RN_FAKE_METRO_SAYS", "iOS Bundled 8ms index.ts (1 module)\n ERROR  [TypeError: x is undefined] \n\nCall Stack\n  <global> (src/a.ts:4:2)\n")
	x.env.CLI.Env = append(x.env.CLI.Env, "RN_FAKE_METRO_SAYS="+os.Getenv("RN_FAKE_METRO_SAYS"))
	for _, already := range []any{nil, true} {
		result, code := x.up(t)
		said, _ := result["js_error"].(map[string]any)
		if code != 0 || result["already"] != already || said["message"] != "TypeError: x is undefined" || said["at"] != "src/a.ts:4" {
			t.Errorf("already %v: %v (%d)", already, result, code)
		}
	}
	x.run(t, "down")
	var errs bytes.Buffer
	person := &Env{IO: IO{Stderr: &errs}, Getenv: func(string) string { return "" }}
	person.humanSummary(map[string]any{"ok": true, "forwards": []any{map[string]any{"role": "metro"}}, "js_error": &metrolog.Error{Message: "TypeError: x is undefined", At: "src/a.ts:4"}})
	if !strings.Contains(errs.String(), "The app has a JavaScript error: TypeError: x is undefined src/a.ts:4\n") {
		t.Errorf("a person reads %s", errs.String())
	}
}

// One command: Expo Go fetched and added, Metro started with what it needs, the phone up, and all of it ended by rn down.
func TestRnUpOpensAnExpoProjectInExpoGo(t *testing.T) {
	x := newFakeExpo(t)
	x.env.CLI.Env = append(x.env.CLI.Env, "NODE_CHANNEL_FD=3", "RN_FAKE_METRO_SAYS=Starting Metro\n")
	left := filepath.Join(os.Getenv("XDG_STATE_HOME"), "frostline", "rn", "expo-go-killed") // by an rn up that had no chance to
	if err := os.MkdirAll(left, 0o700); err != nil {
		t.Fatal(err)
	}
	result, code := x.up(t)
	if code != 0 || !ok(result) {
		t.Fatalf("answer %v (%d)", result, code)
	}
	if _, err := os.Stat(left); err == nil {
		t.Error("what a killed rn up left is still there")
	}
	t.Cleanup(func() { x.run(t, "down") })
	sum := sha256.Sum256(x.archive)
	if got, _ := result["expo_go"].(map[string]any); got["version"] != "58.0.9" || got["sha256"] != hex.EncodeToString(sum[:]) {
		t.Errorf("expo_go %v", result["expo_go"])
	}
	if log := x.file("app.log"); !strings.Contains(log, "ExpoGo-58.app --name ExpoGo-58 --no-warm") {
		t.Errorf("app add: %q", log)
	}
	if up := x.file("up.log"); !strings.HasPrefix(up, "up ExpoGo-58 ") {
		t.Errorf("up: %q", up)
	}
	if args := x.file("metro.args"); args != "start --go --host localhost --port "+strconv.Itoa(x.port) {
		t.Errorf("metro: %q", args)
	}
	env := strings.Split(x.file("metro.env"), "\n")
	ours := slices.ContainsFunc(env, func(entry string) bool {
		return strings.HasPrefix(entry, "FROSTLINE_") || strings.HasPrefix(entry, "NODE_CHANNEL_")
	})
	if ours || slices.Contains(env, "CI=true") || !slices.Contains(env, "EXPO_UNSTABLE_BONJOUR=0") || !strings.Contains(x.file("metro.env"), "ipv4first") {
		t.Errorf("Metro's environment: %q", env)
	}
	if log := text(result, "metro_log"); log == "" {
		t.Errorf("no metro_log in %v", result)
	}
	status, _ := x.run(t, "status")
	if loaded, _ := status["metro_loaded"].(float64); text(status, "metro_log") != text(result, "metro_log") || loaded == 0 { // the app asked for its JavaScript
		t.Errorf("status %v", status)
	}
	if again, c := x.up(t); c != 0 || again["already"] != true || x.fetched != 1 {
		t.Errorf("a second rn up: %v (%d), %d downloads", again, c, x.fetched)
	}
	if down, c := x.run(t, "down"); c != 0 || down["rn_session"] != "ended" {
		t.Fatalf("down %v (%d)", down, c)
	}
	if _, answers := metroAt(t.Context(), x.port); answers {
		t.Error("the Metro this session started still answers after rn down")
	}
}

// A printed `rn up` is the one that was typed: in the project's folder nobody named Expo Go.
func TestTheNextRnUpOfAProjectNamesNoApp(t *testing.T) {
	quick(t)
	x := newFakeExpo(t)
	writeFile(t, filepath.Join(x.dir, "wait-miss"), "")
	t.Cleanup(func() { x.run(t, "down") })
	want := fmt.Sprintf("frostline --device d1 rn up --port %d --wait-for 'Welcome to Expo'", x.port)
	for _, app := range []string{"", "ExpoGo-58"} {
		args := []string{"--wait-for", "Sign in"}
		if app != "" {
			args, want = append([]string{app}, args...), strings.Replace(want, "rn up", "rn up "+app, 1)
		}
		if result, code := x.up(t, args...); code != 1 || result["error"] != "not-ready" || text(result, "next") != want {
			t.Errorf("rn up %q: next %q, want %q (%d)", app, text(result, "next"), want, code)
		}
		x.run(t, "down")
	}
}

// The device's status and its address are asked while Metro starts: this Metro starts only after both questions.
func TestRnUpAsksTheDeviceWhileMetroStarts(t *testing.T) {
	x := newFakeExpo(t)
	x.env.CLI.Env = append(x.env.CLI.Env, "RN_FAKE_METRO_AFTER_QUESTIONS=1")
	if result, code := x.up(t); code != 0 || !ok(result) {
		t.Fatalf("answer %v (%d)", result, code)
	}
	x.run(t, "down")
	if asked := strings.Fields(x.file("asked.log")); slices.Index(asked, "status") > slices.Index(asked, "up") {
		t.Errorf("asked %v", asked)
	}
}

// A device that was in use when it was asked early may be free when Metro answers, and one that was free may be in use by then.
func TestRnUpRefusesNothingByTheEarlyLook(t *testing.T) {
	inUse := `{"ok":true,"supervisor_alive":true,"state":"ready","session":"other-1"}`
	free := `{"ok":true,"supervisor_alive":false}`
	x := newFakeExpo(t)
	writeFile(t, filepath.Join(x.dir, "status"), inUse+"\n"+free)
	if result, code := x.up(t); code != 0 || !ok(result) {
		t.Errorf("in use early, free later: %v (%d)", result, code)
	}
	x.run(t, "down")
	writeFile(t, filepath.Join(x.dir, "status"), inUse)
	if result, code := x.up(t); code != 1 || !strings.Contains(text(result, "message"), errDeviceUp.msg) {
		t.Errorf("in use both times: %v (%d)", result, code)
	}
	writeFile(t, filepath.Join(x.dir, "status"), free+"\n"+inUse)
	x.env.CLI.Env = append(x.env.CLI.Env, "RN_FAKE_STATUS_HOLDS=0s")
	if result, code := x.up(t); code != 1 || !strings.Contains(text(result, "message"), errDeviceUp.msg) {
		t.Errorf("free by an answer too old to go by, in use now: %v (%d)", result, code)
	}
}

// What says whether Expo Go has the project's native code is asked at once: here no question of Expo's linking tool is answered before the
// other one and Expo's list are asked for, and a check that cannot run would let the package through.
func TestRnUpChecksTheNativePackagesAtOnce(t *testing.T) {
	x := newFakeExpo(t)
	writeFile(t, filepath.Join(x.env.Cwd, "node_modules", "expo", "package.json"), `{"version":"58.1.5","engines":{"node":">=22"}}`)
	t.Setenv("RN_FAKE_LINKING_TOGETHER", "--version resolve react-native-config /sdk-58/ios/Podfile.lock")
	t.Setenv("RN_FAKE_NATIVE", `,"react-native-mmkv":{"platforms":{"ios":{"podspecPath":"/p/NitroMmkv.podspec"}}}`)
	if result, code := x.up(t); code != 1 || !strings.Contains(text(result, "message"), "native code of react-native-mmkv, and") {
		t.Fatalf("answer %v (%d)", result, code)
	}
}

func TestRnUpNamesTheNativePackagesExpoGoDoesNotHave(t *testing.T) {
	x := newFakeExpo(t)
	t.Setenv("RN_FAKE_NATIVE", `,"react-native-mmkv":{"platforms":{"ios":{"podspecPath":"/p/NitroMmkv.podspec"}}}`)
	result, code := x.up(t)
	if code != 1 || result["error"] != "unsupported" || !strings.Contains(text(result, "message"), "native code of react-native-mmkv, and") ||
		text(result, "next") != "frostline --device d1 rn up ExpoGo-58" || !strings.Contains(text(result, "hint"), devBuildDocs) || x.fetched != 0 {
		t.Fatalf("answer %v (%d), %d downloads", result, code, x.fetched)
	}
	if result, code = x.up(t, "ExpoGo-58"); code != 0 || !ok(result) { // named: opened anyway
		t.Fatalf("answer %v (%d)", result, code)
	}
	x.run(t, "down")
}

func TestRnUpInExpoGoLeavesTheCallersOwnMetro(t *testing.T) {
	x := newFakeExpo(t)
	writeFile(t, filepath.Join(x.dir, "apps.json"), `{"name":"ExpoGo-58"}`)
	own := httptest.NewServer(fakeProjectMetro(x.env.Cwd))
	t.Cleanup(own.Close)
	x.port = portOf(t, own.Listener.Addr())
	if result, code := x.up(t); code != 0 || result["metro_log"] != nil || x.fetched != 0 {
		t.Fatalf("answer %v (%d), %d downloads", result, code, x.fetched)
	}
	x.run(t, "down")
	if _, answers := metroAt(t.Context(), x.port); !answers || x.file("metro.args") != "" {
		t.Error("the caller's own Metro was replaced or stopped")
	}
	other := httptest.NewServer(fakeProjectMetro(t.TempDir()))
	t.Cleanup(other.Close)
	x.port = portOf(t, other.Listener.Addr())
	if result, code := x.up(t); code != 1 || result["error"] != "busy" || !strings.Contains(text(result, "next"), "rn up --port ") {
		t.Fatalf("another project's Metro: %v (%d)", result, code)
	}
}

// A Metro somebody started with CI set serves the app and watches nothing: the answer is ok and says that no edit will show.
func TestRnUpWarnsOfAMetroThatWatchesNothing(t *testing.T) {
	if !peerCheck {
		t.Skip("only Linux names the process that serves a port")
	}
	x := newFakeExpo(t)
	writeFile(t, filepath.Join(x.dir, "apps.json"), `{"name":"ExpoGo-58"}`)
	metro := exec.Command(os.Args[0], "fake-node", "cli", "start", strconv.Itoa(x.port)) //nolint:gosec,noctx // this test's own binary
	metro.Dir, metro.Env = x.env.Cwd, append(os.Environ(), "RN_FAKE_FRONT=1", "CI=1")
	if err := metro.Start(); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = metro.Process.Kill(); _ = metro.Wait() })
	if err := sampler.Until(t.Context(), sampler.ForeignServer, 20*time.Millisecond, func(ctx context.Context) (bool, error) {
		root, _ := metroAt(ctx, x.port)
		return root != "", nil
	}); err != nil {
		t.Fatal(err)
	}
	result, code := x.up(t)
	want := "env -u CI EXPO_UNSTABLE_BONJOUR=0 NODE_OPTIONS=--dns-result-order=ipv4first npx expo start --go --host localhost --port " + strconv.Itoa(x.port)
	if code != 0 || !strings.HasSuffix(text(result, "warning"), want) {
		t.Fatalf("answer %v (%d)", result, code)
	}
	x.run(t, "down")
}

// Metro without ipv4first can listen on [::1] alone, which no device reaches: refused at once, with the line to type.
func TestRnUpNamesAMetroOnIPv6Only(t *testing.T) {
	x := newFakeExpo(t)
	writeFile(t, filepath.Join(x.dir, "apps.json"), `{"name":"ExpoGo-58"}`)
	six, err := new(net.ListenConfig).Listen(t.Context(), "tcp6", "[::1]:0")
	if err != nil {
		t.Skip("no IPv6 loopback here")
	}
	t.Cleanup(func() { _ = six.Close() })
	x.port = portOf(t, six.Addr())
	result, code := x.up(t)
	if code != 1 || !strings.Contains(text(result, "message"), "[::1]:"+strconv.Itoa(x.port)+" only") || !strings.Contains(text(result, "hint"), "npx expo start --go") ||
		!strings.HasPrefix(text(result, "next"), "frostline --device d1 rn up ") {
		t.Fatalf("answer %v (%d)", result, code)
	}
}

func TestRnUpSaysWhyMetroDidNotStart(t *testing.T) {
	x := newFakeExpo(t)
	writeFile(t, filepath.Join(x.dir, "apps.json"), `{"name":"ExpoGo-58"}`)
	x.env.CLI.Env = append(x.env.CLI.Env, "RN_FAKE_METRO_FAILS=1")
	result, code := x.up(t)
	if code != 1 || !strings.Contains(text(result, "message"), "Cannot parse app.json") || x.file("up.log") != "" {
		t.Fatalf("answer %v (%d)", result, code)
	}
}

func TestFindExpoProject(t *testing.T) {
	dir := t.TempDir()
	if p, err := findExpoProject(dir); p != nil || err != nil {
		t.Fatalf("no project: %v %v", p, err)
	}
	writeFile(t, filepath.Join(dir, "package.json"), `{"dependencies":{"expo":"58"}}`)
	if _, err := findExpoProject(dir); err == nil || !strings.Contains(err.Error(), "not installed") {
		t.Fatalf("not installed: %v", err)
	}
	plantFile(t, filepath.Join(dir, "node_modules", "expo", "package.json"), `{"version":"58.1.5"}`)
	sub := filepath.Join(dir, "src")
	if err := os.Mkdir(sub, 0o700); err != nil {
		t.Fatal(err)
	}
	e := &Env{Cwd: sub}
	if p, err := e.expoFor(""); err != nil || p == nil || p.sdk != "58" || p.dir != dir {
		t.Fatalf("project %+v %v", p, err)
	}
	if p, err := e.expoFor("MyApp"); p != nil || err != nil {
		t.Fatalf("an app of the caller's own: %v %v", p, err)
	}
	if _, err := e.expoFor("ExpoGo-55"); err == nil || !strings.Contains(err.Error(), "this one is SDK 58") {
		t.Fatalf("another SDK: %v", err)
	}
}

// The phone comes up and nothing of the project shows: rn up must not say ok, and neither must the next one, which finds the session.
func TestRnUpIsNotOkWhenNothingOfTheProjectShows(t *testing.T) {
	const killMetro = "kill -9 $(cat $RN_FAKE_DIR/metro.pid)"
	label := []string{"--wait-for", "Home"}
	for _, c := range []struct {
		name, setting, kind, message, next, hint string
		first                                    []string
	}{
		{"Metro ends while the phone starts", "RN_FAKE_WHILE_UP=" + killMetro, "no-metro", "has ended", "frostline --device d1 rn down", "why Metro ended is in ", nil},
		{"Metro ends while rn up waits for the label", "RN_FAKE_WHILE_WAITING=" + killMetro, "no-metro", "has ended", "frostline --device d1 rn down", "why Metro ended is in ", label},
		{"Expo Go never asks for it", "RN_FAKE_ASKS=/status", "not-ready", "has not asked Metro for this project's JavaScript", "frostline --device d1 look", "Metro's output is in ", nil},
		{"Expo Go gets an error for it", "RN_FAKE_ASKS=/?broken", "not-ready", "got an error, so nothing of the project shows. JsonFileError: Error parsing app.json (Metro answered 500)", "frostline --device d1 look", "Metro's output is in ", nil},
	} {
		x := withExpoGo(t)
		x.env.CLI.Env = append(x.env.CLI.Env, "RN_FAKE_ASK_WAIT=300ms", c.setting)
		for i, args := range [][]string{c.first, nil, label} { // the first starts it, the others find it
			if i > 0 { // a session that was there may be somebody's work: it is looked at first
				c.next = strings.Replace(c.next, "rn down", "rn status", 1)
			}
			result, code := x.up(t, args...)
			if code != 1 || result["error"] != c.kind ||
				!strings.Contains(text(result, "message"), c.message) || text(result, "next") != c.next || !strings.Contains(text(result, "hint"), c.hint) ||
				!strings.Contains(text(result, "hint"), "run this again") {
				t.Errorf("%s, rn up %v: %v (%d)", c.name, args, result, code)
			}
		}
		x.run(t, "down")
		x.nothingAnswers(t)
	}
}

// The session's Metro has ended, and something else has its port by now: a server of another kind, or another project's Metro.
func TestRnUpSaysThatSomethingElseHasTheSessionsPort(t *testing.T) {
	x := withExpoGo(t)
	if result, code := x.up(t); code != 0 {
		t.Fatalf("answer %v (%d)", result, code)
	}
	killMetro(t, x.port)
	for want, handler := range map[string]http.Handler{
		"something else answers on port": http.NotFoundHandler(),
		"now serves another project":     fakeProjectMetro(t.TempDir()),
	} {
		listener, err := new(net.ListenConfig).Listen(t.Context(), "tcp", "127.0.0.1:"+strconv.Itoa(x.port))
		if err != nil {
			t.Fatal(err)
		}
		other := &http.Server{Handler: handler, ReadHeaderTimeout: time.Second}
		go func() { _ = other.Serve(listener) }()
		if result, code := x.up(t); code != 1 || result["error"] != "no-metro" || !strings.Contains(text(result, "message"), want) {
			t.Errorf("%s: %v (%d)", want, result, code)
		}
		_ = other.Close()
	}
	x.run(t, "down")
}

// Every refusal ends with a line that can be typed as it stands: it names the device and the port this call named.
func TestARefusalSaysWhatToType(t *testing.T) {
	broken := func(status int) http.Handler {
		return http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) { w.WriteHeader(status) })
	}
	for _, c := range []struct {
		change                    func(t *testing.T, x *fakeExpo)
		name, message, hint, next string
	}{
		{name: "no network", message: "could not ask Expo", hint: "check the network of this machine", change: func(t *testing.T, _ *fakeExpo) {
			t.Helper()
			expoVersionsURL = "https://127.0.0.1:" + strconv.Itoa(freePort(t)) + "/"
		}},
		{name: "Expo's server is down", message: "503", hint: "wait a little", change: func(t *testing.T, _ *fakeExpo) {
			t.Helper()
			server := httptest.NewTLSServer(broken(http.StatusServiceUnavailable))
			t.Cleanup(server.Close)
			expoVersionsURL, expoClient = server.URL, server.Client()
		}},
		{name: "a proxy says no", message: "403", hint: "in a browser", change: func(t *testing.T, _ *fakeExpo) {
			t.Helper()
			server := httptest.NewTLSServer(broken(http.StatusForbidden))
			t.Cleanup(server.Close)
			expoVersionsURL, expoClient = server.URL, server.Client()
		}},
		{name: "a network with its own certificate", message: "certificate", hint: "update-ca-certificates", change: func(*testing.T, *fakeExpo) { expoClient = &http.Client{} }},
		{name: "no packages installed", message: "not installed", hint: "in the project, ", next: "npm install", change: func(t *testing.T, x *fakeExpo) {
			t.Helper()
			if err := os.RemoveAll(filepath.Join(x.env.Cwd, "node_modules")); err != nil {
				t.Fatal(err)
			}
		}},
		{name: "half of it", message: "broke off", change: func(_ *testing.T, x *fakeExpo) { x.missing = 10 }},
	} {
		x := newFakeExpo(t)
		c.change(t, x)
		result, code := x.up(t)
		if c.next == "" {
			c.next = "frostline --device d1 rn up --port " + strconv.Itoa(x.port)
		}
		if code != 1 || !strings.Contains(text(result, "message"), c.message) || !strings.Contains(text(result, "hint"), c.hint) || text(result, "next") != c.next {
			t.Errorf("%s: %v (%d)", c.name, result, code)
		}
	}
}

func TestABoxesNextStepStaysAsItIs(t *testing.T) {
	e, o := &Env{Device: "d1"}, &Options{Port: 8082}
	answer := map[string]any{"next": "frostline look", "or": []any{"frostline status"}}
	e.settle(answer, o)
	if got := nextIn(answer); got.Next != "frostline look" || !slices.Equal(got.Or, []string{"frostline status"}) {
		t.Errorf("%+v", got)
	}
	answer["next"] = nextstep.Words("mend it")
	if e.settle(answer, o); len(answer) != 1 || answer["hint"] != "mend it" {
		t.Errorf("%+v", answer)
	}
}

// Expo runs on a Node that is too old until its own code stops it. rn up says so before it fetches 160 MB; a Metro that runs
// already has a Node of its caller's.
func TestRnUpNamesAnOldNodeBeforeTheDownload(t *testing.T) {
	x := newFakeExpo(t)
	plantFile(t, filepath.Join(x.env.Cwd, "node_modules", "expo", "package.json"), `{"version":"58.1.5","engines":{"node":"^22.13.0 || ^24.3.0 || >=27.0.0"}}`)
	node := func(version string) {
		x.node(t, "[ \"$1\" = --version ] && { echo "+version+"; exit; }\nRN_FAKE_FRONT=1 exec '"+os.Args[0]+"' fake-node \"$@\"\n")
	}
	node("v20.18.0")
	for _, args := range [][]string{nil, {"ExpoGo-58"}} {
		result, code := x.up(t, args...)
		if code != 1 || x.fetched != 0 || text(result, "message") != "Expo SDK 58 needs Node.js 22.13.0 or newer, and node is 20.18.0 here" {
			t.Errorf("rn up %v: %v (%d), %d downloads", args, result, code, x.fetched)
		}
	}
	own := httptest.NewServer(fakeProjectMetro(x.env.Cwd))
	t.Cleanup(own.Close)
	free := freePort(t) // after the server has its own
	x.port = portOf(t, own.Listener.Addr())
	if result, code := x.up(t); code != 0 {
		t.Errorf("a Metro that runs: %v (%d)", result, code)
	}
	x.run(t, "down")
	x.port = free
	node("v23.1.0") // between two lines Expo names: Expo says that itself, and runs
	if result, code := x.up(t); code != 0 {
		t.Errorf("a newer one: %v (%d)", result, code)
	}
	x.run(t, "down")
}

// The words of Expo SDK 58 under Node 20: the first line is the cause, and the last ones are where it came out.
func TestFirstTroubleIsTheCause(t *testing.T) {
	log := filepath.Join(t.TempDir(), "metro.log")
	first := "Node.js (v20.18.0) is outdated and unsupported. Please update to a newer Node.js LTS version (required: >=22.13.0)"
	for output, want := range map[string]string{
		first + "\nGo to: https://nodejs.org/en/download\n\nStarting project at /p\nTypeError: x is not a function\n" + strings.Repeat("    at y (z.js:1)\n", 200): first,
		"Starting project at /home/me/Error handling\n\x1b[31mConfigError: Cannot parse app.json\x1b[0m\n    at a\n":                                               "ConfigError: Cannot parse app.json",
		"Starting project at /p\n\nit just ends\n": "Starting project at /p it just ends",
	} {
		writeFile(t, log, output)
		if got := firstTrouble(log); got != want {
			t.Errorf("%q", got)
		}
	}
}

// The port it proposes is one rn up takes: nothing listens on it, on [::1] either.
func TestThePortItNamesIsFreeOnBothLoopbacks(t *testing.T) {
	port := freePort(t)
	six, err := new(net.ListenConfig).Listen(t.Context(), "tcp6", "[::1]:"+strconv.Itoa(port+1))
	if err != nil {
		t.Skip(err)
	}
	t.Cleanup(func() { _ = six.Close() })
	if got := freePortAfter(t.Context(), &Options{Port: port}); got <= port+1 {
		t.Errorf("%d, and [::1]:%d is taken", got, port+1)
	}
}

// RevenueCat's package: before 8.11.0 it throws where Expo Go lacks its native part, and since 9.6.0 it refuses the App Store's key.
func TestRnUpKnowsWhichRevenueCatOpens(t *testing.T) {
	x := withExpoGo(t)
	t.Setenv("RN_FAKE_NATIVE", `,"react-native-purchases":{"platforms":{"ios":{"podspecPath":"/p/RNPurchases.podspec"}}}`)
	for _, c := range []struct {
		version, message, warning string
	}{
		{"8.10.1", "native code of react-native-purchases 8.10.1 (8.11.0 and later run without it), and", ""},
		{"8.11.0", "", "what needs that code does nothing or says so"},
		{"9.6.0", "", "RevenueCat takes only a Test Store key (test_...) in Expo Go"},
	} {
		plantFile(t, filepath.Join(x.env.Cwd, "node_modules", "react-native-purchases", "package.json"), `{"version":"`+c.version+`"}`)
		result, code := x.up(t)
		if (code == 0) != (c.message == "") || !strings.Contains(text(result, "message"), c.message) || !strings.Contains(text(result, "warning"), c.warning) ||
			strings.Contains(text(result, "warning"), "Test Store") != (c.version == "9.6.0") {
			t.Errorf("%s: %v (%d)", c.version, result, code)
		}
		x.run(t, "down")
	}
}

// One rn up of this account fetches at a time: a second one waits for it, and finds the app.
func TestTwoRnUpsFetchExpoGoOnce(t *testing.T) {
	x := newFakeExpo(t)
	if _, err := x.env.stateDirectory(); err != nil {
		t.Fatal(err)
	}
	turn, err := os.OpenFile(filepath.Join(os.Getenv("XDG_STATE_HOME"), "frostline", "rn", "expo-go.lock"), os.O_RDWR|os.O_CREATE, 0o600) //nolint:gosec // the test's own state
	if err != nil || !tryLock(turn, syscall.LOCK_EX) {
		t.Fatal(err)
	}
	time.AfterFunc(500*time.Millisecond, func() {
		_ = appendFile(filepath.Join(x.dir, "apps.json"), `{"name":"ExpoGo-58"}`)
		_ = turn.Close()
	})
	if result, code := x.up(t); code != 0 || x.fetched != 0 {
		t.Errorf("answer %v (%d), %d downloads", result, code, x.fetched)
	}
	x.run(t, "down")
}

// Another rn up adds Expo Go between this one's look and its turn to fetch: it is not fetched again.
func TestRnUpLooksAgainBeforeItFetches(t *testing.T) {
	x := newFakeExpo(t)
	writeFile(t, filepath.Join(x.dir, "apps-late.json"), `{"name":"ExpoGo-58"}`)
	if result, code := x.up(t); code != 0 || x.fetched != 0 {
		t.Errorf("answer %v (%d), %d downloads", result, code, x.fetched)
	}
	x.run(t, "down")
}
