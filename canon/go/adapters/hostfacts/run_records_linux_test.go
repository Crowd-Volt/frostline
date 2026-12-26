package hostfacts

import (
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"

	"golang.org/x/sys/unix"

	"frostline/domain/model"
)

func TestRunTranscriptIsAppendedOneLinePerCall(t *testing.T) {
	f := newRefFixture(t, "s1", "run-a")
	for _, line := range []string{`{"a":1}`, `{"b":2}`} {
		if err := AppendRunFile(&f.session, "agent-calls.jsonl", []byte(line), 0); err != nil {
			t.Fatal(err)
		}
	}
	if got, _ := os.ReadFile(filepath.Join(f.run, "agent-calls.jsonl")); string(got) != "{\"a\":1}\n{\"b\":2}\n" {
		t.Fatalf("transcript %q", got)
	}
	entries, _ := os.ReadDir(f.run)
	if len(entries) != 1 {
		t.Fatalf("staging files left behind: %v", entries)
	}
}

// A run's call record has a bound: past it the file is rotated to .1 (one generation), and the new file starts with the run's first
// row, the `up` that run show reads. Nothing is staged beside them, and every row since the last rotation is in the file, in order.
func TestRunTranscriptIsRotatedAtItsBound(t *testing.T) {
	f := newRefFixture(t, "s1", "run-a")
	const maxBytes = 200
	first := `{"argv":["_runtime","up"]}`
	must := func(err error) {
		t.Helper()
		if err != nil {
			t.Fatal(err)
		}
	}
	must(AppendRunFile(&f.session, "agent-calls.jsonl", []byte(first), maxBytes))
	rows := make([]string, 0, 40)
	for i := range 40 {
		rows = append(rows, `{"argv":["tap"],"n":`+strconv.Itoa(i)+`}`)
		must(AppendRunFile(&f.session, "agent-calls.jsonl", []byte(rows[i]), maxBytes))
		info, err := os.Stat(filepath.Join(f.run, "agent-calls.jsonl"))
		if err != nil {
			t.Fatal(err)
		}
		if info.Size() > maxBytes {
			t.Fatalf("row %d: the record is %d bytes, over its bound %d", i, info.Size(), maxBytes)
		}
	}
	lines := func(name string) []string {
		text, err := os.ReadFile(filepath.Join(f.run, name)) //nolint:gosec // the test's own run folder
		must(err)
		return strings.Split(strings.TrimSuffix(string(text), "\n"), "\n")
	}
	now, before := lines("agent-calls.jsonl"), lines("agent-calls.jsonl.1")
	if now[0] != first || before[0] != first {
		t.Fatalf("the first row is not kept: %q / %q", now[0], before[0])
	}
	if !slices.Equal(now[1:], rows[len(rows)-len(now)+1:]) {
		t.Fatalf("the record holds %q, want the last %d rows", now, len(now)-1)
	}
	if !slices.Equal(before[1:], rows[len(rows)-len(now)-len(before)+2:len(rows)-len(now)+1]) {
		t.Fatalf("the rotated record holds %q", before)
	}
	entries, _ := os.ReadDir(f.run)
	if len(entries) != 2 {
		t.Fatalf("files beside the record: %v", entries)
	}
}

// Calls that rotate the record at the same time rotate it once each time it fills: every append succeeds, both files hold whole
// rows only, the record keeps the run's first row and stays in its bound, past it by no more than the rows appended alongside.
func TestRunTranscriptRotationsRaceSafely(t *testing.T) {
	f := newRefFixture(t, "s1", "run-a")
	const maxBytes = 400
	first := `{"argv":["_runtime","up"]}`
	if err := AppendRunFile(&f.session, "agent-calls.jsonl", []byte(first), maxBytes); err != nil {
		t.Fatal(err)
	}
	errs := make(chan error, 8*60)
	var wg sync.WaitGroup
	for w := range 8 {
		wg.Go(func() {
			for i := range 60 {
				errs <- AppendRunFile(&f.session, "agent-calls.jsonl", []byte(`{"w":`+strconv.Itoa(w)+`,"n":`+strconv.Itoa(i)+`}`), maxBytes)
			}
		})
	}
	wg.Wait()
	close(errs)
	for err := range errs {
		if err != nil {
			t.Fatal(err)
		}
	}
	for _, name := range []string{"agent-calls.jsonl", "agent-calls.jsonl.1"} {
		text, err := os.ReadFile(filepath.Join(f.run, name)) //nolint:gosec // the test's own run folder
		if err != nil {
			t.Fatal(err)
		}
		lines := strings.Split(strings.TrimSuffix(string(text), "\n"), "\n")
		if lines[0] != first {
			t.Errorf("%s: the first row is %q", name, lines[0])
		}
		for _, line := range lines[1:] {
			if !strings.HasPrefix(line, `{"w":`) || !strings.HasSuffix(line, "}") || strings.Count(line, "{") != 1 {
				t.Errorf("%s: a torn row %q", name, line)
			}
		}
		if name == "agent-calls.jsonl" && len(text) > maxBytes+8*len(`{"w":7,"n":59}`+"\n") { // past it by the rows in flight at most
			t.Errorf("the record is %d bytes, over its bound", len(text))
		}
	}
}

