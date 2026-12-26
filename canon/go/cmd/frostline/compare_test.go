package main

import (
	"bytes"
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"frostline/cli/compare"
	"frostline/cli/lookdiff"
)

func compareApp(t *testing.T, uid int, invoke compare.Invoker) (*frontend, *bytes.Buffer, *bytes.Buffer) {
	t.Helper()
	var stdout, stderr bytes.Buffer
	app := &frontend{stdout: &stdout, stderr: &stderr, getenv: func(string) string { return "" }, lookupEnv: func(string) (string, bool) { return "", false },
		uid:           func() int { return uid },
		legacy:        func(string, []string) int { t.Error("compare reached Python"); return 125 },
		exec:          func(string, []string, []string) int { t.Error("compare reached Python"); return 125 },
		compareInvoke: invoke}
	return app, &stdout, &stderr
}

func compareFixture(t *testing.T) []string {
	t.Helper()
	root := t.TempDir()
	for _, name := range []string{"Base.app", "Head.app"} {
		err := os.MkdirAll(filepath.Join(root, name), 0o755) // #nosec G301 -- a test fixture
		if err != nil {
			t.Fatal(err)
		}
		err = os.WriteFile(filepath.Join(root, name, "Info.plist"), []byte(name), 0o644) // #nosec G306 -- a test fixture
		if err != nil {
			t.Fatal(err)
		}
	}
	err := os.WriteFile(filepath.Join(root, "login.yaml"), []byte("- tapOn: Buy\n"), 0o644) // #nosec G306 -- a test fixture
	if err != nil {
		t.Fatal(err)
	}
	t.Chdir(root)
	return []string{"compare", "--base-app", "Base.app", "--head-app", "Head.app", "--flow", "login.yaml", "--out", "out"}
}

func TestCompareRunsThroughTheFrontAndReportsEachExitCode(t *testing.T) {
	argv := compareFixture(t)
	const w, h = 402, 874 // the status bar and home indicator are masked, so the change is in the body
	picture := lookdiff.EncodePNG(w, h, bytes.Repeat([]byte{200, 200, 200, 255}, w*h))
	changed := bytes.Repeat([]byte{200, 200, 200, 255}, w*h)
	copy(changed[(400*w+100)*4:], []byte{0, 0, 0, 255})
	var calls [][]string
	for _, test := range []struct {
		name string
		want string
		head []byte
		code int
	}{{name: "same", head: picture, code: 0, want: `"verdict":"same"`}, {name: "changed", head: lookdiff.EncodePNG(w, h, changed), code: 41, want: `"verdict":"changed"`}} {
		t.Run(test.name, func(t *testing.T) {
			calls = nil
			invoke := func(_ context.Context, args []string) (int, compare.Answer) {
				calls = append(calls, args)
				if args[0] == "test" && args[1] == "flow" {
					args = args[1:] // the words after `test`: the fixture reads them as the flow's own
					dir := filepath.Join(args[3], "observe")
					_ = os.MkdirAll(dir, 0o755) // #nosec G301 -- a test fixture
					png := picture
					if strings.HasSuffix(args[3], "b") {
						png = test.head
					}
					_ = os.WriteFile(filepath.Join(dir, "001.png"), png, 0o644)                                        // #nosec G306 -- a test fixture
					_ = os.WriteFile(filepath.Join(dir, "001.json"), []byte(`{"n":1,"cmd":"tapOn","rows":[]}`), 0o644) // #nosec G306 -- a test fixture
				}
				return 0, compare.Answer{OK: json.RawMessage("true")}
			}
			app, stdout, _ := compareApp(t, 1000, invoke)
			if code := app.run(t.Context(), append([]string{"--json"}, argv...)); code != test.code {
				t.Fatalf("exit %d, want %d: %s", code, test.code, stdout)
			}
			if !strings.Contains(stdout.String(), test.want) || strings.Count(stdout.String(), "\n") != 1 {
				t.Fatalf("stdout %q", stdout)
			}
			var verbs []string
			for _, call := range calls {
				verbs = append(verbs, call[0])
			}
			if strings.Join(verbs, " ") != "up test relaunch test relaunch test" {
				t.Errorf("verbs %v", verbs)
			}
		})
	}
	human, stdout, _ := compareApp(t, 1000, func(context.Context, []string) (int, compare.Answer) {
		return 11, compare.Answer{Message: json.RawMessage(`"step 2 failed"`)}
	})
	if code := human.run(t.Context(), append([]string{"--json"}, argv...)); code != 40 && code != 11 {
		t.Fatalf("a failed flow exits %d", code)
	}
	if !strings.Contains(stdout.String(), "recipe-failed") && !strings.Contains(stdout.String(), "infra-failed") {
		t.Fatalf("stdout %q", stdout)
	}
}

