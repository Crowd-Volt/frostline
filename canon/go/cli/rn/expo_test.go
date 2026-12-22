package rn

import (
	"archive/tar"
	"bytes"
	"compress/gzip"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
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
	"testing"
	"time"

	"frostline/internal/sampler"
)

// fakeNode is the `node` of the fake Expo project: Expo's linking tool answers from fixed text, `expo start` is a small Metro.
func fakeNode(dir string, args []string) int {
	switch filepath.Base(args[0]) {
	case "autolinking":
		_, _ = os.Stdout.WriteString(map[string]string{
			"resolve": `{"modules":[{"packageName":"expo-symbols","pods":[{"podName":"ExpoSymbols"}]},` +
				`{"packageName":"expo-splash-screen","pods":[{"podName":"ExpoSplashScreen"}]},{"packageName":"expo-dev-client","pods":[{"podName":"expo-dev-client"}]}]}`,
			"react-native-config": `{"dependencies":{"react-native-svg":{"platforms":{"ios":{"podspecPath":"/p/RNSVG.podspec"}}}` + os.Getenv("RN_FAKE_NATIVE") + `}}`,
		}[args[1]])
		return 0
	case "cli":
		_ = os.WriteFile(filepath.Join(dir, "metro.args"), []byte(strings.Join(args[1:], " ")), 0o600)
		_ = os.WriteFile(filepath.Join(dir, "metro.env"), []byte(strings.Join(os.Environ(), "\n")), 0o600)
		if os.Getenv("RN_FAKE_METRO_FAILS") != "" {
			_, _ = os.Stderr.WriteString("ConfigError: Cannot parse app.json\n")
			return 1
		}
		root, _ := os.Getwd()
		server := &http.Server{Addr: "127.0.0.1:" + args[len(args)-1], ReadHeaderTimeout: time.Second, Handler: fakeProjectMetro(root)}
		_ = server.ListenAndServe()
		return 1
	}
	return 2
}

func fakeProjectMetro(root string) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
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
	x.env.CLI.Env = append(x.env.CLI.Env, "PATH="+os.Getenv("PATH"), "CI=true")
	x.archive = tarGz(t, map[string]string{"Info.plist": "<plist/>", "Expo Go": "binary"})
	server := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/versions":
			_, _ = fmt.Fprintf(w, `{"data":{"sdkVersions":{"58.0.0":{"iosClientVersion":"58.0.9","iosClientUrl":"https://%s/go.tar.gz"}}}}`, r.Host)
		case "/sdk-58/ios/Podfile.lock":
			_, _ = io.WriteString(w, "PODS:\n  - ExpoSymbols (58.0.5):\n    - ExpoModulesCore\n  - RNSVG/common (15.1.0)\n\nDEPENDENCIES:\n  - NitroMmkv (from `x`)\n")
		case "/sdk-58/package.json":
			_, _ = io.WriteString(w, `{"dependencies":{"expo-splash-screen":"1"}}`)
		case "/go.tar.gz":
			x.fetched++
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

func tarGz(t *testing.T, files map[string]string) []byte {
	t.Helper()
	var out bytes.Buffer
	zip := gzip.NewWriter(&out)
	pack := tar.NewWriter(zip)
	for name, text := range files {
		if err := pack.WriteHeader(&tar.Header{Name: "./" + name, Mode: 0o644, Size: int64(len(text)), Typeflag: tar.TypeReg}); err != nil {
			t.Fatal(err)
		}
		_, _ = io.WriteString(pack, text)
	}
	_, _ = pack.Close(), zip.Close()
	return out.Bytes()
}

// One command: Expo Go fetched and added, Metro started with what it needs, the phone up, and all of it ended by rn down.
func TestRnUpOpensAnExpoProjectInExpoGo(t *testing.T) {
	x := newFakeExpo(t)
	result, code := x.up(t)
	if code != 0 || !ok(result) {
		t.Fatalf("answer %v (%d)", result, code)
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
	if slices.Contains(env, "CI=true") || !slices.Contains(env, "EXPO_UNSTABLE_BONJOUR=0") || !strings.Contains(x.file("metro.env"), "ipv4first") {
		t.Errorf("Metro's environment: %q", env)
	}
	if log := text(result, "metro_log"); log == "" {
		t.Errorf("no metro_log in %v", result)
	}
	status, _ := x.run(t, "status")
	if text(status, "metro_log") != text(result, "metro_log") {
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

func TestRnUpNamesTheNativePackagesExpoGoDoesNotHave(t *testing.T) {
	x := newFakeExpo(t)
	t.Setenv("RN_FAKE_NATIVE", `,"react-native-mmkv":{"platforms":{"ios":{"podspecPath":"/p/NitroMmkv.podspec"}}}`)
	result, code := x.up(t)
	if code != 1 || result["error"] != "unsupported" || !strings.Contains(text(result, "message"), "native code of react-native-mmkv, and") ||
		!strings.Contains(text(result, "next"), "frostline rn up ExpoGo-58") || x.fetched != 0 {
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
	if result, code := x.up(t); code != 1 || result["error"] != "busy" || !strings.Contains(text(result, "next"), "frostline rn up --port ") {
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
	if code != 1 || !strings.Contains(text(result, "message"), "[::1]:"+strconv.Itoa(x.port)+" only") || !strings.Contains(text(result, "next"), "npx expo start --go") {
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

func TestAnExpoGoWithOtherBytesIsRefused(t *testing.T) {
	path := filepath.Join(t.TempDir(), "expo-go.json")
	if err := rememberExpoGo(path, &expoGo{Version: "58.0.9", SHA256: "aa"}); err != nil {
		t.Fatal(err)
	}
	if err := rememberExpoGo(path, &expoGo{Version: "59.0.2", SHA256: "bb"}); err != nil {
		t.Fatal(err)
	}
	if err := rememberExpoGo(path, &expoGo{Version: "58.0.9", SHA256: "cc"}); err == nil || !strings.Contains(err.Error(), "it was aa") {
		t.Fatalf("other bytes: %v", err)
	}
	var known map[string]expoGo
	if kept, _ := readPrivateText(path); json.Unmarshal([]byte(kept), &known) != nil || len(known) != 2 || known["58.0.9"].SHA256 != "aa" {
		t.Fatalf("kept %v", known)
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
