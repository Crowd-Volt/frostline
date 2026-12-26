package typecheck

import (
	"bufio"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"slices"
	"strconv"
	"strings"
	"sync/atomic"
	"syscall"
	"testing"
	"time"

	"golang.org/x/sys/unix"

	"frostline/codemode"
)

// warmOnly is a warm checker that counts the checks it sent cold.
type warmOnly struct {
	*Warm
	cold *atomic.Int32
}

func (w warmOnly) Run(ctx context.Context, folder string, args []string) ([]byte, int, error) {
	w.cold.Add(1)
	return unhurried{w.Cold}.Run(ctx, folder, args) // as compiler's checks: what it says, not how fast a loaded box says it
}

// warmChecker is the pinned compiler as a warm checker, started before the test (its first check reads the whole surface; on
// a loaded check pool that can take longer than Check's Wall), and closed after it.
func warmChecker(t *testing.T, surface *Surface) warmOnly {
	t.Helper()
	w := warmOnly{&Warm{Cold: compiler(t).Pinned}, &atomic.Int32{}}
	t.Cleanup(func() {
		if err := w.Close(); err != nil {
			t.Error(err)
		}
	})
	bounded, cancel := context.WithTimeout(t.Context(), time.Minute)
	defer cancel()
	if _, err := w.diagnose(bounded, map[string]string{"fl.check.d.ts": surface.Declarations, "session.d.ts": "", "script.js": ""}); err != nil {
		t.Fatal(err)
	}
	return w
}

// A warm checker says what a cold check says, script after script: in both languages, with the device names changing, the
// same script again, and the scripts the other tests refuse, warn of and pass.
func TestAWarmCheckSaysWhatAColdOneSays(t *testing.T) {
	cold, surface := compiler(t), kitSurface(t)
	warm := warmChecker(t, surface)
	type script struct{ lang, text string }
	scripts := []script{{"js", everyForm}, {"ts", everyForm}, {"js", "d.look()"}, {"js", "d.look()"}, {"ts", "d.look()"}}
	for _, tc := range append(append([]expected{}, wrongCalls...), otherFindings...) {
		scripts = append(scripts, script{cmpOr(tc.lang, "js"), tc.script})
	}
	loaded, err := codemode.Load(nil)
	if err != nil {
		t.Fatal(err)
	}
	for _, entry := range loaded.Entries()[:min(40, len(loaded.Entries()))] {
		for line := range strings.SplitSeq(entry.Description, "\n") {
			if example, ok := strings.CutPrefix(line, "Example: "); ok {
				scripts = append(scripts, script{"ts", example + ";"})
			}
		}
	}
	deviceLists := [][]string{{"buyer"}, nil, {"buyer", "seller"}, {}}
	refused := 0
	for i, s := range scripts {
		request := &Request{Script: s.text, Lang: s.lang, Device: "a-1"}
		if devices := deviceLists[i%len(deviceLists)]; devices != nil {
			request.Devices = &devices
		}
		want := Check(t.Context(), request, surface, cold)
		got := Check(t.Context(), request, surface, warm)
		if want.Verdict == Unavailable || !reflect.DeepEqual(got, want) {
			t.Errorf("%s %q:\nwarm %+v\ncold %+v", s.lang, s.text, got, want)
		}
		if want.Verdict == Refused {
			refused++
		}
	}
	if n := warm.cold.Load(); n != 0 {
		t.Errorf("%d of %d checks went cold", n, len(scripts))
	}
	if refused < len(wrongCalls)-3 { // the three unknown-device scripts pass in a run that holds no names
		t.Errorf("only %d refusals among %d scripts", refused, len(scripts))
	}
}