// fullRunRecord is a run whose call record is past a bound of 100 bytes: the next row rotates it.
func fullRunRecord(t *testing.T) (f *refFixture, record string) {
	t.Helper()
	f = newRefFixture(t, "s1", "run-a")
	record = filepath.Join(f.run, "agent-calls.jsonl")
	if err := os.WriteFile(record, []byte(`{"argv":["up"]}`+"\n"+strings.Repeat("x", 100)+"\n"), 0o644); err != nil { //nolint:gosec // the test's own run folder
		t.Fatal(err)
	}
	return f, record
}

// readRunFile is a run file's text, "" when it is missing.
func readRunFile(t *testing.T, path string) string {
	t.Helper()
	text, err := os.ReadFile(path) //nolint:gosec // the test's own run folder
	if err != nil && !os.IsNotExist(err) {
		t.Fatal(err)
	}
	return string(text)
}

// linkedOnce says whether path's file has that one name (Stat_t.Nlink is uint64 on amd64, uint32 on arm64).
func linkedOnce(t *testing.T, path string) bool {
	t.Helper()
	var st unix.Stat_t
	if err := unix.Stat(path, &st); err != nil {
		t.Fatal(err)
	}
	return st.Nlink == 1
}

// SEC-2613 F1: any process that can open the record can hold its flock. A call that would rotate it then appends to it at once,
// and a later call rotates it once the lock is free.
func TestARunRecordsHeldLockNeverHoldsTheCall(t *testing.T) {
	f, record := fullRunRecord(t)
	holder, err := os.Open(record) //nolint:gosec // the test's own run folder
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = holder.Close() }()
	if err = unix.Flock(int(holder.Fd()), unix.LOCK_EX); err != nil {
		t.Fatal(err)
	}
	done := make(chan error, 1)
	go func() { done <- AppendRunFile(&f.session, "agent-calls.jsonl", []byte(`{"argv":["tap"]}`), 100) }()
	select {
	case err = <-done:
	case <-time.After(5 * time.Second):
		t.Fatal("a held lock on the record held the call")
	}
	if err != nil {
		t.Fatal(err)
	}
	if text := readRunFile(t, record); !strings.HasSuffix(text, "x\n"+`{"argv":["tap"]}`+"\n") {
		t.Fatalf("the row is not appended to the record: %q", text)
	}
	if text := readRunFile(t, record+".1"); text != "" {
		t.Fatalf("rotated under another holder's lock: %q", text)
	}
	if err = unix.Flock(int(holder.Fd()), unix.LOCK_UN); err != nil {
		t.Fatal(err)
	}
	if err = AppendRunFile(&f.session, "agent-calls.jsonl", []byte(`{"argv":["look"]}`), 100); err != nil {
		t.Fatal(err)
	}
	if text := readRunFile(t, record); text != `{"argv":["up"]}`+"\n"+`{"argv":["look"]}`+"\n" {
		t.Fatalf("not rotated once the lock was free: %q", text)
	}
}

// SEC-2613 F2 and F4: a name planted at name.new, a hard link to another file or a symlink out of the run, is never written
// through: the rotation stages a file of its own, the other file keeps its text and the record is linked once.
func TestARunRecordsRotationNeverWritesThroughAPlantedStagedName(t *testing.T) {
	for name, plant := range map[string]func(victim, staged string) error{"hard link": os.Link, "symlink": os.Symlink} {
		t.Run(name, func(t *testing.T) {
			f, record := fullRunRecord(t)
			victim := filepath.Join(t.TempDir(), "victim")
			if name == "hard link" {
				victim = filepath.Join(f.run, "victim") // a hard link stays on its filesystem
			}
			if err := os.WriteFile(victim, []byte("keep\n"), 0o600); err != nil {
				t.Fatal(err)
			}
			if err := plant(victim, record+".new"); err != nil {
				t.Fatal(err)
			}
			if err := AppendRunFile(&f.session, "agent-calls.jsonl", []byte(`{"argv":["tap"]}`), 100); err != nil {
				t.Fatal(err)
			}
			if text := readRunFile(t, victim); text != "keep\n" {
				t.Fatalf("the planted file was written: %q", text)
			}
			if text := readRunFile(t, record); text != `{"argv":["up"]}`+"\n"+`{"argv":["tap"]}`+"\n" {
				t.Fatalf("the record is %q", text)
			}
			if !linkedOnce(t, record) {
				t.Fatal("the record has more than one name")
			}
			if _, err := os.Lstat(record + ".new"); !os.IsNotExist(err) {
				t.Fatalf("a staged name is left: %v", err)
			}
		})
	}
}

