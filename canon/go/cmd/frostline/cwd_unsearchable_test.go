package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/cli/compare"
	"frostline/cli/local"
)

// lockedDirectory puts the test in a directory this process cannot search, as a service user is in a member's home. Named
// false, the environment has no $PWD, so os.Getwd answers with the path anyway (the way a sudo that resets the environment
// starts the front) and only the relative arguments fail.
func lockedDirectory(t *testing.T, named bool) {
	t.Helper()
	if os.Geteuid() == 0 {
		t.Skip("root searches every directory")
	}
	locked := filepath.Join(t.TempDir(), "home")
	if err := os.Mkdir(locked, 0o700); err != nil {
		t.Fatal(err)
	}
	t.Chdir(locked)
	if err := os.Chmod(locked, 0); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.Chmod(locked, 0o700) }) //nolint:gosec // restore for RemoveAll
	if !named {
		t.Setenv("PWD", "")
	}
	if _, err := os.Stat("."); err == nil {
		t.Skip("this system searches an unsearchable working directory")
	}
}

// eachWayOfStartingLocked runs a test in both: with a $PWD that names the directory and without one.
func eachWayOfStartingLocked(t *testing.T, run func(t *testing.T)) {
	t.Helper()
	for name, named := range map[string]bool{"pwd-named": true, "pwd-unset": false} {
		t.Run(name, func(t *testing.T) {
			lockedDirectory(t, named)
			run(t)
		})
	}
}

// canary 11-30 (release-tooling r4): `up settings` as the service user in a member's home failed in the front with
// "target: stat .: permission denied" before it reached the core: a relative app word is made absolute from the working
// directory. #1799 moved up and relaunch from the Python caller to this front, so the proofs stage went red.
func TestARelativeAppWordFromAnUnsearchableWorkingDirectoryReachesTheCore(t *testing.T) {
	eachWayOfStartingLocked(t, inARelativeAppWordFromAnUnsearchableWorkingDirectoryReachesTheCore)
}

func inARelativeAppWordFromAnUnsearchableWorkingDirectoryReachesTheCore(t *testing.T) {
	for verb, words := range map[string][]string{"up": {"up", "settings"}, "relaunch": {"relaunch", "--app", "settings"}} {
		t.Run(verb, func(t *testing.T) {
			ctx, cancel := context.WithTimeout(t.Context(), 3*time.Second)
			defer cancel()
			dir, err := os.MkdirTemp("/tmp", "flc") //nolint:usetesting // Short Unix socket path on CI.
			if err != nil {
				t.Fatal(err)
			}
			defer func() { _ = os.RemoveAll(dir) }()
			socket := filepath.Join(dir, "core.sock")
			listener, err := listenTestSocket(ctx, socket)
			if err != nil {
				t.Fatal(err)
			}
			defer func() { _ = listener.Close() }()
			received := make(chan error, 1)
			go func() {
				received <- serveTestCall(listener, func(conn *wire.Conn, call *wire.Call) error {
					var args map[string]any
					if err := json.Unmarshal(call.Args, &args); err != nil {
						return err
					}
					app, _ := args["app"].(string)
					target, _ := args["target"].(string)
					if call.Cwd != "/" || string(call.Verb) != verb || app+target != "settings" {
						return errors.New("cwd " + call.Cwd + ", verb " + string(call.Verb) + ", args " + string(call.Args))
					}
					if err := conn.Send(wire.Out{B64: []byte("{\"ok\":true}\n")}); err != nil {
						return err
					}
					return conn.Send(wire.Exit{Code: 0})
				})
			}()
			var stdout, stderr bytes.Buffer
			front := frontend{stdout: &stdout, stderr: &stderr, getenv: func(string) string { return "" },
				isTeam: func() bool { return false }, lookupEnv: func(string) (string, bool) { return "", false }, client: local.Client{Socket: socket}}
			if code := front.run(ctx, append([]string{"--json"}, words...)); code != 0 {
				t.Fatalf("code %d, stdout %s, stderr %s", code, stdout.String(), stderr.String())
			}
			if serverErr := <-received; serverErr != nil {
				t.Fatal(serverErr)
			}
		})
	}
}

// A relative file cannot be opened from a directory nobody can search, so it is read from "/": the answer names that file,
// never the directory.
func TestARelativeFileFromAnUnsearchableWorkingDirectoryIsRefusedByName(t *testing.T) {
	eachWayOfStartingLocked(t, inARelativeFileFromAnUnsearchableWorkingDirectoryIsRefusedByName)
}

func inARelativeFileFromAnUnsearchableWorkingDirectoryIsRefusedByName(t *testing.T) {
	var stdout, stderr bytes.Buffer
	front := frontend{stdout: &stdout, stderr: &stderr, getenv: func(string) string { return "" },
		isTeam: func() bool { return false }, lookupEnv: func(string) (string, bool) { return "", false },
		client: local.Client{Socket: filepath.Join(t.TempDir(), "none.sock")}}
	if code := front.run(t.Context(), []string{"--json", "multitouch", "pinch.json"}); code != 2 ||
		strings.Contains(stdout.String(), "stat .") || !strings.Contains(stdout.String(), "/pinch.json") {
		t.Fatalf("code %d, stdout %s, stderr %s", code, stdout.String(), stderr.String())
	}
}

