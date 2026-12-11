//go:build linux

package agentdevice

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"net"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"runtime"
	"strconv"
	"strings"
	"syscall"
	"testing"
	"time"

	"golang.org/x/sys/unix"
)

// childEnv makes this test binary the client of a `-- CMD` launch.
const childEnv = "FROSTLINE_AGENTDEVICE_TEST_CHILD"

// childMain is the client: "health" calls /health with the secret from its environment; "leak" runs itself again with the
// secret on its command line, the way a careless script would; "fill" opens Hello and fills its secure field with
// compatSecureText, and fails when a reply carries that text.
func childMain(mode string) int {
	base, secret := os.Getenv(EnvBaseURL), os.Getenv(EnvToken)
	if !strings.HasPrefix(base, "http://127.0.0.1:") || len(secret) != 64 {
		return 5
	}
	for _, arg := range os.Args {
		if strings.Contains(arg, secret) && mode != "leaked" {
			return 6
		}
	}
	if mode == "fill" {
		return childFill(base, secret)
	}
	if mode == "leak" {
		cmd := exec.CommandContext(context.Background(), os.Args[0], "--secret="+secret) // #nosec G204 -- the test binary
		cmd.Env = append(os.Environ(), childEnv+"=leaked")
		_ = cmd.Run()
		time.Sleep(10 * time.Second) // the adapter ends this process when it sees the leak
		return 0
	}
	req, err := http.NewRequestWithContext(context.Background(), http.MethodGet, base+"/health", nil)
	if err != nil {
		return 8
	}
	req.Header.Set("Authorization", "Bearer "+secret)
	resp, err := (&http.Client{Timeout: 5 * time.Second}).Do(req)
	if err != nil {
		return 8
	}
	_ = resp.Body.Close()
	if resp.StatusCode != 200 {
		return 9
	}
	if mode == "leaked" {
		return 0
	}
	return 7
}

func childFill(base, secret string) int {
	for _, step := range []struct {
		command     string
		positionals []string
	}{{"open", []string{"Hello"}}, {"snapshot", nil}, {"fill", []string{"@e4", compatSecureText}}} {
		body, _ := json.Marshal(map[string]any{"jsonrpc": "2.0", "id": "1", "method": "agent_device.command", "params": map[string]any{
			"session": "default", "command": step.command, "positionals": step.positionals, "token": secret}})
		req, err := http.NewRequestWithContext(context.Background(), http.MethodPost, base+"/rpc", bytes.NewReader(body))
		if err != nil {
			return 8
		}
		req.Header.Set("Authorization", "Bearer "+secret)
		req.Header.Set("Content-Type", "application/json")
		resp, err := (&http.Client{Timeout: 5 * time.Second}).Do(req)
		if err != nil {
			return 8
		}
		var out bytes.Buffer
		_, _ = out.ReadFrom(resp.Body)
		_ = resp.Body.Close()
		if bytes.Contains(out.Bytes(), []byte(compatSecureText)) {
			return 10
		}
		if resp.StatusCode != 200 || !bytes.Contains(out.Bytes(), []byte(`"ok":true`)) {
			_, _ = os.Stderr.Write(out.Bytes())
			return 11
		}
	}
	if procHolds(os.Getpid(), compatSecureText) { // the client's own command line and environment
		return 12
	}
	return 0
}

// procHolds reports whether pid's /proc cmdline or environ holds text.
func procHolds(pid int, text string) bool {
	for _, name := range []string{"cmdline", "environ"} {
		data, err := os.ReadFile("/proc/" + strconv.Itoa(pid) + "/" + name) // #nosec G304 -- a /proc entry of this test's own processes
		if err != nil || bytes.Contains(data, []byte(text)) {
			return true
		}
	}
	return false
}

func launch(t *testing.T, o *Options) (int, string) {
	t.Helper()
	var stderr bytes.Buffer
	if o.Core == nil {
		o.Core = &fakeCore{}
	}
	o.Stderr, o.Device, o.Version = &stderr, "d1", "test"
	if o.Admit == nil {
		o.Admit = KernelAdmission()
	}
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	return Run(ctx, o), stderr.String()
}