// SEC-2613 F3: a rotation that cannot finish (a directory at name.1 or name.new, which unlink cannot remove) loses no row and leaves
// the record linked once; the call hears why it was not rotated.
func TestARotationThatFailsStillAppendsTheRow(t *testing.T) {
	for _, blocked := range []string{".1", ".new"} {
		t.Run(blocked, func(t *testing.T) {
			f, record := fullRunRecord(t)
			if err := os.Mkdir(record+blocked, 0o700); err != nil {
				t.Fatal(err)
			}
			want := readRunFile(t, record)
			for i := range 5 {
				row := `{"argv":["tap"],"n":` + strconv.Itoa(i) + `}`
				err := AppendRunFile(&f.session, "agent-calls.jsonl", []byte(row), 100)
				if err == nil || !strings.Contains(err.Error(), "appended unrotated") {
					t.Fatalf("row %d: the call heard %v", i, err)
				}
				want += row + "\n"
			}
			if text := readRunFile(t, record); text != want {
				t.Fatalf("the record is %q, want %q", text, want)
			}
			if !linkedOnce(t, record) {
				t.Fatal("the record has more than one name")
			}
			entries, _ := os.ReadDir(f.run)
			if len(entries) != 2 {
				t.Fatalf("files beside the record: %v", entries)
			}
		})
	}
}

// SEC-2613 D1: a record with another name is never rotated, and the try costs nothing: the generation before (.1) is kept, the
// row is appended and the call hears why.
func TestARunRecordWithASecondNameKeepsItsLastGeneration(t *testing.T) {
	f, record := fullRunRecord(t)
	if err := os.WriteFile(record+".1", []byte("before\n"), 0o644); err != nil { //nolint:gosec // the test's own run folder
		t.Fatal(err)
	}
	if err := os.Link(record, filepath.Join(f.run, "second-name")); err != nil {
		t.Fatal(err)
	}
	want := readRunFile(t, record)
	heard := make([]error, 0, 3)
	for i := range 3 {
		row := `{"argv":["tap"],"n":` + strconv.Itoa(i) + `}`
		heard = append(heard, AppendRunFile(&f.session, "agent-calls.jsonl", []byte(row), 100))
		want += row + "\n"
	}
	if text := readRunFile(t, record+".1"); text != "before\n" {
		t.Fatalf("the generation before is %q", text)
	}
	for i, err := range heard {
		if err == nil || !strings.Contains(err.Error(), "more than one name") {
			t.Fatalf("row %d: the call heard %v", i, err)
		}
	}
	if text := readRunFile(t, record); text != want {
		t.Fatalf("the record is %q, want %q", text, want)
	}
}

// A rotation stopped between its link and its rename (the core killed) leaves .1 as a second name of the record: the next rotation
// drops that name and rotates.
func TestAStoppedRotationsSecondNameIsRepaired(t *testing.T) {
	f, record := fullRunRecord(t)
	if err := os.Link(record, record+".1"); err != nil {
		t.Fatal(err)
	}
	full := readRunFile(t, record)
	if err := AppendRunFile(&f.session, "agent-calls.jsonl", []byte(`{"argv":["tap"]}`), 100); err != nil {
		t.Fatal(err)
	}
	if text := readRunFile(t, record); text != `{"argv":["up"]}`+"\n"+`{"argv":["tap"]}`+"\n" {
		t.Fatalf("not rotated: %q", text)
	}
	if text := readRunFile(t, record+".1"); text != full {
		t.Fatalf("the generation before is %q", text)
	}
	if !linkedOnce(t, record) || !linkedOnce(t, record+".1") {
		t.Fatal("a file with two names is left")
	}
}

