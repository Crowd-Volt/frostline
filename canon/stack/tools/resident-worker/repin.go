package main

// The repin follow's gate. For ten minutes after another device's `up` moves this one, the supervisor keeps late processes
// on the new CPU list (frostline_core._repin_follow). That step is a Python process that asks systemd for the app unit; it
// ran every 2 s whether or not anything was off the list (MEASURED 12-04, four idle Bark devices: 14 steps and 52 systemctl
// runs a minute, 0.16 cores). The supervisor now looks first, with system calls, and asks for the step only when a process
// of the device runs on another list, or the app unit cannot be found yet.

import (
	"os"
	"strconv"
	"strings"
	"syscall"
	"unsafe"
)

const (
	repinCalmMostS = 30.0 // between two reads of the record of a device that rests
	repinLookMostS = 5.0  // between two looks at this process's own CPU list
)

// repinEvery is the follow's period, seconds: _repin_follow's 2 s (#1184 review 4, also while the frame logs are idle) while a
// device is being moved, then an eighth of the time since. A read of the record is a call of the core, which looks at the threads
// of who asks, answers and writes a line of its log: every 2 s for each device they were a sixth of what a resting device cost the
// machine. A move that comes later is seen without the core: it takes this process along with the device's others, so its own list
// is another one, and the next look (at most repinLookMostS later) begins the 2 s again.
func repinEvery(calm float64) float64 { return min(repinCalmMostS, max(2, calm/8)) }

type cpuMask [16]uint64

func maskOf(cpus []int) (m cpuMask, ok bool) {
	for _, c := range cpus {
		if c < 0 || c >= 64*len(m) {
			return m, false
		}
		m[c/64] |= 1 << (c % 64)
	}
	return m, len(cpus) > 0
}

func affinity(pid int) (m cpuMask, ok bool) {
	_, _, errno := syscall.RawSyscall(syscall.SYS_SCHED_GETAFFINITY, uintptr(pid), unsafe.Sizeof(m), uintptr(unsafe.Pointer(&m)))
	return m, errno == 0
}

// offList says whether one of the user's own live processes among pids runs on another CPU list than want. A process that
// is gone, or another user's (root's helpers, which the follow cannot move), does not count.
func offList(pids []int, want cpuMask) bool {
	me := uint32(os.Getuid())
	for _, pid := range pids {
		var st syscall.Stat_t
		if syscall.Stat("/proc/"+strconv.Itoa(pid), &st) != nil || st.Uid != me || procState(pid) == "Z" {
			continue
		}
		if got, ok := affinity(pid); ok && got != want {
			return true
		}
	}
	return false
}

// processTree is root and every process below it.
func processTree(root int) []int {
	pids := []int{root}
	for i := 0; i < len(pids) && i < 4096; i++ {
		dir := "/proc/" + strconv.Itoa(pids[i]) + "/task/"
		tasks, err := os.ReadDir(dir)
		if err != nil {
			continue
		}
		for _, t := range tasks {
			b, err := os.ReadFile(dir + t.Name() + "/children")
			if err != nil {
				continue
			}
			for _, f := range strings.Fields(string(b)) {
				if pid, err := strconv.Atoi(f); err == nil {
					pids = append(pids, pid)
				}
			}
		}
	}
	return pids
}

// unitProcs is every process of the systemd unit named name, and the cgroup directory it was found in (looked for among all
// processes only while dir is not known). ok is false while the unit cannot be read.
func unitProcs(name, dir string) (pids []int, found string, ok bool) {
	if name == "" {
		return nil, "", false
	}
	if dir == "" {
		all, err := os.ReadDir("/proc")
		if err != nil {
			return nil, "", false
		}
		for _, e := range all {
			b, err := os.ReadFile("/proc/" + e.Name() + "/cgroup")
			if err != nil {
				continue
			}
			path := strings.TrimPrefix(strings.TrimSpace(string(b)), "0::")
			if i := strings.Index(path+"/", "/"+name+".service/"); i >= 0 {
				dir = "/sys/fs/cgroup" + path[:i] + "/" + name + ".service"
				break
			}
		}
		if dir == "" {
			return nil, "", false
		}
	}
	b, err := os.ReadFile(dir + "/cgroup.procs")
	if err != nil {
		return nil, "", false
	}
	for _, f := range strings.Fields(string(b)) {
		if pid, err := strconv.Atoi(f); err == nil {
			pids = append(pids, pid)
		}
	}
	return pids, dir, len(pids) > 0
}

// repinNeeded says whether the follow step has anything to do for the device's new list cpus.
func (s *supervisor) repinNeeded(cpus []int) bool {
	want, ok := maskOf(cpus)
	if !ok {
		return true // a list this code cannot hold: leave the judgement to the step
	}
	unit, dir, ok := unitProcs(s.appUnit, s.appCgroup)
	s.appCgroup = dir
	if !ok {
		return true // no unit to look at: the step asks systemd for it
	}
	return offList(unit, want) || offList(processTree(os.Getpid()), want)
}
