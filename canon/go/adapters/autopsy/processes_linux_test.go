package autopsy_test

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"frostline/domain/domaintest"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"syscall"
	"testing"

	"frostline/adapters/autopsy"
	domain "frostline/domain/autopsy"
	"frostline/ports"
)

// testdata/multi-launch/lifecycle.txt is the process lines of a real run's 10 MB app log (density-5, 12-10): a flow suite that
// relaunched the app 12 times. The second launch aborted on an uncaught JSI exception right after a deep link; every other one was
// stopped by the next relaunch's SIGKILL, and the last went down with its session. The autopsy then read only the log's first
// 256 KiB and answered "ok". The app's own lines are gone and its image is named App.

// multiLaunchLog writes the app log of that run: its process lines spread over filler, so the abort sits in the middle of a log
// well over the size that is read whole, past the head window and before the tail window.
func multiLaunchLog(t *testing.T, dir string, extra ...string) {
	t.Helper()
	lines, err := os.ReadFile("testdata/multi-launch/lifecycle.txt")
	if err != nil {
		t.Fatal(err)
	}
	filler := bytes.Repeat([]byte("linux-display runningboard request n=1 pid=1 method=limitationsForInstance:error: reply=value\n"), 1100)
	var log bytes.Buffer
	log.Write(bytes.Repeat(filler, 3))
	for _, l := range append(strings.Split(strings.TrimSpace(string(lines)), "\n"), extra...) {
		log.WriteString(l + "\n")
		log.Write(filler)
	}
	if log.Len() < 3<<20 {
		t.Fatalf("the log is %d bytes: too short to have a middle", log.Len())
	}
	if err := os.MkdirAll(dir, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, "stderr.log"), log.Bytes(), 0o600); err != nil {
		t.Fatal(err)
	}
}

func analyze(t *testing.T, req *ports.AutopsyRequest) *domain.Obj {
	t.Helper()
	runtime.LockOSThread() // threadClock reads this thread's CPU time: a 10 MB log waits for a CPU in the -race gate too
	defer runtime.UnlockOSThread()
	got, err := (&autopsy.Engine{Now: threadClock(t), Seconds: 60}).Analyze(context.Background(), req)
	if err != nil || got.Error != "" {
		t.Fatalf("autopsy: %v %s", err, got.Message)
	}
	res, err := domain.ParseObject(string(got.Result))
	if err != nil {
		t.Fatal(err)
	}
	return res
}

func ends(res *domain.Obj) []string {
	var out []string
	for _, item := range res.Obj("processes").List("items") {
		p, _ := item.(*domain.Obj)
		end := p.Str("end")
		if p.Get("relaunched") == true {
			end += "+relaunched"
		}
		out = append(out, end)
	}
	return out
}

func TestAnEarlierLaunchThatAbortedIsTheVerdictWhenTheLastEndsCleanly(t *testing.T) {
	domaintest.NoneStarted(t)
	const reason = "libc++abi: terminating due to uncaught exception of type facebook::jsi::JSError: Value is undefined, expected an Object"
	for _, tc := range []struct {
		name, last string
		extra      []string
	}{
		{"the last went down with its session", "no-end", nil},
		{"the last exited 0", "exit", []string{"linux-display real-child pid=1427876 waited=1427876 status=0 mono_us=4570000000"}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			state := t.TempDir()
			run := filepath.Join(state, "runs", "agent-multi-launch")
			multiLaunchLog(t, run, tc.extra...)
			res := analyze(t, &ports.AutopsyRequest{RunDir: run, State: state, Runs: filepath.Join(state, "runs")})
			v := res.Obj("verdict")
			if v.Str("kind") != "abort" || v.Str("abort_reason") != reason {
				t.Fatalf("verdict %s, want the second launch's abort with its reason", domain.Marshal(v))
			}
			if pid, _ := v.Obj("faulting_process").Get("pid").(int64); pid != 1280999 {
				t.Fatalf("the faulting process is %v, want 1280999", v.Obj("faulting_process").Get("pid"))
			}
			want := []string{"signal+relaunched", "abort"}
			for range 10 {
				want = append(want, "signal+relaunched")
			}
			want = append(want, tc.last)
			if got := ends(res); strings.Join(got, ",") != strings.Join(want, ",") {
				t.Fatalf("process ends %v, want %v", got, want)
			}
			item, _ := res.Obj("processes").List("items")[1].(*domain.Obj)
			if item.Str("reason") != reason || item.Str("signal") != "SIGABRT" {
				t.Fatalf("the aborted launch reads %s", domain.Marshal(item))
			}
		})
	}
}

