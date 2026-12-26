package autopsy_test

import (
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"

	domain "frostline/domain/autopsy"
	"frostline/ports"
)

// A session whose app was started again after it crashed: the verdict is about the last death, also one that wrote nothing, and the
// one before it is named as earlier. Before this the first crash of the session was told, with its place, whatever came after it.

// The lines of two starts of one app: the first traps with its place in the log, the second runs out of stack, which no handler
// lives to write about, so its receipt is all there is.
func firstTraps() []string {
	return []string{
		"linux-display launched actual-child pid=501 mono_us=1000000000",
		"darling: native-fault tid=501 signal=5 code=1 pc=0x100001024 lr=0x100000FE0 mono_us=1010000000",
		"darling: native-fault-addr tid=501 pid=501 signal=5 code=1 addr=0x100001024 exe=mldr mono_us=1010000100",
		"linux-display real-child pid=501 waited=501 status=85 mono_us=1010100000",
	}
}

func secondRunsOutOfStack() []string {
	return []string{
		"linux-display launched actual-child pid=502 mono_us=1020000000",
		"linux-display real-child pid=502 waited=502 status=8b mono_us=1030000000",
	}
}

// lastSession is the stored record of a session that ended: how the supervisor saw the app go, and which start followed which.
func lastSession(exit string, relaunches ...[2]int) string {
	rows := make([]string, len(relaunches))
	for i, r := range relaunches {
		rows[i] = fmt.Sprintf(`{"from_pid":%d,"pid":%d}`, r[0], r[1])
	}
	if exit != "" {
		exit = `,"app_exit":{` + exit + `}`
	}
	return `{"id":"agent-last","run":"RUN","state":"ended","reason":"down"` + exit + `,"relaunches":[` + strings.Join(rows, ",") + `]}`
}

