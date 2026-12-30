package rn

import (
	"context"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"testing"
	"time"

	"frostline/internal/sampler"
)

// withExpoGo is a fake box that has Expo Go already.
func withExpoGo(t *testing.T) *fakeExpo {
	t.Helper()
	x := newFakeExpo(t)
	writeFile(t, filepath.Join(x.dir, "apps.json"), `{"name":"ExpoGo-58"}`)
	return x
}

// beside is another Expo SDK 58 project, and a caller who stands in it.
func (x *fakeExpo) beside(t *testing.T, name string) *Env {
	t.Helper()
	dir := filepath.Join(t.TempDir(), name)
	plantFile(t, filepath.Join(dir, "package.json"), `{"dependencies":{"expo":"~58.1.5"}}`)
	plantFile(t, filepath.Join(dir, "node_modules", "expo", "package.json"), `{"version":"58.1.5"}`)
	env := *x.env
	env.Cwd = dir
	return &env
}

// metroFor asks for the project's Metro as the session of another device does.
func (x *fakeExpo) metroFor(ctx context.Context, env *Env) (func(), error) {
	return (&session{env: env}).projectMetro(ctx, &Options{App: "ExpoGo-58", Project: env.Cwd, Port: x.port})
}

func (x *fakeExpo) serves(t *testing.T) string {
	t.Helper()
	root, _ := metroAt(t.Context(), x.port)
	return root
}

func (x *fakeExpo) nothingAnswers(t *testing.T) {
	t.Helper()
	if _, answers := metroAt(t.Context(), x.port); answers {
		t.Error("a Metro of ours still answers")
	}
}

func killMetro(t *testing.T, port int) {
	t.Helper()
	_, owners := PortListeners(port)
	if len(owners) == 0 {
		t.Skip("only Linux names the process that serves a port")
	}
	for _, owner := range owners {
		_ = syscall.Kill(owner.PID, syscall.SIGKILL)
	}
	untilTrue(t, func() bool { _, answers := metroAt(t.Context(), port); return !answers })
}

func untilTrue(t *testing.T, done func() bool) {
	t.Helper()
	ctx, cancel := context.WithTimeout(t.Context(), 20*time.Second)
	defer cancel()
	if err := sampler.Until(ctx, sampler.ForeignServer, 20*time.Millisecond, func(context.Context) (bool, error) { return done(), nil }); err != nil {
		t.Fatal(err)
	}
}

// The same command in another project is not the session that runs: the device would go on showing the first one.
func TestRnUpInAnotherProjectIsNotTheRunningSession(t *testing.T) {
	x := withExpoGo(t)
	first := x.env
	if result, code := x.up(t); code != 0 {
		t.Fatalf("the first project: %v", result)
	}
	x.env = x.beside(t, "other")
	result, code := x.up(t)
	if code != 1 || result["error"] != "busy" || !strings.Contains(text(result, "message"), "shows "+first.Cwd+", not "+x.env.Cwd) ||
		text(result, "next") != "frostline --device d1 rn status" || !strings.HasPrefix(nextIn(result).Or[0], "frostline --device second rn up --port ") {
		t.Errorf("the second project: %v (%d)", result, code)
	}
	x.env = first
	if result, code = x.up(t); code != 0 || result["already"] != true {
		t.Errorf("the first project again: %v (%d)", result, code)
	}
	x.run(t, "down")
	x.nothingAnswers(t)
}

// One project on two devices uses one Metro, and the last session that leaves ends it.
func TestTwoDevicesShareAProjectsMetro(t *testing.T) {
	x := withExpoGo(t)
	if result, code := x.up(t); code != 0 {
		t.Fatalf("the first device: %v", result)
	}
	leave, err := x.metroFor(t.Context(), x.env)
	if err != nil {
		t.Fatal(err)
	}
	x.run(t, "down")
	if !sameFolder(x.serves(t), x.env.Cwd) {
		t.Error("the first device's rn down ended the Metro of the second")
	}
	if _, err = x.metroFor(t.Context(), x.beside(t, "other")); err == nil || !strings.Contains(err.Error(), "the Metro of another project ("+x.env.Cwd+")") {
		t.Errorf("another project on a port in use: %v", err)
	}
	leave()
	x.nothingAnswers(t)
}

