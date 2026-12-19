package appium

import (
	"archive/zip"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"frostline/internal/plist"
)

func TestParse(t *testing.T) {
	o, problem := Parse([]string{"--wda", "w.zip", "--app=A.app", "--port", "8200", "--minutes=5"})
	if problem != "" || o.WDA != "w.zip" || o.App != "A.app" || o.Port != 8200 || o.Minutes != 5 {
		t.Fatalf("Parse = %+v %q", o, problem)
	}
	if o, _ := Parse([]string{"--wda", "w", "--app", "a.app"}); o.Port != DefaultPort || o.Minutes != DefaultMinutes {
		t.Fatalf("defaults = %+v", o)
	}
	for _, line := range [][]string{
		{"--app", "a.app"},
		{"--wda", "w"},
		{"--wda", "w", "--app", "a.app", "--port", "80"},
		{"--wda", "w", "--app", "a.app", "--port", "65000"},
		{"--wda", "w", "--app", "a.app", "--minutes", "0"},
		{"--wda", "w", "--app", "a.app", "--minutes", "x"},
		{"--wda", "w", "--app", "a.app", "--bundle-id", "x"},
		{"--wda", "w", "--app", "a.app", "--context", "team"},
		{"--wda"},
	} {
		if _, problem := Parse(line); problem == "" {
			t.Errorf("Parse(%q) accepted", line)
		}
	}
}

func infoPlist(t *testing.T, id string) []byte {
	t.Helper()
	d := plist.NewDict()
	d.Set("CFBundleIdentifier", plist.String(id))
	data, err := plist.EncodeXML(d)
	if err != nil {
		t.Fatal(err)
	}
	return data
}

func write(t *testing.T, path string, data []byte) {
	t.Helper()
	if err := os.MkdirAll(filepath.Dir(path), 0o750); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, data, 0o600); err != nil {
		t.Fatal(err)
	}
}

// fixtures makes an app under test and an Xcode products folder holding the runner.
func fixtures(t *testing.T) (app, products string) {
	t.Helper()
	dir := t.TempDir()
	app = filepath.Join(dir, "Demo.app")
	write(t, filepath.Join(app, "Info.plist"), infoPlist(t, "org.example.demo"))
	write(t, filepath.Join(app, "Demo"), []byte("binary"))
	if err := os.Symlink("Demo", filepath.Join(app, "Alias")); err != nil {
		t.Fatal(err)
	}
	products = filepath.Join(dir, "Build", "Products")
	runner := filepath.Join(products, "Debug-iphonesimulator", runnerApp)
	write(t, filepath.Join(runner, "Info.plist"), infoPlist(t, "com.facebook.WebDriverAgentRunner.xctrunner"))
	write(t, filepath.Join(runner, "PlugIns", "WebDriverAgentRunner.xctest", "WebDriverAgentRunner"), []byte("bundle"))
	return app, products
}

func readRun(t *testing.T, stage string) *plist.Dict {
	t.Helper()
	data, err := os.ReadFile(filepath.Join(stage, xctestrun)) // #nosec G304 -- this test's own stage
	if err != nil {
		t.Fatal(err)
	}
	value, err := plist.Decode(data)
	if err != nil {
		t.Fatal(err)
	}
	run, _ := value.(*plist.Dict)
	if run == nil {
		t.Fatal("the .xctestrun is not a dictionary")
	}
	target, _ := run.Values["WebDriverAgentRunner"].(*plist.Dict)
	if target == nil {
		t.Fatal("no WebDriverAgentRunner target")
	}
	return target
}

