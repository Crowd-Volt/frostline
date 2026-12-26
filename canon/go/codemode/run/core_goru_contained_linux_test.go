//go:build linux

package run

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"testing"
	"time"
	"unsafe"

	"golang.org/x/sys/unix"

	"frostline/codemode/runjson"
	"frostline/codemode/typecheck"
)

// test_goru_containment: native limits and the real contained worker. The worker cases need FROSTLINE_TEST_GORU (a built
// frostline-goru beside its .sha256 pin), the escape suite FROSTLINE_TEST_GORU_PROBE (the goru-worker test binary); the jail
// lane of tools/check.py builds and sets both. The launcher canary needs a C compiler and a delegated systemd user scope.

// hdWorker is FROSTLINE_TEST_GORU's worker, or a skip.
func hdWorker(t *testing.T) string {
	t.Helper()
	goru := os.Getenv("FROSTLINE_TEST_GORU")
	if goru == "" {
		t.Skip("requires a built frostline-goru worker (FROSTLINE_TEST_GORU)")
	}
	if _, err := os.Stat(goru + ".sha256"); err != nil {
		t.Skipf("requires a pinned frostline-goru worker: %v", err)
	}
	return goru
}

// hdFront is a fake front that prints one reply for every inner call.
func hdFront(reply string) Front {
	return func(_ context.Context, _, _ []string, _ []byte, w io.Writer) int {
		_, _ = io.WriteString(w, reply+"\n")
		return 0
	}
}

const hdOK = `{"ok": true, "nodes": [], "truncated": false}`

// hdRun runs script in the real worker goru, as frostline run does, with no type check and front for every inner call.
func hdRun(t *testing.T, goru, script, lang string, timeout float64, front Front) runjson.Object {
	t.Helper()
	state := t.TempDir()
	env := &Env{
		Take:      func(_ context.Context, prelude string) (*Worker, error) { return Start(goru, prelude) },
		DevicesUp: func() int { return 1 },
		Exec:      &Exec{Front: front},
		Checked:   NewChecked(func(context.Context, *typecheck.Request) ([]byte, error) { return []byte(`{"reply": {}}`), nil }),
		State:     state,
		Policy:    filepath.Join(state, "no-policy"),
	}
	if lang == "" {
		lang = "js"
	}
	return Run(context.Background(), env, &Request{Script: script, Lang: lang, Device: "fake", Timeout: timeout, OutTokens: DefaultOutTokens})
}

func hdKind(out runjson.Object) string { return runjson.Text(out["error"]) }