func TestChildFormHandsTheSecretOnlyInTheEnvironment(t *testing.T) {
	t.Setenv(EnvToken, "a-stale-token-from-the-shell")
	env := append(os.Environ(), childEnv+"=health")
	code, stderr := launch(t, &Options{Command: []string{os.Args[0]}, Env: env})
	if code != 7 {
		t.Fatalf("exit %d, want the child's 7: %s", code, stderr)
	}
	if strings.Contains(stderr, "a-stale-token") {
		t.Fatalf("stderr: %s", stderr)
	}
}

// REV-2528 F1/F2 through a whole launch: a client's fill of a secure field reaches the core only on the type verb's stdin.
// The text is in no /proc cmdline or environ of the client or the adapter, in no argument the core gets, in no reply and in
// no line the adapter writes.
func TestSecureFillReachesTheCoreOnlyOnStdin(t *testing.T) {
	core := &fakeCore{}
	env := append(os.Environ(), childEnv+"=fill")
	code, stderr := launch(t, &Options{Command: []string{os.Args[0]}, Env: env, Core: core})
	if code != 0 {
		t.Fatalf("child exit %d: %s", code, stderr)
	}
	if strings.Contains(stderr, compatSecureText) {
		t.Fatalf("the adapter wrote the secret: %s", stderr)
	}
	if procHolds(os.Getpid(), compatSecureText) {
		t.Fatal("the adapter's /proc cmdline or environ holds the secret")
	}
	calls, stdins := core.Calls(), core.Stdins()
	typed := -1
	for i, call := range calls {
		if strings.Contains(call, compatSecureText) {
			t.Fatalf("a core argument carries the secret: %s", call)
		}
		if strings.HasPrefix(call, "type ") {
			typed = i
		}
	}
	if typed < 0 || calls[typed] != `type {"clear":true,"secret":true}` || stdins[typed] != compatSecureText+"\n" {
		t.Fatalf("the secure fill typed %v with stdin %q", calls, stdins)
	}
	for i, in := range stdins {
		if i != typed && in != "" {
			t.Fatalf("%s had stdin", calls[i])
		}
	}
}

func TestSecretOnACommandLineEndsTheLaunch(t *testing.T) {
	if _, err := os.Stat("/proc/self/fd"); err != nil {
		t.Skip("no /proc")
	}
	env := append(os.Environ(), childEnv+"=leak")
	started := time.Now()
	code, stderr := launch(t, &Options{Command: []string{os.Args[0]}, Env: env})
	if code != 1 || !strings.Contains(stderr, "command line") || time.Since(started) > 9*time.Second {
		t.Fatalf("exit %d after %v: %s", code, time.Since(started), stderr)
	}
}

func TestDeviceIsRequired(t *testing.T) {
	var stderr bytes.Buffer
	if code := Run(context.Background(), &Options{Stderr: &stderr, Core: &fakeCore{}}); code != 2 || !strings.Contains(stderr.String(), "--device") {
		t.Fatalf("exit %d: %s", code, stderr.String())
	}
}

