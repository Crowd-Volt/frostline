package budget

import (
	"bufio"
	"encoding/json"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"slices"
	"strings"
	"syscall"
	"testing"
	"time"
)

const resourceCalls = 15
const workloadDirEnv = "FROSTLINE_BUDGET_WORKLOAD"

type usage struct {
	Verb        string `json:"verb"`
	Allocations uint64 `json:"allocations"`
	CPUNS       int64  `json:"cpu_ns"`
}

type baseline struct {
	Syscalls    int    `json:"syscalls"`
	Allocations uint64 `json:"allocations"`
}

func TestDispatchResources(t *testing.T) {
	if os.Getuid() == 0 {
		t.Skip("known-root-env: nested offline builds need the service user's Go module cache")
	}
	dir := t.TempDir()
	build(t, dir, "frostline/cmd/frostline-budget-fakecore")
	build(t, dir, "frostline/test/budget/callone")
	binary, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	trace := filepath.Join(dir, "syscalls")
	workload := []string{binary, "-test.run=^TestResourceWorkload$"}
	run := func(command string, args []string) []byte {
		cmd := exec.CommandContext(t.Context(), command, args...) //nolint:gosec // own fixture and strace
		cmd.Env = append(os.Environ(), workloadDirEnv+"="+dir, "GOMAXPROCS=2")
		out, err := cmd.CombinedOutput()
		if err != nil {
			t.Fatalf("workload: %v\n%s", err, out)
		}
		return out
	}
	out := run(binary, workload[1:])
	tracer, traceErr := exec.LookPath("strace")
	if traceErr != nil {
		t.Fatalf("the Linux dispatch resource gate requires strace: %v", traceErr)
	}
	run(tracer, append([]string{"-f", "-qq", "-s", "100", "-o", trace, "--"}, workload...))
	limit := resourceBaseline(t)
	observed := readTrace(t, trace)
	allocations, cpu := readUsage(t, string(out))
	for _, verb := range []string{"tap", "look"} {
		got := observed[verb]
		if len(got) != resourceCalls || len(allocations[verb]) != resourceCalls || len(cpu[verb]) != resourceCalls {
			t.Fatalf("%s incomplete sample: syscalls=%d allocations=%d cpu=%d", verb, len(got), len(allocations[verb]), len(cpu[verb]))
		}
		slices.Sort(got)
		slices.Sort(allocations[verb])
		slices.Sort(cpu[verb])
		systemCalls, allocs, duration := got[resourceCalls/2], allocations[verb][resourceCalls/2], cpu[verb][resourceCalls/2]
		t.Logf("%s median of %d: %d syscalls, %d allocations, %v CPU", verb, resourceCalls, systemCalls, allocs, duration)
		want := limit[verb]
		if want.Syscalls <= 0 || systemCalls*5 > want.Syscalls*6 {
			t.Errorf("%s syscall median %d exceeds baseline %d by more than 20%%", verb, systemCalls, want.Syscalls)
		}
		if want.Allocations == 0 || allocs*5 > want.Allocations*6 {
			t.Errorf("%s allocation median %d exceeds baseline %d by more than 20%%", verb, allocs, want.Allocations)
		}
		if duration > 30*time.Millisecond {
			t.Errorf("%s median CPU %v exceeds 30 ms", verb, duration)
		}
	}
}

func resourceBaseline(t *testing.T) map[string]baseline {
	t.Helper()
	raw, err := os.ReadFile("resource_baseline_linux.json")
	if err != nil {
		t.Fatal(err)
	}
	var entries map[string]map[string]baseline
	if err := json.Unmarshal(raw, &entries); err != nil {
		t.Fatal(err)
	}
	arch := entries[runtime.GOARCH]
	if len(arch) == 0 {
		t.Fatalf("missing dispatch resource baseline for %s", runtime.GOARCH)
	}
	return arch
}

