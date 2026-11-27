//go:build linux

package serve

import (
	"bytes"
	"os"
	"strconv"
	"strings"
	"time"

	"golang.org/x/sys/unix"

	"frostline/cli/session"
)

const (
	reapPoll = 50 * time.Millisecond
	// reapAfterKill bounds the wait for processes sent SIGKILL: one stuck in the kernel is reported, not waited for.
	reapAfterKill = 2 * time.Second
)

// sweep follows a set of processes: the ones root picks, and their descendants follow admits. For a pipe's session, a tool
// call has its own process group, and the process that runs a check its own session, so no group or session id covers them.
// Two things do: every one inherits the pipe's id in its environment, and one that dropped the environment (the script
// sandbox) is still a child of one that kept it. A process is held by a pidfd from the moment it is found, so a reused
// process id is never signalled.
type sweep struct {
	held   map[procKey]int // the process -> its pidfd
	root   func(pid int, p proc) bool
	follow func(p proc) bool
}

type procKey struct {
	start string // the start time, which tells two users of one pid apart
	pid   int
}

type proc struct {
	mark   string // the pipe id in its environment; "" when it has none or the environment cannot be read
	start  string
	parent int
	uid    int // the real uid
}

func readProc(pid int) (proc, bool) {
	dir := "/proc/" + strconv.Itoa(pid)
	stat, err := os.ReadFile(dir + "/stat") // #nosec G304 -- procfs
	if err != nil {
		return proc{}, false
	}
	// pid (comm) state ppid ...; comm may hold spaces and parentheses. The start time is the 22nd field.
	fields := strings.Fields(string(stat[bytes.LastIndexByte(stat, ')')+1:]))
	if len(fields) < 20 || fields[0] == "Z" || fields[0] == "X" {
		return proc{}, false
	}
	parent, err := strconv.Atoi(fields[1])
	if err != nil {
		return proc{}, false
	}
	uid, ok := realUID(dir)
	if !ok {
		return proc{}, false
	}
	p := proc{parent: parent, start: fields[19], uid: uid}
	if environ, err := os.ReadFile(dir + "/environ"); err == nil { //nolint:gosec // procfs
		for entry := range bytes.SplitSeq(environ, []byte{0}) {
			if value, found := bytes.CutPrefix(entry, []byte(session.PipeEnv+"=")); found {
				p.mark = string(value)
			}
		}
	}
	return p, true
}

// realUID is read from status: a process that is not dumpable still shows it, while its /proc files belong to root.
func realUID(dir string) (int, bool) {
	status, err := os.ReadFile(dir + "/status") // #nosec G304 -- procfs
	if err != nil {
		return 0, false
	}
	for line := range strings.SplitSeq(string(status), "\n") {
		if value, found := strings.CutPrefix(line, "Uid:"); found {
			if ids := strings.Fields(value); len(ids) > 0 {
				uid, aerr := strconv.Atoi(ids[0])
				return uid, aerr == nil
			}
		}
	}
	return 0, false
}

// find returns the set's processes now: the roots, and their descendants that are followed. This process and its ancestors
// are never in it (the admin who removes their own account runs this from a front of that account).
func (s *sweep) find() map[int]proc {
	entries, err := os.ReadDir("/proc")
	if err != nil {
		return nil
	}
	all, children := map[int]proc{}, map[int][]int{}
	var queue []int
	for _, entry := range entries {
		pid, err := strconv.Atoi(entry.Name())
		if err != nil || pid <= 1 {
			continue
		}
		p, ok := readProc(pid)
		if !ok {
			continue
		}
		all[pid] = p
		children[p.parent] = append(children[p.parent], pid)
	}
	own := map[int]bool{}
	for pid := os.Getpid(); pid > 1 && !own[pid]; pid = all[pid].parent {
		own[pid] = true
	}
	for pid, p := range all {
		if !own[pid] && s.root(pid, p) {
			queue = append(queue, pid)
		}
	}
	for key := range s.held { // one held already may have lost its parent since: its children are still the pipe's
		if p, ok := all[key.pid]; ok && p.start == key.start {
			queue = append(queue, key.pid)
		}
	}
	found := map[int]proc{}
	for len(queue) > 0 {
		pid := queue[0]
		queue = queue[1:]
		if _, seen := found[pid]; seen {
			continue
		}
		found[pid] = all[pid]
		for _, child := range children[pid] {
			if !own[child] && s.follow(all[child]) {
				queue = append(queue, child)
			}
		}
	}
	return found
}

