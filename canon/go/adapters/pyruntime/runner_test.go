package pyruntime

import (
	"bytes"
	"context"
	"errors"
	"io"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"testing"
	"time"
)

func wrapper(t *testing.T, body string) *Runner {
	t.Helper()
	dir := t.TempDir()
	path := filepath.Join(dir, "frostline")
	if err := os.WriteFile(path, []byte("#!/bin/sh\n"+body+"\n"), 0o700); err != nil { //nolint:gosec // a test script
		t.Fatal(err)
	}
	return &Runner{Wrapper: path, Home: "/opt/frostline", State: "/var/lib/frostline", SvcName: "frostline",
		SvcHome: "/var/lib/frostline/home", RuntimeDir: "/run/user/999"}
}

func TestMemberCannotReachServiceAuthority(t *testing.T) {
	r := wrapper(t, `env | sort`)
	var out bytes.Buffer
	req := &Request{Stdout: &out, Stderr: &out, Account: "bob", Output: "json",
		Env: map[string]string{"SUDO_USER": "frostline", "SUDO_UID": "0", "FROSTLINE_GATED": "1",
			"FROSTLINE_CORE_IO_DIR": "/tmp/x", "FROSTLINE_CORE_NONDUMPABLE": "0", CoreStepEnv: "1", "FROSTLINE_HOME": "/home/bob/kit", "PATH": "/home/bob/bin",
			"FROSTLINE_DEVICE": "bob"}}
	res, err := r.Run(context.Background(), req)
	if err != nil || res.Code != 0 {
		t.Fatal(res, err)
	}
	env := out.String()
	for _, want := range []string{"SUDO_USER=bob\n", "FROSTLINE_HOME=/opt/frostline\n", "PATH=" + SecurePath + "\n",
		"FROSTLINE_OUTPUT=json\n", "FROSTLINE_CORE_NONDUMPABLE=1\n", "USER=frostline\n"} {
		if !strings.Contains(env, want) {
			t.Errorf("missing %q in\n%s", want, env)
		}
	}
	for _, bad := range []string{CoreStepEnv + "=", "SUDO_UID=", "FROSTLINE_GATED=", "FROSTLINE_CORE_IO_DIR=", "FROSTLINE_CORE_NONDUMPABLE=0", "SUDO_USER=frostline", "FROSTLINE_DEVICE="} {
		if strings.Contains(env, bad) {
			t.Errorf("caller value %q reached the CLI", bad)
		}
	}
	// The service user itself gets no SUDO_USER (today it ran bin/frostline directly).
	out.Reset()
	req.Account = ""
	if _, err := r.Run(context.Background(), req); err != nil {
		t.Fatal(err)
	}
	if strings.Contains(out.String(), "SUDO_USER") {
		t.Fatal("SUDO_USER set for the service user")
	}
}

func TestExitCodeStdinAndStreams(t *testing.T) {
	r := wrapper(t, `cat; echo "args:$*"; echo oops >&2; exit 7`)
	var out, errb bytes.Buffer
	res, err := r.Run(context.Background(), &Request{Stdin: strings.NewReader("in\n"), Stdout: &out, Stderr: &errb,
		Argv: []string{"--device", "a", "tap", "1", "2"}, Output: "human"})
	if err != nil || res.Code != 7 || !res.Started {
		t.Fatal(res, err)
	}
	if out.String() != "in\nargs:--device a tap 1 2\n" || errb.String() != "oops\n" {
		t.Fatalf("%q %q", out.String(), errb.String())
	}
}

func TestCancelSendsSIGINTThenSIGKILLToTheGroup(t *testing.T) {
	// The script ignores SIGINT, as a hung CLI would: SIGKILL ends it after KillGrace.
	r := wrapper(t, `trap '' INT; sleep 30 & wait`)
	ctx, cancel := context.WithCancel(context.Background())
	time.AfterFunc(100*time.Millisecond, cancel)
	start := time.Now()
	res, err := r.Run(ctx, &Request{Stdout: &bytes.Buffer{}, Stderr: &bytes.Buffer{}, Output: "json"})
	took := time.Since(start)
	if err != nil || res.Code != 137 {
		t.Fatal(res, err)
	}
	if took < KillGrace || took > KillGrace+3*time.Second {
		t.Fatalf("took %v", took)
	}
	// SIGINT alone ends a CLI that honours it, with 130.
	r = wrapper(t, `trap 'exit 130' INT; sleep 30 & wait`)
	ctx, cancel = context.WithCancel(context.Background())
	time.AfterFunc(100*time.Millisecond, cancel)
	res, err = r.Run(ctx, &Request{Stdout: &bytes.Buffer{}, Stderr: &bytes.Buffer{}, Output: "json"})
	if err != nil || res.Code != 130 {
		t.Fatal(res, err)
	}
}

func TestExitDoesNotWaitForAnOpenStdin(t *testing.T) {
	r := wrapper(t, `exit 0`)
	pr, pw := io.Pipe()
	t.Cleanup(func() { _ = pw.Close() })
	start := time.Now()
	res, err := r.Run(context.Background(), &Request{Stdin: pr, Stdout: &bytes.Buffer{}, Stderr: &bytes.Buffer{}})
	if err != nil || res.Code != 0 || time.Since(start) > time.Second {
		t.Fatal(res, err, time.Since(start))
	}
}