func readLast(t *testing.T, lines []string, session string) *domain.Obj {
	t.Helper()
	state := t.TempDir()
	run := filepath.Join(state, "runs", "agent-last")
	if err := os.MkdirAll(run, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(run, "stderr.log"), []byte(strings.Join(lines, "\n")+"\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	return analyze(t, &ports.AutopsyRequest{RunDir: run, State: state, Runs: filepath.Join(state, "runs"), Saved: []byte(strings.Replace(session, "RUN", run, 1))})
}

// field is one field of an answer as JSON, null when it is not there.
func field(o *domain.Obj, key string) string {
	text := string(domain.Marshal(domain.NewObj("x", o.Get(key))))
	return strings.TrimSuffix(strings.TrimPrefix(text, `{"x":`), "}")
}

func TestTheVerdictIsAboutTheLastDeathOfTheSession(t *testing.T) {
	const seen = `"verified":true,"observed_at":"2026-12-25T07:05:48Z"`
	earlierTrap := `[{"pid":501,"signal":"SIGTRAP","exit_code":null,"at":"2026-12-25T07:05:28Z","file":"stderr.log","line":2}]`
	for _, tc := range []struct {
		name, session       string
		lines               []string
		kind, signal, at    string
		earlier             string // as JSON; empty for none
		says                []string
		saysNot             []string
		pid                 int64
		frames              bool
		tookPlaceInTheFirst bool
	}{
		{
			name: "both wrote their place", lines: append(firstTraps(),
				"linux-display launched actual-child pid=502 mono_us=1020000000",
				"darling: native-fault tid=502 signal=11 code=1 pc=0x200002048 lr=0x200002000 mono_us=1029900000",
				"darling: native-fault-addr tid=502 pid=502 signal=11 code=1 addr=0x10 exe=mldr mono_us=1029900100",
				"linux-display real-child pid=502 waited=502 status=8b mono_us=1030000000"),
			session: lastSession(`"pid":502,"exit_signal":"SIGSEGV",`+seen, [2]int{501, 502}),
			pid:     502, kind: "crash", signal: "SIGSEGV", at: "2026-12-25T07:05:48Z", earlier: earlierTrap, frames: true,
			says: []string{"0x200002048", "That was at 07:05:48 UTC.", "an earlier end in this session: pid 501 with SIGTRAP at 07:05:28 UTC (stderr.log:2)"},
		},
		{
			name: "the last one wrote nothing", lines: append(firstTraps(), secondRunsOutOfStack()...),
			session: lastSession(`"pid":502,"exit_signal":"SIGSEGV",`+seen, [2]int{501, 502}),
			pid:     502, kind: "crash", signal: "SIGSEGV", at: "2026-12-25T07:05:48Z", earlier: earlierTrap,
			says: []string{"SIGSEGV", "That was at 07:05:48 UTC.", "The logs hold no line that says where in the app.", "pid 501 with SIGTRAP"},
		},
		{
			name: "no record of the exit: the logs alone say which was last", lines: append(firstTraps(), secondRunsOutOfStack()...),
			session: lastSession("", [2]int{501, 502}),
			pid:     502, kind: "crash", signal: "SIGSEGV",
			earlier: `[{"pid":501,"signal":"SIGTRAP","exit_code":null,"at":null,"file":"stderr.log","line":2}]`,
			says:    []string{"no line that says where in the app", "pid 501 with SIGTRAP (stderr.log:2)"}, saysNot: []string{" UTC"},
		},
		{
			name: "the record names a start that no log holds", lines: firstTraps(),
			session: lastSession(`"pid":502,"exit_signal":"SIGSEGV",`+seen, [2]int{501, 502}),
			pid:     502, kind: "crash", signal: "SIGSEGV", at: "2026-12-25T07:05:48Z",
			earlier: `[{"pid":501,"signal":"SIGTRAP","exit_code":null,"at":null,"file":"stderr.log","line":2}]`,
			says:    []string{"The logs that were read hold nothing of this start of the app, so where it ended is not known.", "pid 501 with SIGTRAP"},
		},
		{
			name: "nothing says how the last one ended", lines: append(firstTraps(), secondRunsOutOfStack()[:1]...),
			session: lastSession(`"pid":502,`+seen, [2]int{501, 502}),
			pid:     502, kind: "unknown", at: "2026-12-25T07:05:48Z",
			earlier: `[{"pid":501,"signal":"SIGTRAP","exit_code":null,"at":null,"file":"stderr.log","line":2}]`,
			says:    []string{"The app (pid 502) ended, and nothing that was read says how", "pid 501 with SIGTRAP"}, saysNot: []string{"crashed", "app exited"},
		},
		{
			name:    "the line that would say it is too long to keep",
			lines:   append(firstTraps(), secondRunsOutOfStack()[0], "Fatal error: "+strings.Repeat("x", 9<<10)),
			session: lastSession(`"pid":502,`+seen, [2]int{501, 502}),
			pid:     502, kind: "unknown", at: "2026-12-25T07:05:48Z",
			earlier: `[{"pid":501,"signal":"SIGTRAP","exit_code":null,"at":null,"file":"stderr.log","line":2}]`,
			says:    []string{"The app (pid 502) ended, and nothing that was read says how", `The scan was cut: "stderr.log" line 6`, "pid 501 with SIGTRAP"},
		},
		{
			name: "the app was started again after its last crash and still ran", lines: append(append(firstTraps(), secondRunsOutOfStack()...),
				"linux-display launched actual-child pid=503 mono_us=1040000000"),
			session: lastSession(`"pid":502,"exit_signal":"SIGSEGV",`+seen, [2]int{501, 502}, [2]int{502, 503}),
			pid:     502, kind: "crash", signal: "SIGSEGV", at: "2026-12-25T07:05:48Z", earlier: earlierTrap,
			says: []string{"The app was started again after that (pid 503).", "pid 501 with SIGTRAP"},
		},
		{
			name: "the app was started again after its last crash and left by itself", lines: append(append(firstTraps(), secondRunsOutOfStack()...),
				"linux-display launched actual-child pid=503 mono_us=1040000000",
				"linux-display real-child pid=503 waited=503 status=0 mono_us=1050000000"),
			session: lastSession(`"pid":503,"exit_status":0,`+seen, [2]int{501, 502}, [2]int{502, 503}),
			pid:     502, kind: "crash", signal: "SIGSEGV", at: "2026-12-25T07:05:28Z",
			earlier: `[{"pid":501,"signal":"SIGTRAP","exit_code":null,"at":"2026-12-25T07:05:08Z","file":"stderr.log","line":2}]`,
			says:    []string{"The app was started again after that (pid 503), and that one ended with exit status 0.", "pid 501 with SIGTRAP"},
		},
		{
			name: "a kill before a relaunch is not told as the crash", lines: append(firstTraps(),
				"linux-display launched actual-child pid=502 mono_us=1020000000",
				"linux-display real-child pid=502 waited=502 status=9 mono_us=1030000000",
				"linux-display launched actual-child pid=503 mono_us=1030100000"),
			session: lastSession(`"pid":501,"exit_signal":"SIGTRAP",`+seen, [2]int{501, 502}, [2]int{502, 503}),
			pid:     501, kind: "crash", signal: "SIGTRAP", at: "2026-12-25T07:05:48Z", frames: true, tookPlaceInTheFirst: true,
			says: []string{"The app was started again after that (pid 503)."}, saysNot: []string{"SIGKILL", "earlier end"},
		},
		{
			name: "a record that nobody verified places nothing", lines: append(firstTraps(), secondRunsOutOfStack()...),
			session: lastSession(`"pid":777,"exit_signal":"SIGABRT","verified":false,"observed_at":"2026-12-25T07:05:48Z"`, [2]int{501, 502}),
			pid:     502, kind: "crash", signal: "SIGSEGV",
			earlier: `[{"pid":501,"signal":"SIGTRAP","exit_code":null,"at":null,"file":"stderr.log","line":2}]`,
			says:    []string{"pid 501 with SIGTRAP"}, saysNot: []string{"SIGABRT", "777"},
		},
	} {
		t.Run(tc.name, func(t *testing.T) {
			res := readLast(t, tc.lines, tc.session)
			v := res.Obj("verdict")
			shown := domain.Marshal(v)
			signal := ""
			if o, ok := v.Get("signal").(*domain.Obj); ok {
				signal = o.Str("name")
			}
			if pid, _ := v.Obj("faulting_process").Get("pid").(int64); pid != tc.pid || v.Str("kind") != tc.kind || signal != tc.signal {
				t.Errorf("the verdict is not %s %q of pid %d: %s", tc.kind, tc.signal, tc.pid, shown)
			}
			if at, _ := v.Get("at").(string); at != tc.at {
				t.Errorf("it is said to have been at %q, want %q", at, tc.at)
			}
			want := "null"
			if tc.earlier != "" {
				want = tc.earlier
			}
			if got := field(v, "earlier"); got != want {
				t.Errorf("earlier deaths %s\nwant %s", got, want)
			}
			if got := len(v.List("stack_frames")) != 0; got != tc.frames {
				t.Errorf("it has a place: %t, want %t: %s", got, tc.frames, shown)
			}
			if !tc.tookPlaceInTheFirst && strings.Contains(field(v, "stack_frames")+field(v, "evidence"), "100001024") {
				t.Errorf("the place of the crash before it is shown as this one's: %s", shown)
			}
			for _, want := range tc.says {
				if !strings.Contains(v.Str("summary"), want) {
					t.Errorf("the summary does not say %q: %s", want, v.Str("summary"))
				}
			}
			for _, bad := range tc.saysNot {
				if strings.Contains(v.Str("summary"), bad) {
					t.Errorf("the summary says %q: %s", bad, v.Str("summary"))
				}
			}
		})
	}
}

// A session of many crashes names the last eight before the one it tells, and says how many there were.
func TestOnlyTheLastEightDeathsBeforeItAreListed(t *testing.T) {
	var lines []string
	for pid := 501; pid <= 511; pid++ {
		lines = append(lines, fmt.Sprintf("linux-display launched actual-child pid=%d mono_us=%d000000", pid, pid),
			fmt.Sprintf("linux-display real-child pid=%d waited=%d status=8b mono_us=%d500000", pid, pid, pid))
	}
	v := readLast(t, lines, lastSession(`"pid":511,"exit_signal":"SIGSEGV","verified":true,"observed_at":"2026-12-25T07:05:48Z"`)).Obj("verdict")
	earlier := v.List("earlier")
	if len(earlier) != 8 || !strings.Contains(v.Str("summary"), "pid 510 with SIGSEGV") || !strings.Contains(v.Str("summary"), ", and 9 before it.") {
		t.Fatalf("%d earlier deaths: %s", len(earlier), domain.Marshal(v))
	}
	if first, _ := earlier[0].(*domain.Obj); first.Get("pid") != int64(503) {
		t.Fatalf("the oldest listed is %v, want pid 503", first.Get("pid"))
	}
}

// The device's clock can run slower than the machine's: then the stamps of the logs say no time of day of the deaths before the last.
func TestADeviceWithASlowerClockHasNoTimeOfItsEarlierDeaths(t *testing.T) {
	session := lastSession(`"pid":502,"exit_signal":"SIGSEGV","verified":true,"observed_at":"2026-12-25T07:05:48Z"`, [2]int{501, 502})
	for scale, want := range map[string]string{`{"n":1}`: `"2026-12-25T07:05:28Z"`, `{"n":4}`: "null"} {
		v := readLast(t, append(firstTraps(), secondRunsOutOfStack()...), strings.Replace(session, `{"id"`, `{"time_scale":`+scale+`,"id"`, 1)).Obj("verdict")
		first, _ := v.List("earlier")[0].(*domain.Obj)
		if got := field(first, "at"); v.Str("at") != "2026-12-25T07:05:48Z" || got != want {
			t.Errorf("a clock of %s: the first was at %s, want %s: %s", scale, got, want, v.Str("summary"))
		}
	}
}

// The record can name a start that no log holds, and the start after it ended too: the last is the one that came last.
func TestARecordWithoutALogStandsWhereItsStartWas(t *testing.T) {
	v := readLast(t, append(firstTraps(), "linux-display launched actual-child pid=503 mono_us=1040000000", "linux-display real-child pid=503 waited=503 status=86 mono_us=1050000000"),
		lastSession(`"pid":502,"exit_signal":"SIGSEGV","verified":true,"observed_at":"2026-12-25T07:05:48Z"`, [2]int{501, 502}, [2]int{502, 503})).Obj("verdict")
	var earlier []any
	for _, item := range v.List("earlier") {
		d, _ := item.(*domain.Obj)
		earlier = append(earlier, d.Get("pid"))
	}
	if v.Obj("faulting_process").Get("pid") != int64(503) || !slices.Equal(earlier, []any{int64(501), int64(502)}) {
		t.Fatalf("the last is pid 503 after 501 and 502: %v, %s", earlier, domain.Marshal(v))
	}
}

// A session with one start of its app reads as it did: no time, no earlier end, no sentence more.
func TestASessionWithOneStartHasNoEarlierDeath(t *testing.T) {
	res := readLast(t, firstTraps(), lastSession(`"pid":501,"exit_signal":"SIGTRAP","verified":true,"observed_at":"2026-12-25T07:05:48Z"`))
	v := res.Obj("verdict")
	if v.Has("at") || v.Has("earlier") || v.Str("summary") != "app crashed with SIGTRAP at 0x100001024." {
		t.Fatalf("the verdict of one start changed: %s", domain.Marshal(v))
	}
}

// testdata/fourteen-starts is the process lines of a real session (12-25) that started its app 14 times: six starts trapped, and the
// supervisor's record is of the last. The first of the six was told.
func TestARealSessionOfFourteenStartsTellsItsSixthCrash(t *testing.T) {
	log, err := os.ReadFile("testdata/fourteen-starts/lifecycle.txt")
	if err != nil {
		t.Fatal(err)
	}
	res := readLast(t, strings.Split(strings.TrimSpace(string(log)), "\n"),
		lastSession(`"pid":1309599,"exit_signal":"SIGTRAP","verified":true,"observed_at":"2026-12-25T07:05:48Z"`))
	v := res.Obj("verdict")
	if pid, _ := v.Obj("faulting_process").Get("pid").(int64); pid != 1309599 || v.Str("at") != "2026-12-25T07:05:48Z" {
		t.Fatalf("the verdict is not the last crash, pid 1309599 at 07:05:48: %s", domain.Marshal(v))
	}
	var earlier []string
	for _, item := range v.List("earlier") {
		d, _ := item.(*domain.Obj)
		earlier = append(earlier, fmt.Sprintf("%v %s %s", d.Get("pid"), d.Str("signal"), d.Str("at")))
	}
	want := []string{"764629 SIGTRAP 2026-12-25T06:57:24Z", "870177 SIGTRAP 2026-12-25T06:59:11Z", "970259 SIGTRAP 2026-12-25T07:00:59Z",
		"1076199 SIGTRAP 2026-12-25T07:02:49Z", "1218251 SIGTRAP 2026-12-25T07:04:43Z"}
	if !slices.Equal(earlier, want) {
		t.Fatalf("the crashes before it read %q, want %q", earlier, want)
	}
}
