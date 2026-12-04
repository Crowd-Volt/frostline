package hostfacts

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"syscall"

	"golang.org/x/sys/unix"
)

// The core splits the host into one CPU block per device (stack/tools/frostline_core.py allocate_cpus). An input verb that
// waits for the screen runs the app, DisplayHost, darlingserver and the keyboard on that block. MEASURED on lab 4, kit
// 74776173c544, five devices, one run: a device allowed on every CPU tapped at p50 2.22 s and p95 3.12 s (n=42), against
// 2.82 s and 3.72 s (n=42) on a block. A CPUBurst holds every CPU the host allows for the device's processes until the verb is
// done, then returns them to the block the session record names then (the core may have re-split it meanwhile).

// burstRoots are the kernel trees a burst reads and writes, and the admin's opt-in file: the unified cgroup tree, /proc and
// /etc/frostline/cpu-burst. Tests point them at temporary folders.
type burstRoots struct {
	cgroup, proc, optIn string
	// optInOwner is the user that must own the opt-in file: root. Tests name their own.
	optInOwner uint32
}

func hostRoots() burstRoots {
	return burstRoots{cgroup: "/sys/fs/cgroup", proc: "/proc", optIn: "/etc/frostline/cpu-burst", optInOwner: 0}
}

// cpuBurstEnabled says whether the hold is switched on. It is opt-in: the core's environment (FROSTLINE_CPU_BURST=1) or the
// admin's file holding 1; FROSTLINE_CPU_BURST=0 wins over the file. POLICY (root, 11-25): with the switch on, a member who sends input verbs back to back keeps their device on every host CPU, and nothing caps
// that: it is an admin opt-in for an internal box.
func cpuBurstEnabled(roots burstRoots) bool {
	if env, set := os.LookupEnv("FROSTLINE_CPU_BURST"); set {
		return env == "1"
	}
	// A link is not followed and a FIFO does not block; the file must be a regular file owned by root (the admin) of at most 16
	// bytes: a larger one is not a switch.
	fd, err := syscall.Open(roots.optIn, syscall.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK|syscall.O_CLOEXEC, 0)
	if err != nil {
		return false
	}
	file := os.NewFile(uintptr(fd), "cpu-burst")
	defer func() { _ = file.Close() }()
	var st syscall.Stat_t
	if syscall.Fstat(fd, &st) != nil || st.Mode&syscall.S_IFMT != syscall.S_IFREG || st.Uid != roots.optInOwner || st.Size > 16 {
		return false
	}
	var buf [16]byte
	n, _ := file.Read(buf[:])
	return strings.TrimSpace(string(buf[:n])) == "1"
}

// unitRE matches the systemd launch unit the runner names; anything else in a launch record is refused.
var unitRE = regexp.MustCompile(`^ios-linux-app-[A-Za-z0-9_.@-]+$`)

// ErrNoCPUBurst means the device has no CPU block to widen or its unit cannot be found. The caller continues without one.
var ErrNoCPUBurst = errors.New("no cpu burst for this device")

// CPUBurst holds a device's processes on every host CPU. The zero value is inactive and End on it does nothing.
type CPUBurst struct {
	read SessionRead
	// block is the CPU block the device had when the hold began: End falls back to it when the session record cannot be read.
	block   []int
	unit    string
	roots   burstRoots
	session ControlSession
	on      bool
}

// BeginCPUBurst widens the processes of the session's device unit to every CPU this process may use. It returns an inactive
// burst and ErrNoCPUBurst when the device already has every CPU, has no budget record, or its unit is not found. Only
// processes of the service user are touched. Off unless opted in (cpuBurstEnabled).
func BeginCPUBurst(session *ControlSession, uid uint32, read SessionRead) (CPUBurst, error) {
	return beginCPUBurst(hostRoots(), session, uid, read)
}

// SessionRead reads the session record of the burst's device from the session store.
type SessionRead func() (doc []byte, found bool, err error)

func beginCPUBurst(roots burstRoots, session *ControlSession, uid uint32, read SessionRead) (CPUBurst, error) {
	if !cpuBurstEnabled(roots) {
		return CPUBurst{}, ErrNoCPUBurst
	}
	block, unit, err := burstTarget(roots, session, uid, read)
	if err != nil {
		return CPUBurst{}, err
	}
	var host unix.CPUSet
	if err := unix.SchedGetaffinity(0, &host); err != nil {
		return CPUBurst{}, fmt.Errorf("read host cpus: %w", err)
	}
	if cpuSetCovers(&host, block) {
		return CPUBurst{}, ErrNoCPUBurst
	}
	// Armed whether or not any thread changed: a hold a killed core left behind finds the device already wide, and this call's End
	// must still narrow it.
	setUnitAffinity(roots, unit, &host, uid)
	return CPUBurst{session: *session, unit: unit, roots: roots, block: block, read: read, on: true}, nil
}

// End puts the unit back on the device's block as the session record names it now, or on the block it had when the hold began
// when the record cannot be read (the device is never left wide for want of a read). It is safe to call twice.
func (b *CPUBurst) End(uid uint32) {
	if !b.on {
		return
	}
	b.on = false
	block, _, err := burstTarget(b.roots, &b.session, uid, b.read)
	if err != nil || len(block) == 0 {
		block = b.block
	}
	var set unix.CPUSet
	for _, cpu := range block {
		set.Set(cpu)
	}
	setUnitAffinity(b.roots, b.unit, &set, uid)
}

// Active reports whether the burst is holding the device's CPUs.
func (b *CPUBurst) Active() bool { return b.on }