func TestStageFromProductsFolder(t *testing.T) {
	app, products := fixtures(t)
	for _, wda := range []string{products, filepath.Dir(filepath.Dir(products)), filepath.Join(products, "Debug-iphonesimulator", runnerApp)} {
		stage := t.TempDir()
		id, err := Stage(t.Context(), &Options{WDA: wda, App: app, Port: 8123}, stage)
		if err != nil || id != "org.example.demo" {
			t.Fatalf("Stage(%s) = %q, %v", wda, id, err)
		}
		target := readRun(t, stage)
		dict, _ := target.Values["EnvironmentVariables"].(*plist.Dict)
		if dict == nil {
			t.Fatal("no EnvironmentVariables")
		}
		env := dict.Values
		if env["USE_IP"] != plist.String("127.0.0.1") || env["USE_PORT"] != plist.String("8123") || env["MJPEG_SERVER_PORT"] != plist.String("9123") {
			t.Fatalf("environment = %v", env)
		}
		if target.Values["UITargetAppPath"] != plist.String("__TESTROOT__/Demo.app") ||
			target.Values["TestHostBundleIdentifier"] != plist.String("com.facebook.WebDriverAgentRunner.xctrunner") {
			t.Fatalf("target = %v", target.Values)
		}
		if link, err := os.Readlink(filepath.Join(stage, "Demo.app", "Alias")); err != nil || link != "Demo" {
			t.Fatalf("link = %q, %v", link, err)
		}
	}
}

func TestStageRefusals(t *testing.T) {
	cases := map[string]func(app, products string) Options{
		"not an app": func(app, products string) Options { return Options{WDA: products, App: filepath.Dir(app)} },
		"no runner":  func(app, _ string) Options { return Options{WDA: t.TempDir(), App: app} },
		"runner as app": func(_, products string) Options {
			return Options{WDA: products, App: filepath.Join(products, "Debug-iphonesimulator", runnerApp)}
		},
		"link out of it": func(app, products string) Options {
			must(t, os.Symlink("/etc/passwd", filepath.Join(app, "Out")))
			return Options{WDA: products, App: app}
		},
		"link chain out": func(app, products string) Options {
			must(t, os.MkdirAll(filepath.Join(app, "a", "b", "c"), 0o750))
			must(t, os.Symlink("../..", filepath.Join(app, "a", "b", "c", "L2")))       // a: inside
			must(t, os.Symlink("L2/../../..", filepath.Join(app, "a", "b", "c", "L1"))) // lexically a; resolved, above the bundle
			return Options{WDA: products, App: app}
		},
	}
	for name, options := range cases {
		o := options(fixtures(t))
		o.Port = 8100
		if _, err := Stage(t.Context(), &o, t.TempDir()); err == nil {
			t.Errorf("%s: staged", name)
		} else if strings.Contains(name, "link") && !strings.Contains(err.Error(), "links outside") {
			t.Errorf("%s: %v", name, err)
		}
	}
}

func must(t *testing.T, err error) {
	t.Helper()
	if err != nil {
		t.Fatal(err)
	}
}

func zipOf(t *testing.T, entries map[string]string) string {
	t.Helper()
	var buf bytes.Buffer
	w := zip.NewWriter(&buf)
	for name, body := range entries {
		f, err := w.Create(name)
		must(t, err)
		_, err = io.WriteString(f, body)
		must(t, err)
	}
	must(t, w.Close())
	path := filepath.Join(t.TempDir(), "wda.zip")
	write(t, path, buf.Bytes())
	return path
}

func TestStageFromReleaseZip(t *testing.T) {
	app, _ := fixtures(t)
	info := string(infoPlist(t, "com.facebook.WebDriverAgentRunner.xctrunner"))
	good := zipOf(t, map[string]string{
		"WebDriverAgentRunner-Runner.app/Info.plist":                                               info,
		"WebDriverAgentRunner-Runner.app/PlugIns/WebDriverAgentRunner.xctest/WebDriverAgentRunner": "x",
		"README": "ignored",
	})
	stage := t.TempDir()
	if id, err := Stage(t.Context(), &Options{WDA: good, App: app, Port: 8100}, stage); err != nil || id != "org.example.demo" {
		t.Fatalf("Stage = %q, %v", id, err)
	}
	if _, err := os.Stat(filepath.Join(stage, "README")); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("README extracted: %v", err)
	}
	for name, entries := range map[string]map[string]string{
		"traversal": {"WebDriverAgentRunner-Runner.app/../../escape": "x", "WebDriverAgentRunner-Runner.app/Info.plist": info},
		"no runner": {"Other.app/Info.plist": info},
	} {
		if _, err := Stage(t.Context(), &Options{WDA: zipOf(t, entries), App: app, Port: 8100}, t.TempDir()); err == nil {
			t.Errorf("%s: staged", name)
		}
	}
}

