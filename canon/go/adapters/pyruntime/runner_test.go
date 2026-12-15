package pyruntime

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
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
	return &Runner{Wrapper: path, Home: "/opt/frostline", State: "/home/me/.local/state/frostline", Account: "me",
		UserHome: "/home/me", RuntimeDir: "/run/user/1000"}
}

func TestCallerCannotReachTheCoresAuthority(t *testing.T) {
	r := wrapper(t, `env | sort`)
	var out bytes.Buffer
	req := &Request{Stdout: &out, Stderr: &out, Output: "json",
		Env: map[string]string{"FROSTLINE_GATED": "1",
			"FROSTLINE_CORE_IO_DIR": "/tmp/x", "FROSTLINE_CORE_NONDUMPABLE": "0", CoreStepEnv: "1",
			"FROSTLINE_STEP_WORKER": "record", "FROSTLINE_STEP_IO": "1:2", "FROSTLINE_HOME": "/home/bob/kit", "PATH": "/home/bob/bin",
			"FROSTLINE_DEVICE": "bob"}}
	res, err := r.Run(context.Background(), req)
	if err != nil || res.Code != 0 {
		t.Fatal(res, err)
	}
	env := out.String()
	for _, want := range []string{"HOME=/home/me\n", "FROSTLINE_STATE=/home/me/.local/state/frostline\n", "FROSTLINE_HOME=/opt/frostline\n", "PATH=" + SecurePath + "\n",
		"FROSTLINE_OUTPUT=json\n", "FROSTLINE_CORE_NONDUMPABLE=1\n", "USER=me\n", "XDG_RUNTIME_DIR=/run/user/1000\n"} {
		if !strings.Contains(env, want) {
			t.Errorf("missing %q in\n%s", want, env)
		}
	}
	for _, bad := range []string{CoreStepEnv + "=", "FROSTLINE_GATED=", "FROSTLINE_CORE_IO_DIR=", "FROSTLINE_CORE_NONDUMPABLE=0", "FROSTLINE_DEVICE=",
		"FROSTLINE_STEP_WORKER=", "FROSTLINE_STEP_IO="} {
		if strings.Contains(env, bad) {
			t.Errorf("caller value %q reached the CLI", bad)
		}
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

// cancelWhenReady cancels the call at the script's first output: the script prints only once its trap is set, so the
// SIGINT can never land before the trap, however slowly a loaded box starts the shell.
type cancelWhenReady struct {
	cancel context.CancelFunc
	at     time.Time
	once   sync.Once
}

func (w *cancelWhenReady) Write(p []byte) (int, error) {
	w.once.Do(func() { w.at = time.Now(); w.cancel() })
	return len(p), nil
}

func TestCancelSendsSIGINTThenSIGKILLToTheGroup(t *testing.T) {
	// The script ignores SIGINT, as a hung CLI would: SIGKILL ends it after KillGrace.
	r := wrapper(t, `trap '' INT; echo ready; sleep 30 & wait`)
	ctx, cancel := context.WithCancel(context.Background())
	ready := &cancelWhenReady{cancel: cancel}
	res, err := r.Run(ctx, &Request{Stdout: ready, Stderr: &bytes.Buffer{}, Output: "json"})
	took := time.Since(ready.at)
	if err != nil || res.Code != 137 {
		t.Fatal(res, err)
	}
	if took < KillGrace || took > KillGrace+3*time.Second {
		t.Fatalf("took %v from the cancel", took)
	}
	// SIGINT alone ends a CLI that honours it, with 130.
	r = wrapper(t, `trap 'exit 130' INT; echo ready; sleep 30 & wait`)
	ctx, cancel = context.WithCancel(context.Background())
	res, err = r.Run(ctx, &Request{Stdout: &cancelWhenReady{cancel: cancel}, Stderr: &bytes.Buffer{}, Output: "json"})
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

func TestCaptureReturnsWhatTheStepPrintedWithNoCallerNamed(t *testing.T) {
	r := wrapper(t, `echo "{\"as\":\"${FROSTLINE_GATED:-nobody}\",\"argv\":\"$*\"}"`)
	out, err := r.Capture(context.Background(), []string{"_warm-app", "--app", "/x.app"}, map[string]string{"FROSTLINE_GATED": "mallory"})
	if err != nil || string(out) != "{\"as\":\"nobody\",\"argv\":\"_warm-app --app /x.app\"}\n" {
		t.Fatalf("out %q, err %v", out, err)
	}
	failing := wrapper(t, `echo "partial"; echo "the step said no" >&2; exit 3`)
	if out, err = failing.Capture(context.Background(), nil, nil); err == nil || !strings.Contains(err.Error(), "exit 3: the step said no") || string(out) != "partial\n" {
		t.Fatalf("out %q, err %v", out, err)
	}
}

// REVIEW-1787 B1: only the core's own steps carry the marker the CLI's core-only steps ask for; a caller's cannot.
func TestOnlyTheCoresOwnStepCarriesTheStepMarker(t *testing.T) {
	r := wrapper(t, `echo "{\"step\":\"${FROSTLINE_CORE_STEP:-none}\"}"`)
	out, err := r.Capture(context.Background(), []string{"_runtime", "begin"}, map[string]string{CoreStepEnv: "forged"})
	if err != nil || string(out) != "{\"step\":\"1\"}\n" {
		t.Fatalf("a step of the core: %q %v", out, err)
	}
	var viaCall bytes.Buffer
	if _, err := r.Run(context.Background(), &Request{Stdout: &viaCall, Env: map[string]string{CoreStepEnv: "1"}, Output: "json"}); err != nil {
		t.Fatal(err)
	}
	if got := strings.TrimSpace(viaCall.String()); got != `{"step":"none"}` {
		t.Fatalf("a call a caller made carries the marker: %q", got)
	}
}

// A detached job (ports.RuntimeJobs) runs in a session of its own, reads nothing, is no core step, appends its output to the
// job log, and is answered while it still runs; Exited closes once it has ended. A context that has ended starts nothing.
func TestADetachedJobRunsOnItsOwnAndIsAnsweredWhileItRuns(t *testing.T) {
	r := wrapper(t, `echo "job pid=$$ sid=$(cut -d' ' -f6 /proc/$$/stat) step=${FROSTLINE_CORE_STEP:-none} out=$FROSTLINE_OUTPUT stdin=$(readlink /proc/$$/fd/0) args=$*"
while [ ! -e "$RELEASE" ]; do sleep 0.02; done
echo done`)
	r.State = t.TempDir()
	release := filepath.Join(t.TempDir(), "release")
	env := map[string]string{"RELEASE": release, CoreStepEnv: "forged"}
	cancelled, cancel := context.WithCancel(t.Context())
	cancel()
	if _, err := r.Detach(cancelled, []string{"_cache-kick", "--after-down"}, env); err == nil {
		t.Fatal("a job started with its context ended")
	}
	if JobLog == "bgcache.log" { // a job's own output is never the file the workers it starts write to (see JobLog)
		t.Fatal("jobs write the shared-cache worker's log")
	}
	log := filepath.Join(r.State, "frostline-agent", JobLog)
	lines := make([]string, 0, 2)
	for range 2 {
		started, err := r.Detach(t.Context(), []string{"_cache-kick", "--after-down"}, env)
		if err != nil {
			t.Fatal(err)
		}
		select {
		case <-started.Exited:
			t.Fatal("Detach waited for the job")
		default:
		}
		if err := os.WriteFile(release, nil, 0o600); err != nil {
			t.Fatal(err)
		}
		select {
		case <-started.Exited:
		case <-time.After(10 * time.Second):
			t.Fatal("Exited never closed")
		}
		_ = os.Remove(release)
		lines = append(lines, fmt.Sprintf("job pid=%d sid=%d step=none out=json stdin=/dev/null args=_cache-kick --after-down", started.PID, started.PID))
	}
	got, err := os.ReadFile(log) //nolint:gosec // the test's own
	if err != nil {
		t.Fatal(err)
	}
	if len(lines) != 2 {
		t.Fatalf("%d jobs, want 2", len(lines))
	}
	if want := lines[0] + "\ndone\n" + lines[1] + "\ndone\n"; string(got) != want {
		t.Fatalf("the background log:\n%s\nwant\n%s", got, want)
	}
}

// SEC-3140: the job log is opened O_NOFOLLOW. A bgjobs.log that is a symbolic link starts no job and writes nothing where it points.
func TestADetachedJobRefusesALinkedJobLog(t *testing.T) {
	r := wrapper(t, `echo ran`)
	r.State = t.TempDir()
	agent := filepath.Join(r.State, "frostline-agent")
	if err := os.MkdirAll(agent, 0o700); err != nil {
		t.Fatal(err)
	}
	target := filepath.Join(t.TempDir(), "elsewhere")
	if err := os.WriteFile(target, []byte("kept\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(target, filepath.Join(agent, JobLog)); err != nil {
		t.Fatal(err)
	}
	if _, err := r.Detach(t.Context(), []string{"_cache-kick", "--after-down"}, nil); err == nil || !strings.Contains(err.Error(), "the job log") {
		t.Fatalf("a linked job log: %v", err)
	}
	if got, err := os.ReadFile(target); err != nil || string(got) != "kept\n" { //nolint:gosec // the test's own
		t.Fatalf("the link's target: %q %v", got, err)
	}
}
