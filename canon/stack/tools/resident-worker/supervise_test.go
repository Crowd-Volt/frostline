package main

import (
	"bytes"
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"testing"
	"time"
)

func TestClaimBoundWait(t *testing.T) {
	for _, tc := range []struct {
		name          string
		deadline, now float64
		wait          float64
		expired       bool
	}{
		{"plain session", 0, 100, 5, false},
		{"bound later than next wake", 110, 100, 5, false},
		{"bound before next wake", 102, 100, 2, false},
		{"at bound", 100, 100, 0, true},
		{"past bound", 99, 100, 0, true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			s := supervisor{rec: map[string]any{"claim_bound_end": tc.deadline}}
			wait, expired := s.claimBoundWait(tc.now, 5)
			if wait != tc.wait || expired != tc.expired {
				t.Fatalf("claimBoundWait = %g, %t; want %g, %t", wait, expired, tc.wait, tc.expired)
			}
		})
	}
}

// TestUnitOOM: the parked supervisor ends a session out of memory only on its unit's own stop record saying so: systemd's
// oom-kill result, or a kernel OOM kill counted in the unit's memory.events (systemd may record the group kill as signal).
// A link or a FIFO at the record is refused, never followed or waited on.
func TestUnitOOM(t *testing.T) {
	dir := controllerDir(t)
	write := func(name, body string) string {
		p := filepath.Join(dir, name)
		if err := os.WriteFile(p, []byte(body), 0o600); err != nil {
			t.Fatal(err)
		}
		return p
	}
	oom := write("oom.json", `{"service_result": "oom-kill"}`)
	link := filepath.Join(dir, "link.json")
	if err := os.Symlink(oom, link); err != nil {
		t.Fatal(err)
	}
	fifo := filepath.Join(dir, "fifo.json")
	if err := syscall.Mkfifo(fifo, 0o600); err != nil {
		t.Fatal(err)
	}
	for _, tc := range []struct {
		name, path string
		want       bool
	}{
		{"no record yet", filepath.Join(dir, "absent.json"), false},
		{"no record named", "", false},
		{"systemd says oom-kill", oom, true},
		{"a clean stop", write("ok.json", `{"service_result": "success", "cgroup": {"files": {"memory.events": "oom 0\noom_kill 0\n"}}}`), false},
		{"signal with a kernel OOM kill", write("sig.json", `{"service_result": "signal", "cgroup": {"files": {"memory.events": "low 0\noom 1\noom_kill 1\noom_group_kill 1\n"}}}`), true},
		{"signal without one", write("sig0.json", `{"service_result": "signal", "cgroup": {"files": {"memory.events": "oom_kill 0\noom_group_kill 3\n"}}}`), false},
		{"counters of the wrong shape", write("bad.json", `{"service_result": "signal", "cgroup": {"files": {"memory.events": 7}}}`), false},
		{"not JSON", write("torn.json", `{"service_result": "oom-k`), false},
		{"a link to an oom-kill record", link, false},
		{"a FIFO", fifo, false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			if got := (&supervisor{unitRecord: tc.path, appUnit: "ios-linux-app-none"}).unitOOM(); got != tc.want {
				t.Fatalf("unitOOM(%s) = %t, want %t", tc.name, got, tc.want)
			}
		})
	}
}

// controllerDir makes STATE/controller-runs/CTL as launch.py does (0700, this account's) and gives CTL's path.
func controllerDir(t *testing.T) string {
	t.Helper()
	dir := filepath.Join(t.TempDir(), "controller-runs", "app-h85-I-test")
	if err := os.MkdirAll(dir, 0o700); err != nil {
		t.Fatal(err)
	}
	return dir
}