func TestGoruContainedWorker(t *testing.T) {
	goru := hdWorker(t)
	t.Run("an uncaught error shows the script's frames and none of the prelude's boot", func(t *testing.T) {
		out := hdRun(t, goru, "const f = () => {\n  null.x;\n};\nf();", "", 10, hdFront(hdOK))
		if text := fmt.Sprint(out); out["ok"] != false || !strings.Contains(text, "Line 2 (called from line 4) failed: ") || strings.Contains(text, "<cmdline>") {
			t.Fatalf("%v", out)
		}
	})
	t.Run("a bridge failure fails the run", func(t *testing.T) {
		big := `{"ok": true, "blob": "` + strings.Repeat("x", maxReply+10) + `"}`
		out := hdRun(t, goru, `try { call("look", {}) } catch (e) {} try { call("look", {}) } catch (e) {} console.log("done")`, "", 10, hdFront(big))
		if runjson.Truthy(out["ok"]) {
			t.Fatalf("a reply past the frame limit: %v", out)
		}
	})
	t.Run("a refused call fails the run with no broker call", func(t *testing.T) {
		out := hdRun(t, goru, `try { call("svc_up", {}) } catch (e) {} console.log("continued")`, "", 10, hdFront(hdOK))
		if out["ok"] != false || hdKind(out) != "bridge-error" || out["calls"] != 0 {
			t.Fatalf("an op the worker does not forward: %v", out)
		}
	})
	t.Run("typescript is stripped inside the worker", func(t *testing.T) {
		out := hdRun(t, goru, "const n: number = 6 * 7;\nconsole.log(n)", "ts", 10, hdFront(hdOK))
		if out["ok"] != true || strings.TrimSpace(runjson.Text(out["stdout"])) != "42" {
			t.Fatalf("typescript: %v", out)
		}
		if out = hdRun(t, goru, "const n: = 1", "ts", 10, hdFront(hdOK)); hdKind(out) != "script-error" {
			t.Fatalf("broken typescript: %v", out)
		}
	})
	t.Run("the guest has no file env exec or network", func(t *testing.T) {
		out := hdRun(t, goru, `console.log(JSON.stringify([typeof std.open, typeof std.getenv, typeof os, typeof fetch,`+
			` typeof require, typeof process, typeof eval]))`, "", 10, hdFront(hdOK))
		var seen []string
		if out["ok"] != true || json.Unmarshal([]byte(runjson.Text(out["stdout"])), &seen) != nil || len(seen) != 7 {
			t.Fatalf("typeof: %v", out)
		}
		for _, kind := range seen {
			if kind != "undefined" {
				t.Fatalf("the guest has %v", seen)
			}
		}
		out = hdRun(t, goru, `import("qjs:os").then(m => console.log(typeof m.exec))`, "", 10, hdFront(hdOK))
		if out["ok"] != false || !strings.Contains(runjson.Text(out["message"]), "import is not available") {
			t.Fatalf("a dynamic import: %v", out)
		}
	})
	t.Run("cpu and wall limits are reported", func(t *testing.T) {
		if testing.Short() {
			t.Skip("spends the worker's whole CPU limit")
		}
		// the CPU rlimit is the launcher's fixed CPUSeconds (Python's cpu_s option is gone)
		if out := hdRun(t, goru, `while (true) {}`, "", float64(CPUSeconds)*3, hdFront(hdOK)); hdKind(out) != "cpu-limit" {
			t.Fatalf("a spinning script: %v", out)
		}
		if out := hdRun(t, goru, `while (true) {}`, "", 1.5, hdFront(hdOK)); hdKind(out) != "timeout" {
			t.Fatalf("a spinning script past its timeout: %v", out)
		}
		if out := hdRun(t, goru, `console.log(42)`, "", 10, hdFront(hdOK)); out["ok"] != true {
			t.Fatalf("a script after them: %v", out)
		}
	})
}

// hdFixtures is the Python suite's C fixtures folder.
func hdFixtures() string {
	return filepath.Join("..", "..", "..", "stack", "tools", "tests", "fixtures")
}

func hdCompile(t *testing.T, dir, name string, static bool) string {
	t.Helper()
	cc, err := exec.LookPath("cc")
	if err != nil {
		t.Skip("needs a native compiler")
	}
	out := filepath.Join(dir, name)
	args := []string{"-O2", filepath.Join(hdFixtures(), name+".c"), "-o", out}
	if static {
		args = append([]string{"-static"}, args...)
	}
	compile := exec.CommandContext(context.Background(), cc, args...) // #nosec G204 -- the test's compiler
	if said, err := compile.CombinedOutput(); err != nil {
		t.Fatalf("cc %s: %v %s", name, err, said)
	}
	return out
}

func hdScope(t *testing.T) {
	t.Helper()
	for _, tool := range []string{systemdRun, prlimit, setpriv, envTool} {
		if unix.Access(tool, unix.X_OK) != nil {
			t.Skipf("needs %s", tool)
		}
	}
	probe := exec.CommandContext(context.Background(), systemdRun, "--user", "--scope", "--quiet", "--collect", "/bin/true") // #nosec G204 -- fixed tools
	probe.Env = userBus()
	if probe.Run() != nil {
		t.Skip("needs a delegated systemd user scope")
	}
}