func TestStandaloneConfigIsPrivateAndRemoved(t *testing.T) {
	runtime := t.TempDir()
	err := os.Chmod(runtime, 0o700) // #nosec G302 -- a test folder
	if err != nil {
		t.Fatal(err)
	}
	var stderr bytes.Buffer
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan int, 1)
	go func() {
		done <- Run(ctx, &Options{Stderr: &stderr, Core: &fakeCore{}, Admit: KernelAdmission(), Device: "d1", RuntimeDir: runtime})
	}()
	dir := filepath.Join(runtime, "frostline", "agent-device")
	var config string
	for deadline := time.Now().Add(10 * time.Second); config == "" && time.Now().Before(deadline); time.Sleep(20 * time.Millisecond) {
		if entries, _ := os.ReadDir(dir); len(entries) == 1 {
			config = filepath.Join(dir, entries[0].Name())
		}
	}
	if config == "" {
		t.Fatal("no config was written")
	}
	info, err := os.Stat(config)
	if err != nil || info.Mode().Perm() != 0o600 {
		t.Fatalf("config mode: %v %v", info, err)
	}
	data, err := os.ReadFile(config) // #nosec G304 -- the config this test's launch wrote
	if err != nil {
		t.Fatal(err)
	}
	var written map[string]string
	if json.Unmarshal(data, &written) != nil || !strings.HasPrefix(written["daemonBaseUrl"], "http://127.0.0.1:") ||
		written["tenant"] != configTenant || !regexp.MustCompile(`^[0-9a-f]{32}$`).MatchString(written["runId"]) || len(written) != 4 {
		t.Fatalf("config: %s", data) // a client refuses a --remote-config without a tenant and a run id
	}
	cancel()
	<-done
	if _, err := os.Stat(config); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("the config outlived the launch: %v", err)
	}
	secret := string(data[bytes.Index(data, []byte(`"daemonAuthToken":"`))+19:][:64])
	if strings.Contains(stderr.String(), secret) || !strings.Contains(stderr.String(), "port") {
		t.Fatalf("stderr: %s", stderr.String())
	}
}

func TestStandaloneConfigLocationsRefused(t *testing.T) {
	loose := t.TempDir()
	err := os.Chmod(loose, 0o755) // #nosec G302 -- a test folder
	if err != nil {
		t.Fatal(err)
	}
	state := t.TempDir()
	err = os.Chmod(state, 0o700) // #nosec G302 -- a test folder
	if err != nil {
		t.Fatal(err)
	}
	for name, o := range map[string]*Options{
		"no runtime dir":   {},
		"loose folder":     {ConfigOut: filepath.Join(loose, "c.json")},
		"inside state":     {ConfigOut: filepath.Join(state, "c.json"), StateDir: state},
		"missing folder":   {ConfigOut: filepath.Join(loose, "nope", "c.json")},
		"relative runtime": {RuntimeDir: "run/user"},
	} {
		if code, stderr := launch(t, o); code != 2 {
			t.Fatalf("%s: exit %d: %s", name, code, stderr)
		}
	}
}

// gone waits up to limit for pid to exit, through a pidfd (no pid reuse can fool it once the fd is open).
// groupGoneLimit is how long a test waits for a client group to end: the watcher's SIGTERM, its 3 s grace and SIGKILL, with
// room for a loaded check runner (one wait timed out at load 70). gone returns at the exit, so a pass costs no more.
const groupGoneLimit = 30 * time.Second

func gone(t *testing.T, pid int, limit time.Duration) bool {
	t.Helper()
	fd, err := unix.PidfdOpen(pid, 0)
	if errors.Is(err, unix.ESRCH) {
		return true
	}
	if err != nil {
		t.Fatalf("pidfd_open %d: %v", pid, err)
	}
	defer func() { _ = unix.Close(fd) }()
	// poll(2) is never restarted after a signal handler runs, whatever SA_RESTART says: a SIGCHLD from the client's own processes
	// ending, or the runtime's preemption signal (SIGURG), ends it with EINTR. That is not an answer: poll again for the rest of
	// limit (density-5 #2609 run 1: "outlived the killed adapter" 0.09 s into a 30 s wait).
	for deadline := time.Now().Add(limit); ; {
		left := max(time.Until(deadline).Milliseconds(), 0)
		n, err := unix.Poll([]unix.PollFd{{Fd: int32(fd), Events: unix.POLLIN}}, int(left)) // #nosec G115 -- a descriptor, and at most limit
		if errors.Is(err, unix.EINTR) && left > 0 {
			continue
		}
		return err == nil && n == 1
	}
}