// TestUnitOOMKeepsToTheLaunchsOwnControllerFolder: the record is read and created only in the launch's own
// controller folder. A controller or a controller-runs swapped for a link to a decoy with an oom-kill record, a folder another
// account owns, a controller-runs that is not 0700 or a controller others can write: none ends the session, and no record is
// created in a decoy.
func TestUnitOOMKeepsToTheLaunchsOwnControllerFolder(t *testing.T) {
	oom := []byte(`{"service_result": "oom-kill"}`)
	layout := func(t *testing.T) (state, record, decoyRuns string) {
		t.Helper()
		ctl := controllerDir(t)
		state = filepath.Dir(filepath.Dir(ctl))
		decoyRuns = filepath.Join(t.TempDir(), "decoy-runs")
		if err := os.MkdirAll(filepath.Join(decoyRuns, "app-h85-I-test"), 0o700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(decoyRuns, "app-h85-I-test", "unit-cgroup.json"), oom, 0o600); err != nil {
			t.Fatal(err)
		}
		return state, filepath.Join(ctl, "unit-cgroup.json"), decoyRuns
	}
	swap := func(t *testing.T, folder, to string) {
		t.Helper()
		if err := os.RemoveAll(folder); err != nil {
			t.Fatal(err)
		}
		if err := os.Symlink(to, folder); err != nil {
			t.Fatal(err)
		}
	}
	t.Run("its own record ends it", func(t *testing.T) {
		_, record, _ := layout(t)
		if err := os.WriteFile(record, oom, 0o600); err != nil {
			t.Fatal(err)
		}
		if !(&supervisor{unitRecord: record}).unitOOM() {
			t.Fatal("the launch's own oom-kill record did not end the session")
		}
	})
	for _, tc := range []struct {
		name  string
		spoil func(t *testing.T, state, record, decoyRuns string)
	}{
		{"the controller swapped for a link", func(t *testing.T, _, record, decoyRuns string) {
			swap(t, filepath.Dir(record), filepath.Join(decoyRuns, "app-h85-I-test"))
		}},
		{"controller-runs swapped for a link", func(t *testing.T, state, _, decoyRuns string) {
			swap(t, filepath.Join(state, "controller-runs"), decoyRuns)
		}},
		{"controller-runs not 0700", func(t *testing.T, state, record, _ string) {
			if err := os.WriteFile(record, oom, 0o600); err != nil {
				t.Fatal(err)
			}
			if err := os.Chmod(filepath.Join(state, "controller-runs"), 0o750); err != nil {
				t.Fatal(err)
			}
		}},
		{"a controller others can write", func(t *testing.T, _, record, _ string) {
			if err := os.WriteFile(record, oom, 0o600); err != nil {
				t.Fatal(err)
			}
			if err := os.Chmod(filepath.Dir(record), 0o770); err != nil {
				t.Fatal(err)
			}
		}},
		{"folders of another account", func(t *testing.T, _, record, _ string) {
			if err := os.WriteFile(record, oom, 0o600); err != nil {
				t.Fatal(err)
			}
			was := guestUID
			guestUID = func() int { return was() + 1 }
			t.Cleanup(func() { guestUID = was })
		}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			state, record, decoyRuns := layout(t)
			tc.spoil(t, state, record, decoyRuns)
			if (&supervisor{unitRecord: record}).unitOOM() {
				t.Fatal("the session was ended by a record outside the launch's own controller folder")
			}
		})
	}
	t.Run("no record is created through a linked controller-runs", func(t *testing.T) {
		state, record, decoyRuns := layout(t)
		decoy := filepath.Join(decoyRuns, "app-h85-I-test", "unit-cgroup.json")
		if err := os.Remove(decoy); err != nil {
			t.Fatal(err)
		}
		swap(t, filepath.Join(state, "controller-runs"), decoyRuns)
		writeRecord(record, map[string]any{"service_result": "oom-kill"})
		if _, err := os.Lstat(decoy); !os.IsNotExist(err) {
			t.Fatalf("a record was created in the decoy (%v)", err)
		}
	})
}