// collect holds every process of the set not held yet and returns their pidfds. A process this account may not signal
// is left out: it is not one this serve can stop, or wait for.
func (s *sweep) collect() []int {
	var added []int
	for pid, p := range s.find() {
		key := procKey{start: p.start, pid: pid}
		if _, held := s.held[key]; held {
			continue
		}
		fd, err := unix.PidfdOpen(pid, 0)
		if err != nil {
			continue
		}
		if again, ok := readProc(pid); !ok || again.start != p.start || unix.PidfdSendSignal(fd, 0, nil, 0) != nil {
			_ = unix.Close(fd)
			continue
		}
		s.held[key] = fd
		added = append(added, fd)
	}
	return added
}

// running returns the pidfds of the held processes that have not exited.
func (s *sweep) running() []int {
	var alive []int
	for _, fd := range s.held {
		poll := []unix.PollFd{{Fd: int32(fd), Events: unix.POLLIN}} // #nosec G115 -- a descriptor fits
		if n, err := unix.Poll(poll, 0); err != nil || n == 0 {
			alive = append(alive, fd)
		}
	}
	return alive
}

func signalAll(fds []int, signal unix.Signal) {
	for _, fd := range fds {
		_ = unix.PidfdSendSignal(fd, signal, nil, 0) // it exited meanwhile
	}
}

// reap ends every process of the pipe id: those with its id, and their descendants that carry no other mark (a session
// keeper, which outlives the pipe, carries its own).
func reap(id string, grace time.Duration) int {
	return (&sweep{
		root:   func(_ int, p proc) bool { return p.mark == id },
		follow: func(p proc) bool { return p.mark == "" || p.mark == id },
	}).end(grace)
}

// reapLeftovers ends what an earlier broker left running. A broker that crashed or was killed never ran its sessions'
// cuts, and its unit's KillMode=process leaves their processes alive across the restart. A new broker has no session yet,
// so every process in its unit (mine) that carries a pipe's id is a leftover, with its descendants. A session keeper and
// what it starts carry the keeper's mark and stay, and so do the device's processes, which this account cannot signal.
func reapLeftovers(mine func(pid int) bool, grace time.Duration) int {
	return (&sweep{
		root:   func(pid int, p proc) bool { return p.mark != "" && p.mark != session.PipeKeeper && mine(pid) },
		follow: func(p proc) bool { return p.mark != session.PipeKeeper },
	}).end(grace)
}

// EndAccount ends the frostline processes of one account: every process of uid whose executable front accepts (its
// sessions' fronts, served or over ssh, and its session keepers) and their descendants under the same uid. The account's
// other processes are not touched. It is for `team remove`, which runs it as root. It returns how many outlived SIGKILL.
func EndAccount(uid int, front func(executable string) bool, grace time.Duration) int {
	return (&sweep{
		root: func(pid int, p proc) bool {
			if p.uid != uid {
				return false
			}
			executable, err := os.Readlink("/proc/" + strconv.Itoa(pid) + "/exe")
			return err == nil && front(executable)
		},
		follow: func(p proc) bool { return p.uid == uid },
	}).end(grace)
}

// end ends every process of the set: SIGTERM to each, then SIGKILL to what is left after grace. A process that appears
// meanwhile gets the same. It returns how many were still running when it gave up.
func (s *sweep) end(grace time.Duration) int {
	s.held = map[procKey]int{}
	defer func() {
		for _, fd := range s.held {
			_ = unix.Close(fd)
		}
	}()
	first := s.collect()
	if len(first) == 0 {
		return 0 // a session that ended by itself, with nothing left behind
	}
	signalAll(first, unix.SIGTERM)
	for deadline := time.Now().Add(grace); time.Now().Before(deadline); time.Sleep(reapPoll) {
		added := s.collect()
		signalAll(added, unix.SIGTERM)
		if len(added) == 0 && len(s.running()) == 0 {
			return 0
		}
	}
	for deadline := time.Now().Add(reapAfterKill); ; time.Sleep(reapPoll) {
		added := s.collect() // while their parents still live
		alive := s.running()
		if len(added) == 0 && len(alive) == 0 {
			return 0
		}
		signalAll(alive, unix.SIGKILL)
		if !time.Now().Before(deadline) {
			return len(s.running())
		}
	}
}