// The warm checker is the cold one's jail: it quotes no file it was not given, and the kernel holds it to its own CPU budget.
func TestTheWarmCheckerIsJailed(t *testing.T) {
	surface := kitSurface(t)
	warm := warmChecker(t, surface)
	secret := t.TempDir()
	if err := os.WriteFile(filepath.Join(secret, "marker-two.d.ts"), []byte("export declare const markerThree: number;"), 0o600); err != nil {
		t.Fatal(err)
	}
	script := "/// <reference path=\"" + filepath.Join(secret, "marker-two.d.ts") + "\" />\nconst a = await import(\"" + secret + "\"); a.x;"
	report := checkScript(t, surface, warm, "js", script)
	if report.Verdict == Unavailable || warm.cold.Load() != 0 {
		t.Fatalf("%s %s, %d cold", report.Verdict, report.Reason, warm.cold.Load())
	}
	for _, found := range append(report.Diagnostics, report.Warnings...) {
		if strings.Contains(found.Message, "markerThree") {
			t.Errorf("the warm checker quoted a file it was not given: %s", found.Message)
		}
	}
	limits, err := os.ReadFile("/proc/" + strconv.Itoa(warm.server.command.Process.Pid) + "/limits")
	if err != nil {
		t.Fatal(err)
	}
	if !cpuLimit(string(limits), serverCPUSeconds) {
		t.Errorf("the warm checker's CPU limit:\n%s", limits)
	}
	if status, err := os.ReadFile("/proc/" + strconv.Itoa(warm.server.command.Process.Pid) + "/status"); err != nil || !strings.Contains(string(status), "NoNewPrivs:\t1") {
		t.Errorf("the warm checker is not no_new_privs: %v\n%s", err, status)
	}
}

// cpuLimit says whether a /proc limits file holds CPU time to seconds, soft and hard.
func cpuLimit(limits string, seconds int) bool {
	for line := range strings.SplitSeq(limits, "\n") {
		if strings.HasPrefix(line, "Max cpu time") {
			fields := strings.Fields(line)
			return len(fields) >= 5 && fields[3] == strconv.Itoa(seconds) && fields[4] == strconv.Itoa(seconds)
		}
	}
	return false
}

// A checker that died is not asked again: that check goes cold, and the next starts another warm checker.
func TestADeadWarmCheckerGoesCold(t *testing.T) {
	surface := kitSurface(t)
	warm := warmChecker(t, surface)
	first := warm.server
	first.kill()
	<-first.exited
	if report := checkScript(t, surface, warm, "js", `d.tapp("x")`); report.Verdict != Refused || warm.cold.Load() != 1 {
		t.Fatalf("after the checker died: %s %s, %d cold", report.Verdict, report.Reason, warm.cold.Load())
	}
	if _, err := os.Stat(first.folder); !errors.Is(err, os.ErrNotExist) {
		t.Errorf("the dead checker's folder stays: %v", err)
	}
	if report := checkScript(t, surface, warm, "js", `d.tapp("y")`); report.Verdict != Refused || warm.cold.Load() != 1 || warm.server == nil || warm.server == first {
		t.Fatalf("the next check: %s %s, %d cold", report.Verdict, report.Reason, warm.cold.Load())
	}
}

// A check that comes while another runs goes cold rather than wait.
func TestABusyWarmCheckerGoesCold(t *testing.T) {
	surface := kitSurface(t)
	warm := warmChecker(t, surface)
	warm.mu.Lock()
	report := checkScript(t, surface, warm, "js", `d.tapp("x")`)
	warm.mu.Unlock()
	if report.Verdict != Refused || warm.cold.Load() != 1 {
		t.Fatalf("%s %s, %d cold", report.Verdict, report.Reason, warm.cold.Load())
	}
}

// A check past its time ends the warm checker (and is made cold).
func TestAWarmCheckPastItsTimeEndsTheChecker(t *testing.T) {
	surface := kitSurface(t)
	warm := warmChecker(t, surface)
	server := warm.server
	// What it is asked goes nowhere, so it has no answer: one that answered before it was killed made this test red on GitHub (2026-12-23).
	nowhere, err := os.OpenFile(os.DevNull, os.O_WRONLY, 0)
	if err != nil {
		t.Fatal(err)
	}
	asks := server.in
	t.Cleanup(func() { _ = asks.Close() })
	server.in = nowhere
	ended, cancel := context.WithCancel(t.Context())
	cancel()
	if _, err = warm.diagnose(ended, map[string]string{"fl.check.d.ts": surface.Declarations, "session.d.ts": "", "script.js": "x"}); err == nil {
		t.Fatal("a check past its time answered")
	}
	if warm.server != nil {
		t.Fatal("the checker stays")
	}
	select {
	case <-server.exited:
	case <-time.After(5 * time.Second):
		t.Fatal("the checker still runs")
	}
}

