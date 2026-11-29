package hostfacts

import (
	"bytes"
	"encoding/json"
	"os"
	"path/filepath"
	"runtime"
	"sort"
	"strconv"
	"strings"

	"golang.org/x/sys/unix"

	"frostline/domain/lifecycle"
)

// parseCPUList parses "0-2,5" (a cpuset file).
func parseCPUList(text string) []int {
	var out []int
	for _, part := range strings.Split(strings.TrimSpace(text), ",") {
		if part == "" {
			continue
		}
		lo, hi, _ := strings.Cut(part, "-")
		a, err := strconv.Atoi(lo)
		if err != nil {
			return nil
		}
		b := a
		if hi != "" {
			if b, err = strconv.Atoi(hi); err != nil {
				return nil
			}
		}
		for i := a; i <= b; i++ {
			out = append(out, i)
		}
	}
	return out
}

// HostCPUs is frostline_core.host_cpus: the CPUs a launch on this host may use (the nearest cgroup with a
// cpuset.cpus.effective, else every online CPU), intersected with this process's affinity.
func HostCPUs(roots ProcRoots) []int {
	var cpus []int
	if b, err := os.ReadFile(filepath.Join(roots.Proc, "self", "cgroup")); err == nil {
		for _, line := range strings.Split(string(b), "\n") {
			rel, ok := strings.CutPrefix(line, "0::")
			if !ok {
				continue
			}
			dir := filepath.Join(roots.Cgroup, strings.TrimPrefix(strings.TrimSpace(rel), "/"))
			for len(cpus) == 0 && len(dir) > len(roots.Cgroup) {
				t, err := os.ReadFile(filepath.Join(dir, "cpuset.cpus.effective")) //nolint:gosec // a cgroup file under the host cgroup root
				if err == nil {
					cpus = parseCPUList(string(t))
				}
				dir = filepath.Dir(dir)
			}
			break
		}
	}
	if len(cpus) == 0 {
		if t, err := os.ReadFile("/sys/devices/system/cpu/online"); err == nil {
			cpus = parseCPUList(string(t))
		}
	}
	if len(cpus) == 0 {
		for i := range runtime.NumCPU() {
			cpus = append(cpus, i)
		}
	}
	var set unix.CPUSet
	if unix.SchedGetaffinity(0, &set) != nil {
		return cpus
	}
	var both []int
	for _, c := range cpus {
		if set.IsSet(c) {
			both = append(both, c)
		}
	}
	if len(both) == 0 {
		return cpus
	}
	sort.Ints(both)
	return both
}

// ReadForwards lists the live forwards recorded in dir: each FID.json whose agent still runs (its pid and start time match
// the record). It removes nothing.
func ReadForwards(dir string, roots ProcRoots) []lifecycle.Forward {
	names, err := filepath.Glob(filepath.Join(dir, "*.json"))
	if err != nil {
		return nil
	}
	sort.Strings(names)
	var out []lifecycle.Forward
	for _, p := range names {
		if strings.HasSuffix(p, ".ended.json") {
			continue
		}
		raw, err := os.ReadFile(p) //nolint:gosec // a forward record of the device folder the core owns
		if err != nil {
			continue
		}
		var d struct {
			Name       *string         `json:"name"`
			ID         string          `json:"id"`
			Reach      string          `json:"reach"`
			NameMapped json.RawMessage `json:"name_mapped"`
			PIDStart   json.RawMessage `json:"pid_start"`
			PID        int             `json:"pid"`
		}
		if json.Unmarshal(raw, &d) != nil || d.PID <= 0 || pidStart(roots, d.PID) != strings.Trim(string(d.PIDStart), `"`) {
			continue
		}
		out = append(out, lifecycle.Forward{ID: d.ID, Reach: d.Reach, Name: d.Name, NameMapped: d.NameMapped})
	}
	return out
}

// pidStart is frostline_forward._pid_start: the start time field of /proc/PID/stat.
func pidStart(roots ProcRoots, pid int) string {
	b, err := os.ReadFile(filepath.Join(roots.Proc, strconv.Itoa(pid), "stat"))
	if err != nil {
		return ""
	}
	rest := strings.Fields(string(b[bytes.LastIndexByte(b, ')')+1:]))
	if len(rest) > 19 {
		return rest[19]
	}
	return ""
}

// ReadBgFrozen reads the background build's pause record (AGENT_ROOT/bgcache.frozen), nil when there is none.
func ReadBgFrozen(agentRoot string) *lifecycle.BgPause {
	b, err := os.ReadFile(filepath.Join(agentRoot, "bgcache.frozen")) //nolint:gosec // the pause record in the core's own agent folder
	if err != nil {
		return nil
	}
	var rec struct {
		Launching bool    `json:"launching"`
		HoldUntil float64 `json:"hold_until"`
	}
	if json.Unmarshal(b, &rec) != nil {
		return nil
	}
	return &lifecycle.BgPause{Launching: rec.Launching, HoldUntil: rec.HoldUntil}
}

// LaunchAlias is frostline_core.launch_alias: when STATE/demoapp-launch is a folder, STATE/launch is (made, if missing)
// its alias and replies spell the one as the other. "" when there is none.
func LaunchAlias(state string) (internal, public string) {
	internalDir, pub := filepath.Join(state, "demoapp-launch"), filepath.Join(state, "launch")
	if st, err := os.Stat(internalDir); err != nil || !st.IsDir() {
		return "", ""
	}
	if _, err := os.Lstat(pub); err != nil {
		tmp := filepath.Join(state, ".launch."+strconv.Itoa(os.Getpid()))
		if os.Symlink("demoapp-launch", tmp) != nil || os.Rename(tmp, pub) != nil {
			_ = os.Remove(tmp)
		}
	}
	if to, err := os.Readlink(pub); err == nil && to == "demoapp-launch" {
		return internalDir, pub
	}
	return "", ""
}