func env(call func(ctx context.Context) (int, []byte), status func() (Status, error)) (*Env, *bytes.Buffer) {
	var out bytes.Buffer
	return &Env{
		Call: func(ctx context.Context, _ string, args []string, _ io.Writer) (int, []byte) {
			switch args[0] {
			case "down":
				return 1, []byte(`{"ok":false,"error":"no-session","message":"no frostline session"}`)
			case "device":
				return 0, []byte(`{"ok":true,"devices":[{"device":"appium","state":"ended"},{"device":"other","state":"ready"}]}`)
			}
			return call(ctx)
		},
		Status:    func(context.Context, string) (Status, error) { return status() },
		Free:      func(int) bool { return true },
		Owned:     func(int) error { return nil },
		Stdout:    &out,
		Stderr:    io.Discard,
		Poll:      time.Millisecond,
		ReadyWait: time.Minute, // a bound for a run that never gets ready, never the pass path: a loaded box is slow
		JSON:      true,
	}, &out
}

func TestRunReadyThenInterrupt(t *testing.T) {
	app, products := fixtures(t)
	ctx, interrupt := context.WithCancel(context.Background())
	var polls atomic.Int32
	e, out := env(func(ctx context.Context) (int, []byte) {
		return stopped(ctx, t), []byte(`{"ok":false,"error":"interrupted"}`)
	}, func() (Status, error) {
		if polls.Add(1) < 3 {
			return Status{}, errors.New("connection refused")
		}
		return Status{Version: "26.5", Ready: true}, nil
	})
	e.Stdout = afterReady{out, interrupt} // the person stops it once the ready line is out
	e.TempDir = t.TempDir()
	code, failure := Run(ctx, &Options{WDA: products, App: app, Port: 8100, Minutes: 1}, "appium", e)
	if code != 0 || failure != nil {
		t.Fatalf("Run = %d %+v", code, failure)
	}
	var ready Ready
	if err := json.Unmarshal(out.Bytes(), &ready); err != nil {
		t.Fatalf("ready line %q: %v", out.String(), err)
	}
	if ready.BundleID != "org.example.demo" || ready.Capabilities.WebDriverAgentURL != "http://127.0.0.1:8100" ||
		ready.Capabilities.PlatformVersion != "26.5" || ready.MJPEGURL != "http://127.0.0.1:9100" {
		t.Fatalf("ready = %+v", ready)
	}
	if entries, _ := os.ReadDir(e.TempDir); len(entries) != 0 {
		t.Fatalf("stage left behind: %v", entries)
	}
}

func TestRunTestEndsBeforeReady(t *testing.T) {
	app, products := fixtures(t)
	e, out := env(func(context.Context) (int, []byte) {
		return 4, []byte(`{"ok":false,"error":"test","message":"runner stopped (exit)"}`)
	}, func() (Status, error) { return Status{}, errors.New("refused") })
	e.TempDir = t.TempDir()
	code, failure := Run(context.Background(), &Options{WDA: products, App: app, Port: 8100, Minutes: 1}, "appium", e)
	if code != 4 || failure == nil || !strings.Contains(failure.Message, "never answered: runner stopped") || out.Len() != 0 {
		t.Fatalf("Run = %d %+v %q", code, failure, out.String())
	}
}