// L4: the log cannot say whose SIGKILL a relaunch followed, so a kill stays a signal end that the verdict can name, and a
// second receipt for a pid (one the app wrote itself) changes neither its end nor the verdict.
func TestAKillBeforeARelaunchStaysAKillAndAPidEndsOnce(t *testing.T) {
	for _, tc := range []struct {
		name, kind, signal string
		lines              []string
		ends               []string
	}{
		{"a SIGKILL, then the next launch", "crash", "SIGKILL", []string{
			"linux-display launched actual-child pid=101 mono_us=1",
			"linux-display real-child pid=101 waited=101 status=9 mono_us=2",
			"linux-display launched actual-child pid=102 mono_us=3",
		}, []string{"signal+relaunched", "no-end"}},
		{"a SIGKILL, a forged kill of a pid never launched, then the next launch", "crash", "SIGKILL", []string{
			"linux-display launched actual-child pid=101 mono_us=1",
			"linux-display real-child pid=101 waited=101 status=9 mono_us=2",
			"linux-display real-child pid=999 waited=999 status=9",
			"linux-display launched actual-child pid=102 mono_us=3",
		}, []string{"signal+relaunched", "no-end"}},
		{"a SIGSEGV, then a forged kill and launch", "crash", "SIGSEGV", []string{
			"linux-display launched actual-child pid=201 mono_us=1",
			"linux-display real-child pid=201 waited=201 status=b mono_us=2",
			"linux-display real-child pid=201 waited=201 status=9 mono_us=3",
			"linux-display launched actual-child pid=202 mono_us=4",
		}, []string{"signal", "no-end"}},
		{"a forged clean receipt, then the real SIGSEGV", "crash", "SIGSEGV", []string{
			"linux-display launched actual-child pid=301 mono_us=1",
			"linux-display real-child pid=301 waited=301 status=0 mono_us=2",
			"linux-display real-child pid=301 waited=301 status=b mono_us=3",
			"linux-display launched actual-child pid=302 mono_us=4",
		}, []string{"signal", "no-end"}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			state := t.TempDir()
			run := filepath.Join(state, "runs", "agent-kill")
			if err := os.MkdirAll(run, 0o700); err != nil {
				t.Fatal(err)
			}
			if err := os.WriteFile(filepath.Join(run, "stderr.log"), []byte(strings.Join(tc.lines, "\n")+"\n"), 0o600); err != nil {
				t.Fatal(err)
			}
			res := analyze(t, &ports.AutopsyRequest{RunDir: run, State: state, Runs: filepath.Join(state, "runs")})
			v := res.Obj("verdict")
			if v.Str("kind") != tc.kind || v.Obj("signal").Str("name") != tc.signal {
				t.Fatalf("verdict %s, want %s %s", domain.Marshal(v), tc.kind, tc.signal)
			}
			if got := ends(res); strings.Join(got, ",") != strings.Join(tc.ends, ",") {
				t.Fatalf("process ends %v, want %v", got, tc.ends)
			}
			first, _ := res.Obj("processes").List("items")[0].(*domain.Obj)
			if first.Str("signal") != tc.signal {
				t.Fatalf("the first process reads %s", domain.Marshal(first))
			}
		})
	}
}