// A session killed with no chance to clean up leaves its Metro. The next rn up knows it as ours: the same project goes on with
// it and ends it later, another project gets the port, and rn down alone ends it too.
func TestAKilledSessionsMetroIsStillOurs(t *testing.T) {
	x := withExpoGo(t)
	killed := func() {
		t.Helper()
		result, code := x.up(t)
		if code != 0 {
			t.Fatalf("answer %v (%d)", result, code)
		}
		pid, _ := result["keeper_pid"].(float64)
		_ = syscall.Kill(int(pid), syscall.SIGKILL)
		untilTrue(t, func() bool { return ended(int(pid)) })
		_ = os.Remove(filepath.Join(x.dir, "app-up")) // its device is down by now
		if !sameFolder(x.serves(t), x.env.Cwd) {
			t.Fatal("this test needs the Metro that a killed session leaves")
		}
	}
	first := x.env
	killed()
	if result, code := x.up(t); code != 0 || text(result, "metro_log") == "" {
		t.Errorf("the same project: %v (%d)", result, code)
	}
	x.run(t, "down")
	x.nothingAnswers(t)

	killed()
	x.env = x.beside(t, "other")
	if result, code := x.up(t); code != 0 || !sameFolder(x.serves(t), x.env.Cwd) {
		t.Errorf("another project: %v (%d), the port serves %s", result, code, x.serves(t))
	}
	x.run(t, "down")
	x.nothingAnswers(t)

	x.env = first
	killed()
	x.run(t, "down")
	x.nothingAnswers(t)
}

// A mark names a Metro's process group only while that Metro is the one that runs: between two it names nobody's.
func TestAMetroThatDoesNotStartLeavesNoNumber(t *testing.T) {
	x := withExpoGo(t)
	base, err := x.env.stateDirectory()
	if err != nil {
		t.Fatal(err)
	}
	seat, err := metroSeatAt(t.Context(), filepath.Dir(base), x.port, 0)
	if err != nil {
		t.Fatal(err)
	}
	defer seat.closeDoor()
	if err = seat.setMark(metroMark{Project: "/gone", Group: 4242}); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", t.TempDir())
	if _, err = (&session{env: x.env}).startMetro(t.Context(), &Options{Project: x.env.Cwd, Port: x.port}, seat); err == nil {
		t.Fatal("it started without a node")
	}
	if mark := seat.mark(); mark.Group != 0 || mark.Project != x.env.Cwd {
		t.Errorf("mark %+v", mark)
	}
}

func readAll(path string) string {
	data, _ := os.ReadFile(path) //nolint:gosec // the test's own file
	return string(data)
}

func ended(pid int) bool {
	return syscall.Kill(pid, 0) != nil || strings.Contains(readAll("/proc/"+strconv.Itoa(pid)+"/stat"), ") Z ")
}

func TestRnUpSaysThatTheSessionsMetroHasEnded(t *testing.T) {
	x := withExpoGo(t)
	if result, code := x.up(t); code != 0 {
		t.Fatalf("answer %v (%d)", result, code)
	}
	killMetro(t, x.port)
	if _, err := x.metroFor(t.Context(), x.beside(t, "other")); err == nil || !strings.Contains(err.Error(), "the Metro of another project ("+x.env.Cwd+")") {
		t.Errorf("another project on the port of a session whose Metro has ended: %v", err)
	}
	result, code := x.up(t)
	if code != 1 || result["error"] != "no-metro" || text(result, "next") != "frostline --device d1 rn status" ||
		!strings.Contains(text(result, "hint"), "when that session is yours, end it with rn down and run this again") {
		t.Errorf("answer %v (%d)", result, code)
	}
	x.run(t, "down")
	if result, code = x.up(t); code != 0 {
		t.Errorf("after the two commands it names: %v (%d)", result, code)
	}
	x.run(t, "down")
}