// The Python caller (every verb the Go core does not serve yet) is run from "/" too, so its own working-directory reads hold.
func TestTheLegacyCallerStartsInASearchableDirectory(t *testing.T) {
	eachWayOfStartingLocked(t, inTheLegacyCallerStartsInASearchableDirectory)
}

func inTheLegacyCallerStartsInASearchableDirectory(t *testing.T) {
	var cwd string
	var cwdErr error
	front := frontend{stdout: io.Discard, stderr: io.Discard, getenv: func(string) string { return "" },
		isTeam: func() bool { return false }, lookupEnv: func(string) (string, bool) { return "", false },
		legacy: func(string, []string) int { cwd, cwdErr = os.Getwd(); return 0 }}
	if code := front.run(t.Context(), []string{"wait", "--for", "file", "x"}); code != 0 || cwdErr != nil || cwd != "/" {
		t.Fatalf("code %d, working directory %q, %v", code, cwd, cwdErr)
	}
}

func TestRNStatusFromAnUnsearchableWorkingDirectory(t *testing.T) {
	eachWayOfStartingLocked(t, inRNStatusFromAnUnsearchableWorkingDirectory)
}

func inRNStatusFromAnUnsearchableWorkingDirectory(t *testing.T) {
	t.Setenv("XDG_STATE_HOME", t.TempDir())
	var stdout, stderr bytes.Buffer
	front := frontend{stdout: &stdout, stderr: &stderr, getenv: func(string) string { return "" }, home: func() (string, error) { return t.TempDir(), nil },
		isTeam: func() bool { return false }, lookupEnv: func(string) (string, bool) { return "", false },
		legacy: func(string, []string) int { t.Error("rn reached Python"); return 125 }}
	if code := front.run(t.Context(), []string{"--device", "d2", "rn", "status"}); code != 1 || !strings.Contains(stdout.String(), "no RN session is running") {
		t.Fatalf("code %d, stdout %q, stderr %q", code, stdout.String(), stderr.String())
	}
}

func TestCompareFromAnUnsearchableWorkingDirectory(t *testing.T) {
	eachWayOfStartingLocked(t, inCompareFromAnUnsearchableWorkingDirectory)
}

func inCompareFromAnUnsearchableWorkingDirectory(t *testing.T) {
	var invoked int
	front, stdout, stderr := compareApp(t, 1000, func(context.Context, []string) (int, compare.Answer) {
		invoked++
		return 0, compare.Answer{OK: json.RawMessage("true")}
	})
	code := front.run(t.Context(), []string{"--json", "compare", "--base-app", "Base.app", "--head-app", "Head.app", "--flow", "login.yaml", "--out", "out"})
	if out := stdout.String() + stderr.String(); strings.Contains(out, "stat .") || invoked != 0 || code == 0 {
		t.Fatalf("code %d, invoked %d, output %s", code, invoked, out)
	}
}

// canary 11-29 (release-tooling r3): a service-side child runs the installed front in a member's home, which the service
// user cannot search; os.Getwd failed with "stat .: permission denied" and the call (open-url's down of the Safari session)
// ended without reaching the core. The front now calls from "/" then.
func TestAnUnsearchableWorkingDirectoryStillReachesTheCore(t *testing.T) {
	if os.Geteuid() == 0 {
		t.Skip("root searches every directory")
	}
	ctx, cancel := context.WithTimeout(t.Context(), 3*time.Second)
	defer cancel()
	dir, err := os.MkdirTemp("/tmp", "flc") //nolint:usetesting // Short Unix socket path on CI.
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = os.RemoveAll(dir) }()
	locked := filepath.Join(dir, "home")
	if err = os.Mkdir(locked, 0o700); err != nil {
		t.Fatal(err)
	}
	t.Chdir(locked)
	if err = os.Chmod(locked, 0); err != nil {
		t.Fatal(err)
	}
	defer func() { _ = os.Chmod(locked, 0o700) }() //nolint:gosec // restore for RemoveAll
	if _, err = os.Getwd(); err == nil {
		t.Skip("this system resolves an unsearchable working directory")
	}
	path := filepath.Join(dir, "core.sock")
	listener, err := listenTestSocket(ctx, path)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = listener.Close() }()
	received := make(chan error, 1)
	go func() {
		received <- serveTestCall(listener, func(conn *wire.Conn, call *wire.Call) error {
			if call.Cwd != "/" {
				return errors.New("cwd " + call.Cwd)
			}
			if err := conn.Send(wire.Out{B64: []byte("{\"ok\":true}\n")}); err != nil {
				return err
			}
			return conn.Send(wire.Exit{Code: 0})
		})
	}()
	var stdout, stderr bytes.Buffer
	app := frontend{stdout: &stdout, stderr: &stderr, getenv: func(string) string { return "" },
		isTeam: func() bool { return false }, lookupEnv: func(string) (string, bool) { return "", false }, client: local.Client{Socket: path}}
	if code := app.run(ctx, []string{"devices", "--json"}); code != 0 {
		t.Fatalf("code %d, stderr %s", code, stderr.String())
	}
	if serverErr := <-received; serverErr != nil {
		t.Fatal(serverErr)
	}
}
