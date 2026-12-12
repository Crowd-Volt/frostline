package workspace

import (
	"context"
	"errors"
	"fmt"
	"io/fs"
	"maps"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"time"

	"frostline/internal/devicecg"
	"frostline/internal/sampler"

	"golang.org/x/sys/unix"
)

// What CheckNamespaces reads: which threads are a device's, from the device launch units' own cgroups, and each distinct mount
// table once. Both are read afresh by every check. A table is never kept past it, and never by its namespace's number alone: a
// tree's namespace is a slave of the account's, so a mount made on the host later can reach it and cover the mask.

type deviceProcess struct {
	threads []int
	pid     int
}

// deviceProcesses lists the processes of the device launch units with their threads, as the units' cgroups list them: the
// membership devicecg.InText reads from one process, read once a unit instead of from every thread of the box. The whole tree
// is walked, as the core's own root shows it, and it must name the core itself: another tree would list no device and pass.
// probe (set while /proc can hide a device thread as gone) pins a task /proc did not show: one that lives is returned as hidden,
// unless only another account's own cgroups list it (anothers).
func deviceProcesses(proc string, uid int, probe func(tid int) (uint64, bool, error)) ([]deviceProcess, []hiddenTask, error) {
	root := filepath.Join(proc, "self", "root", "sys", "fs", "cgroup")
	lists := newMemberLists()
	if err := ownCgroup(proc, root, lists); err != nil {
		return nil, nil, err
	}
	var leaders, threads []int
	foreign := map[int]bool{} // listed by another account's own cgroups only
	listedOurs := map[int]bool{}
	// unread passes over a directory that went away, or a closed one that hides no device of the core's account; any other
	// failure ends the walk.
	unread := func(path string, err error) error {
		if cgroupGone(err) || errors.Is(err, os.ErrPermission) && (anothers(path, uid) || !holdsDevices(strings.TrimPrefix(path, root), uid)) {
			return nil
		}
		return err
	}
	err := filepath.WalkDir(root, func(path string, entry fs.DirEntry, walkErr error) error {
		if walkErr != nil {
			if entry == nil {
				return walkErr
			}
			return unread(path, walkErr)
		}
		relative := strings.TrimPrefix(path, root)
		if !entry.IsDir() || !devicecg.InText("0::"+relative) {
			return nil
		}
		for _, list := range []struct {
			into *[]int
			file string
		}{{&leaders, "cgroup.procs"}, {&threads, "cgroup.threads"}} {
			ids, err := lists.read(filepath.Join(path, list.file))
			// A threaded cgroup lists no processes: its threads say whose they are.
			if errors.Is(err, unix.EOPNOTSUPP) {
				continue
			}
			if err != nil {
				if failed := unread(path, err); failed != nil {
					return failed
				}
				continue
			}
			*list.into = append(*list.into, ids...)
			theirs := anothers(path, uid)
			for _, id := range ids {
				if theirs && !listedOurs[id] {
					foreign[id] = true
				} else {
					listedOurs[id], foreign[id] = true, false
				}
			}
		}
		return nil
	})
	if err != nil {
		return nil, nil, fmt.Errorf("walk the cgroups: %w", err)
	}
	return processesOf(proc, leaders, threads, probe, foreign)
}

// processesOf groups the units' threads by process: every thread of a listed process, and a listed thread of any other.
// With probe, a task /proc says is gone is pinned: one that lives is hidden, returned apart (its threads are each listed).
func processesOf(proc string, leaders, threads []int, probe func(tid int) (uint64, bool, error), foreign map[int]bool) ([]deviceProcess, []hiddenTask, error) {
	found, seen := map[int][]int{}, map[int]bool{}
	var hidden []hiddenTask
	for _, pid := range leaders {
		if _, done := found[pid]; done {
			continue
		}
		entries, err := os.ReadDir(filepath.Join(proc, strconv.Itoa(pid), "task"))
		if processGone(err) {
			if probe != nil {
				threads = append(threads, pid) // hidden or gone: pinned with the threads
			}
			continue
		}
		if err != nil {
			return nil, nil, fmt.Errorf("list process threads: %w", err)
		}
		found[pid] = []int{}
		for _, entry := range entries {
			if tid, parseErr := strconv.Atoi(entry.Name()); parseErr == nil {
				found[pid] = append(found[pid], tid)
				seen[tid] = true
			}
		}
	}
	for _, tid := range threads {
		if seen[tid] {
			continue
		}
		status, err := os.ReadFile(filepath.Join(proc, strconv.Itoa(tid), "status")) //nolint:gosec // fixed procfs entry
		if processGone(err) {
			if probe == nil || foreign[tid] {
				continue
			}
			ino, alive, probeErr := probe(tid)
			if probeErr != nil {
				return nil, nil, probeErr
			}
			if alive {
				hidden = append(hidden, hiddenTask{tid: tid, ino: ino})
				seen[tid] = true
			}
			continue
		}
		if err != nil {
			return nil, nil, fmt.Errorf("find the process of thread %d: %w", tid, err)
		}
		pid, err := strconv.Atoi(statusField(string(status), "Tgid:"))
		if err != nil {
			return nil, nil, fmt.Errorf("thread %d names no process", tid)
		}
		found[pid] = append(found[pid], tid)
		seen[tid] = true
	}
	processes := make([]deviceProcess, 0, len(found))
	for _, pid := range slices.Sorted(maps.Keys(found)) {
		processes = append(processes, deviceProcess{pid: pid, threads: found[pid]})
	}
	return processes, hidden, nil
}