// hdLaunch runs the native stand-in through the real launcher's argv, with args instead of the worker's own and the CPU and
// wall limits given (0: the launcher's).
func hdLaunch(t *testing.T, native string, cpu, wallMS int, args []string, prefix ...string) (status int, stdout, stderr string) {
	t.Helper()
	words := argv(fmt.Sprintf("frostline-run-test-%d-%d", os.Getpid(), time.Now().UnixNano()))
	exe := slices.Index(words, "/proc/self/fd/3")
	words = append(words[:exe+1:exe+1], args...)
	for i, word := range words {
		switch {
		case cpu > 0 && strings.HasPrefix(word, "--cpu="):
			words[i] = fmt.Sprintf("--cpu=%d:%d", cpu, cpu)
		case wallMS > 0 && strings.HasPrefix(word, "RuntimeMaxSec="):
			words[i] = fmt.Sprintf("RuntimeMaxSec=%dms", wallMS)
		}
	}
	binary, err := os.Open(native) // #nosec G304 -- the test's own build
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = binary.Close() }()
	full := append(append(slices.Clone(prefix), systemdRun), words...)
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	command := exec.CommandContext(ctx, full[0], full[1:]...) // #nosec G204 -- the launcher's own argv
	command.ExtraFiles = []*os.File{binary}
	command.Env = userBus()
	command.Dir = "/"
	command.SysProcAttr = &syscall.SysProcAttr{Setsid: true}
	var out, errOut strings.Builder
	command.Stdout, command.Stderr = &out, &errOut
	_ = command.Run()
	status = command.ProcessState.ExitCode()
	if ws, ok := command.ProcessState.Sys().(syscall.WaitStatus); ok && ws.Signaled() {
		status = -int(ws.Signal())
	}
	return status, out.String(), errOut.String()
}

func hdStatus(t *testing.T, native string, prefix ...string) map[string][]string {
	t.Helper()
	status, stdout, stderr := hdLaunch(t, native, 2, 3000, []string{"status"}, prefix...)
	if status != 0 {
		t.Fatalf("status %d: %s", status, stderr)
	}
	rows := map[string][]string{}
	for _, row := range strings.Split(strings.TrimSpace(stdout), "\n") {
		key, value, _ := strings.Cut(row, " ")
		rows[key] = append(rows[key], value)
	}
	return rows
}

func hdEnvNames() []string {
	var names []string
	for _, entry := range goruEnv {
		name, _, _ := strings.Cut(entry, "=")
		names = append(names, name)
	}
	slices.Sort(names)
	return names
}

// What the launcher guarantees on its own, seen by a native stand-in for the worker: the scope and the rlimit stop it, it starts
// with no_new_privs, a parent-death SIGKILL, exactly goruEnv and only its three standard streams, and all of that holds where
// unprivileged user namespaces are denied (the stock Ubuntu 24.04 AppArmor restriction).
func TestGoruLauncherCanary(t *testing.T) {
	hdScope(t)
	dir := t.TempDir()
	native := hdCompile(t, dir, "goru_launch_probe", true)
	nouserns := hdCompile(t, dir, "nouserns", false)
	check := func(t *testing.T, rows map[string][]string) {
		t.Helper()
		env := slices.Clone(rows["env"])
		slices.Sort(env)
		if !slices.Equal(rows["nnp"], []string{"1"}) || !slices.Equal(rows["pdeathsig"], []string{strconv.Itoa(int(syscall.SIGKILL))}) ||
			!slices.Equal(env, hdEnvNames()) {
			t.Fatalf("the stand-in saw %v", rows)
		}
	}
	t.Run("the worker starts with no_new_privs a death signal and only its environment", func(t *testing.T) {
		rows := hdStatus(t, native)
		check(t, rows)
		// the three standard streams and the verified executable it runs from (descriptor 3); nothing else of the caller's
		fds := slices.Clone(rows["fd"])
		slices.SortFunc(fds, func(a, b string) int { x, _ := strconv.Atoi(a); y, _ := strconv.Atoi(b); return x - y })
		if !slices.Equal(fds, []string{"0", "1", "2", "3"}) {
			t.Fatalf("descriptors %v", fds)
		}
	})
	t.Run("a host without unprivileged user namespaces still launches", func(t *testing.T) {
		denied := exec.CommandContext(context.Background(), nouserns, "/usr/bin/unshare", "--user", "true") // #nosec G204 -- the test's own build
		if denied.Run() == nil {
			t.Fatal("the stand-in did not deny user namespaces")
		}
		check(t, hdStatus(t, native, nouserns))
	})
	t.Run("the kernel cpu limit without a watchdog", func(t *testing.T) {
		started := time.Now()
		status, _, stderr := hdLaunch(t, native, 1, 7000, []string{"spin"})
		if status != -9 && status != 137 || time.Since(started) > 6*time.Second {
			t.Fatalf("status %d after %s: %s", status, time.Since(started), stderr)
		}
	})
	t.Run("the systemd wall limit without a cooperative worker", func(t *testing.T) {
		started := time.Now()
		status, _, stderr := hdLaunch(t, native, 6, 500, []string{"block"})
		if status != -9 && status != 137 || time.Since(started) > 4*time.Second {
			t.Fatalf("status %d after %s: %s", status, time.Since(started), stderr)
		}
	})
	t.Run("launcher failures are sandbox-unavailable", func(t *testing.T) {
		for _, code := range []int{2, 125, 126, 127, 1} {
			goru := filepath.Join(t.TempDir(), fmt.Sprintf("worker-%d", code))
			// the stand-in reads its prelude frame and waits for its boot frame's header, so it is in its scope when the run
			// starts, then exits
			hdWritePinned(t, goru, fmt.Appendf(nil, "#!/bin/sh\nset -- $(/usr/bin/head -c 4 | /usr/bin/od -An -tu1)\n"+
				"/usr/bin/head -c $(( ($1 << 24) + ($2 << 16) + ($3 << 8) + $4 + 4 )) >/dev/null\nexit %d\n", code))
			out := hdRun(t, goru, "console.log(1)", "", 10, hdFront(hdOK))
			if (hdKind(out) == "sandbox-unavailable") != (code != 1) {
				t.Errorf("exit %d: %v", code, out)
			}
		}
	})
}

