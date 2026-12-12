package hostfacts

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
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
	text, _, ok := readSwitchFile(roots)
	return ok && text == "1"
}

// readSwitchFile reads the admin's switch file roots.optIn: its trimmed text, false when there is none to trust. A link is not
// followed and a FIFO does not block; the file must be a regular file owned by root (the admin) of at most 16 bytes: a larger one
// is not a switch. writable says whether its group or others may write it.
func readSwitchFile(roots burstRoots) (text string, writable, ok bool) {
	fd, err := syscall.Open(roots.optIn, syscall.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK|syscall.O_CLOEXEC, 0)
	if err != nil {
		return "", false, false
	}
	file := os.NewFile(uintptr(fd), filepath.Base(roots.optIn))
	defer func() { _ = file.Close() }()
	var st syscall.Stat_t
	if syscall.Fstat(fd, &st) != nil || st.Mode&syscall.S_IFMT != syscall.S_IFREG || st.Uid != roots.optInOwner || st.Size > 16 {
		return "", false, false
	}
	var buf [16]byte
	n, _ := file.Read(buf[:])
	return strings.TrimSpace(string(buf[:n])), st.Mode&0o022 != 0, true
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
	hold    context.Context //nolint:containedctx // the verb's, without its cancel: End runs after the verb
	session ControlSession
	on      bool
}

// BeginCPUBurst widens the processes of the session's device unit to every CPU this process may use. It returns an inactive
// burst and ErrNoCPUBurst when the device already has every CPU, has no budget record, or its unit is not found. Only
// processes of the service user are touched. Off unless opted in (cpuBurstEnabled). The hold outlives the verb ctx belongs to:
// its reads keep ctx's values, not its cancel.
func BeginCPUBurst(ctx context.Context, session *ControlSession, uid uint32, read SessionRead) (CPUBurst, error) {
	return beginCPUBurst(context.WithoutCancel(ctx), hostRoots(), session, uid, read)
}

// SessionRead reads the session record of the burst's device from the session store.
type SessionRead func() (doc []byte, found bool, err error)

func beginCPUBurst(hold context.Context, roots burstRoots, session *ControlSession, uid uint32, read SessionRead) (CPUBurst, error) {
	if !cpuBurstEnabled(roots) {
		return CPUBurst{}, ErrNoCPUBurst
	}
	block, unit, err := burstTarget(hold, roots, session, uid, read)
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
	return CPUBurst{session: *session, unit: unit, roots: roots, block: block, read: read, hold: hold, on: true}, nil
}

// End puts the unit back on the device's block as the session record names it now, or on the block it had when the hold began
// when the record cannot be read (the device is never left wide for want of a read). It is safe to call twice.
func (b *CPUBurst) End(uid uint32) {
	if !b.on {
		return
	}
	b.on = false
	block, _, err := burstTarget(b.hold, b.roots, &b.session, uid, b.read)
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

func burstTarget(_ context.Context, roots burstRoots, session *ControlSession, uid uint32, read SessionRead) (block []int, unit string, err error) {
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
	name, ok := ownLaunchUnit(session) // SEC-2668 LOW-1: the session record's unit, never run/launch.stdout's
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

// readLaunchRecord reads the launcher's stdout of the session's run (run/launch.stdout, which the device can write): the run is a
// direct child of Endpoint.Root/runs by its clean absolute path, and the file is read by readDeviceFile's rules, at most
// maxRunRecordBytes.
func readLaunchRecord(ctx context.Context, session *ControlSession, uid uint32) ([]byte, error) {
	if !inRuns(session.Endpoint.Root, session.Run) {
		return nil, ErrRefLocation
	}
	return readDeviceFile(ctx, session.Endpoint.Root, uid, filepath.Join(session.Run, "run", "launch.stdout"), maxRunRecordBytes)
}

// ownLaunchUnit is the systemd unit of the session's own launch, as frostline_core.launch_unit has it: the unit
// the supervisor recorded (ControlSession.Unit), once launch.py made its controller (ownController), with ".service". Never what
// run/launch.stdout, which the device can write, names.
func ownLaunchUnit(session *ControlSession) (string, bool) {
	if _, ok := ownController(session.Endpoint.Root, session.Unit); !ok {
		return "", false
	}
	return session.Unit + ".service", true
}

// ownController is the controller folder of the launch unit unit under the state folder state, as
// frostline_launch.launch_controller has it: launch.py makes STATE/controller-runs/app-h85-I-<the unit's suffix> (before
// systemd-run) from the unit the supervisor recorded, so it is derived from that unit (frostline_unit.NAME in full), never read
// from run/launch.stdout. A folder and no link on the way, else none.
func ownController(state, unit string) (string, bool) {
	if !launchUnitName.MatchString(unit) || !filepath.IsAbs(state) {
		return "", false
	}
	controllers := filepath.Join(state, "controller-runs")
	ctl := filepath.Join(controllers, "app-h85-I-"+strings.TrimPrefix(unit, launchUnitPrefix))
	for _, dir := range []string{controllers, ctl} {
		if info, err := os.Lstat(dir); err != nil || !info.IsDir() { // Lstat: a link is not the folder
			return "", false
		}
	}
	return ctl, true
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