func statusField(status, name string) string {
	for line := range strings.SplitSeq(status, "\n") {
		if value, ok := strings.CutPrefix(line, name); ok {
			return strings.TrimSpace(value)
		}
	}
	return ""
}

// ownCgroup proves that the tree at root is the one this process's own cgroup is in.
func ownCgroup(proc, root string, lists *memberLists) error {
	text, err := os.ReadFile(filepath.Join(proc, "self", "cgroup")) //nolint:gosec // fixed procfs entry
	if err != nil {
		return fmt.Errorf("identify the dispatcher's cgroup: %w", err)
	}
	own := statusField(string(text), "0::")
	if !filepath.IsAbs(own) {
		return errors.New("the dispatcher is in no unified cgroup")
	}
	ids, err := lists.read(filepath.Join(root, own, "cgroup.procs"))
	if err != nil {
		return fmt.Errorf("read the dispatcher's cgroup: %w", err)
	}
	if !slices.Contains(ids, os.Getpid()) {
		return errors.New("the cgroup tree does not list the dispatcher")
	}
	return nil
}

// memberRereads is how many times one check reads again a member list that named a member 0: about 0.3 s of pauses in all.
const memberRereads = 6

// memberLists reads the member lists of one check. Its pauses are the check's, not each list's: however many units name a 0 (a
// member of a team box can make many units whose threads come and go), one check pauses at most memberRereads times.
type memberLists struct {
	wait func(time.Duration) error
	next *sampler.Backoff
	left int
}

var errRereadsSpent = errors.New("the check has read its member lists again as often as it may")

func newMemberLists() *memberLists {
	// A pause of a few ms between two reads of one list: the namespace check is called without a context, and must not end early.
	return &memberLists{
		next: sampler.Doubling(sampler.Retry, 5*time.Millisecond, 160*time.Millisecond),
		wait: func(d time.Duration) error { return sampler.Pause(context.Background(), d) },
		left: memberRereads,
	}
}

// read is one list's members (membersOf), paused from the check's budget.
func (m *memberLists) read(path string) ([]int, error) {
	return membersOf(path, func() error {
		if m.left == 0 {
			return errRereadsSpent
		}
		m.left--
		return m.wait(m.next.Next())
	})
}

// membersOf reads a cgroup's member list. The kernel lists a member as 0 when it has no process id in the reader's namespace: a
// thread that is exiting (its id is let go just before it leaves the cgroup) or one of another pid namespace. Many devices start
// and end threads all the time, so an exiting one is read now and then (canary-r22, 8 devices: test flow ended at once with exit
// 22). It is gone a moment later, so the list is read again after wait; a member that stays unnamed is one the check cannot
// inspect, and refuses.
func membersOf(path string, wait func() error) ([]int, error) {
	for read := 0; ; read++ {
		ids, unnamed, err := readCgroupIDs(path)
		if err != nil || !unnamed {
			return ids, err
		}
		waitErr := error(nil)
		if read < memberRereads {
			waitErr = wait()
		}
		if read == memberRereads || errors.Is(waitErr, errRereadsSpent) {
			return nil, fmt.Errorf("%s lists \"0\" after %d reads: a member with no process id here", path, read+1)
		}
		if waitErr != nil {
			return nil, waitErr
		}
	}
}

// readCgroupIDs reads a member list once, and says whether it named a member 0.
func readCgroupIDs(path string) (ids []int, unnamed bool, err error) {
	text, err := os.ReadFile(path) //nolint:gosec // a fixed file of a cgroup directory
	if err != nil {
		return nil, false, fmt.Errorf("read a cgroup's members: %w", err)
	}
	for _, word := range strings.Fields(string(text)) {
		id, parseErr := strconv.Atoi(word)
		switch {
		case parseErr == nil && id == 0:
			unnamed = true
		case parseErr != nil || id < 1:
			return nil, false, fmt.Errorf("%s lists %q", path, word)
		default:
			ids = append(ids, id)
		}
	}
	return ids, unnamed, nil
}