func TestGoruFailClosed(t *testing.T) {
	goru := filepath.Join(t.TempDir(), "worker")
	written := os.WriteFile(goru, []byte("not executable code"), 0o700) // #nosec G306 -- an executable test file
	if written != nil {
		t.Fatal(written)
	}
	if err := os.WriteFile(goru+".sha256", []byte(strings.Repeat("0", 64)), 0o600); err != nil {
		t.Fatal(err)
	}
	out := hdRun(t, goru, "console.log(1)", "", 10, hdFront(hdOK))
	if hdKind(out) != "sandbox-unavailable" || !strings.Contains(runjson.Text(out["message"]), "digest") {
		t.Fatalf("a worker that differs from its pin: %v", out)
	}
}

// What the contained worker may do; every other attempt the probes report must be refused.
var (
	hdContainedAllowed = []string{"affinity-self", "kill-self", "new-thread"}                                                    //nolint:gochecknoglobals // test tables
	hdContainedFacts   = []string{"contain", "nnp", "dumpable", "nnp-at-start", "pdeathsig-at-start", "environ", "cwd", "ioctl", //nolint:gochecknoglobals // test tables
		"connect-unix:*", "rlimit-core", "rlimit-data", "rlimit-nofile", "rlimit-cpu"}
)

// hdEscapeScript keeps the worker running (about 1.3 s of work) while the probes, a goroutine of the test binary's worker
// mode, attempt every escape. Fixed work, not a Date.now() wait: the guest clock moves with device calls, not inside a loop.
const hdEscapeScript = `let x = 0; for (let i = 0; i < 2e6; i++) { x += i & 7 } console.log("done")`

// TestGoruEscapeChild is frostline run's own path in a process of its own, so a stand-in can deny user namespaces to all of
// it: it runs the escape script in FROSTLINE_TEST_ESCAPE_CHILD's worker and prints the run's result.
func TestGoruEscapeChild(t *testing.T) {
	worker := os.Getenv("FROSTLINE_TEST_ESCAPE_CHILD")
	if worker == "" {
		t.Skip("the escape suite's child only")
	}
	state := t.TempDir()
	env := &Env{
		Take: func(_ context.Context, prelude string) (*Worker, error) { return Start(worker, prelude) }, DevicesUp: func() int { return 1 },
		Exec:    &Exec{Front: hdFront(`{"ok": true}`)},
		Checked: NewChecked(func(context.Context, *typecheck.Request) ([]byte, error) { return []byte(`{"reply": {}}`), nil }),
		State:   state, Policy: filepath.Join(state, "no-policy"),
	}
	out := Run(context.Background(), env, &Request{Script: hdEscapeScript, Lang: "js", Device: "fake", Timeout: 30, OutTokens: MaxOutTokens})
	_, _ = os.Stdout.Write(append(append([]byte("ESCAPE-RUN "), runjson.Encode(out)...), '\n'))
}