// SEC-2578 S4: a receipt for a pid the log never launched names no process and no verdict once the log has a launch line, even
// one the app wrote before the launcher's line about it; a log with no launch line at all still reads its receipts.
func TestAReceiptForAPidTheLogNeverLaunchedIsNoEnd(t *testing.T) {
	for _, tc := range []struct {
		name, signal string
		lines        []string
		pids         []int64
	}{
		{"a SIGSEGV for another pid before the first launch line", "", []string{
			"linux-display real-child pid=999 waited=999 status=b",
			"linux-display launched actual-child pid=401 mono_us=1",
			"linux-display real-child pid=401 waited=401 status=0 mono_us=2",
			"linux-display launched actual-child pid=402 mono_us=3",
		}, []int64{401, 402}},
		{"a SIGKILL for the app's own pid before its launch line", "SIGSEGV", []string{
			"linux-display real-child pid=401 waited=401 status=9",
			"linux-display launched actual-child pid=401 mono_us=1",
			"linux-display real-child pid=401 waited=401 status=b mono_us=2",
			"linux-display launched actual-child pid=402 mono_us=3",
		}, []int64{401, 402}},
		{"a launch line glued to unterminated app text (SEC-2592-delta D2)", "SIGSEGV", []string{
			"xlinux-display launched actual-child pid=401 mono_us=1",
			"linux-display real-child pid=401 waited=401 status=b mono_us=2",
			"linux-display launched actual-child pid=402 mono_us=3",
		}, []int64{401, 402}},
		{"no launch line at all", "SIGSEGV", []string{
			"linux-display real-child pid=10 waited=10 status=b",
		}, nil},
	} {
		t.Run(tc.name, func(t *testing.T) {
			state := t.TempDir()
			run := filepath.Join(state, "runs", "agent-unlaunched")
			if err := os.MkdirAll(run, 0o700); err != nil {
				t.Fatal(err)
			}
			if err := os.WriteFile(filepath.Join(run, "stderr.log"), []byte(strings.Join(tc.lines, "\n")+"\n"), 0o600); err != nil {
				t.Fatal(err)
			}
			res := analyze(t, &ports.AutopsyRequest{RunDir: run, State: state, Runs: filepath.Join(state, "runs")})
			if got := res.Obj("verdict").Obj("signal").Str("name"); got != tc.signal {
				t.Fatalf("verdict %s, want signal %q", domain.Marshal(res.Obj("verdict")), tc.signal)
			}
			var pids []int64
			for _, item := range res.Obj("processes").List("items") {
				if p, _ := item.(*domain.Obj); p != nil {
					pid, _ := p.Get("pid").(int64)
					pids = append(pids, pid)
					if pid == 401 && p.Str("signal") != tc.signal {
						t.Fatalf("process 401 reads %s", domain.Marshal(p))
					}
				}
			}
			if fmt.Sprint(pids) != fmt.Sprint(tc.pids) {
				t.Fatalf("processes %v, want %v", pids, tc.pids)
			}
		})
	}
}

// A run that is not the device's live session is handed the app's own log of its recorded launch (ports.AutopsyRequest.AppLog),
// already pinned by the core through the guest door as `frostline logs --native --run` pins it; the engine only reads it and leaves
// it open for the core to close. Without one, the run's own files are all it reads.
func TestAnEndedRunReadsTheAppLogTheCorePinned(t *testing.T) {
	domaintest.NoneStarted(t)
	state := t.TempDir()
	runs := filepath.Join(state, "runs")
	run := filepath.Join(runs, "agent-ended")
	if err := os.MkdirAll(run, 0o700); err != nil {
		t.Fatal(err)
	}
	appRun := filepath.Join(state, "demoapp-launch", "r", "20261210T172210Z-336d")
	multiLaunchLog(t, appRun)
	for _, tc := range []struct {
		name, kind string
		pinned     bool
	}{
		{"its recorded app run", "abort", true},
		{"none", "unknown", false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			req := &ports.AutopsyRequest{RunDir: run, State: state, Runs: runs}
			if tc.pinned {
				log := pinnedFile(t, filepath.Join(appRun, "stderr.log"))
				req.AppLog = log
				defer func() {
					if !log.open {
						t.Error("the engine closed the core's descriptor")
					}
				}()
			}
			res := analyze(t, req)
			if got := res.Obj("verdict").Str("kind"); got != tc.kind {
				t.Fatalf("verdict %s, want %s", got, tc.kind)
			}
			if tc.kind == "abort" && !strings.Contains(string(domain.Marshal(res.Obj("verdict"))), `"file":"app_run/stderr.log"`) {
				t.Fatalf("the evidence is not the app run's log: %s", domain.Marshal(res.Obj("verdict")))
			}
		})
	}
}