func burstTarget(roots burstRoots, session *ControlSession, uid uint32, read SessionRead) (block []int, unit string, err error) {
	if read == nil {
		return nil, "", ErrNoCPUBurst
	}
	raw, found, err := read()
	if err != nil || !found {
		return nil, "", ErrNoCPUBurst
	}
	var record struct {
		CPUs []int `json:"cpus"`
	}
	if json.Unmarshal(raw, &record) != nil || len(record.CPUs) == 0 {
		return nil, "", ErrNoCPUBurst
	}
	launch, err := readRunRecord(session, "run/launch.stdout", uid)
	if err != nil {
		return nil, "", ErrNoCPUBurst
	}
	name, ok := launchUnit(launch)
	if !ok {
		return nil, "", ErrNoCPUBurst
	}
	id := strconv.FormatUint(uint64(uid), 10)
	dir := filepath.Join(roots.cgroup, "user.slice", "user-"+id+".slice", "user@"+id+".service", "app.slice", name)
	if info, statErr := os.Stat(dir); statErr != nil || !info.IsDir() {
		return nil, "", ErrNoCPUBurst
	}
	return record.CPUs, dir, nil
}

// maxRunRecordBytes bounds a run record read for the hold.
const maxRunRecordBytes = 1 << 20

// readRunRecord reads one record of the session's run directory, hardened like the reference frame's location: the run is pinned
// under Endpoint.Root/runs by its cleaned absolute path with every directory on the way owned by the service user and not
// writable by others, and the record is opened without following a link or blocking, then must be a regular file of that user and
// at most maxRunRecordBytes. A FIFO or a link in its place is refused, never waited on. rel is a file name, or "dir/name" one
// level down.
func readRunRecord(session *ControlSession, rel string, uid uint32) ([]byte, error) {
	run, _, err := refFrameDir(session)
	if err != nil {
		return nil, err
	}
	defer func() { _ = run.Close() }()
	dir, name := run, rel
	if sub, file, nested := strings.Cut(rel, "/"); nested {
		subdir, openErr := openShotDirectory(run, sub, uid)
		if openErr != nil {
			return nil, openErr
		}
		defer func() { _ = subdir.Close() }()
		dir, name = subdir, file
	}
	fd, err := syscall.Openat(int(dir.Fd()), name, syscall.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK|syscall.O_CLOEXEC, 0)
	if err != nil {
		return nil, fmt.Errorf("open run record: %w", err)
	}
	file := os.NewFile(uintptr(fd), name)
	defer func() { _ = file.Close() }()
	var st syscall.Stat_t
	if syscall.Fstat(fd, &st) != nil || st.Mode&syscall.S_IFMT != syscall.S_IFREG || st.Uid != uid {
		return nil, errShotDirectory
	}
	data, err := io.ReadAll(io.LimitReader(file, maxRunRecordBytes+1))
	if err != nil || len(data) > maxRunRecordBytes {
		return nil, ErrNoCPUBurst
	}
	return data, nil
}

// launchUnit finds the systemd unit name the runner printed: {"unit": "ios-linux-app-...service"}.
func launchUnit(launch []byte) (string, bool) {
	key := []byte(`"unit"`)
	for rest := launch; ; {
		i := bytes.Index(rest, key)
		if i < 0 {
			return "", false
		}
		rest = rest[i+len(key):]
		colon := bytes.IndexByte(rest, ':')
		if colon < 0 {
			return "", false
		}
		value := bytes.TrimLeft(rest[colon+1:], " \t")
		if len(value) == 0 || value[0] != '"' {
			continue
		}
		end := bytes.IndexByte(value[1:], '"')
		if end < 0 {
			return "", false
		}
		if name := string(value[1 : 1+end]); unitRE.MatchString(name) && !strings.Contains(name, "..") {
			return strings.TrimSuffix(name, ".service") + ".service", true // the runner names it bare, as systemd-run --unit takes it
		}
	}
}

func cpuSetCovers(have *unix.CPUSet, want []int) bool {
	for cpu := 0; cpu < len(have)*64; cpu++ {
		if have.IsSet(cpu) && !slices.Contains(want, cpu) {
			return false
		}
	}
	return true
}

// setUnitAffinity allows every thread of every process of the unit that uid owns on set only.
func setUnitAffinity(roots burstRoots, unit string, set *unix.CPUSet, uid uint32) {
	raw, err := os.ReadFile(filepath.Join(unit, "cgroup.procs")) //nolint:gosec // the device's own unit cgroup
	if err != nil {
		return
	}
	for _, field := range strings.Fields(string(raw)) {
		pid, err := strconv.Atoi(field)
		if err != nil || !ownedBy(roots, pid, uid) {
			continue
		}
		tasks, err := os.ReadDir(filepath.Join(roots.proc, field, "task"))
		if err != nil {
			continue
		}
		for _, task := range tasks {
			tid, err := strconv.Atoi(task.Name())
			if err != nil {
				continue
			}
			var now unix.CPUSet
			if unix.SchedGetaffinity(tid, &now) == nil && now == *set {
				continue
			}
			_ = unix.SchedSetaffinity(tid, set)
		}
	}
}

func ownedBy(roots burstRoots, pid int, uid uint32) bool {
	info, err := os.Stat(filepath.Join(roots.proc, strconv.Itoa(pid)))
	if err != nil {
		return false
	}
	stat, ok := info.Sys().(*syscall.Stat_t)
	return ok && stat.Uid == uid
}