// Two projects at the same moment on one port: one gets it, and the other is told whose it is.
func TestTwoProjectsAtOnceOnOnePort(t *testing.T) {
	x := withExpoGo(t)
	type answer struct {
		leave func()
		err   error
	}
	both := make(chan answer, 2)
	for _, env := range []*Env{x.env, x.beside(t, "other")} {
		go func() {
			leave, err := x.metroFor(t.Context(), env)
			both <- answer{leave, err}
		}()
	}
	one, two := <-both, <-both
	if (one.err == nil) == (two.err == nil) {
		t.Errorf("both the same: %v, %v", one.err, two.err)
	}
	for _, a := range []answer{one, two} {
		if a.err == nil {
			a.leave()
		} else if !strings.Contains(a.err.Error(), "the Metro of another project (") {
			t.Error(a.err)
		}
	}
	x.nothingAnswers(t)
}

// Another project's Metro takes the port between the look and our start. Our node then ends, as Expo's does.
func TestAMetroThatTakesThePortFirstIsNotOurs(t *testing.T) {
	x := withExpoGo(t)
	x.node(t, "echo 'Port is being used by another process'\nsleep 1\nexit 1\n")
	other := httptest.NewUnstartedServer(fakeProjectMetro(t.TempDir()))
	x.port = portOf(t, other.Listener.Addr())
	other.Start()
	t.Cleanup(other.Close)
	base, err := x.env.stateDirectory()
	if err != nil {
		t.Fatal(err)
	}
	seat, err := metroSeatAt(t.Context(), filepath.Dir(base), x.port, 0)
	if err != nil {
		t.Fatal(err)
	}
	defer seat.closeDoor()
	o := &Options{App: "ExpoGo-58", Project: x.env.Cwd, Port: x.port}
	if _, err = (&session{env: x.env}).startMetro(t.Context(), o, seat); err == nil || !strings.Contains(err.Error(), "the Metro of another project (") {
		t.Errorf("answer %v", err)
	}
}

// Ctrl-C while Metro starts leaves neither it nor a helper of its, though both ignore the first signal.
func TestAnInterruptWhileMetroStartsLeavesNothing(t *testing.T) {
	x := withExpoGo(t)
	pids := filepath.Join(t.TempDir(), "pids")
	x.node(t, "trap '' TERM INT\nsleep 60 &\necho $$ $! done > '"+pids+"'\nwait\nsleep 60\n")
	ctx, cancel := context.WithCancel(t.Context())
	defer cancel()
	go func() {
		_ = sampler.Until(ctx, sampler.ForeignServer, 20*time.Millisecond, func(context.Context) (bool, error) { return strings.Contains(readAll(pids), "done"), nil })
		cancel()
	}()
	if _, err := x.metroFor(ctx, x.env); err == nil || !strings.Contains(err.Error(), "interrupted while Metro started") {
		t.Errorf("answer %v", err)
	}
	for _, word := range strings.Fields(readAll(pids)) {
		if pid, err := strconv.Atoi(word); err == nil {
			untilTrue(t, func() bool { return ended(pid) })
		}
	}
}