// gone waits its whole limit through signals. poll(2) is never restarted after a signal handler, and under load Go's own
// preemption signal (SIGURG) or a SIGCHLD lands on the polling thread: TestClientGroupEndsWhenTheAdapterIsKilled failed in 0.09 s
// of its 30 s limit (#2609's check, 12-11), "outlived" read from an EINTR.
func TestGoneWaitsThroughSignals(t *testing.T) {
	sleeper := exec.CommandContext(t.Context(), "sleep", "1")
	if err := sleeper.Start(); err != nil {
		t.Fatal(err)
	}
	go func() { _ = sleeper.Wait() }() // this test's own child
	tids, result := make(chan int, 1), make(chan bool, 1)
	go func() {
		runtime.LockOSThread() // the signals below go to the thread that polls
		defer runtime.UnlockOSThread()
		tids <- unix.Gettid()
		result <- gone(t, sleeper.Process.Pid, 10*time.Second)
	}()
	tid, start := <-tids, time.Now()
	tick := time.NewTicker(20 * time.Millisecond)
	defer tick.Stop()
	for {
		select {
		case ok := <-result:
			if !ok || time.Since(start) < 500*time.Millisecond {
				t.Fatalf("gone = %v after %s, want true once the 1 s sleep ends", ok, time.Since(start))
			}
			return
		case <-tick.C:
			_ = unix.Tgkill(os.Getpid(), tid, unix.SIGURG) // the runtime's preemption signal: harmless to the process
		}
	}
}

// readPid waits for a client script to write a pid into path.
func readPid(t *testing.T, path string) int {
	t.Helper()
	for deadline := time.Now().Add(10 * time.Second); time.Now().Before(deadline); time.Sleep(20 * time.Millisecond) {
		data, err := os.ReadFile(path) // #nosec G304 -- this test's own file
		if pid, perr := strconv.Atoi(strings.TrimSpace(string(data))); err == nil && perr == nil && pid > 1 {
			return pid
		}
	}
	t.Fatalf("no pid in %s", path)
	return 0
}

// SEC-2528 F4: what the client starts ends with the launch, carrying the URL and secret nowhere.
func TestClientGroupEndsWhenTheClientExits(t *testing.T) {
	dir := t.TempDir()
	grandchild := filepath.Join(dir, "grandchild")
	var stderr bytes.Buffer
	code := Run(t.Context(), &Options{Stderr: &stderr, Core: &fakeCore{}, Device: "d1", Version: "test", Env: os.Environ(),
		Admit: func(net.Conn, string) error { return nil }, Command: []string{"sh", "-c", `sleep 600 & echo $! > "$0"`, grandchild}})
	if code != 0 {
		t.Fatalf("launch: %d %s", code, stderr.String())
	}
	if pid := readPid(t, grandchild); !gone(t, pid, groupGoneLimit) {
		_ = syscall.Kill(pid, syscall.SIGKILL) // this test's own sleep
		t.Fatalf("the client's background process %d outlived the launch", pid)
	}
}

func TestClientGroupEndsWhenTheAdapterIsKilled(t *testing.T) {
	dir := t.TempDir()
	grandchild, child := filepath.Join(dir, "grandchild"), filepath.Join(dir, "child")
	adapter := exec.CommandContext(t.Context(), os.Args[0], "sh", "-c", `sleep 600 & echo $! > "$0"; echo $$ > "$1"; exec sleep 601`,
		grandchild, child) // #nosec G204 -- the test binary
	adapter.Env = append(os.Environ(), compatEnv+"=1")
	if err := adapter.Start(); err != nil {
		t.Fatal(err)
	}
	pids := []int{readPid(t, grandchild), readPid(t, child)}
	_ = adapter.Process.Kill() // SIGKILL to the exact adapter this test started: none of its code runs
	_ = adapter.Wait()
	for _, pid := range pids {
		if !gone(t, pid, groupGoneLimit) {
			_ = syscall.Kill(pid, syscall.SIGKILL) // this test's own sleep
			t.Fatalf("process %d of the client outlived the killed adapter", pid)
		}
	}
}