func TestCompareRefusesWhatItShouldBeforeAnyCall(t *testing.T) {
	argv := compareFixture(t)
	never := func(context.Context, []string) (int, compare.Answer) {
		t.Error("a call was made")
		return 1, compare.Answer{Error: json.RawMessage(`"never"`)}
	}
	for _, test := range []struct {
		name string
		want string
		args []string
		uid  int
		code int
	}{
		{name: "root", uid: 0, args: argv, code: 2, want: "without sudo"},
		{name: "bad option", uid: 1000, args: append(append([]string{}, argv...), "--bogus"), code: 2, want: "no option --bogus"},
		{name: "missing flow", uid: 1000, args: []string{"compare", "--base-app", "Base.app", "--head-app", "Head.app"}, code: 2, want: "--flow"},
		{name: "recipe is gone", uid: 1000, args: append(append([]string{}, argv...), "--recipe", "x"), code: 2, want: "compare takes a flow file with --flow"},
		{name: "ref mode is gone", uid: 1000, args: []string{"compare", "--base", "main", "--head", "feat", "--flow", "l.yaml"}, code: 2, want: "Build on your machine"},
		{name: "solo", uid: 1000, args: append([]string{"--solo"}, argv...), code: 2, want: "--solo is not supported for compare"},
	} {
		t.Run(test.name, func(t *testing.T) {
			app, stdout, stderr := compareApp(t, test.uid, never)
			if code := app.run(t.Context(), append([]string{"--json"}, test.args...)); code != test.code {
				t.Fatalf("exit %d: %s %s", code, stdout, stderr)
			}
			if !strings.Contains(stdout.String()+stderr.String(), test.want) {
				t.Fatalf("want %q in %q %q", test.want, stdout, stderr)
			}
		})
	}
}

func TestCompareHelpNeedsNoCoreAndNoAccount(t *testing.T) {
	for _, argv := range [][]string{{"compare", "--help"}, {"compare", "-h"}, {"help", "compare"}} {
		app, stdout, _ := compareApp(t, 0, nil)
		if code := app.run(t.Context(), argv); code != 0 || !strings.Contains(stdout.String(), "Usage\n  frostline compare --base-app") {
			t.Errorf("%v: %d %q", argv, code, stdout)
		}
	}
}

func TestCompareCallsThisFrontWithTheContextAndDevice(t *testing.T) {
	t.Setenv("FROSTLINE_TEST_COMPARE_FRONT", "1")
	app := &frontend{stderr: &bytes.Buffer{}}
	executable, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	app.executable = executable
	code, seen := app.selfInvoker("lab", "d2")(t.Context(), []string{"relaunch", "--clear-state"})
	if code != 3 || string(seen.OK) != "true" || !strings.Contains(string(seen.Message), `--context lab --device d2 relaunch --clear-state --json`) || !strings.Contains(string(seen.Error), "json") {
		t.Fatalf("code %d answer %s", code, seen.Message)
	}
	app.executable = "/nonexistent/frostline"
	if code, seen = app.selfInvoker("", "")(t.Context(), []string{"up"}); code != 1 || string(seen.Error) != `"infra"` {
		t.Fatalf("a front that cannot start gave %d %s", code, seen.Error)
	}
}

func TestCompareInterruptsARunningCallInsteadOfKillingIt(t *testing.T) {
	mark := filepath.Join(t.TempDir(), "ready")
	t.Setenv("FROSTLINE_TEST_COMPARE_SIGINT", mark)
	app := &frontend{stderr: &bytes.Buffer{}}
	executable, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	app.executable = executable
	ctx, cancel := context.WithCancel(t.Context())
	defer cancel()
	go func() {
		for range 500 {
			if _, err := os.Stat(mark); err == nil {
				cancel()
				return
			}
			time.Sleep(10 * time.Millisecond)
		}
		cancel()
	}()
	code, seen := app.selfInvoker("", "")(ctx, []string{"up"})
	if code != 130 || string(seen.Message) != `"interrupted"` {
		t.Fatalf("the call was killed, not interrupted: code %d answer %s", code, seen.Message)
	}
}