// An idle checker ends, and Close ends one: its process and its folder are gone, and later checks run cold.
func TestAWarmCheckerEndsWhenIdleOrClosed(t *testing.T) {
	surface := kitSurface(t)
	warm := warmChecker(t, surface)
	warm.Idle = 50 * time.Millisecond
	checkScript(t, surface, warm, "js", "d.look()") // sets the timer to the new Idle
	server := warm.server
	deadline := time.Now().Add(10 * time.Second)
	for {
		warm.mu.Lock()
		gone := warm.server == nil
		warm.mu.Unlock()
		if gone {
			break
		}
		if time.Now().After(deadline) {
			t.Fatal("an idle checker stays")
		}
		time.Sleep(20 * time.Millisecond)
	}
	if _, err := os.Stat(server.folder); !errors.Is(err, os.ErrNotExist) || unix.Kill(server.command.Process.Pid, 0) == nil {
		t.Fatalf("an idle checker's folder or process stays: %v", err)
	}
	warm.Idle = 0
	checkScript(t, surface, warm, "js", "d.look()")
	server = warm.server
	if server == nil {
		t.Fatal("no checker after the idle one")
	}
	if err := warm.Close(); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(server.folder); !errors.Is(err, os.ErrNotExist) || unix.Kill(server.command.Process.Pid, 0) == nil {
		t.Fatalf("a closed checker's folder or process stays: %v", err)
	}
	if report := checkScript(t, surface, warm, "js", `d.tapp("x")`); report.Verdict != Refused || warm.cold.Load() != 1 {
		t.Fatalf("after Close: %s %s, %d cold", report.Verdict, report.Reason, warm.cold.Load())
	}
}

// The diagnostics of a report are the errors, in the command-line compiler's order and without repeats.
func TestFindingsAreTheErrorsInOrder(t *testing.T) {
	item := func(line, char, code int, message string, severity int) map[string]any {
		return map[string]any{"range": map[string]any{"start": map[string]int{"line": line, "character": char},
			"end": map[string]int{"line": line, "character": char + 1}}, "severity": severity, "code": code, "message": message}
	}
	answer, err := json.Marshal(map[string]any{"kind": "full", "items": []any{
		item(3, 0, 2339, "late", 1), item(1, 4, 2551, "first\n  because\n    deeper", 1), item(1, 4, 2551, "first\n  because\n    deeper", 1),
		item(0, 0, 6133, "unused", 4), item(1, 2, 7006, "a suggestion", 2), item(1, 4, 2345, "same place, lower code", 1),
	}})
	if err != nil {
		t.Fatal(err)
	}
	found, err := findings(answer)
	if err != nil {
		t.Fatal(err)
	}
	want := []finding{{line: 2, column: 5, code: 2345, chain: []string{"same place, lower code"}},
		{line: 2, column: 5, code: 2551, chain: []string{"first", "because", "deeper"}}, {line: 4, column: 1, code: 2339, chain: []string{"late"}}}
	if !reflect.DeepEqual(found, want) {
		t.Errorf("got %+v", found)
	}
	for _, bad := range []string{`{"kind": "unchanged", "items": []}`, `{"kind": "full", "items": [{"severity": 1, "code": "x"}]}`, `[]`} {
		if _, err := findings(json.RawMessage(bad)); err == nil {
			t.Errorf("%s was read", bad)
		}
	}
	if found, err := findings(json.RawMessage(`{"kind": "full", "items": [{"severity": 1, "code": "2339", "message": "m"}]}`)); err != nil || len(found) != 1 || found[0].code != 2339 {
		t.Errorf("a code as a string: %+v %v", found, err)
	}
	// SEC-3449 FU-3: a diagnostic with no severity, or one past the four the protocol names, is an error, never dropped.
	for _, item := range []string{`{"code": 2339, "message": "no severity"}`, `{"severity": 0, "code": 2339, "message": "zero"}`,
		`{"severity": 5, "code": 2339, "message": "unknown"}`} {
		if found, err := findings(json.RawMessage(`{"kind": "full", "items": [` + item + `]}`)); err != nil || len(found) != 1 || found[0].code != 2339 {
			t.Errorf("%s: %+v %v, want one error", item, found, err)
		}
	}
	for severity := 2; severity <= 4; severity++ {
		item := `{"severity": ` + strconv.Itoa(severity) + `, "code": 2339, "message": "m"}`
		if found, err := findings(json.RawMessage(`{"kind": "full", "items": [` + item + `]}`)); err != nil || len(found) != 0 {
			t.Errorf("severity %d: %+v %v, want none", severity, found, err)
		}
	}
}