func TestNothingStartsAfterTheCallEnded(t *testing.T) {
	marker := filepath.Join(t.TempDir(), "ran")
	r := wrapper(t, `touch `+marker)
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	res, err := r.Run(ctx, &Request{Stdout: &bytes.Buffer{}, Stderr: &bytes.Buffer{}})
	if err == nil || res.Started {
		t.Fatal(res, err)
	}
	if _, err := os.Stat(marker); err == nil {
		t.Fatal("the CLI ran after the call ended")
	}
}

func TestNothingOfTheCallOutlivesIt(t *testing.T) {
	pidfile := filepath.Join(t.TempDir(), "child")
	// The CLI leaves a child in its process group and exits.
	r := wrapper(t, `sleep 60 & echo $! > `+pidfile+`; exit 0`)
	res, err := r.Run(context.Background(), &Request{Stdout: &bytes.Buffer{}, Stderr: &bytes.Buffer{}})
	if err != nil || res.Code != 0 {
		t.Fatal(res, err)
	}
	b, err := os.ReadFile(pidfile) //nolint:gosec // test file
	if err != nil {
		t.Fatal(err)
	}
	pid, _ := strconv.Atoi(strings.TrimSpace(string(b)))
	deadline := time.Now().Add(2 * time.Second)
	for syscall.Kill(pid, 0) == nil {
		if time.Now().After(deadline) {
			t.Fatalf("child %d of the call is still running", pid)
		}
		time.Sleep(10 * time.Millisecond)
	}
}

func TestAFailedCommitStartsNothing(t *testing.T) {
	marker := filepath.Join(t.TempDir(), "ran")
	r := wrapper(t, `touch `+marker)
	res, err := r.Run(context.Background(), &Request{Stdout: &bytes.Buffer{}, Stderr: &bytes.Buffer{},
		Commit: func() error { return errors.New("sandboxed since") }})
	if !errors.Is(err, ErrNotCommitted) || res.Started {
		t.Fatal(res, err)
	}
	if _, err := os.Stat(marker); err == nil {
		t.Fatal("the CLI ran after its commit check failed")
	}
}

func TestPreStartRefusalDoesNotAllocateStdinPipes(t *testing.T) {
	r := wrapper(t, "exit 9")
	pipes := func() int {
		t.Helper()
		entries, err := os.ReadDir("/proc/self/fd")
		if err != nil {
			t.Fatal(err)
		}
		return len(entries)
	}
	before := pipes()
	for range 12 {
		ctx, cancel := context.WithCancel(t.Context())
		req := &Request{
			Stdin: strings.NewReader("typed secrets"),
			Commit: func() error {
				cancel()
				return nil
			},
		}
		result, err := r.Run(ctx, req)
		cancel()
		if result.Started || !errors.Is(err, context.Canceled) {
			t.Fatalf("cancelled child was started: %+v %v", result, err)
		}
		req.Commit = func() error { return errors.New("sender revoked") }
		result, err = r.Run(t.Context(), req)
		if result.Started || !errors.Is(err, ErrNotCommitted) {
			t.Fatalf("revoked child was started: %+v %v", result, err)
		}
	}
	if after := pipes(); after > before {
		t.Fatalf("pre-start refusals leaked descriptors: %d before, %d after", before, after)
	}
}

func TestCaptureReturnsWhatTheStepPrintedAsTheCaller(t *testing.T) {
	r := wrapper(t, `echo "{\"as\":\"$SUDO_USER\",\"argv\":\"$*\"}"`)
	out, err := r.Capture(context.Background(), []string{"_warm-app", "--app", "/x.app"}, map[string]string{"SUDO_USER": "mallory"}, "alice")
	if err != nil || string(out) != "{\"as\":\"alice\",\"argv\":\"_warm-app --app /x.app\"}\n" {
		t.Fatalf("out %q, err %v", out, err)
	}
	failing := wrapper(t, `echo "partial"; echo "the step said no" >&2; exit 3`)
	if out, err = failing.Capture(context.Background(), nil, nil, ""); err == nil || !strings.Contains(err.Error(), "exit 3: the step said no") || string(out) != "partial\n" {
		t.Fatalf("out %q, err %v", out, err)
	}
}

// REVIEW-1787 B1: only the core's own steps carry the marker the CLI's core-only steps ask for; a caller's cannot.
func TestOnlyTheCoresOwnStepCarriesTheStepMarker(t *testing.T) {
	r := wrapper(t, `echo "{\"step\":\"${FROSTLINE_CORE_STEP:-none}\"}"`)
	out, err := r.Capture(context.Background(), []string{"_runtime", "begin"}, map[string]string{CoreStepEnv: "forged"}, "alice")
	if err != nil || string(out) != "{\"step\":\"1\"}\n" {
		t.Fatalf("a step of the core: %q %v", out, err)
	}
	var viaCall bytes.Buffer
	if _, err := r.Run(context.Background(), &Request{Stdout: &viaCall, Account: "alice", Env: map[string]string{CoreStepEnv: "1"}, Output: "json"}); err != nil {
		t.Fatal(err)
	}
	if got := strings.TrimSpace(viaCall.String()); got != `{"step":"none"}` {
		t.Fatalf("a call a caller made carries the marker: %q", got)
	}
}