// TestUnitOOMReadsTheLiveUnit: with no stop record (systemd killed its writer), the unit's own memory.events, read while
// its cgroup is there, ends the session; a unit with no OOM kill, or another unit's, does not.
func TestUnitOOMReadsTheLiveUnit(t *testing.T) {
	root := t.TempDir()
	defer func(was string) { cgroupFS = was }(cgroupFS)
	cgroupFS = root
	uid := os.Getuid()
	unit := filepath.Join(root, "user.slice", "user-"+strconv.Itoa(uid)+".slice", "user@"+strconv.Itoa(uid)+".service", "app.slice", "ios-linux-app-x.service")
	if err := os.MkdirAll(unit, 0o700); err != nil {
		t.Fatal(err)
	}
	events := filepath.Join(unit, "memory.events")
	s := &supervisor{appUnit: "ios-linux-app-x", unitRecord: filepath.Join(controllerDir(t), "unit-cgroup.json")}
	for _, tc := range []struct {
		name, events string
		want         bool
	}{
		{"running", "low 0\nhigh 0\nmax 3\noom 0\noom_kill 0\noom_group_kill 0\n", false},
		{"group-killed", "low 0\nhigh 0\nmax 9\noom 4\noom_kill 31\noom_group_kill 1\n", true},
	} {
		if err := os.WriteFile(events, []byte(tc.events), 0o600); err != nil {
			t.Fatal(err)
		}
		if got := s.unitOOM(); got != tc.want {
			t.Fatalf("%s: unitOOM = %t, want %t", tc.name, got, tc.want)
		}
	}
	if (&supervisor{appUnit: "ios-linux-app-y"}).unitOOM() {
		t.Fatal("another unit's kill ended this session")
	}
	// root 12-10: no stop record, so the unit's counters are kept in its place (run show keeps its unit-memory row)
	b, err := os.ReadFile(s.unitRecord)
	if err != nil {
		t.Fatalf("no counters saved: %v", err)
	}
	var saved struct {
		Cgroup struct {
			Unit  string            `json:"unit"`
			Files map[string]string `json:"files"`
		} `json:"cgroup"`
		Note string `json:"note"`
	}
	if err := json.Unmarshal(b, &saved); err != nil || saved.Cgroup.Unit != "ios-linux-app-x.service" || saved.Note != savedNote ||
		!strings.Contains(saved.Cgroup.Files["memory.events"], "oom_kill 31") {
		t.Fatalf("saved record %s (%v)", b, err)
	}
	// never over a record the hook wrote, nor through a link
	hook := []byte(`{"service_result":"oom-kill"}`)
	if err := os.WriteFile(s.unitRecord, hook, 0o600); err != nil {
		t.Fatal(err)
	}
	s.unitOOM()
	if b, _ := os.ReadFile(s.unitRecord); !bytes.Equal(b, hook) {
		t.Fatalf("the hook's record was replaced: %s", b)
	}
	elsewhere := filepath.Join(root, "elsewhere.json")
	if err := os.Remove(s.unitRecord); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(elsewhere, s.unitRecord); err != nil {
		t.Fatal(err)
	}
	saveUnitCounters(s.unitRecord, "ios-linux-app-x.service", unit)
	if _, err := os.Lstat(elsewhere); !os.IsNotExist(err) {
		t.Fatal("the counters were written through a link")
	}
}