// A message is read by its length; a header past its bound or a frame past maxFrame is too much.
func TestTheWarmCheckerSaysTooMuch(t *testing.T) {
	read := func(stream string) ([]byte, error) {
		return (&server{out: bufio.NewReader(strings.NewReader(stream))}).read()
	}
	if frame, err := read("Content-Type: x\r\ncontent-length: 2\r\n\r\n{}"); err != nil || string(frame) != "{}" {
		t.Errorf("a frame: %q %v", frame, err)
	}
	big := "Content-Length: " + strconv.Itoa(maxFrame+1) + "\r\n\r\n" + strings.Repeat(" ", maxFrame+1) // whole, and still too much
	for _, stream := range []string{big, strings.Repeat("X: y\r\n", 20) + "Content-Length: 2\r\n\r\n{}", "\r\n{}", "Content-Length: 5\r\n\r\n{}"} {
		if frame, err := read(stream); err == nil {
			t.Errorf("%q read as %q", clip(stream, 40), frame)
		}
	}
}

// Prepare starts the checker holding the surface, so the first check sends only the script.
func TestPrepareGivesTheCheckerTheSurface(t *testing.T) {
	surface := kitSurface(t)
	warm := &Warm{Cold: compiler(t).Pinned}
	t.Cleanup(func() { _ = warm.Close() })
	bounded, cancel := context.WithTimeout(t.Context(), time.Minute)
	defer cancel()
	if err := warm.Prepare(bounded, surface); err != nil {
		t.Fatal(err)
	}
	if warm.server == nil || warm.server.texts["fl.check.d.ts"] != surface.Declarations || warm.server.texts["session.d.ts"] == "" {
		t.Fatal("the prepared checker does not hold the surface")
	}
}

// end kills a checker that does not stop when its input closes, and removes its folder.
func TestEndKillsAStuckChecker(t *testing.T) {
	folder := t.TempDir()
	command := exec.CommandContext(context.WithoutCancel(t.Context()), "/bin/sh", "-c", "trap '' TERM HUP; while :; do sleep 1; done")
	command.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	theirs, in, err := os.Pipe()
	if err != nil {
		t.Fatal(err)
	}
	command.Stdin = theirs
	if err = command.Start(); err != nil {
		t.Fatal(err)
	}
	_ = theirs.Close()
	s := &server{command: command, in: in, exited: make(chan struct{}), folder: folder}
	go func() { _ = command.Wait(); close(s.exited) }()
	began := time.Now()
	if err = s.end(); err != nil || time.Since(began) > time.Second {
		t.Fatalf("end: %v after %s", err, time.Since(began))
	}
	if _, err = os.Stat(folder); !errors.Is(err, os.ErrNotExist) {
		t.Errorf("the folder stays: %v", err)
	}
}

// stalled is a warm checker that never answers: each check waits for its context to end. Its cold checks pass at once.
type stalled struct{ cold *atomic.Int32 }

func (s stalled) diagnose(ctx context.Context, _ map[string]string) ([]finding, error) { //nolint:unparam // a warmCompiler's shape
	<-ctx.Done()
	return nil, ctx.Err()
}

func (s stalled) Run(context.Context, string, []string) ([]byte, int, error) {
	s.cold.Add(1)
	return nil, 0, nil
}

// SEC-3449 FU-1 W1: a warm checker that stalls holds a check no longer than the wall; the check then goes cold. The test's own
// deadline is far past it, as an MCP call's is.
func TestTheWallBoundsAWarmCheck(t *testing.T) {
	ctx, cancel := context.WithTimeout(t.Context(), 10*Wall)
	defer cancel()
	compiler := stalled{&atomic.Int32{}}
	began := time.Now()
	report := Check(ctx, &Request{Script: "d.look()", Lang: "js"}, kitSurface(t), compiler)
	if took := time.Since(began); took > Wall+2*time.Second {
		t.Errorf("a stalled warm checker held the check %s, past the wall of %s", took, Wall)
	}
	if report.Verdict != Passed || compiler.cold.Load() != 1 {
		t.Errorf("%s %s, %d cold checks, want a cold pass", report.Verdict, report.Reason, compiler.cold.Load())
	}
}

