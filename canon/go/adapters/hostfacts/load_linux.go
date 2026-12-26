package hostfacts

import (
	"context"
	"errors"
	"fmt"
	"io/fs"
	"math"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"time"

	"golang.org/x/sys/unix"

	"frostline/domain/load"
	"frostline/internal/devicecg"
	"frostline/internal/sampler"
)

// LoadWindow is how long a load reading samples the box's and each unit's CPU use: long enough that an idle device (0.02 core)
// and an active one (0.58-0.70) read apart, short enough for doctor.
const LoadWindow = time.Second

// loadFileLimit bounds one /proc or cgroup file of a load reading (memory.stat is the longest, ~2 KiB).
const loadFileLimit = 16 << 10

// LoadReader samples the box and the account's own live launch units (DESIGN-density-6-admission PR 1: a readout, it decides
// nothing). It reads /proc/stat, /proc/meminfo and /proc/pressure, the cpu.pressure of the slice that holds the account's devices, the
// CPU limits and the CPU set above it, and each unit's cpu.stat, memory.stat, memory.current and cpu.pressure under the account's app.slice: host-owned counters only,
// no guest file.
type LoadReader struct {
	// Sleep waits out the window (nil: sampler.Pause, which a ctx that ends early makes an error).
	Sleep func(ctx context.Context, d time.Duration) error
	// Now is the clock the window is measured by (nil: time.Now).
	Now func() time.Time
	// Affinity is how many CPUs this process may run on now (nil: the kernel's answer; runtime.NumCPU is the answer of the start).
	Affinity func() int
	Roots    ProcRoots
	Window   time.Duration
	UID      uint32
}

// Sample reads the box and units over the window. A unit whose name is not a launch unit's, or whose cgroup is gone, is left
// out. An error is a box that could not be read at all, or a ctx that ended in the window.
func (l *LoadReader) Sample(ctx context.Context, units []load.Unit) (load.Sample, error) {
	units = launchUnits(units)
	set := l.cpuSet()
	cpu0, err := readBoxStat(l.Roots.Proc, set)
	if err != nil {
		return load.Sample{}, err
	}
	use0, limits0 := l.unitUsage(units), l.cpuLimits()
	now := l.Now
	if now == nil {
		now = time.Now
	}
	start := now()
	if werr := l.measureWindow(ctx); werr != nil {
		return load.Sample{}, werr
	}
	window := now().Sub(start).Seconds()
	cpu1, err := readBoxStat(l.Roots.Proc, set)
	if err != nil {
		return load.Sample{}, err
	}
	out := load.Sample{Host: l.host(cpu0, cpu1, window)}
	for _, lim := range l.cpuLimits() {
		for _, was := range limits0 { // a group that uses its whole limit is as full as a box whose CPUs are all taken
			if was.group == lim.group && window > 0 && lim.usec >= was.usec {
				out.Host.Busy = max(out.Host.Busy, min(1, round2((lim.usec-was.usec)/1e6/window/lim.cpus)))
			}
		}
	}
	for _, u := range units {
		if s, ok := l.unitSample(u, use0, window); ok {
			out.Units = append(out.Units, s)
		}
	}
	return out, nil
}

// Instant reads the box and units at once: every counter a window is needed for reads 0 (Host.Busy, each unit's Cores).
func (l *LoadReader) Instant(units []load.Unit) (load.Sample, error) {
	cpu, err := readBoxStat(l.Roots.Proc, nil)
	if err != nil {
		return load.Sample{}, err
	}
	out := load.Sample{Host: l.host(cpu, cpu, 0)}
	for _, u := range launchUnits(units) {
		if s, ok := l.unitSample(u, nil, 0); ok {
			out.Units = append(out.Units, s)
		}
	}
	return out, nil
}

// measureWindow waits out the sample window once: a measurement's span, not a poll (no event says "a second of CPU passed").
func (l *LoadReader) measureWindow(ctx context.Context) error {
	d := l.Window
	if d <= 0 {
		d = LoadWindow
	}
	if l.Sleep != nil {
		return l.Sleep(ctx, d)
	}
	if err := sampler.Pause(ctx, d); err != nil {
		return fmt.Errorf("the load window: %w", err)
	}
	return nil
}

func launchUnits(units []load.Unit) []load.Unit {
	var out []load.Unit
	for _, u := range units {
		if launchUnitName.MatchString(u.Name) {
			out = append(out, u)
		}
	}
	return out
}