// TestUnitOOMReadsTheJournalWhenTheUnitIsGone (lab 12-10 g3, g5): a unit-level kill removes the unit's cgroup before the
// supervisor wakes and the kernel kills the stop hook. The user manager's own unit-result entry then ends the session, and
// a record says so. Only journald's trusted fields name the sender: a device process runs as this user and can log any
// MESSAGE_ID, USER_UNIT and UNIT_RESULT, and rename itself systemd.
func TestUnitOOMReadsTheJournalWhenTheUnitIsGone(t *testing.T) {
	root := t.TempDir()
	defer func(was, j string) { cgroupFS, journalctl = was, j }(cgroupFS, journalctl)
	cgroupFS = root
	uid := strconv.Itoa(os.Getuid())
	mgr := filepath.Join(root, "user.slice", "user-"+uid+".slice", "user@"+uid+".service")
	unit := filepath.Join(mgr, "app.slice", "ios-linux-app-g5.service")
	entries, calls := filepath.Join(root, "entries.json"), filepath.Join(root, "calls")
	journalctl = filepath.Join(root, "journalctl")
	script := "#!/bin/sh\necho \"$*\" >> '" + calls + "'\ncat '" + entries + "'\n"
	if err := os.WriteFile(journalctl, []byte(script), 0o700); err != nil {
		t.Fatal(err)
	}
	scope := "/user.slice/user-" + uid + ".slice/user@" + uid + ".service/init.scope"
	entry := func(over map[string]string) string {
		e := map[string]string{"MESSAGE_ID": unitResultMsg, "USER_UNIT": "ios-linux-app-g5.service", "UNIT_RESULT": "oom-kill",
			"_UID": uid, "_PID": "1176", "_COMM": "systemd", "_SYSTEMD_CGROUP": scope}
		for k, v := range over {
			e[k] = v
		}
		b, _ := json.Marshal(e)
		return string(b)
	}
	nCalls := func() int {
		b, _ := os.ReadFile(calls)
		return strings.Count(string(b), "\n")
	}
	// one run: the unit's cgroup is there (seen), then gone, with ENTRIES in the journal and MANAGER in init.scope
	run := func(manager string, lines ...string) (*supervisor, bool) {
		t.Helper()
		_ = os.RemoveAll(mgr)
		_ = os.Remove(calls)
		if err := os.MkdirAll(unit, 0o700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(unit, "memory.events"), []byte("oom_kill 0\n"), 0o600); err != nil {
			t.Fatal(err)
		}
		if manager != "" {
			if err := os.MkdirAll(filepath.Join(mgr, "init.scope"), 0o700); err != nil {
				t.Fatal(err)
			}
			if err := os.WriteFile(filepath.Join(mgr, "init.scope", "cgroup.procs"), []byte(manager+"\n"), 0o600); err != nil {
				t.Fatal(err)
			}
		}
		if err := os.WriteFile(entries, []byte(strings.Join(lines, "\n")+"\n"), 0o600); err != nil {
			t.Fatal(err)
		}
		s := &supervisor{appUnit: "ios-linux-app-g5", unitRecord: filepath.Join(controllerDir(t), "unit-cgroup.json")}
		if s.unitOOM() {
			t.Fatal("a running unit with no OOM kill ended the session")
		}
		if err := os.RemoveAll(unit); err != nil {
			t.Fatal(err)
		}
		got := s.unitOOM()
		return s, got
	}
	for _, tc := range []struct {
		name, manager string
		lines         []string
		want          bool
	}{
		{"the manager's entry", "1176", []string{entry(nil)}, true},
		{"forged: another PID named systemd", "1176", []string{entry(map[string]string{"_PID": "4242"})}, false},
		{"forged: another user", "1176", []string{entry(map[string]string{"_UID": "0"})}, false},
		{"forged: no manager PID, renamed in the unit's cgroup", "", []string{entry(map[string]string{"_PID": "4242",
			"_SYSTEMD_CGROUP": "/user.slice/user-" + uid + ".slice/user@" + uid + ".service/app.slice/ios-linux-app-g5.service"})}, false},
		{"no manager PID, the manager's scope", "", []string{entry(nil)}, true},
		{"no manager PID, not systemd in the manager's scope", "", []string{entry(map[string]string{"_COMM": "sh"})}, false},
		{"forged: two PIDs in init.scope is no manager PID", "4242\n1176", []string{entry(map[string]string{"_PID": "4242", "_COMM": "sh",
			"_SYSTEMD_CGROUP": "/user.slice/user-" + uid + ".slice/user@" + uid + ".service/app.slice/x.service"})}, false},
		{"a plain failure", "1176", []string{entry(map[string]string{"UNIT_RESULT": "exit-code"})}, false},
		{"another unit's kill", "1176", []string{entry(map[string]string{"USER_UNIT": "ios-linux-app-other.service"})}, false},
		{"another message", "1176", []string{entry(map[string]string{"MESSAGE_ID": "7ad2d189f7e94e70a38c781354912448"})}, false},
		{"not JSON, then the entry", "1176", []string{"{oops", `{"_UID":["no"]}`, entry(nil)}, true},
		{"empty journal", "1176", nil, false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			s, got := run(tc.manager, tc.lines...)
			if got != tc.want {
				t.Fatalf("unitOOM = %t, want %t", got, tc.want)
			}
			b, err := os.ReadFile(s.unitRecord)
			if !tc.want {
				if err == nil {
					t.Fatalf("a record was saved: %s", b)
				}
				return
			}
			var rec struct {
				ServiceResult string `json:"service_result"`
				CgroupError   string `json:"cgroup_error"`
				Note          string `json:"note"`
			}
			if err != nil || json.Unmarshal(b, &rec) != nil || rec.ServiceResult != "oom-kill" || rec.CgroupError != "unit-killed-counters-unavailable" ||
				!strings.HasPrefix(rec.Note, "oom-kill (counters lost)") {
				t.Fatalf("record %s (%v)", b, err)
			}
			// the saved record now answers by itself: no more journal reads
			n := nCalls()
			if !s.unitOOM() || nCalls() != n {
				t.Fatal("the saved record did not end the session by itself")
			}
		})
	}
	t.Run("bounded reads", func(t *testing.T) {
		s, _ := run("1176")
		for range 5 {
			s.unitOOM()
		}
		if n := nCalls(); n != journalReads {
			t.Fatalf("%d journal reads, want %d", n, journalReads)
		}
		if b, _ := os.ReadFile(calls); !strings.Contains(string(b), "--user") || !strings.Contains(string(b), "USER_UNIT=ios-linux-app-g5.service") {
			t.Fatalf("journalctl args %q", b)
		}
	})
	t.Run("a unit never seen is not read", func(t *testing.T) {
		_ = os.RemoveAll(mgr)
		_ = os.Remove(calls)
		s := &supervisor{appUnit: "ios-linux-app-g5", unitRecord: filepath.Join(controllerDir(t), "unit-cgroup.json")}
		if s.unitOOM() || nCalls() != 0 {
			t.Fatal("the journal was read for a unit whose cgroup was never there")
		}
	})
	t.Run("a hook record stops the reads", func(t *testing.T) {
		s, _ := run("1176")
		_ = os.Remove(s.unitRecord)
		if err := os.WriteFile(s.unitRecord, []byte(`{"service_result":"success"}`), 0o600); err != nil {
			t.Fatal(err)
		}
		n := nCalls()
		if s.unitOOM() || nCalls() != n {
			t.Fatal("the journal was read with the hook's record there")
		}
	})
}