// SEC-3449 FU-1 L1: only the server's exact arguments raise the jail's CPU limit; every other compiler, a near miss included,
// is held to a cold check's. The jail runs this test binary as its compiler, which prints the limit it was left (TestMain).
func TestOnlyTheServerGetsTheServersCPULimit(t *testing.T) {
	self, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	for _, c := range []struct {
		args []string
		want int
	}{
		{nil, compilerCPUSeconds},
		{[]string{"--noEmit", "script.js"}, compilerCPUSeconds},
		{ServerArgs, serverCPUSeconds},
		{[]string{"--lsp", "--stdio", "x"}, compilerCPUSeconds},
		{[]string{"--lsp"}, compilerCPUSeconds},
		{[]string{"--stdio", "--lsp"}, compilerCPUSeconds},
		{[]string{"x", "--lsp", "--stdio"}, compilerCPUSeconds},
	} {
		// "/" stands for the compiler's folder: this binary and its libraries run from it
		argv := append([]string{jailArgument, "/", t.TempDir(), self}, c.args...)
		out, runErr := exec.CommandContext(t.Context(), self, argv...).CombinedOutput() //nolint:gosec // this test binary
		if want := strconv.Itoa(c.want) + " " + strconv.Itoa(c.want) + "\n"; runErr != nil || string(out) != want {
			t.Errorf("%q: %q %v, want %q", c.args, out, runErr, want)
		}
	}
}

// SEC-3449 FU-1 L2 and L3: the warm checker runs in a scope of its own with the server's limits, and dies with the process
// that started it.
func TestTheWarmCheckerRunsInItsScope(t *testing.T) {
	w := &Warm{Cold: &Pinned{Folder: "/kit/tsc", Self: "/front", Jail: "_tsc-jail"}}
	command, err := w.serverCommand(t.Context(), os.Stdin, "/run/check")
	if err != nil {
		t.Fatal(err)
	}
	argv := command.Args
	end := slices.Index(argv, "--")
	if end < 0 || !slices.Equal(argv[:3], []string{systemdRun, "--user", "--scope"}) {
		t.Fatalf("not in a scope: %q", argv)
	}
	var properties []string
	for i := 3; i < end; i++ {
		if argv[i] == "-p" && i+1 < end {
			properties = append(properties, argv[i+1])
		}
	}
	for _, want := range []string{"MemoryMax=512M", "MemorySwapMax=0", "TasksMax=64", "CPUQuota=200%", "RuntimeMaxSec=1800", "OOMPolicy=kill"} {
		if !slices.Contains(properties, want) {
			t.Errorf("the scope lacks %s: %q", want, argv)
		}
	}
	if want := []string{"/front", "_tsc-jail", "/kit/tsc", "/run/check", "/proc/self/fd/3", "--lsp", "--stdio"}; !slices.Equal(argv[end+1:], want) {
		t.Errorf("the checker's command: %q, want %q", argv[end+1:], want)
	}
	if attr := command.SysProcAttr; attr == nil || attr.Pdeathsig != syscall.SIGKILL || !attr.Setpgid {
		t.Errorf("the checker does not die with its parent in a group of its own: %+v", attr)
	}
}

// seats is an account's warm seats in a test: n, taken without waiting.
type seats struct{ free atomic.Int32 }

func (s *seats) take() (func(), bool) {
	if s.free.Add(-1) < 0 {
		s.free.Add(1)
		return nil, false
	}
	return func() { s.free.Add(1) }, true
}

// SEC-3449 FU-2: three sessions of one member keep at most two warm checkers; the third checks cold until a seat is free, and
// a checker that ends frees its seat.
func TestThreeSessionsKeepTwoWarmCheckers(t *testing.T) {
	surface, account := kitSurface(t), &seats{}
	account.free.Store(2)
	sessions := make([]warmOnly, 3)
	for i := range sessions {
		sessions[i] = warmOnly{&Warm{Cold: compiler(t).Pinned, Seat: account.take}, &atomic.Int32{}}
		t.Cleanup(func() { _ = sessions[i].Close() })
	}
	start := func(w warmOnly) error {
		bounded, cancel := context.WithTimeout(t.Context(), time.Minute)
		defer cancel()
		_, err := w.diagnose(bounded, map[string]string{"fl.check.d.ts": surface.Declarations, "session.d.ts": "", "script.js": ""})
		return err
	}
	for i, w := range sessions[:2] {
		if err := start(w); err != nil {
			t.Fatalf("session %d: %v", i, err)
		}
	}
	if err := start(sessions[2]); !errors.Is(err, errNoSeat) {
		t.Fatalf("a third warm checker: %v", err)
	}
	report := checkScript(t, surface, sessions[2], "js", "d.look()")
	if report.Verdict != Passed || sessions[2].cold.Load() != 1 || sessions[2].server != nil {
		t.Errorf("the third session: %s %s, %d cold, warm %t", report.Verdict, report.Reason, sessions[2].cold.Load(), sessions[2].server != nil)
	}
	if free := account.free.Load(); free != 0 {
		t.Errorf("%d seats free with two checkers running", free)
	}
	if err := sessions[0].Close(); err != nil {
		t.Fatal(err)
	}
	if err := start(sessions[2]); err != nil {
		t.Fatalf("the third session, once a seat was freed: %v", err)
	}
	for _, w := range sessions {
		_ = w.Close()
	}
	if free := account.free.Load(); free != 2 {
		t.Errorf("%d seats free after every checker ended, want 2", free)
	}
}