func (l *LoadReader) host(cpu0, cpu1 boxStat, window float64) load.Host {
	h := load.Host{VCPUs: cpu1.cpus, WindowS: round2(window)}
	h.CPUs, h.CPUsWhy = l.mayUse(cpu1.cpus)
	if total := cpu1.total - cpu0.total; total > 0 {
		h.Busy = round2(float64(total-(cpu1.idle-cpu0.idle)) / float64(total))
	}
	cpu, okCPU := readPSI(filepath.Join(l.Roots.Proc, "pressure", "cpu"))
	mem, okMem := readPSI(filepath.Join(l.Roots.Proc, "pressure", "memory"))
	h.CPUSome, h.CPUFull, h.MemSome, h.MemFull = cpu.some, cpu.full, mem.some, mem.full
	h.PSIUnreadable = !okCPU || !okMem
	slice := l.deviceGroups()[0]
	devices, okDevices := readPSI(filepath.Join(slice, "cpu.pressure"))
	h.DevicesCPUSome = devices.some
	if _, err := os.Lstat(slice); !okDevices && !errors.Is(err, fs.ErrNotExist) { // no folder: no device has run yet, none waits
		h.DevicesUnread = true
	}
	if b, err := readCapped(filepath.Join(l.Roots.Proc, "meminfo"), loadFileLimit); err == nil {
		h.MemTotal = meminfoBytes(string(b), "MemTotal:")
		h.MemAvailable = meminfoBytes(string(b), "MemAvailable:")
	}
	return h
}

// deviceGroups are the cgroup folders the devices run under: their own slice first, the top of the tree this process sees last. In a
// container the top is the container's own group and has its limits; the top of a machine's own tree has none.
func (l *LoadReader) deviceGroups() []string {
	dir := filepath.Join(devicecg.ManagerDir(l.Roots.Cgroup, uint64(l.UID)), "app.slice", devicecg.Slice)
	out := []string{dir}
	for dir != l.Roots.Cgroup && len(out) < 16 {
		dir = filepath.Dir(dir)
		out = append(out, dir)
	}
	return out
}

// cpuSet is the set of CPUs the devices may run on: that of the nearest group above them that has one. Empty: it is not known.
func (l *LoadReader) cpuSet() map[string]bool {
	for _, dir := range l.deviceGroups() {
		b, err := readCapped(filepath.Join(dir, "cpuset.cpus.effective"), loadFileLimit)
		if text := strings.TrimSpace(string(b)); err == nil && text != "" {
			return cpuNames(text)
		}
	}
	return nil
}

// cpuNames are the names of /proc/stat's rows for a list of CPUs like "0-3,8"; none for a list that is not understood.
func cpuNames(list string) map[string]bool {
	out := map[string]bool{}
	for part := range strings.SplitSeq(list, ",") {
		from, to, isRange := strings.Cut(part, "-")
		if !isRange {
			to = from
		}
		a, errFrom := strconv.Atoi(from)
		b, errTo := strconv.Atoi(to)
		if errFrom != nil || errTo != nil || a < 0 || b < a || b > 1<<16 {
			return nil
		}
		for i := a; i <= b; i++ {
			out["cpu"+strconv.Itoa(i)] = true
		}
	}
	return out
}

// cpuLimit is one group with a CPU limit that the devices run under, and the CPU time the group has used.
type cpuLimit struct {
	group      string
	cpus, usec float64
}

// cpuLimits are the CPU limits above the devices (cpu.max "QUOTA PERIOD" in microseconds, "max PERIOD" for none).
func (l *LoadReader) cpuLimits() []cpuLimit {
	var out []cpuLimit
	for _, dir := range l.deviceGroups() {
		b, err := readCapped(filepath.Join(dir, "cpu.max"), loadFileLimit)
		if err != nil {
			continue
		}
		f := strings.Fields(string(b))
		if len(f) != 2 {
			continue
		}
		quota, ok := number(f[0])
		period, okPeriod := number(f[1])
		if !ok || !okPeriod || quota <= 0 || period <= 0 {
			continue
		}
		lim := cpuLimit{group: dir, cpus: quota / period, usec: math.NaN()}
		if stat, err := readCapped(filepath.Join(dir, "cpu.stat"), loadFileLimit); err == nil {
			if use, ok := keyed(string(stat), "usage_usec"); ok {
				lim.usec = use
			}
		}
		out = append(out, lim)
	}
	return out
}

// mayUse is how many of the shown CPUs the devices may use, and why when these are fewer: the least of the CPUs shown, those that the
// nearest group above the devices and this process may run on, and every limit above the devices.
func (l *LoadReader) mayUse(shown int) (float64, string) {
	cpus, why := float64(shown), ""
	less := func(n float64, who string) {
		if n > 0 && n < cpus {
			cpus, why = n, fmt.Sprintf("%s %.4g of %d CPUs", who, n, shown)
		}
	}
	affinity := l.Affinity
	if affinity == nil {
		affinity = runsOn
	}
	less(float64(affinity()), "the devices may run on")
	less(float64(len(l.cpuSet())), "the devices may run on")
	for _, lim := range l.cpuLimits() {
		if lim.group == l.Roots.Cgroup {
			less(lim.cpus, "a CPU limit: this container may use")
		} else {
			less(lim.cpus, "a CPU limit: "+filepath.Base(lim.group)+" may use")
		}
	}
	return cpus, why
}

// runsOn is how many CPUs this process may run on, asked at each look: a running container can be given more or fewer. 0: not known.
func runsOn() int {
	var set unix.CPUSet
	if unix.SchedGetaffinity(0, &set) != nil {
		return 0
	}
	return set.Count()
}