// TestUnitEnded: any stop record of the launch unit hands the session back to Python, which ends a ready one before its bound.
func TestUnitEnded(t *testing.T) {
	dir := controllerDir(t)
	record := filepath.Join(dir, "unit-cgroup.json")
	s := &supervisor{unitRecord: record}
	if s.unitEnded() || (&supervisor{}).unitEnded() {
		t.Fatal("a unit still running (no record yet) or no record named counts as ended")
	}
	if err := os.WriteFile(record, []byte(`{"service_result": "success"}`), 0o600); err != nil {
		t.Fatal(err)
	}
	if !s.unitEnded() {
		t.Fatal("a clean stop record did not count as the unit's end")
	}
	if s.unitOOM() {
		t.Fatal("a clean stop is not an out-of-memory end")
	}
}

// A live hook keeps the daemon's old socket in place for as long as it holds the device's names. The repair looks at it, and each look
// starts Python: it is asked for every few seconds, not on every pass, which the end of the last one is enough to start.
func TestAHookThatStaysIsNotRepairedOnEveryPass(t *testing.T) {
	dir := t.TempDir()
	hook, steps, step := filepath.Join(dir, "mDNSResponder.fwd-real"), filepath.Join(dir, "steps"), filepath.Join(dir, "step.sh")
	for path, text := range map[string]string{hook: "", steps: "", step: "#!/bin/sh\necho \"$2\" >> " + steps + "\necho '{}'\n"} {
		if err := os.WriteFile(path, []byte(text), 0o700); err != nil {
			t.Fatal(err)
		}
	}
	s := newSupervisor(map[string]any{
		"sid": "s", "stop_file": filepath.Join(dir, "stop"), "state_dir": dir, "runsh_pid": float64(os.Getpid()),
		"step_argv": []any{step, "--step"}, "repair_real": hook,
	}, nil)
	if s == nil {
		t.Fatal("no supervisor")
	}
	asked := func() int {
		text, err := os.ReadFile(steps)
		if err != nil {
			t.Fatal(err)
		}
		return strings.Count(string(text), "repair")
	}
	passes := func() {
		for range 40 {
			time.Sleep(10 * time.Millisecond) // a step ends meanwhile
			_, _ = syscall.Write(s.wakeW, []byte{1})
			if _, done := s.iter(); done {
				t.Fatal("the supervisor ended")
			}
		}
	}
	began := time.Now()
	passes()
	if got, most := asked(), 1+int(time.Since(began)/(5*time.Second)); got < 1 || got > most {
		t.Errorf("%d repairs in 40 passes, want 1 to %d", got, most)
	}
	if s.repairNext > wall()+5 {
		t.Errorf("the next repair is %.0f s away", s.repairNext-wall())
	}
	before := asked()
	s.repairNext = wall()
	if passes(); asked() == before {
		t.Error("a repair is not asked for again")
	}
	s.endSteps(time.Second)
}