// SEC-3449 FU-1 S1: two sessions' warm checkers are their own: closing one leaves the other running and checking warm.
func TestClosingOneWarmCheckerLeavesTheOther(t *testing.T) {
	surface := kitSurface(t)
	one, other := warmChecker(t, surface), warmChecker(t, surface)
	if one.server == nil || other.server == nil || one.server == other.server {
		t.Fatal("two sessions share a checker")
	}
	pid := other.server.command.Process.Pid
	if err := one.Close(); err != nil {
		t.Fatal(err)
	}
	if err := syscall.Kill(pid, 0); err != nil || other.server == nil {
		t.Fatalf("closing one session's checker ended the other's: %v", err)
	}
	if report := checkScript(t, surface, other, "js", "d.look()"); report.Verdict != Passed || other.cold.Load() != 0 {
		t.Errorf("the other session: %s %s, %d cold", report.Verdict, report.Reason, other.cold.Load())
	}
}

// Close ends a checker that is only starting: its first answer may be long in coming (a systemd slow to give it its scope), and a
// session that ends does not wait for it. Nothing of the checker stays, and none starts after. Needs no compiler: the checker is a
// script that never answers.
func TestCloseDoesNotWaitForACheckerThatIsStarting(t *testing.T) {
	root := t.TempDir()
	t.Setenv("XDG_RUNTIME_DIR", t.TempDir())
	folder, pid := filepath.Join(root, "tsc"), filepath.Join(root, "pid")
	sum := sha256.Sum256([]byte("a compiler"))
	for name, content := range map[string]string{filepath.Join(folder, "tsc"): "a compiler", folder + ".sha256": hex.EncodeToString(sum[:]) + "\n",
		filepath.Join(root, "silent"): "#!/bin/sh\necho $$ > " + pid + ".new && mv " + pid + ".new " + pid + "\nsleep 60\n"} {
		if err := errors.Join(os.MkdirAll(filepath.Dir(name), 0o700), os.WriteFile(name, []byte(content), 0o700)); err != nil { //nolint:gosec // a test executable
			t.Fatal(err)
		}
	}
	warm := &Warm{Cold: &Pinned{Folder: folder, Self: filepath.Join(root, "silent"), Jail: jailArgument, Unscoped: true}}
	prepared := make(chan error, 1)
	go func() { prepared <- warm.Prepare(t.Context(), &Surface{}) }()
	var started []byte
	for deadline := time.Now().Add(10 * time.Second); len(started) == 0; time.Sleep(5 * time.Millisecond) {
		select {
		case err := <-prepared:
			t.Fatalf("the checker did not start: %v", err)
		default:
		}
		if started, _ = os.ReadFile(pid); time.Now().After(deadline) { //nolint:gosec // the test's own file
			t.Fatal("the checker did not start")
		}
	}
	closed := make(chan error, 1)
	go func() { closed <- warm.Close() }()
	select {
	case err := <-closed:
		if err != nil {
			t.Fatal(err)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("Close waits for a checker that has not answered yet")
	}
	if err := <-prepared; !errors.Is(err, context.Canceled) {
		t.Errorf("the start says %v, want that it was ended", err)
	}
	process, err := strconv.Atoi(strings.TrimSpace(string(started)))
	if err != nil || unix.Kill(process, 0) == nil {
		t.Errorf("the checker %q still runs (%v)", started, err)
	}
	if left, err := os.ReadDir(os.Getenv("XDG_RUNTIME_DIR")); err != nil || len(left) != 0 {
		t.Errorf("the checker's folder stays: %v %v", left, err)
	}
	if err := warm.Prepare(t.Context(), &Surface{}); !errors.Is(err, errClosed) {
		t.Errorf("a checker started after Close: %v", err)
	}
}