func (l *LoadReader) unitDir(unit string) string {
	return devicecg.UnitDir(devicecg.ManagerDir(l.Roots.Cgroup, uint64(l.UID)), unit+".service")
}

// unitUsage is each unit's cpu.stat usage_usec at the window's start.
func (l *LoadReader) unitUsage(units []load.Unit) map[string]float64 {
	out := map[string]float64{}
	for _, u := range units {
		if b, err := readCapped(filepath.Join(l.unitDir(u.Name), "cpu.stat"), loadFileLimit); err == nil {
			if v, ok := keyed(string(b), "usage_usec"); ok {
				out[u.Name] = v
			}
		}
	}
	return out
}

func (l *LoadReader) unitSample(u load.Unit, use0 map[string]float64, window float64) (load.UnitSample, bool) {
	dir := l.unitDir(u.Name)
	stat, err := readCapped(filepath.Join(dir, "cpu.stat"), loadFileLimit)
	if err != nil {
		return load.UnitSample{}, false
	}
	s := load.UnitSample{Unit: u}
	if v, ok := keyed(string(stat), "usage_usec"); ok && window > 0 {
		if v0, seen := use0[u.Name]; seen && v >= v0 {
			s.Cores = round2((v - v0) / 1e6 / window)
		}
	}
	if b, err := readCapped(filepath.Join(dir, "memory.stat"), loadFileLimit); err == nil {
		anon, _ := keyed(string(b), "anon")
		shmem, _ := keyed(string(b), "shmem")
		file, _ := keyed(string(b), "file")
		s.AnonBytes, s.FileBytes = int64(anon+shmem), int64(file-shmem) // shmem is in file; it cannot be dropped, so it is anon here
	}
	if b, err := readCapped(filepath.Join(dir, "memory.current"), loadFileLimit); err == nil {
		if v, ok := number(string(b)); ok {
			s.CurrentBytes = int64(v)
		}
	}
	if b, err := readCapped(filepath.Join(dir, "cpu.pressure"), loadFileLimit); err == nil {
		s.WaitAvg10 = psiLine(string(b), "some")
	}
	return s, true
}

// boxStat is /proc/stat's aggregate cpu line: all jiffies, idle (idle + iowait) jiffies, and how many cpuN lines follow.
type boxStat struct {
	total, idle int64
	cpus        int
}

// readBoxStat reads it; the jiffies are those of the CPUs in only, when /proc/stat has a row for each of them (one that was made for
// a container may count its CPUs from 0 again: then it shows the container's own, and all rows count).
func readBoxStat(proc string, only map[string]bool) (boxStat, error) {
	b, err := readCapped(filepath.Join(proc, "stat"), 1<<20)
	if err != nil {
		return boxStat{}, err
	}
	var out, set boxStat
	for line := range strings.SplitSeq(string(b), "\n") {
		f := strings.Fields(line)
		switch {
		case len(f) > 5 && f[0] == "cpu":
			out.add(f[1:])
		case len(f) > 0 && strings.HasPrefix(f[0], "cpu"):
			out.cpus++
			if len(f) > 5 && only[f[0]] {
				set.cpus++
				set.add(f[1:])
			}
		}
	}
	if set.cpus > 0 && set.cpus == len(only) && set.cpus < out.cpus {
		out.total, out.idle = set.total, set.idle
	}
	return out, nil
}

// add counts one row's jiffies.
func (s *boxStat) add(row []string) {
	for i, v := range row {
		n, _ := strconv.ParseInt(v, 10, 64)
		s.total += n
		if i == 3 || i == 4 { // idle, iowait
			s.idle += n
		}
	}
}

type psi struct{ some, full float64 }

func readPSI(path string) (psi, bool) {
	b, err := readCapped(path, loadFileLimit)
	if err != nil {
		return psi{}, false
	}
	return psi{some: psiLine(string(b), "some"), full: psiLine(string(b), "full")}, true
}

// psiLine is the avg10 of a pressure file's some or full line.
func psiLine(text, which string) float64 {
	for line := range strings.SplitSeq(text, "\n") {
		rest, ok := strings.CutPrefix(line, which+" ")
		if !ok {
			continue
		}
		for field := range strings.FieldsSeq(rest) {
			if v, ok := strings.CutPrefix(field, "avg10="); ok {
				n, _ := strconv.ParseFloat(v, 64)
				return n
			}
		}
	}
	return 0
}

// meminfoBytes is one /proc/meminfo row (kB) in bytes.
func meminfoBytes(text, key string) int64 {
	for line := range strings.SplitSeq(text, "\n") {
		if rest, ok := strings.CutPrefix(line, key); ok {
			if f := strings.Fields(rest); len(f) > 0 {
				n, _ := strconv.ParseInt(f[0], 10, 64)
				return n << 10
			}
		}
	}
	return 0
}

func round2(x float64) float64 { return math.Round(x*100) / 100 }