// cgroupGone is a cgroup removed while it was read.
func cgroupGone(err error) bool { return processGone(err) || errors.Is(err, unix.ENODEV) }

// holdsDevices says whether closing the cgroup directory at relative (its path below the tree's root) could hide a device of
// the account uid: a device launch unit or a directory in one, the subtree of the account's own service manager, where its
// units are made, and the directories that lead there. A directory elsewhere that root closed (a hardened service, a
// container runtime) refuses nobody's staging. A unit outside the manager's subtree is still found by the walk.
func holdsDevices(relative string, uid int) bool {
	manager := fmt.Sprintf("/user.slice/user-%d.slice/user@%d.service", uid, uid)
	_, inside := relativeMountPath(manager, relative)
	_, leads := relativeMountPath(relative, manager)
	return inside || leads || devicecg.InText("0::"+relative)
}

// anothers is a directory of another account's own (not root's, not the core's): what it closes to the core holds no process of
// the core's account that this account did not put there, and one member of a box cannot refuse every other's staging with it.
func anothers(path string, uid int) bool {
	info, err := os.Lstat(path)
	if err != nil {
		return false
	}
	owner, ok := info.Sys().(*syscall.Stat_t)
	return ok && owner.Uid != 0 && int(owner.Uid) != uid
}

// mountTable is one distinct mount table of one check, and what the launcher's masks say of it once asked.
type mountTable struct {
	masked *bool
	mounts []byte
}

// tableKey is what the kernel makes a task's mount table from: its mount namespace and its root directory.
type tableKey struct {
	namespace    string
	mount, inode uint64
	major, minor uint32
}

func tableKeyOf(dir string) (tableKey, bool) {
	namespace, err := os.Readlink(filepath.Join(dir, "ns", "mnt"))
	if err != nil {
		return tableKey{}, false
	}
	var root unix.Statx_t
	const want = unix.STATX_INO | unix.STATX_MNT_ID
	if unix.Statx(unix.AT_FDCWD, filepath.Join(dir, "root"), 0, want, &root) != nil || root.Mask&want != want {
		return tableKey{}, false
	}
	return tableKey{namespace: namespace, mount: root.Mnt_id, inode: root.Ino, major: root.Dev_major, minor: root.Dev_minor}, true
}

// mountTables reads each distinct mount table of one check once: threads that share a namespace and a root share the bytes. A
// key stands only while both are held open (so neither number can name another until the check ends) and only if the thread
// still has it after the read. A thread whose namespace or root the core may not read (a non-dumpable one) is read itself.
type mountTables struct {
	byKey     map[tableKey]*mountTable
	byContent map[string]*mountTable
	held      []int
}

func (m *mountTables) read(dir string) (*mountTable, error) {
	key, keyed := tableKeyOf(dir)
	if table := m.byKey[key]; keyed && table != nil {
		return table, nil
	}
	keyed = keyed && m.hold(dir)
	mounts, err := os.ReadFile(filepath.Join(dir, "mountinfo")) //nolint:gosec // fixed procfs entry in a numeric process directory
	if err != nil {
		return nil, fmt.Errorf("read mount table: %w", err)
	}
	if m.byContent == nil {
		m.byKey, m.byContent = map[tableKey]*mountTable{}, map[string]*mountTable{}
	}
	table := m.byContent[string(mounts)]
	if table == nil {
		table = &mountTable{mounts: mounts}
		m.byContent[string(mounts)] = table
	}
	if after, still := tableKeyOf(dir); keyed && still && after == key {
		m.byKey[key] = table
	}
	return table, nil
}

// hold opens the thread's mount namespace and root, which keeps both from being freed.
func (m *mountTables) hold(dir string) bool {
	for _, name := range []string{filepath.Join("ns", "mnt"), "root"} {
		flags := unix.O_RDONLY | unix.O_CLOEXEC
		if name == "root" {
			flags = unix.O_PATH | unix.O_CLOEXEC
		}
		fd, err := unix.Open(filepath.Join(dir, name), flags, 0)
		if err != nil {
			return false
		}
		m.held = append(m.held, fd)
	}
	return true
}

func (m *mountTables) release() {
	for _, fd := range m.held {
		_ = unix.Close(fd)
	}
	*m = mountTables{}
}