// Every program of the project's may start a helper that ignores the first signal, lets go of Metro's lock and holds its output. The
// helpers of the check end with it, before rn up answers and without holding it up; Metro's ends with rn down.
func TestNothingThatTheProjectStartsStays(t *testing.T) {
	x := withExpoGo(t)
	pids := filepath.Join(t.TempDir(), "pids")
	x.node(t, "(trap '' TERM; exec 3>&-; while :; do sleep 1; done) &\necho $! $(basename \"$1\") >> '"+pids+"'\n"+
		"RN_FAKE_FRONT=1 exec '"+os.Args[0]+"' fake-node \"$@\"\n")
	t.Setenv("RN_FAKE_NATIVE", `,"react-native-mmkv":{"platforms":{"ios":{"podspecPath":"/p/NitroMmkv.podspec"}}}`)
	started := time.Now()
	if result, _ := x.up(t); !strings.Contains(text(result, "message"), "native code of react-native-mmkv, and") || time.Since(started) > 4*time.Second {
		t.Errorf("the check with helpers: %v after %s", result, time.Since(started))
	}
	helpers := func(of string) (all []int) {
		for line := range strings.Lines(readAll(pids)) {
			if words := strings.Fields(line); len(words) == 2 && words[1] == of {
				pid, _ := strconv.Atoi(words[0])
				all = append(all, pid)
			}
		}
		return all
	}
	checks := helpers("autolinking")
	if len(checks) != 2 {
		t.Errorf("%d helpers of the check, want 2", len(checks))
	}
	for _, pid := range checks {
		untilTrue(t, func() bool { return ended(pid) })
	}
	if result, code := x.up(t, "ExpoGo-58"); code != 0 {
		t.Fatalf("answer %v (%d)", result, code)
	}
	metros := helpers("cli")
	if len(metros) != 1 || ended(metros[0]) {
		t.Fatalf("no helper of Metro's: %v", metros)
	}
	x.run(t, "down")
	untilTrue(t, func() bool { return ended(metros[0]) })
}

// nothingRunsFrom fails a test that leaves a program of its folder running.
func nothingRunsFrom(t *testing.T, dir string) {
	t.Helper()
	commands, _ := filepath.Glob("/proc/[0-9]*/cmdline")
	for _, command := range commands {
		if words := strings.ReplaceAll(readAll(command), "\x00", " "); strings.Contains(words, dir+"/") && !ended(pidOf(command)) {
			t.Errorf("still running at the test's end: %s", words)
			_ = syscall.Kill(pidOf(command), syscall.SIGKILL)
		}
	}
}

func pidOf(command string) int {
	pid, _ := strconv.Atoi(filepath.Base(filepath.Dir(command)))
	return pid
}

// Since SDK 54 Expo names the project's folder as a URL holds it; before, as it is, one byte for a letter such as é.
func TestAProjectInAFolderWithASpaceOrAnAccent(t *testing.T) {
	x := withExpoGo(t)
	for _, name := range []string{"My App", "café", "100% mine", "a%20b", "日本"} {
		env := x.beside(t, name)
		latin := make([]byte, 0, len(env.Cwd))
		for _, letter := range env.Cwd {
			latin = append(latin, byte(letter)) //nolint:gosec // a letter past one byte is no case of the older Expo
		}
		headers := []string{(&url.URL{Path: env.Cwd}).EscapedPath()}
		if name == "a%20b" || name == "100% mine" {
			headers = append(headers, env.Cwd) // as it is: what looks like a URL's %20 is the name
		}
		if name != "日本" {
			headers = append(headers, string(latin))
		}
		for _, header := range headers {
			own := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
				w.Header().Set("X-React-Native-Project-Root", header)
				_, _ = w.Write([]byte("packager-status:running"))
			}))
			x.port = portOf(t, own.Listener.Addr())
			if leave, err := x.metroFor(t.Context(), env); err != nil {
				t.Errorf("%s: %v", name, err)
			} else {
				leave()
			}
			own.Close()
		}
	}
	x.env, x.port = x.beside(t, "My App"), freePort(t)
	if result, code := x.up(t); code != 0 {
		t.Errorf("a Metro we start there: %v (%d)", result, code)
	}
	x.run(t, "down")
	x.nothingAnswers(t)
}