func TestRunNeverReady(t *testing.T) {
	app, products := fixtures(t)
	e, _ := env(func(ctx context.Context) (int, []byte) {
		<-ctx.Done()
		return 130, nil
	}, func() (Status, error) { return Status{Ready: false}, nil })
	e.TempDir, e.ReadyWait = t.TempDir(), 20*time.Millisecond
	code, failure := Run(context.Background(), &Options{WDA: products, App: app, Port: 8100, Minutes: 1}, "appium", e)
	if code != 1 || failure == nil || failure.Kind != "timeout" {
		t.Fatalf("Run = %d %+v", code, failure)
	}
}

func TestRunPortInUse(t *testing.T) {
	e, _ := env(nil, nil)
	e.Free = func(port int) bool { return port != 9100 }
	code, failure := Run(context.Background(), &Options{WDA: "w", App: "a.app", Port: 8100, Minutes: 1}, "appium", e)
	if code != 2 || failure == nil || !strings.Contains(failure.Message, "9100") {
		t.Fatalf("Run = %d %+v", code, failure)
	}
}

func TestCapabilitiesJSON(t *testing.T) {
	data, err := json.Marshal(Caps("http://127.0.0.1:8100", "26.5"))
	if err != nil {
		t.Fatal(err)
	}
	want := `{"platformName":"iOS","appium:automationName":"XCUITest","appium:udid":"frostline","appium:platformVersion":"26.5",` +
		`"appium:webDriverAgentUrl":"http://127.0.0.1:8100","appium:skipLogCapture":true,"appium:noReset":true}`
	if string(data) != want {
		t.Fatalf("capabilities = %s", data)
	}
}

func TestRunWaitsForItsDeviceToGo(t *testing.T) {
	app, products := fixtures(t)
	for _, tc := range []struct {
		want string
		down []byte
		code int
	}{
		{"", []byte(`{"ok":true}`), 0},
		{"did not stop", []byte(`{"ok":false,"error":"busy","message":"the device did not stop"}`), 1},
	} {
		ctx, interrupt := context.WithCancel(context.Background())
		var downs []string
		e, out := env(nil, func() (Status, error) { return Status{Version: "26.5", Ready: true}, nil })
		e.Stdout = afterReady{out, interrupt}
		downCode := 0
		if tc.code != 0 {
			downCode = 1
		}
		e.Call = func(ctx context.Context, device string, args []string, _ io.Writer) (int, []byte) {
			switch args[0] {
			case "down":
				downs = append(downs, device+" "+strings.Join(args, " "))
				return downCode, tc.down
			case "device":
				return 0, []byte(`{"ok":true,"devices":[]}`)
			}
			return stopped(ctx, t), nil
		}
		e.TempDir = t.TempDir()
		code, failure := Run(ctx, &Options{WDA: products, App: app, Port: 8100, Minutes: 1}, "appium", e)
		if code != tc.code || (tc.want == "") != (failure == nil) || failure != nil && !strings.Contains(failure.Message, tc.want) {
			t.Fatalf("Run = %d %+v, want %d %q", code, failure, tc.code, tc.want)
		}
		if len(downs) != 1 || downs[0] != "appium down --wait" {
			t.Fatalf("downs = %q", downs)
		}
	}
}

// afterReady stops the run once its ready line is written: a stop from the status poll itself can end the test before
// Run sees the answer (the run then never was ready, and says so).
type afterReady struct {
	out       *bytes.Buffer
	interrupt context.CancelFunc
}

func (w afterReady) Write(b []byte) (int, error) {
	defer w.interrupt()
	return w.out.Write(b)
}

// stopped is the fake test's end: it runs until the run stops it, which these tests do once the ready line is out. A run
// that never stops it (one that waits for its test before printing the ready line, say) fails here instead of hanging.
func stopped(ctx context.Context, t *testing.T) int {
	select {
	case <-ctx.Done():
		return 130
	case <-time.After(time.Minute):
		t.Errorf("the test was never stopped: the run did not print its ready line while the test ran")
		return 99
	}
}