func TestRunTranscriptRefusesLinksNamesAndPipes(t *testing.T) {
	f := newRefFixture(t, "s1", "run-a")
	other := filepath.Join(t.TempDir(), "elsewhere")
	if err := os.WriteFile(other, []byte("keep"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(other, filepath.Join(f.run, "agent-calls.jsonl")); err != nil {
		t.Fatal(err)
	}
	if AppendRunFile(&f.session, "agent-calls.jsonl", []byte("x"), 0) == nil {
		t.Fatal("appended through a link")
	}
	if err := unix.Mkfifo(filepath.Join(f.run, "relaunches.jsonl"), 0o600); err != nil {
		t.Fatal(err)
	}
	if AppendRunFile(&f.session, "relaunches.jsonl", []byte("x"), 0) == nil {
		t.Fatal("appended to a FIFO")
	}
	for _, name := range []string{"", ".", "..", "a/b", "../x"} {
		if AppendRunFile(&f.session, name, nil, 0) == nil {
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
	// The reads are handed the whole record: it says who ended the app.
	if exited, record := (observer{session: &ObservationSession{session: f.session}}).AppExited(t.Context()); !exited || string(record) != f.session.AppExit {
		t.Fatalf("a read is told %v and %q", exited, record)
	}
	// A zombie of the wrong runner, or inside another launch unit, is not the app.
	f.session.RunShPID = 4194300 // no process of ours has it above it
	if _, gone = ReadAppExit(t.Context(), &f.session); gone {
		t.Fatal("a process outside the runner was taken for the app")
	}
	f.session.RunShPID = int64(os.Getpid())
	f.session.Unit = exitUnit
	if _, gone = ReadAppExit(t.Context(), &f.session); !gone {
		t.Fatal("before launch.py made the controller the session's unit is not yet the launch's: the runner decides")
	}
	if err := os.MkdirAll(filepath.Join(f.state, "controller-runs", exitController), 0o700); err != nil {
		t.Fatal(err)
	}
	if _, gone = ReadAppExit(t.Context(), &f.session); gone {
		t.Fatal("a process outside the launch's unit was taken for the app")
	}
}

const (
	exitUnit       = "ios-linux-app-h85-I-20261211T000000Z-0e0e0e"
	exitController = "app-h85-I-20261211T000000Z-0e0e0e"
)

// SEC-2668 LOW-1: the launch unit the app's exit is judged by is the session record's, never one run/launch.stdout (the device
// can write it) names.
func TestAnAppsExitIsJudgedByTheSessionRecordsUnit(t *testing.T) {
	f := exitFixture(t, exitedApp(t))
	pid := appPID(t, f)
	f.session.AppExit = `{"pid": ` + strconv.Itoa(pid) + `, "exit_status": 3, "verified": true}`
	f.session.RunShPID = int64(os.Getpid())
	groups, err := os.ReadFile("/proc/" + strconv.Itoa(pid) + "/cgroup")
	if err != nil {
		t.Skip(err)
	}
	line := strings.TrimSpace(string(groups))
	if err := os.MkdirAll(filepath.Join(f.run, "run"), 0o700); err != nil {
		t.Fatal(err)
	}
	forge := func(t *testing.T, unit string) {
		t.Helper()
		if err := os.WriteFile(filepath.Join(f.run, "run", "launch.stdout"), []byte(`{"unit": "`+unit+`"}`+"\n"), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	// a launch with no unit of its own (no controller): a record naming some unit does not take the runner's word away
	forge(t, "ios-linux-app-x")
	if _, gone := ReadAppExit(t.Context(), &f.session); !gone {
		t.Fatal("a forged launch record made the app below its runner not the app")
	}
	// the session's own unit, made: a record naming the unit the zombie is in does not put it inside the launch
	f.session.Unit = exitUnit
	if err := os.MkdirAll(filepath.Join(f.state, "controller-runs", exitController), 0o700); err != nil {
		t.Fatal(err)
	}
	if own := line[strings.LastIndex(line, "/")+1:]; strings.HasSuffix(own, ".service") {
		forge(t, strings.TrimSuffix(own, ".service"))
	}
	if _, gone := ReadAppExit(t.Context(), &f.session); gone {
		t.Fatal("a forged launch record put a process outside the session's unit inside it")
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
	session, err = decodeControlSession(t.TempDir(), 1000, record(`,"runsh_pid":"soon","app_exit":"gone","continues_sessions":"s0"`))
	if err != nil || session.RunShPID != 0 || session.AppExit != "" || session.Lineage != "" {
		t.Fatalf("%+v, %v", session, err)
	}
	// The app under a UI test, beside the runner that the session was started with.
	session, err = decodeControlSession(t.TempDir(), 1000, record(`,"app":{"app_name":"Suite-Runner.app","under_test":{"app_name":"Target.app","executable":"Target"}}`))
	if err != nil || session.AppName != "Suite-Runner.app" || session.UnderTest != "Target.app/Target" {
		t.Fatalf("%+v, %v", session, err)
	}
	if session, err = decodeControlSession(t.TempDir(), 1000, record(`,"app":{"app_name":"Mine.app"}`)); err != nil || session.UnderTest != "" {
		t.Fatalf("%+v, %v", session, err)
	}
	// The launches it took the place of (open-url's switch to Safari carries them on).
	session, err = decodeControlSession(t.TempDir(), 1000, record(`,"continues_sessions":["fc-check","s0"]`))
	if err != nil || session.Lineage != "fc-check,s0" || !slices.Equal(lineage(session.Lineage), []string{"fc-check", "s0"}) || lineage("") != nil {
		t.Fatalf("%+v, %v", session, err)
	}
}