// An agent's rn tool passes --running-metro: it opens what runs and starts no program of the project's, not even the check.
func TestRunningMetroStartsNoProgramOfTheProject(t *testing.T) {
	x := newFakeExpo(t)
	ran := filepath.Join(t.TempDir(), "ran")
	x.node(t, "echo \"$@\" >> '"+ran+"'\nexit 1\n")
	refused := func(what string, args ...string) {
		t.Helper()
		result, code := x.up(t, append(args, RunningMetroFlag)...)
		if code != 1 || result["error"] != "unsupported" || !strings.HasPrefix(text(result, "next"), "frostline --device d1 rn up") ||
			!strings.Contains(text(result, "hint"), "in a shell in the project") || x.fetched != 0 {
			t.Errorf("%s: %v (%d), %d downloads", what, result, code, x.fetched)
		}
	}
	refused("no Metro, no Expo Go")
	refused("no Metro, no Expo Go, named", "ExpoGo-58")
	own := httptest.NewServer(fakeProjectMetro(x.env.Cwd))
	t.Cleanup(own.Close)
	free := freePort(t) // after the server has its own
	x.port = portOf(t, own.Listener.Addr())
	refused("no Expo Go")
	if result, _ := x.up(t, RunningMetroFlag); !strings.HasPrefix(text(result, "message"), "ExpoGo-58 is not an added app here, and this tool starts none") {
		t.Errorf("what is not ready: %v", result)
	}
	writeFile(t, filepath.Join(x.dir, "apps.json"), `{"name":"ExpoGo-58"}`)
	if result, code := x.up(t, RunningMetroFlag); code != 0 {
		t.Errorf("both are there: %v (%d)", result, code)
	}
	x.run(t, "down")
	x.port = free
	refused("Expo Go and no Metro")
	o := &Options{App: "ExpoGo-58", Project: x.env.Cwd, Port: free, RunningMetro: true} // Metro ended after rn up looked
	if _, err := (&session{env: x.env}).projectMetro(t.Context(), o); err == nil || !strings.Contains(err.Error(), "starts none of the project's programs") {
		t.Errorf("the session itself: %v", err)
	}
	// the same through the whole command: this Metro answers rn up's look, and has ended when the session of its own process looks
	short := httptest.NewUnstartedServer(nil)
	metro := fakeProjectMetro(x.env.Cwd)
	short.Config.Handler = http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_ = short.Listener.Close()
		metro.ServeHTTP(w, r)
	})
	short.Start()
	t.Cleanup(short.Close)
	x.port = portOf(t, short.Listener.Addr())
	refused("Metro ends before the session starts")
	if out := readAll(ran); out != "" {
		t.Errorf("node ran: %s", out)
	}
}

// node replaces the fake project's node by a script.
func (x *fakeExpo) node(t *testing.T, script string) {
	t.Helper()
	bin := t.TempDir()
	writeFile(t, filepath.Join(bin, "node"), "#!/bin/sh\n"+script)
	if err := os.Chmod(filepath.Join(bin, "node"), 0o700); err != nil { //nolint:gosec // a program
		t.Fatal(err)
	}
	t.Setenv("PATH", bin+":"+os.Getenv("PATH"))
	x.env.CLI.Env = append(x.env.CLI.Env, "PATH="+os.Getenv("PATH"))
	t.Cleanup(func() { nothingRunsFrom(t, bin) })
}

// A look at a lock is over when it returns, also while this process starts other programs: each has a copy of every open file until
// its exec, and `rn up` starts several beside its Metro. A lock left with one of them read as a Metro that does not end.
func TestALookAtALockLeavesNothingHeld(t *testing.T) {
	seat := &metroSeat{dir: t.TempDir()}
	done := make(chan struct{})
	var starts sync.WaitGroup
	for range 4 {
		starts.Go(func() {
			for {
				select {
				case <-done:
					return
				default:
					_ = exec.CommandContext(t.Context(), "/bin/true").Run()
				}
			}
		})
	}
	defer starts.Wait()
	defer close(done)
	for n := range 3000 {
		if !seat.free("alive") {
			t.Fatalf("look %d: the look before it still holds the lock", n)
		}
	}
}
