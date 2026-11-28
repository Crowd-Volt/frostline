package hostfacts

import (
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"testing"

	"golang.org/x/sys/unix"

	"frostline/domain/model"
)

func TestRunFilesAreWrittenWholeAppendedAndReadBack(t *testing.T) {
	f := newRefFixture(t, "s1", "run-a")
	if _, err := ReadRunFile(&f.session, "last-action.json"); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("a missing file: %v", err)
	}
	for _, body := range []string{`{"before": null}`, `{"before": {}, "kind": "tap"}`} {
		if err := WriteRunFile(&f.session, "last-action.json", []byte(body)); err != nil {
			t.Fatal(err)
		}
		got, err := ReadRunFile(&f.session, "last-action.json")
		if err != nil || string(got) != body {
			t.Fatalf("read %q: %v", got, err)
		}
	}
	info, err := os.Stat(filepath.Join(f.run, "last-action.json"))
	if err != nil || info.Mode().Perm() != 0o600 {
		t.Fatalf("mode %v, %v: Python's file is 0600", info, err)
	}
	for _, line := range []string{`{"a":1}`, `{"b":2}`} {
		if err = AppendRunFile(&f.session, "agent-calls.jsonl", []byte(line)); err != nil {
			t.Fatal(err)
		}
	}
	if got, _ := os.ReadFile(filepath.Join(f.run, "agent-calls.jsonl")); string(got) != "{\"a\":1}\n{\"b\":2}\n" {
		t.Fatalf("transcript %q", got)
	}
	entries, _ := os.ReadDir(f.run)
	if len(entries) != 2 {
		t.Fatalf("staging files left behind: %v", entries)
	}
}

