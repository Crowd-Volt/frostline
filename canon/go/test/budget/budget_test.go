// Package budget checks dispatch resource usage in CI and provides a separate wall-clock test for quiet labs.
package budget

import (
	"bufio"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"testing"
	"time"
)

const calls = 300

func build(t *testing.T, dir, pkg string) string {
	t.Helper()
	out := filepath.Join(dir, filepath.Base(pkg))
	cmd := exec.CommandContext(t.Context(), "go", "build", "-trimpath", "-o", out, pkg) //nolint:gosec // a package of this module
	cmd.Env = append(os.Environ(), "CGO_ENABLED=0")
	if b, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("build %s: %v\n%s", pkg, err, b)
	}
	return out
}

func percentile(xs []time.Duration, p float64) time.Duration {
	s := slices.Clone(xs)
	slices.Sort(s)
	return s[int(float64(len(s)-1)*p)]
}

func measure(t *testing.T, client, sock string) map[string][]time.Duration {
	t.Helper()
	results := map[string][]time.Duration{}
	for i := range 2 * calls {
		verb, args := "tap", `{"x":10,"y":20}`
		if i%2 == 1 {
			verb, args = "look", `{}`
		}
		r, w, err := os.Pipe()
		if err != nil {
			t.Fatal(err)
		}
		cmd := exec.CommandContext(t.Context(), client, sock, verb, args) //nolint:gosec // built above
		cmd.ExtraFiles = []*os.File{w}
		cmd.Env = append(os.Environ(), "CALLONE_TIMING_FD=3")
		start := time.Now()
		out, err := cmd.Output()
		wall := time.Since(start)
		_ = w.Close()
		buf := make([]byte, 32)
		n, _ := r.Read(buf)
		_ = r.Close()
		if err != nil || !strings.Contains(string(out), `"ok":true`) {
			t.Fatalf("%s call %d: %v %q", verb, i, err, out)
		}
		device, _ := strconv.ParseInt(string(buf[:n]), 10, 64)
		results[verb] = append(results[verb], wall-time.Duration(device))
	}
	return results
}

func TestDispatchWallClock(t *testing.T) {
	if os.Getenv("FROSTLINE_BUDGET_WALL") != "1" {
		t.Skip("run with FROSTLINE_BUDGET_WALL=1 on a quiet lab")
	}
	dir := t.TempDir()
	core := build(t, dir, "frostline/cmd/frostline-budget-fakecore")
	client := build(t, dir, "frostline/test/budget/callone")
	server := startCore(t, core, false)
	for verb, samples := range measure(t, client, server.socket) {
		p50, p95 := percentile(samples, 0.50), percentile(samples, 0.95)
		t.Logf("MEASURED %s dispatch over %d calls: p50 %v p95 %v", verb, len(samples), p50, p95)
		if p50 >= 5*time.Millisecond || verb == "tap" && p95 >= 15*time.Millisecond {
			t.Errorf("%s over wall-clock budget: p50 %v p95 %v", verb, p50, p95)
		}
	}

}

type budgetCore struct {
	process *os.Process
	output  *bufio.Reader
	socket  string
}

func startCore(t *testing.T, core string, collect bool) budgetCore {
	t.Helper()
	sock := shortSocket(t)
	args := []string{"--socket", sock}
	if collect {
		args = append(args, "--collect")
	}
	srv := exec.CommandContext(t.Context(), core, args...) //nolint:gosec // built by the test
	srv.Env = []string{"PATH=" + filepath.Dir(core), "GOMAXPROCS=2"}
	stdout, err := srv.StdoutPipe()
	if err != nil {
		t.Fatal(err)
	}
	if err := srv.Start(); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = srv.Process.Kill(); _ = srv.Wait() })
	reader := bufio.NewReader(stdout)
	if line, err := reader.ReadString('\n'); err != nil || !strings.HasPrefix(line, "ready") {
		t.Fatalf("core did not start: %q %v", line, err)
	}
	return budgetCore{process: srv.Process, output: reader, socket: sock}
}

// shortSocket is a socket path under /tmp: a test TMPDIR can exceed sun_path's 107 bytes.
func shortSocket(t *testing.T) string {
	t.Helper()
	dir, err := os.MkdirTemp("/tmp", "flc") //nolint:usetesting // t.TempDir may be longer than sun_path allows
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.RemoveAll(dir) })
	return filepath.Join(dir, "s")
}