// fileLog is a ports.LogFile over an open file, as the guest door hands one out.
type fileLog struct {
	*os.File
	size int64
	open bool
}

func (f *fileLog) Size() int64                      { return f.size }
func (f *fileLog) Identity() (device, inode uint64) { return 1, 2 }
func (f *fileLog) Close() error {
	f.open = false
	if err := f.File.Close(); err != nil {
		return fmt.Errorf("close %s: %w", f.Name(), err)
	}
	return nil
}

func pinnedFile(t *testing.T, name string) *fileLog {
	t.Helper()
	f, err := os.Open(name) //nolint:gosec // the test's own fixture
	if err != nil {
		t.Fatal(err)
	}
	st, err := f.Stat()
	if err != nil {
		t.Fatal(err)
	}
	log := &fileLog{File: f, size: st.Size(), open: true}
	t.Cleanup(func() { _ = log.Close() })
	return log
}

// SEC-2578: the shared table of receipt lines an app could write for itself; Python's app_exit runs the same file
// (stack/tools/tests/test_guest_file_readers.py), so the two read every one of them alike.
func TestForgedReceiptsReadAsPythonReadsThem(t *testing.T) {
	raw, err := os.ReadFile("../../domain/autopsy/testdata/receipts/forged.json")
	if err != nil {
		t.Fatal(err)
	}
	var table struct {
		Cases []struct {
			Signal   *string  `json:"signal"`
			Exit     *int64   `json:"exit"`
			Name     string   `json:"name"`
			Statuses []string `json:"statuses"`
			Lines    []string `json:"lines"`
			Record   []any    `json:"record"`
			Watchdog bool     `json:"watchdog"`
		} `json:"cases"`
	}
	if err := json.Unmarshal(raw, &table); err != nil || len(table.Cases) == 0 {
		t.Fatalf("table: %v", err)
	}
	for _, tc := range table.Cases {
		t.Run(tc.Name, func(t *testing.T) {
			lines := []string{"linux-display launched actual-child pid=401 mono_us=1"}
			for i, st := range tc.Statuses {
				lines = append(lines, fmt.Sprintf("linux-display real-child pid=401 waited=401 status=%s mono_us=%d", st, i+2))
			}
			for _, l := range tc.Lines {
				lines = append(lines, strings.ReplaceAll(l, "{pid}", "401"))
			}
			lines = append(lines, "linux-display launched actual-child pid=402 mono_us=99")
			state := t.TempDir()
			run := filepath.Join(state, "runs", "agent-receipts")
			if err := os.MkdirAll(run, 0o700); err != nil {
				t.Fatal(err)
			}
			if err := os.WriteFile(filepath.Join(run, "stderr.log"), []byte(strings.Join(lines, "\n")+"\n"), 0o600); err != nil {
				t.Fatal(err)
			}
			if tc.Record != nil { // the runner's host record for the run's app run, as Python's harness writes it
				const app = "20261211T010203Z-abcd"
				record, err := json.Marshal(map[string]any{"generations": tc.Record})
				if err != nil {
					t.Fatal(err)
				}
				ctl := filepath.Join(state, "control", app)
				session := fmt.Sprintf(`{"run": %q, "app_run": %q}`, run, filepath.Join(state, "app-runs", app))
				if os.MkdirAll(ctl, 0o700) != nil || os.WriteFile(filepath.Join(ctl, "stage-reaps.json"), bytes.ReplaceAll(record, []byte(`"{pid}"`), []byte("401")), 0o600) != nil ||
					os.WriteFile(filepath.Join(run, "session.json"), []byte(session), 0o600) != nil {
					t.Fatal("the host record was not written")
				}
			}
			res := analyze(t, &ports.AutopsyRequest{RunDir: run, State: state, Runs: filepath.Join(state, "runs")})
			var got *domain.Obj
			for _, item := range res.Obj("processes").List("items") {
				p, _ := item.(*domain.Obj)
				switch {
				case p != nil && p.Get("pid") == int64(401):
					got = p
				case p == nil || p.Get("pid") != int64(402):
					t.Fatalf("a process the log never launched: %s", domain.Marshal(res.Obj("processes")))
				}
			}
			// the verdict names the same end: no other pid's receipt and no line outside the grammar reaches it (S4), and no
			// bootstrap-stage line names DisplayHost's end
			v := res.Obj("verdict")
			name := v.Obj("signal").Str("name")
			if watchdog := v.Obj("faulting_process").Str("name") == "DisplayHost" && v.Str("signature") == "render-watchdog"; watchdog != tc.Watchdog ||
				!tc.Watchdog && (v.Obj("faulting_process").Str("name") == "DisplayHost" || tc.Signal == nil && name != "" || tc.Signal != nil && name != *tc.Signal) {
				t.Fatalf("verdict %s", domain.Marshal(v))
			}
			if got == nil {
				t.Fatalf("no process 401: %s", domain.Marshal(res.Obj("processes")))
			}
			sig, _ := got.Get("signal").(string)
			code, hasCode := got.Get("exit_code").(int64)
			if (tc.Signal == nil) != (sig == "") || tc.Signal != nil && *tc.Signal != sig ||
				(tc.Exit == nil) == hasCode || tc.Exit != nil && *tc.Exit != code {
				t.Fatalf("process 401 reads %s", domain.Marshal(got))
			}
		})
	}
}