// TestResourceWorkload runs the same fresh client and resident server under trace and without trace.
func TestResourceWorkload(t *testing.T) {
	dir := os.Getenv(workloadDirEnv)
	if dir == "" {
		t.Skip("subprocess workload")
	}
	server := startCore(t, filepath.Join(dir, "frostline-budget-fakecore"), true)
	client := filepath.Join(dir, "callone")
	for _, verb := range []string{"tap", "look"} {
		args := `{}`
		if verb == "tap" {
			args = `{"x":10,"y":20}`
		}
		for i := range resourceCalls + 2 {
			var before usage
			if i >= 2 {
				before = coreUsage(t, &server)
				_, _ = fmt.Fprintln(os.Stdout, "budget-start-"+verb)
			}
			cmd := exec.CommandContext(t.Context(), client, server.socket, verb, args) //nolint:gosec // built by the test
			cmd.Env = append(os.Environ(), "FROSTLINE_BUDGET_COLLECT=1")
			out, err := cmd.CombinedOutput()
			if i >= 2 {
				_, _ = fmt.Fprintln(os.Stdout, "budget-end")
			}
			if err != nil || !strings.Contains(string(out), `"ok":true`) {
				t.Fatalf("%s call failed: %v %q", verb, err, out)
			}
			if i < 2 {
				continue
			}
			after := coreUsage(t, &server)
			data := usage{
				Verb:        verb,
				Allocations: after.Allocations - before.Allocations + clientAllocations(t, string(out)),
				CPUNS:       after.CPUNS - before.CPUNS + (cmd.ProcessState.UserTime() + cmd.ProcessState.SystemTime()).Nanoseconds(),
			}
			raw, err := json.Marshal(data)
			if err != nil {
				t.Fatal(err)
			}
			_, _ = fmt.Fprintf(os.Stdout, "budget-usage %s\n", raw)
		}
	}
}

func coreUsage(t *testing.T, server *budgetCore) usage {
	t.Helper()
	if err := server.process.Signal(syscall.SIGUSR1); err != nil {
		t.Fatal(err)
	}
	line, err := server.output.ReadString('\n')
	if err != nil {
		t.Fatal(err)
	}
	var data usage
	if _, scanErr := fmt.Sscanf(line, "budget-core %d %d", &data.Allocations, &data.CPUNS); scanErr != nil {
		t.Fatalf("invalid core resource report: %q: %v", line, scanErr)
	}
	return data
}

func clientAllocations(t *testing.T, out string) uint64 {
	t.Helper()
	for line := range strings.SplitSeq(out, "\n") {
		var allocations uint64
		if _, err := fmt.Sscanf(line, "budget-client %d", &allocations); err == nil {
			return allocations
		}
	}
	t.Fatalf("client missing allocation count: %q", out)
	return 0
}

func readUsage(t *testing.T, out string) (map[string][]uint64, map[string][]time.Duration) {
	t.Helper()
	allocs, cpu := map[string][]uint64{}, map[string][]time.Duration{}
	for line := range strings.SplitSeq(out, "\n") {
		raw, ok := strings.CutPrefix(line, "budget-usage ")
		if !ok {
			continue
		}
		var data usage
		if err := json.Unmarshal([]byte(raw), &data); err != nil {
			t.Fatal(err)
		}
		allocs[data.Verb] = append(allocs[data.Verb], data.Allocations)
		cpu[data.Verb] = append(cpu[data.Verb], time.Duration(data.CPUNS))
	}
	return allocs, cpu
}

func readTrace(t *testing.T, path string) map[string][]int {
	t.Helper()
	file, err := os.Open(path) //nolint:gosec // trace path is inside this test's temporary directory
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = file.Close() })
	results := map[string][]int{}
	maxSyncs := map[string]int{}
	scanner := bufio.NewScanner(file)
	var verb string
	var syscalls, syncs int
	for scanner.Scan() {
		line := scanner.Text()
		_, name, ok := strings.Cut(line, " ")
		if !ok {
			continue
		}
		name = strings.TrimLeft(name, " ")
		if strings.HasPrefix(name, "write(") {
			switch {
			case strings.Contains(name, `"budget-start-tap\n"`):
				verb, syscalls, syncs = "tap", 0, 0
				continue
			case strings.Contains(name, `"budget-start-look\n"`):
				verb, syscalls, syncs = "look", 0, 0
				continue
			case verb != "" && strings.Contains(name, `"budget-end\n"`):
				if verb == "look" && syncs != 0 || verb == "tap" && syncs > 2 {
					t.Errorf("%s call issued %d fsync/fdatasync syscalls", verb, syncs)
				}
				results[verb] = append(results[verb], syscalls)
				maxSyncs[verb] = max(maxSyncs[verb], syncs)
				verb = ""
				continue
			}
		}
		if verb == "" || strings.HasPrefix(name, "<") {
			continue
		}
		syscall, _, found := strings.Cut(name, "(")
		if !found {
			continue
		}
		syscalls++
		if syscall == "fsync" || syscall == "fdatasync" {
			syncs++
		}
		if syscall == "execve" && strings.Contains(name, "python") {
			t.Errorf("%s call started Python: %s", verb, line)
		}
	}
	if err := scanner.Err(); err != nil {
		t.Fatal(err)
	}
	t.Logf("maximum sync syscalls per call: tap %d, look %d", maxSyncs["tap"], maxSyncs["look"])
	return results
}