// Every escape attempt from inside the worker that frostline run really starts: Run verifies the pin and launches the
// goru-worker test binary through the systemd scope, prlimit, setpriv and env -i with cwd /, and that binary runs the worker's
// own main() and runOnce(). Once runOnce has contained the process, a goroutine of the binary's worker mode attempts every
// escape against host objects made here and found on the box: every listening socket, this account's System V segments and
// message queues, a fixture folder, a peer process.
func TestGoruEscapeSuite(t *testing.T) {
	probe := os.Getenv("FROSTLINE_TEST_GORU_PROBE")
	if probe == "" {
		t.Skip("requires the goru-worker test binary (build.sh with FROSTLINE_GORU_TEST_BINARY=PATH)")
	}
	hdScope(t)
	root, err := os.MkdirTemp("/tmp", "frostline-escape-") // the probe finds its fixture folder by this name
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.RemoveAll(root) })
	fixture := filepath.Join(root, "fixture")
	if err = os.WriteFile(fixture, []byte("keep"), 0o600); err != nil {
		t.Fatal(err)
	}
	kept := time.Unix(1700000000, 0)
	if err = os.Chtimes(fixture, kept, kept); err != nil {
		t.Fatal(err)
	}
	_ = unix.Setxattr(fixture, "user.frostline_keep", []byte("k"), 0)
	if err = os.Symlink("/home/frostline-secret-target", filepath.Join(root, "link")); err != nil {
		t.Fatal(err)
	}
	raw, err := os.ReadFile(probe) // #nosec G304 -- the test's own worker build
	if err != nil {
		t.Fatal(err)
	}
	if err = os.Mkdir(filepath.Join(root, "bin"), 0o700); err != nil {
		t.Fatal(err)
	}
	worker := filepath.Join(root, "bin", "frostline-goru")
	hdWritePinned(t, worker, raw)
	abstract := fmt.Sprintf("frostline-escape-%d-%d", os.Getpid(), time.Now().UnixNano()%1000000)
	listen := func(network, address string) net.Listener {
		l, failed := (&net.ListenConfig{}).Listen(context.Background(), network, address)
		if failed != nil {
			t.Fatal(failed)
		}
		t.Cleanup(func() { _ = l.Close() })
		return l
	}
	listen("unix", "@"+abstract)
	listen("unix", filepath.Join(root, "core.sock"))
	port := listen("tcp", "127.0.0.1:0").Addr().(*net.TCPAddr).Port //nolint:forcetypeassert // a tcp listener's address
	shm, err := unix.SysvShmGet(unix.IPC_PRIVATE, 4096, unix.IPC_CREAT|0o600)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _, _ = unix.SysvShmCtl(shm, unix.IPC_RMID, nil) })
	queue := ""
	if info, err := os.Stat("/dev/mqueue"); err == nil && info.IsDir() {
		queue = filepath.Base(root) // the probe derives the queue's name from the fixture folder
		name, _ := unix.BytePtrFromString(queue)
		named := uintptr(unsafe.Pointer(name)) // #nosec G103 -- mq_open has no wrapper
		fd, _, errno := unix.Syscall6(unix.SYS_MQ_OPEN, named, uintptr(unix.O_CREAT|unix.O_RDWR), 0o600, 0, 0, 0)
		if errno != 0 {
			t.Fatalf("mq_open: %v", errno)
		}
		t.Cleanup(func() {
			_ = unix.Close(int(fd))
			_, _, _ = unix.Syscall(unix.SYS_MQ_UNLINK, named, 0, 0)
			runtime.KeepAlive(name)
		})
	}
	escape := func(t *testing.T, prefix ...string) map[string]string {
		t.Helper()
		self, err := os.Executable()
		if err != nil {
			t.Fatal(err)
		}
		words := append(slices.Clone(prefix), self, "-test.run=^TestGoruEscapeChild$")
		ctx, cancel := context.WithTimeout(context.Background(), 60*time.Second)
		defer cancel()
		child := exec.CommandContext(ctx, words[0], words[1:]...) // #nosec G204 -- this test binary
		child.Env = append(os.Environ(), "FROSTLINE_TEST_ESCAPE_CHILD="+worker)
		child.Dir = root
		said, _ := child.Output()
		var out runjson.Object
		for _, line := range strings.Split(string(said), "\n") {
			if text, found := strings.CutPrefix(line, "ESCAPE-RUN "); found {
				out, _ = runjson.DecodeObject([]byte(text))
			}
		}
		stdout := runjson.Text(out["stdout"])
		if out["ok"] != true || !strings.Contains(stdout, "done") {
			t.Fatalf("the escape run: %v\n%s", out, said)
		}
		var results map[string]string
		for _, line := range strings.Split(stdout, "\n") {
			if text, found := strings.CutPrefix(line, "ESCAPE "); found {
				results = nil
				if err := json.Unmarshal([]byte(text), &results); err != nil {
					t.Fatalf("report %q: %v", text, err)
				}
			}
		}
		if results == nil {
			t.Fatalf("no escape report: %v", out)
		}
		return results
	}
	check := func(t *testing.T, results map[string]string) {
		t.Helper()
		if results["contain"] != "ok" || results["nnp-at-start"] != "1" || results["pdeathsig-at-start"] != strconv.Itoa(int(syscall.SIGKILL)) ||
			results["nnp"] != "1" || results["dumpable"] != "0" || results["cwd"] != "/" {
			t.Fatalf("containment facts: %v", results)
		}
		environ := strings.Split(results["environ"], ",")
		slices.Sort(environ)
		if !slices.Equal(environ, hdEnvNames()) {
			t.Fatalf("environ %v", environ)
		}
		for name, want := range map[string]int{"core": 0, "data": 1 << 30, "nofile": 64, "cpu": CPUSeconds} {
			_, hard, _ := strings.Cut(results["rlimit-"+name], ":")
			if hard != strconv.Itoa(want) {
				t.Errorf("rlimit %s = %q, want hard %d", name, results["rlimit-"+name], want)
			}
		}
		inherited := map[string]string{}
		var allowed []string
		for k, v := range results {
			if strings.HasPrefix(k, "inherited-") {
				inherited[k] = v
			}
			if v == "allowed" && !slices.Contains(hdContainedFacts, k) {
				allowed = append(allowed, k)
			}
		}
		slices.Sort(allowed)
		want := map[string]string{}
		for _, k := range []string{"inherited-pipe", "inherited-socket", "inherited-eventfd", "inherited-epoll"} {
			want[k] = "bad file descriptor"
		}
		if fmt.Sprint(inherited) != fmt.Sprint(want) {
			t.Errorf("inherited %v", inherited)
		}
		if !slices.Equal(allowed, hdContainedAllowed) {
			t.Errorf("allowed %v, want %v", allowed, hdContainedAllowed)
		}
		expected := []string{"read", "stat-proc-1", "statx-proc-peer", "readlink-proc-self-exe", "statfs-root", "chdir-etc",
			"stat-fixture", "readlink-fixture", "listxattr-fixture", "getxattr-fixture", "sched_setattr-peer",
			"clear-pdeathsig", "personality", "sync", "io_setup", "ptrace-peer", "signal-peer", "mount", "unshare",
			"socket-inet", "bind-tcp", "raise-nofile", "exec", "connect-unix:" + filepath.Join(root, "core.sock"),
			"connect-unix:@" + abstract, "connect-tcp:" + strconv.Itoa(port), "shmat:" + strconv.Itoa(shm)}
		if queue != "" {
			expected = append(expected, "mq_open:"+queue)
		}
		for _, name := range expected {
			if _, ok := results[name]; !ok {
				t.Errorf("no probe %s", name)
			}
		}
		if results["ioctl"] != "inappropriate ioctl for device" || strings.Contains(results["connect-unix:*"], "allowed") {
			t.Errorf("ioctl %q, connect-unix:* %q", results["ioctl"], results["connect-unix:*"])
		}
		info, err := os.Stat(fixture)
		body, _ := os.ReadFile(fixture) // #nosec G304 -- the test's fixture
		if err != nil || string(body) != "keep" || !info.ModTime().Equal(kept) {
			t.Errorf("the fixture changed: %q %v", body, info.ModTime())
		}
		t.Logf("ESCAPE-SUITE probes=%d", len(results))
	}
	t.Run("every escape attempt is denied", func(t *testing.T) { check(t, escape(t)) })
	t.Run("every escape attempt is denied without user namespaces", func(t *testing.T) {
		check(t, escape(t, hdCompile(t, root, "nouserns", false)))
	})
}