// SEC-2595 R2: how DisplayHost ended comes from the runner's host record (control/<app run>/stage-reaps.json), as in Python's
// frostline_runs.stage_reap; a bootstrap-stage line in the app's log is cited beside it, never the reason. SEC-2595-delta D2: the newest
// generation's row decides and names its own app, whatever launch lines the log holds; D3: with no record the line is the log's claim.
func TestDisplayHostsEndComesOnlyFromTheHostRecord(t *testing.T) {
	const app = "20261211T010203Z-abcd"
	row := func(gen int, pid, waited int, status string, killed int, apps, stages string) string {
		return fmt.Sprintf(`{"pid":%d,"waited":%d,"status":%q,"killed":%d,"generation":%d,"leader":700,"apps":[%s],"stages":[%s]}`,
			pid, waited, status, killed, gen, apps, stages)
	}
	watchdog := row(1, 777, 777, "9", 0, "401", "777")
	rec := func(rows ...string) string { return `{"generations":[` + strings.Join(rows, ",") + `]}` }
	big := `{"generations":[` + watchdog + `],"pad":"` + strings.Repeat("x", 1<<20) + `"}`
	for _, tc := range []struct {
		name, record, appRun string
		mode                 os.FileMode
		link, linkFile, fifo bool
		named                bool
		app                  int64
	}{
		{name: "a watchdog kill of the app's own stage", record: rec(watchdog), named: true, app: 401},
		{name: "the newest generation's app, whatever the log launched", record: rec(row(1, 777, 777, "9", 0, "500", "777")), named: true, app: 500},
		{name: "no record", record: ""},
		{name: "a SIGKILL stage one sent itself", record: rec(row(1, 777, 777, "9", 1, "401", "777"))},
		{name: "a failed waitpid (G4)", record: rec(row(1, 777, 778, "9", 0, "401", "777"))},
		{name: "a SIGSEGV, not a SIGKILL (G5)", record: rec(row(1, 777, 777, "b", 0, "401", "777"))},
		{name: "a status that is not plain hex (G13)", record: rec(row(1, 777, 777, "+9", 0, "401", "777"))},
		{name: "a reaped pid the runner never saw as the app's parent (F3)", record: rec(row(1, 778, 778, "9", 0, "401", "777"))},
		{name: "a later generation that has not ended (F4)", record: rec(watchdog, `{"generation":2,"leader":701,"apps":[401],"stages":[]}`)},
		{name: "a later generation's own end over an earlier watchdog kill (D2)", record: rec(watchdog, row(2, 888, 888, "0", 0, "402", "888"))},
		{name: "an app pid written as a float", record: rec(strings.Replace(watchdog, "[401]", "[401.0]", 1))},
		{name: "a record over 1 MiB (G14)", record: big},
		{name: "a control folder others can read", record: rec(watchdog), mode: 0o755},
		{name: "a linked control folder", record: rec(watchdog), link: true},
		{name: "a linked record (G9)", record: rec(watchdog), linkFile: true},
		{name: "a FIFO for a record (G11)", fifo: true},
		{name: "an app run whose name is no run's (G12)", record: rec(watchdog), appRun: "not-a-run"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			name := app
			if tc.appRun != "" {
				name = tc.appRun
			}
			mode := tc.mode
			if mode == 0 {
				mode = 0o700
			}
			state := t.TempDir()
			run := filepath.Join(state, "runs", "agent-record")
			if err := os.MkdirAll(run, 0o700); err != nil {
				t.Fatal(err)
			}
			session := fmt.Sprintf(`{"run": %q, "app_run": %q}`, run, filepath.Join(state, "app-runs", name))
			log := "linux-display launched actual-child pid=401 mono_us=1\nlinux-display bootstrap-stage image pid=777 waited=777 status=9 killed=0 mono_us=2\n"
			for file, body := range map[string]string{"session.json": session, "stderr.log": log} {
				if err := os.WriteFile(filepath.Join(run, file), []byte(body), 0o600); err != nil {
					t.Fatal(err)
				}
			}
			ctl := filepath.Join(state, "control", name)
			if tc.link {
				ctl = filepath.Join(state, "elsewhere")
			}
			if err := os.MkdirAll(ctl, 0o700); err != nil || os.Chmod(ctl, mode) != nil {
				t.Fatal(err)
			}
			if tc.link {
				if err := os.MkdirAll(filepath.Join(state, "control"), 0o700); err != nil {
					t.Fatal(err)
				}
				if err := os.Symlink(ctl, filepath.Join(state, "control", name)); err != nil {
					t.Fatal(err)
				}
			}
			file := filepath.Join(ctl, "stage-reaps.json")
			switch {
			case tc.fifo:
				if err := syscall.Mkfifo(file, 0o600); err != nil {
					t.Fatal(err)
				}
			case tc.linkFile:
				if err := os.WriteFile(filepath.Join(ctl, "real.json"), []byte(tc.record), 0o600); err != nil {
					t.Fatal(err)
				}
				if err := os.Symlink("real.json", file); err != nil {
					t.Fatal(err)
				}
			case tc.record != "":
				if err := os.WriteFile(file, []byte(tc.record), 0o600); err != nil {
					t.Fatal(err)
				}
			}
			res := analyze(t, &ports.AutopsyRequest{RunDir: run, State: state, Runs: filepath.Join(state, "runs")})
			v := res.Obj("verdict")
			named := v.Obj("faulting_process").Str("name") == "DisplayHost"
			if named != tc.named || named && (v.Str("signature") != "render-watchdog" || v.Obj("faulting_process").Get("pid") != int64(777) ||
				!strings.Contains(v.Str("summary"), fmt.Sprintf("app pid %d", tc.app))) {
				t.Fatalf("verdict %s", domain.Marshal(v))
			}
			if !bytes.Contains(domain.Marshal(v), []byte("bootstrap-stage image pid=777")) {
				t.Fatalf("the stage line is not cited: %s", domain.Marshal(v))
			}
			// D3: a line no record decided is named as the log's claim, in the summary and as app-writable evidence in the hints
			claim := strings.Contains(v.Str("summary"), "the app can write such a line")
			hints := domain.Marshal(res.Obj("hints"))
			if claim == tc.named || claim && !bytes.Contains(hints, []byte(`"source":"stderr.log:2","trust":"app-writable"`)) {
				t.Fatalf("the unrecorded line: %s %s", domain.Marshal(v), hints)
			}
			if older := strings.Contains(v.Str("summary"), "no host record for this run (older kit)"); claim && older != (tc.record == "" && !tc.fifo || tc.fifo ||
				tc.mode != 0 || tc.link || tc.linkFile || tc.appRun != "" || strings.Contains(tc.record, `"pad"`) || strings.Contains(tc.record, "401.0")) {
				t.Fatalf("the reason for no record: %s", v.Str("summary"))
			}
		})
	}
}