func TestRunFilesRefuseLinksNamesAndPipes(t *testing.T) {
	f := newRefFixture(t, "s1", "run-a")
	other := filepath.Join(t.TempDir(), "elsewhere")
	if err := os.WriteFile(other, []byte("keep"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(other, filepath.Join(f.run, "agent-calls.jsonl")); err != nil {
		t.Fatal(err)
	}
	if AppendRunFile(&f.session, "agent-calls.jsonl", []byte("x")) == nil {
		t.Fatal("appended through a link")
	}
	if err := unix.Mkfifo(filepath.Join(f.run, "last-action.json"), 0o600); err != nil {
		t.Fatal(err)
	}
	if _, err := ReadRunFile(&f.session, "last-action.json"); err == nil {
		t.Fatal("read a FIFO")
	}
	for _, name := range []string{"", ".", "..", "a/b", "../x"} {
		if _, _ = ReadRunFile(&f.session, name); WriteRunFile(&f.session, name, nil) == nil || AppendRunFile(&f.session, name, nil) == nil {
			t.Errorf("name %q was accepted", name)
		}
	}
	got, _ := os.ReadFile(other) //nolint:gosec // the test's own file
	if string(got) != "keep" {
		t.Fatalf("the link's target changed: %q", got)
	}
}

// exitedApp starts a process, lets it exit and leaves it unreaped: a zombie below this process, the state of an app that died
// under its supervisor.
func exitedApp(t *testing.T) int {
	t.Helper()
	cmd := exec.CommandContext(t.Context(), "true")
	if err := cmd.Start(); err != nil {
		t.Skipf("cannot start a process: %v", err)
	}
	t.Cleanup(func() { _ = cmd.Wait() })
	var info unix.Siginfo
	if err := unix.Waitid(unix.P_PID, cmd.Process.Pid, &info, unix.WEXITED|unix.WNOWAIT, nil); err != nil {
		t.Fatalf("wait for exit: %v", err)
	}
	return cmd.Process.Pid
}

func exitFixture(t *testing.T, pid int) *refFixture {
	t.Helper()
	f := newRefFixture(t, "s1", "run-a")
	frames := filepath.Join(f.state, "frames-a")
	if err := os.Mkdir(frames, 0o700); err != nil {
		t.Fatal(err)
	}
	if pid != 0 {
		if err := os.WriteFile(filepath.Join(frames, "client-pid.txt"), []byte(strconv.Itoa(pid)+"\n"), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	f.session.Frames = model.NewGuestPath(frames)
	return f
}

func TestAnAppThatDiedUnderItsRunnerIsGone(t *testing.T) {
	f := exitFixture(t, exitedApp(t))
	// Only a process below the session's runner counts: without one the zombie could be anyone's.
	if _, gone := ReadAppExit(t.Context(), &f.session); gone {
		t.Fatal("a zombie with no runner named was taken for the app")
	}
	f.session.RunShPID = int64(os.Getpid())
	f.session.AppExit = `{"pid": 1, "observed_at": "x"}`
	exit, gone := ReadAppExit(t.Context(), &f.session)
	if !gone || exit.Record != "" {
		t.Fatalf("exit %+v, %v: a record of another process is not this one's", exit, gone)
	}
	pid := appPID(t, f)
	f.session.AppExit = `{"pid": ` + strconv.Itoa(pid) + `, "exit_status": 3, "verified": true}`
	if exit, gone = ReadAppExit(t.Context(), &f.session); !gone || exit.PID != int64(pid) || exit.Record != f.session.AppExit {
		t.Fatalf("exit %+v, %v", exit, gone)
	}
	// A zombie of the wrong runner, or inside another launch unit, is not the app.
	f.session.RunShPID = 4194300 // no process of ours has it above it
	if _, gone = ReadAppExit(t.Context(), &f.session); gone {
		t.Fatal("a process outside the runner was taken for the app")
	}
	f.session.RunShPID = int64(os.Getpid())
	launch := filepath.Join(f.run, "run")
	if err := os.Mkdir(launch, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(launch, "launch.stdout"), []byte("{\"unit\": \"ios-linux-app-x.service\"}\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	if _, gone = ReadAppExit(t.Context(), &f.session); gone {
		t.Fatal("a process outside the launch's unit was taken for the app")
	}
}

func appPID(t *testing.T, f *refFixture) int {
	t.Helper()
	data, err := os.ReadFile(filepath.Join(f.state, "frames-a", "client-pid.txt"))
	if err != nil {
		t.Fatal(err)
	}
	pid, err := strconv.Atoi(string(data[:len(data)-1]))
	if err != nil {
		t.Fatal(err)
	}
	return pid
}

func TestAProcessThatIsGoneIsTheAppOnlyOnTheSupervisorsWord(t *testing.T) {
	const absent = 4194300 // above any pid_max in use
	f := exitFixture(t, absent)
	if _, gone := ReadAppExit(t.Context(), &f.session); gone {
		t.Fatal("an unknown process was taken for an exited app")
	}
	f.session.AppExit = `{"pid": ` + strconv.Itoa(absent) + `, "verified": false}`
	if _, gone := ReadAppExit(t.Context(), &f.session); gone {
		t.Fatal("an unverified record was taken for an exit")
	}
	f.session.AppExit = `{"pid": ` + strconv.Itoa(absent) + `, "verified": true}`
	if exit, gone := ReadAppExit(t.Context(), &f.session); !gone || exit.PID != absent {
		t.Fatalf("exit %+v, %v", exit, gone)
	}
}

func TestARunningOrUnnamedAppIsNotGone(t *testing.T) {
	f := exitFixture(t, os.Getpid())
	f.session.RunShPID = int64(os.Getppid())
	f.session.AppExit = `{"pid": ` + strconv.Itoa(os.Getpid()) + `, "verified": true}`
	if _, gone := ReadAppExit(t.Context(), &f.session); gone {
		t.Fatal("a running process was taken for an exited app")
	}
	for name, text := range map[string]string{"none": "", "one": "1", "text": "soon", "zero": "0"} {
		g := exitFixture(t, 0)
		if text != "" {
			if err := os.WriteFile(filepath.Join(g.state, "frames-a", "client-pid.txt"), []byte(text), 0o600); err != nil {
				t.Fatal(err)
			}
		}
		if _, gone := ReadAppExit(t.Context(), &g.session); gone {
			t.Errorf("%s: an exit without a process", name)
		}
	}
}

func TestTheSessionRecordCarriesTheAppExitAndTheRunner(t *testing.T) {
	record := func(extra string) []byte {
		return []byte(`{"id":"r1","state":"ready","boot_id":"b","t_up":10.25,"supervisor_pid":123` + extra + `}`)
	}
	session, err := decodeControlSession(t.TempDir(), 1000, record(`,"runsh_pid":777,"app_exit":{"pid":5,"exit_signal":"SIGKILL","verified":true}`))
	if err != nil || session.RunShPID != 777 || session.AppExit != `{"pid":5,"exit_signal":"SIGKILL","verified":true}` {
		t.Fatalf("%+v, %v", session, err)
	}
	// Odd values name nothing and never refuse the session: a tap on a live device must not depend on them.
	session, err = decodeControlSession(t.TempDir(), 1000, record(`,"runsh_pid":"soon","app_exit":"gone"`))
	if err != nil || session.RunShPID != 0 || session.AppExit != "" {
		t.Fatalf("%+v, %v", session, err)
	}
}