// A relaunch whose command is gone leaves the record at `relaunching`, and the runner brings the new app up all the same. The
// supervisor asks the runtime to settle it: once the command has ended without a word, and once the app that was missing is there.
func TestARelaunchThatNobodyFinishesIsAskedFor(t *testing.T) {
	gone := exec.Command("sleep", "30")
	if err := gone.Start(); err != nil {
		t.Fatal(err)
	}
	pfd, err := pidfdOpen(gone.Process.Pid)
	if err != nil {
		t.Fatal(err)
	}
	ino, ok := pidfsInode(pfd)
	_ = syscall.Close(pfd)
	_ = gone.Process.Kill()
	_ = gone.Wait()
	if !ok {
		t.Skip("this kernel cannot tell two processes of one number apart")
	}
	own, err := pidfdOpen(os.Getpid())
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = syscall.Close(own) }()
	live, _ := pidfsInode(own)
	sock := filepath.Join(shortDir(t), "core.sock")
	core := startFakeCore(t, sock)
	command := func(pid int, ino uint64) map[string]any {
		return map[string]any{"t0": 1.5, "pid": pid, "ino": ino, "from_pid": 41}
	}
	before := command(gone.Process.Pid, ino)
	before["t0"] = 0.5
	mark := func(t0 float64) map[string]any { return map[string]any{"t0": t0} }
	for name, c := range map[string]struct {
		state   string
		by      map[string]any // relaunch_by
		left    map[string]any // relaunch_abandoned
		app     int            // the app that the supervisor has bound, 0 for none
		asks    bool
		settled bool // the record needs no more reads for this
	}{
		"its command works on it":                      {state: "relaunching", by: command(os.Getpid(), live), app: 52},
		"its command was killed":                       {state: "relaunching", by: command(gone.Process.Pid, ino), asks: true},
		"its command's number went to another process": {state: "relaunching", by: command(os.Getpid(), ino), asks: true},
		"given up, no app yet":                         {state: "relaunching", by: command(gone.Process.Pid, ino), left: mark(1.5)},
		"given up, the old app still ends":             {state: "relaunching", by: command(gone.Process.Pid, ino), left: mark(1.5), app: 41},
		"given up, and the new app is up":              {state: "relaunching", by: command(gone.Process.Pid, ino), left: mark(1.5), app: 52, asks: true},
		"the one before it was given up":               {state: "relaunching", by: command(os.Getpid(), live), left: mark(0.5), app: 52},
		"nobody is named, an older kit's record":       {state: "relaunching", app: 52},
		"an older kit's, after one of this kit":        {state: "relaunching", by: before, app: 52},
		"done":                                         {state: "ready", by: command(gone.Process.Pid, ino), app: 52, settled: true},
	} {
		core.set(map[string]any{"id": "s", "state": c.state, "relaunch_t0": 1.5, "relaunch_by": c.by, "relaunch_abandoned": c.left})
		s := &supervisor{sid: "s", session: "d1", coreSocket: sock, appTurned: true, appPid: c.app, appVerified: c.app != 0}
		s.recordCheck()
		if asks := len(s.queue) == 1 && s.queue[0].event == "relaunch-left"; asks != c.asks || len(s.queue) > 1 {
			t.Errorf("%s: asked %v, want %v", name, s.queue, c.asks)
		}
		if s.appTurned == c.settled {
			t.Errorf("%s: reads the record again: %v", name, s.appTurned)
		}
	}
}
