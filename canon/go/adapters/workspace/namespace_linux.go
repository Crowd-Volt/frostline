package workspace

import (
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"sync/atomic"
	"time"

	"frostline/internal/devicecg"
	"frostline/internal/procfacts"
	"frostline/internal/sampler"
	"frostline/ports"

	"golang.org/x/sys/unix"
)

var errUnmaskedCoreIO = errors.New("private caller I/O is unavailable while a device process has an unmasked mount namespace")

// errViewUnmasked is a device thread's mount table judged not to cover the private root (not a read that failed): the one refusal
// checkSettled repeats.
var errViewUnmasked = fmt.Errorf("%w", errUnmaskedCoreIO)

// ProtectProcess makes the core process non-dumpable, so no other process of the box can read its memory.
func ProtectProcess() error {
	if err := unix.Prctl(unix.PR_SET_DUMPABLE, 0, 0, 0, 0); err != nil {
		return fmt.Errorf("disable dispatcher dumpability: %w", err)
	}
	return nil
}

// CheckNamespaces refuses private staging while a device process (a process of the core's account in a device launch unit) sees
// target through a mount namespace the core's mask does not cover: it could read what the core stages.
func CheckNamespaces(proc, target string, uid int, hidden HiddenThreads) error {
	launcher, err := readLauncherRecord()
	if err != nil {
		return err
	}
	host := filepath.Join(proc, "self")
	hostNS, err := os.Readlink(filepath.Join(host, "ns", "mnt"))
	if err != nil {
		return fmt.Errorf("identify dispatcher mount namespace: %w", err)
	}
	hostMounts, err := os.ReadFile(filepath.Join(host, "mountinfo")) //nolint:gosec // fixed procfs entry
	if err != nil {
		return fmt.Errorf("read dispatcher mount table: %w", err)
	}
	userNS, err := os.Readlink(filepath.Join(host, "ns", "user"))
	if err != nil {
		return fmt.Errorf("identify dispatcher user namespace: %w", err)
	}
	hostRoot, err := os.Stat(filepath.Join(host, "root"))
	if err != nil {
		return fmt.Errorf("identify dispatcher root: %w", err)
	}
	// cgroup.procs names processes as the dispatcher's pid namespace numbers them: a /proc of another one finds none of them.
	if self, linkErr := os.Readlink(host); linkErr == nil && self != strconv.Itoa(os.Getpid()) {
		return fmt.Errorf("%w: %s is not the dispatcher's pid namespace's (self is %s)", errUnmaskedCoreIO, proc, self)
	}
	var procMount unix.Statx_t
	statErr := unix.Statx(unix.AT_FDCWD, proc, 0, unix.STATX_MNT_ID, &procMount)
	if statErr == nil && procMount.Mask&unix.STATX_MNT_ID == 0 {
		statErr = errors.New("the kernel names no mount id")
	}
	if statErr != nil {
		return fmt.Errorf("%w: identify the mount of %s: %w", errUnmaskedCoreIO, proc, statErr)
	}
	gidMap, _ := os.ReadFile(filepath.Join(host, "gid_map")) //nolint:gosec // fixed procfs entry; unread, no gid= group is held
	var probe func(tid int) (uint64, bool, error)
	if why, invisible := procHides(hostMounts, strconv.FormatUint(procMount.Mnt_id, 10), gidMap, inGroup); why != "" {
		if !invisible || hidden == nil {
			return procHidesRefusal{proc: proc, why: why, invisible: invisible}
		}
		probe = taskAlive // hidepid=invisible shows a hidden thread as gone: its pidfd tells which it is
	}
	state := filepath.Dir(target)
	stateMount, ok := stateMountAt(hostMounts, state)
	if !ok {
		return errUnmaskedCoreIO
	}
	core := coreIOMountView{launcher: launcher, mounts: hostMounts, root: hostRoot, state: stateMount, mountNS: hostNS, userNS: userNS, initialMaps: fullIdentityMaps(host), coverage: mountCoverage(hostMounts, target)}
	processes, concealed, err := deviceProcesses(proc, uid, probe)
	if err != nil {
		return fmt.Errorf("%w: list the device processes: %w", errUnmaskedCoreIO, err)
	}
	defer core.tables.release()
	hiddenHeld := make(chan error, 1) // read beside the visible ones: with many devices up each half takes its time
	go func() { hiddenHeld <- core.holdHidden(concealed, target, hidden) }()
	visibleErr := core.holdVisible(proc, processes, target, uid)
	if hiddenErr := <-hiddenHeld; visibleErr == nil {
		return hiddenErr
	}
	return visibleErr
}

// holdVisible holds the threads of the device processes /proc shows the core.
func (core *coreIOMountView) holdVisible(proc string, processes []deviceProcess, target string, uid int) error {
	for _, process := range processes {
		group := filepath.Join(proc, strconv.Itoa(process.pid), "task")
		threads := make([]string, len(process.threads))
		for i, tid := range process.threads {
			threads[i] = filepath.Join(group, strconv.Itoa(tid))
		}
		if checkErr := checkDeviceProcess(filepath.Join(group, strconv.Itoa(process.pid)), threads, target, strconv.Itoa(uid), core); checkErr != nil {
			refusal := fmt.Errorf("check process %d for caller I/O: %w", process.pid, checkErr)
			if errors.Is(checkErr, errViewUnmasked) {
				return processRefused{refusal}
			}
			return refusal
		}
	}
	return nil
}

// procHidesRefusal is the refusal of a /proc whose options can hide a device process (procHides says why), in the words of the
// box's admin: the cause and its fix, and nothing about mount namespaces, which this box may never have had. The fix is
// hidepid=invisible, never "turn hidepid off": a team box's installer mounts /proc hidepid=invisible,gid=frostline-proc, and the
// core reads the processes that mount hides through the namespace service. invisible: the mount is that one, and this check had
// no namespace-service reader (only a check built without one). It is still the private-I/O refusal underneath (errors.Is
// errUnmaskedCoreIO), answered at once like before, and a ports.HostRefusal, so the verbs that stage a call's folders (test, device
// spawn, record) answer these words, not their own.
type procHidesRefusal struct {
	proc, why string
	invisible bool
}

func (e procHidesRefusal) Error() string {
	switch {
	case e.invisible:
		return fmt.Sprintf("%s is mounted with hidepid=invisible, and this check has no namespace service to read the processes it "+
			"hides (%s)", e.proc, e.why)
	case strings.HasPrefix(e.why, "hidepid="):
		return fmt.Sprintf("%s is mounted %s, which hides this account's device processes from Frostline. Frostline works with "+
			"/proc hidepid=invisible (what a team box mounts) or with no hidepid. Fix: on a team box, run the kit's installer again "+
			"(its team sync mounts /proc hidepid=invisible,gid=frostline-proc and writes the fstab line); on another box, sudo mount "+
			"--options-source=mtab -o remount,hidepid=invisible %s and use hidepid=invisible on the %s line of /etc/fstab.",
			e.proc, e.why, e.proc, e.proc)
	}
	return fmt.Sprintf("%s has mount options Frostline cannot check (%s); it needs a proc mount with hidepid=invisible or none",
		e.proc, e.why)
}

func (e procHidesRefusal) Unwrap() []error {
	return []error{errUnmaskedCoreIO, &ports.HostRefusal{Message: e.Error()}}
}

// procHides says how the procfs mounted at proc (mounts is the dispatcher's own table) can hide a live process of the dispatcher's
// account from it, or "" when it shows them all. The check finds every device thread in /proc and passes over one /proc says is
// gone; a procfs with hidepid answers "gone" (invisible) or a refusal (noaccess) for a process the reader may not ptrace-read,
// which a non-dumpable process of the reader's own account is: a device thread that made itself non-dumpable would pass unread.
// The mount is the one the path resolves to (mountID, from statx: a link or a folder inside a procfs leads to it). The mount's gid=
// group exempts its members from noaccess and invisible, not from ptraceable; the kernel prints that group as the initial user
// namespace numbers it (MEASURED, Linux 6.17 in a container: gid=60000 reads gid=1060000), so it is read back through the
// dispatcher's gid_map. A mount the table does not list (only a test's fixture table can omit it) or that is no procfs (a
// fixture tree) shows what its files show. invisible: the hiding is hidepid=invisible's, which shows a hidden thread as gone, so a
// thread pidfd tells a hidden live thread from a gone one and the namespace service can read it (HiddenThreads).
func procHides(mounts []byte, mountID string, gidMap []byte, member func(gid int) bool) (why string, invisible bool) {
	var row []string
	for line := range strings.SplitSeq(string(mounts), "\n") {
		if fields := strings.Fields(line); len(fields) >= 5 && fields[0] == mountID {
			row = fields
		}
	}
	if row == nil {
		return "", false
	}
	separator := slices.Index(row, "-")
	if separator < 0 || len(row) < separator+4 {
		return "an unreadable mount line", false
	}
	if row[separator+1] != "proc" {
		return "", false
	}
	hide, gid := "", -1
	for option := range strings.SplitSeq(row[separator+3], ",") {
		name, value, _ := strings.Cut(option, "=")
		switch name {
		case "hidepid":
			hide = value
		case "gid":
			parsed, err := strconv.Atoi(value)
			if err != nil {
				return "gid=" + value, false
			}
			gid = parsed
		}
	}
	switch hide {
	case "", "off", "0":
		return "", false
	case "noaccess", "1", "invisible", "2":
		if local, mapped := groupInside(gidMap, gid); mapped && member(local) {
			return "", false
		}
		return "hidepid=" + hide + ", and the dispatcher is not in its gid= group", hide == "invisible" || hide == "2"
	default:
		return "hidepid=" + hide, false
	}
}

// groupInside is the group the initial user namespace numbers gid, as a gid_map maps it into the reader's namespace.
func groupInside(gidMap []byte, gid int) (int, bool) {
	if gid < 0 {
		return 0, false
	}
	for line := range strings.SplitSeq(string(gidMap), "\n") {
		fields := strings.Fields(line)
		if len(fields) != 3 {
			continue
		}
		span := make([]int, 0, len(fields))
		for _, field := range fields {
			value, err := strconv.Atoi(field)
			if err != nil || value < 0 {
				return 0, false
			}
			span = append(span, value)
		}
		inside, outside, count := span[0], span[1], span[2]
		if gid >= outside && gid-outside < count {
			return inside + gid - outside, true
		}
	}
	return 0, false
}

// inGroup is the kernel's in_group_p for the dispatcher: its filesystem group (its effective one) or a supplementary group.
func inGroup(gid int) bool {
	if unix.Getegid() == gid {
		return true
	}
	groups, err := unix.Getgroups()
	return err == nil && slices.Contains(groups, gid)
}

// processRefused is a check that a device process's own view refused (errViewUnmasked): not the walk that lists the processes, and
// not a read of the process that failed.
type processRefused struct{ error }

func (r processRefused) Unwrap() error { return r.error }

// settleTime is how long checkSettled repeats a check a device process refused.
const settleTime = time.Second

// checkSettled is check, repeated while a device process refuses it, for at most settleTime: only a check that passes whole admits.
// A stand-in systemd has just started in a unit (the `enter` client a unit's ExecStopPost runs when a device stops, the clients
// `up` starts) is in the host's mount namespace until the namespace service vouches for it, a moment later (MEASURED, lab 7,
// 8 devices: an unvouched `enter` client, and test flow refused at once with exit 22 as another device went down). A process that
// stays unmasked still refuses, a second later, as a ports.HostBusy: the one refusal a later call may not meet. A walk that fails is
// not repeated (its member lists have their own reads).
func checkSettled(check func() error, wait func(time.Duration) error, now func() time.Time) error {
	pause := sampler.Doubling(sampler.Retry, 25*time.Millisecond, 400*time.Millisecond)
	end := now().Add(settleTime)
	for {
		err := check()
		var refused processRefused
		if !errors.As(err, &refused) {
			return err
		}
		next := pause.Next()
		if now().Add(next).After(end) || wait(next) != nil {
			return &ports.HostBusy{Err: err}
		}
	}
}

type coreIOMountView struct {
	launcher    *launcherRecord
	root        os.FileInfo
	mountNS     string
	userNS      string
	state       mountLocation
	mounts      []byte
	coverage    []string
	tables      mountTables
	initialMaps bool
}

// checkDeviceProcess holds the threads of one device process to the mask. Its account, and whether the namespace service
// vouches for it as a stand-in, are read once from its leader's status; a leader that is gone leaves each thread to its own.
func checkDeviceProcess(leader string, threads []string, target, uid string, core *coreIOMountView) error {
	held, gone := false, true
	err := inspectPinnedThread(leader, func(pinned string) error {
		status, err := os.ReadFile(filepath.Join(pinned, "status")) //nolint:gosec // fixed procfs entry in a numeric process directory
		if processGone(err) {
			return nil
		}
		if err != nil {
			return fmt.Errorf("read process credentials: %w", err)
		}
		gone = false
		// Only the core's own account is held to the mask: another account cannot reach the private root at all.
		service, err := runsAs(string(status), uid)
		held = service && (core.launcher == nil || !standInVouched(string(status)))
		return err
	})
	if err != nil {
		return err
	}
	if gone && (len(threads) != 1 || threads[0] != leader) {
		for _, thread := range threads {
			if checkErr := checkDeviceProcess(thread, []string{thread}, target, uid, core); checkErr != nil {
				return checkErr
			}
		}
	}
	if !held {
		return nil
	}
	for _, thread := range threads {
		err := inspectPinnedThread(thread, func(pinned string) error {
			err := core.hold(pinned, target)
			if err != nil && excused(pinned) {
				return nil
			}
			return err
		})
		if err != nil {
			return fmt.Errorf("thread %s: %w", filepath.Base(thread), err)
		}
	}
	return nil
}

// runsAs says whether any of the four user IDs a /proc status text holds is uid. A status that says none refuses.
func runsAs(status, uid string) (bool, error) {
	service, seen := false, false
	for line := range strings.SplitSeq(status, "\n") {
		fields, ok := strings.CutPrefix(line, "Uid:")
		if !ok {
			continue
		}
		seen = true
		ids := strings.Fields(fields)
		if len(ids) != 4 {
			return false, errUnmaskedCoreIO
		}
		service = service || slices.Contains(ids, uid)
	}
	if !seen {
		return false, errUnmaskedCoreIO
	}
	return service, nil
}

// excused is a thread the mask check refused that is no live device thread after all: it exited, it is a zombie, or its number
// now names a process outside every device unit.
func excused(dir string) bool {
	status, err := os.ReadFile(filepath.Join(dir, "status")) //nolint:gosec // fixed procfs entry in a numeric process directory
	if err != nil {
		return processGone(err)
	}
	if strings.HasPrefix(statusField(string(status), "State:"), "Z ") {
		return true
	}
	cgroup, err := os.ReadFile(filepath.Join(dir, "cgroup")) //nolint:gosec // fixed procfs entry in a numeric process directory
	if err != nil {
		return processGone(err)
	}
	return !devicecg.InText(string(cgroup))
}

func inspectPinnedThread(dir string, inspect func(string) error) (result error) {
	// A plain descriptor, not an os.File: a check pins hundreds of threads and polls none of them.
	peer, err := unix.Open(dir, unix.O_RDONLY|unix.O_CLOEXEC, 0)
	if processGone(err) {
		return nil
	}
	if err != nil {
		return fmt.Errorf("pin process directory: %w", err)
	}
	defer func() { _ = unix.Close(peer) }()
	// Proc entries reached through this directory fd belong to the original
	// task even if the numeric TID is reused during the inspection.
	dir = "/proc/self/fd/" + strconv.Itoa(peer)
	defer func() {
		if result != nil {
			if _, statErr := os.Stat(filepath.Join(dir, "status")); processGone(statErr) {
				result = nil
			}
		}
	}()
	return inspect(dir)
}

// hold refuses a live thread of a device process whose view of the private root the mask does not cover.
func (core *coreIOMountView) hold(dir, target string) error {
	if core.launcher != nil {
		return core.launcher.hold(&core.tables, dir, target)
	}
	ns, nsErr := os.Readlink(filepath.Join(dir, "ns", "mnt"))
	if errors.Is(nsErr, unix.ESRCH) {
		return nil
	}
	if nsErr == nil && ns == core.mountNS {
		return nil
	}
	table, err := core.tables.read(dir)
	if processGone(err) || errors.Is(err, unix.EINVAL) {
		return nil // exited: a zombie holds no mount namespace, and a task in its exit path (still R, D or X) answers EINVAL
	}
	if err != nil {
		return fmt.Errorf("%w: read process mount table: %w", errUnmaskedCoreIO, err)
	}
	mounts, state := table.mounts, filepath.Dir(target)
	// Overlay layers can expose the host tree without sharing its mount
	// device number. FUSE, NFS, 9p and virtiofs remain root-only residuals:
	// nsguard does not create them and mountinfo cannot identify their backing.
	if overlayUsesState(mounts, state) {
		return errViewUnmasked
	}
	userNS, userErr := os.Readlink(filepath.Join(dir, "ns", "user"))
	if errors.Is(userErr, unix.ESRCH) {
		return nil
	}
	sameUserNS := userErr == nil && userNS == core.userNS
	if hasCoreIOMask(mounts, target) {
		// Runtime resources are bind-mounted elsewhere under state. A
		// sibling bind cannot expose the masked core I/O subtree.
		if !maskReachesRoot(mounts, target) || core.hasPrivateMountAlias(mounts, target) {
			return errViewUnmasked
		}
		// A nondumpable resident conceals its namespace symlinks. Without
		// initial-namespace privileges its descendants cannot install full
		// identity UID and GID maps in a separate user namespace.
		if sameUserNS || (errors.Is(userErr, unix.EACCES) && core.initialMaps && fullIdentityMaps(dir)) {
			return nil
		}
		return errViewUnmasked
	}
	// Nondumpable host supervisors deny ns/mnt. Kernel mount IDs distinguish
	// cloned mounts even when their filesystem and mount point match. Compare
	// the root and every mount covering the target, including stacked mounts.
	// Unrelated device mounts may appear after the host snapshot.
	if errors.Is(nsErr, unix.EACCES) && len(core.coverage) != 0 &&
		slices.Equal(core.coverage, mountCoverage(mounts, target)) &&
		!core.hasPrivateMountAlias(mounts, target) {
		return nil
	}
	if !sameUserNS || stateHasMountAlias(mounts, state, core.state) {
		return errViewUnmasked
	}
	differentRoot, absent := stateAbsentInProcessRoot(dir, state, core.root, os.OpenRoot)
	if differentRoot || !absent {
		return errViewUnmasked
	}
	return nil
}

func (core *coreIOMountView) hasPrivateMountAlias(mounts []byte, target string) bool {
	// The caller already proved the enclosing state mount exists.
	private, _ := stateMountAt(core.mounts, target)
	return stateHasMountAlias(mounts, target, private)
}

func fullIdentityMaps(dir string) bool {
	for _, name := range []string{"uid_map", "gid_map"} {
		data, err := os.ReadFile(filepath.Join(dir, name)) //nolint:gosec // fixed procfs entry beneath a pinned task
		if err != nil || !fullIdentityMap(data) {
			return false
		}
	}
	return true
}

func fullIdentityMap(data []byte) bool {
	line := strings.TrimSuffix(string(data), "\n")
	if strings.ContainsAny(line, "\r\n") {
		return false
	}
	fields := strings.Fields(line)
	return len(fields) == 3 && fields[0] == "0" && fields[1] == "0" && fields[2] == "4294967295"
}

func processGone(err error) bool {
	return errors.Is(err, os.ErrNotExist) || errors.Is(err, unix.ESRCH)
}

// Only a process sharing our root can prove absence this way. A chroot
// can hide the absolute path while retaining an outside working directory.
func stateAbsentInProcessRoot(dir, state string, host os.FileInfo, open func(string) (*os.Root, error)) (differentRoot, absent bool) {
	root, err := open(filepath.Join(dir, "root"))
	if errors.Is(err, unix.ESRCH) {
		return false, true
	}
	if errors.Is(err, os.ErrNotExist) {
		_, statErr := os.Stat(dir)
		return false, processGone(statErr)
	}
	if err != nil {
		return false, false
	}
	defer func() { _ = root.Close() }()
	info, err := root.Stat(".")
	if err != nil || !os.SameFile(info, host) {
		return true, false
	}
	name := strings.TrimPrefix(state, "/")
	if name == "" {
		return false, false
	}
	_, err = root.Stat(name)
	return false, errors.Is(err, os.ErrNotExist) || errors.Is(err, unix.ENOTDIR)
}

type mountLocation struct {
	device string
	root   string
	point  string
}

var mountinfoUnescape = //nolint:gochecknoglobals // a fixed replacer
strings.NewReplacer(`\134`, `\`, `\040`, " ", `\011`, "\t", `\012`, "\n")

func mountLocationFromLine(line string) (mountLocation, bool) {
	fields := strings.Fields(line)
	if len(fields) < 6 {
		return mountLocation{}, false
	}
	return mountLocation{device: fields[2], root: mountinfoUnescape.Replace(fields[3]), point: mountinfoUnescape.Replace(fields[4])}, true
}

func relativeMountPath(base, path string) (string, bool) {
	if base == path {
		return "", true
	}
	return strings.CutPrefix(path, strings.TrimSuffix(base, "/")+"/")
}

// mountCoverage keeps all rows covering target, including each mount ID and
// parent ID. Without the root row the view cannot identify the host namespace.
func mountCoverage(mounts []byte, target string) []string {
	var coverage []string
	root := false
	for line := range strings.SplitSeq(string(mounts), "\n") {
		mount, ok := mountLocationFromLine(line)
		if !ok {
			continue
		}
		if _, covers := relativeMountPath(mount.point, target); covers {
			coverage = append(coverage, line)
			root = root || mount.point == "/"
		}
	}
	if !root {
		return nil
	}
	slices.Sort(coverage)
	return coverage
}

// stateMountAt records the filesystem-relative location of the configured
// state directory, including when the host itself uses a bind mount.
func stateMountAt(mounts []byte, state string) (mountLocation, bool) {
	var best mountLocation
	for _, line := range strings.Split(string(mounts), "\n") {
		mount, ok := mountLocationFromLine(line)
		if !ok {
			continue
		}
		if _, inside := relativeMountPath(mount.point, state); inside && len(mount.point) >= len(best.point) {
			best = mount
		}
	}
	relative, ok := relativeMountPath(best.point, state)
	if !ok || best.device == "" {
		return mountLocation{}, false
	}
	best.root = filepath.Join(best.root, relative)
	return best, true
}

func stateHasMountAlias(mounts []byte, state string, host mountLocation) bool {
	for _, line := range strings.Split(string(mounts), "\n") {
		mount, ok := mountLocationFromLine(line)
		if !ok || mount.device != host.device {
			continue
		}
		if relative, covered := relativeMountPath(mount.root, host.root); covered {
			if filepath.Join(mount.point, relative) != state {
				return true
			}
		} else if relative, inside := relativeMountPath(host.root, mount.root); inside {
			if mount.point != filepath.Join(state, relative) {
				return true
			}
		}
	}
	return false
}

var mountinfoEscape = //nolint:gochecknoglobals // a fixed replacer
strings.NewReplacer(`\`, `\134`, " ", `\040`, "\t", `\011`, "\n", `\012`)

func hasCoreIOMask(mounts []byte, target string) bool {
	target = mountinfoEscape.Replace(target)
	found := false
	for _, line := range strings.Split(string(mounts), "\n") {
		fields := strings.Fields(line)
		if len(fields) < 6 || fields[4] != target {
			continue
		}
		_, fs, ok := strings.Cut(line, " - ")
		filesystem := strings.Fields(fs)
		if found || !ok || len(filesystem) != 3 || fields[3] != "/" ||
			filesystem[0] != "tmpfs" || filesystem[1] != "frostline-nsguard" {
			return false
		}
		opts := "," + fields[5] + ","
		for _, flag := range []string{",ro,", ",nosuid,", ",nodev,", ",noexec,"} {
			if !strings.Contains(opts, flag) {
				return false
			}
		}
		found = true
	}
	return found
}

// maskReachesRoot disqualifies mount stacks with an ancestor of target
// outside the mask's own parent chain.
func maskReachesRoot(mounts []byte, target string) bool {
	parents := make(map[string]string)
	var maskID string
	for line := range strings.SplitSeq(string(mounts), "\n") {
		fields := strings.Fields(line)
		if len(fields) < 6 {
			continue
		}
		point := mountinfoUnescape.Replace(fields[4])
		if _, covers := relativeMountPath(point, target); !covers {
			continue
		}
		parents[fields[0]] = fields[1]
		if point == target {
			maskID = fields[0]
		}
	}
	for id := maskID; id != ""; {
		parent := parents[id]
		delete(parents, id)
		id = parent
	}
	return len(parents) == 0
}

var overlayUnescape = //nolint:gochecknoglobals // a fixed replacer
strings.NewReplacer(
	`\134`, `\`, `\040`, " ", `\011`, "\t", `\012`, "\n", `\054`, ",", `\072`, ":",
)

func overlayUsesState(mounts []byte, state string) bool {
	for line := range strings.SplitSeq(string(mounts), "\n") {
		_, tail, ok := strings.Cut(line, " - ")
		if !ok || !strings.HasPrefix(tail, "overlay ") {
			continue
		}
		fields := strings.Fields(tail)
		if len(fields) != 3 {
			return true
		}
		for opt := range strings.SplitSeq(fields[2], ",") {
			key, value, _ := strings.Cut(opt, "=")
			switch key {
			case "lowerdir":
				if lowerLayersUseState(value, state) {
					return true
				}
			case "lowerdir+", "datadir+", "upperdir", "workdir":
				if overlayLayerUsesState(overlayUnescape.Replace(value), state) {
					return true
				}
			}
		}
	}
	return false
}

// Legacy lowerdir uses colon separators and backslash escapes within each
// path. Decode the mount table's outer escapes before honoring the inner ones.
var legacyOverlayUnescape = //nolint:gochecknoglobals // a fixed replacer
strings.NewReplacer(
	`\134`, `\`, `\040`, " ", `\011`, "\t", `\012`, "\n", `\054`, ",", `\072`, `\:`,
)

func lowerLayersUseState(value, state string) bool {
	value = legacyOverlayUnescape.Replace(value)
	var layer strings.Builder
	for index := 0; index < len(value); index++ {
		switch value[index] {
		case '\\':
			index++
			if index == len(value) {
				return true
			}
			layer.WriteByte(value[index])
		case ':':
			if layer.Len() > 0 && overlayLayerUsesState(layer.String(), state) {
				return true
			}
			layer.Reset()
		default:
			layer.WriteByte(value[index])
		}
	}
	return overlayLayerUsesState(layer.String(), state)
}

func overlayLayerUsesState(layer, state string) bool {
	if !filepath.IsAbs(layer) {
		return true
	}
	layer = filepath.Clean(layer)
	_, containsState := relativeMountPath(layer, state)
	_, insideState := relativeMountPath(state, layer)
	return containsState || insideState
}

// userNamespaceRecord is the file the user-namespace launcher writes inside its holder namespace, and nowhere else.
var userNamespaceRecord = "/etc/frostline/userns.json" //nolint:gochecknoglobals // a test points it elsewhere

// launcherRecord is what the launcher says about the namespace the core runs in.
type launcherRecord struct {
	RealState string `json:"real_state"` // the state folder's real path: the launcher binds it at the in-namespace state path
}

// readLauncherRecord returns nil when the core does not run in a launcher namespace. A record that cannot be read or understood
// refuses private staging: the core cannot tell which namespace it is in.
func readLauncherRecord() (*launcherRecord, error) {
	data, err := os.ReadFile(userNamespaceRecord)
	if errors.Is(err, os.ErrNotExist) {
		return nil, nil //nolint:nilnil // no launcher namespace
	}
	if err != nil {
		return nil, fmt.Errorf("%w: read the launcher's record: %w", errUnmaskedCoreIO, err)
	}
	var rec launcherRecord
	if json.Unmarshal(data, &rec) != nil || !filepath.IsAbs(rec.RealState) || filepath.Clean(rec.RealState) != rec.RealState {
		return nil, fmt.Errorf("%w: the launcher's record has no real state folder", errUnmaskedCoreIO)
	}
	return &rec, nil
}

// standInRoot is where the namespace service (root) vouches for the stand-ins of the processes it starts for a unit: the client of a
// unit's `supervise` or `enter`, and the supervisor's own `tree` client. A stand-in is in the unit's cgroup and the host's mount
// namespace by construction (systemd starts it there); the process it stands for is masked inside the account's namespace.
const standInRootDefault = "/run/frostline-nsd/standin"

// standInPaths is {vouch folder, procfs root}; only a test points it elsewhere (atomically: other tests run in parallel).
var standInPaths atomic.Pointer[[2]string] //nolint:gochecknoglobals // a test points it elsewhere

func standInLocations() (string, string) {
	if p := standInPaths.Load(); p != nil {
		return p[0], p[1]
	}
	return standInRootDefault, "/proc"
}

// standInVouched reports whether the service wrote this process's start time under this account's folder: the file is root's, so
// only the service can vouch, and a reused pid has another start time. status is the thread's /proc status (its Tgid names the process).
func standInVouched(status string) bool {
	tgid := ""
	for line := range strings.SplitSeq(status, "\n") {
		if value, ok := strings.CutPrefix(line, "Tgid:"); ok {
			tgid = strings.TrimSpace(value)
		}
	}
	if _, err := strconv.ParseUint(tgid, 10, 32); err != nil {
		return false
	}
	_, procRoot := standInLocations()
	stat, err := os.ReadFile(filepath.Join(procRoot, tgid, "stat")) //nolint:gosec // fixed procfs entry
	if err != nil {
		return false
	}
	_, after, found := strings.Cut(string(stat), ") ")
	if !found {
		return false
	}
	fields := strings.Fields(after)
	return len(fields) > 19 && vouchedStandIn(tgid, fields[19])
}

// vouchedStandIn reports whether the service vouched for process tgid started at start (field 22 of its stat).
func vouchedStandIn(tgid, start string) bool {
	if _, err := strconv.ParseUint(tgid, 10, 32); err != nil || start == "" {
		return false
	}
	vouchRoot, _ := standInLocations()
	vouch, err := os.ReadFile(filepath.Join(vouchRoot, strconv.Itoa(os.Getuid()), tgid)) //nolint:gosec // the account's own folder under the service's
	return err == nil && strings.TrimSpace(string(vouch)) == start
}

// hold holds a device thread to the launcher's masks. The namespace service builds a mount namespace for the account (no
// user namespace), so the core can read every mount table of its own account's processes. What the service guarantees: every
// process of a launch tree has, in its own mount table, exactly one tmpfs mask (frostline-nsguard) at core-io under both paths of
// the state, and holds no capability. The exceptions are the stand-ins systemd starts in the unit's cgroup (the clients of
// `supervise`, `tree` and `enter`): the service vouches for them by name and start time (standInVouched). A thread whose mount
// table the core cannot read refuses. Making itself non-dumpable does not hide a thread while /proc has no hidepid (CheckNamespaces
// refuses a /proc whose hidepid could, procHides): mountinfo is
// world-readable whatever the dumpability (the ns links, root, cwd, fd and memory are what close), so every live thread of the
// account is read (MEASURED, lab 7, kernel 7.0: 293 of 293 device threads, 15 of them non-dumpable; SEC-caller-01).
func (l *launcherRecord) hold(tables *mountTables, dir, target string) error {
	table, err := tables.read(dir)
	if processGone(err) || errors.Is(err, unix.EINVAL) {
		return nil
	}
	if err != nil {
		return fmt.Errorf("%w: read process mount table: %w", errUnmaskedCoreIO, err)
	}
	if table.masked == nil {
		masked := l.masks(table.mounts, target)
		table.masked = &masked
	}
	if !*table.masked {
		return errViewUnmasked
	}
	return nil
}

// places are the private root under both paths of the state.
func (l *launcherRecord) places(target string) []string {
	return []string{target, filepath.Join(l.RealState, "core-io")}
}

// masks says whether a mount table carries the launcher's masks: exactly one tmpfs mask at core-io under both paths of the state,
// reaching the table's root. It judges by the rows whose mount point is one of these places or lies above one and by no other, so it
// says the same of a whole table and of those rows alone, which is all holdHidden asks the namespace service for.
func (l *launcherRecord) masks(mounts []byte, target string) bool {
	for _, at := range l.places(target) {
		if !hasCoreIOMask(mounts, at) || !maskReachesRoot(mounts, at) {
			return false
		}
	}
	return true
}

// HiddenThreads reads the device threads that a procfs with hidepid=invisible hides from the core (non-dumpable threads of the core's
// own account: hidepid hides what the reader may not ptrace-read), each named by its thread id and pidfs inode, through the namespace
// service (hostfacts.FactsLink.View): one answer for each of tasks, in their order, its mount table at least with every row whose
// mount point is a folder in over or lies above one. Gone is one the service has no live task of the core's account for: it ended, or
// it is another account's.
type HiddenThreads func(tasks []procfacts.Task, over []string) ([]procfacts.Seen, error)

// hiddenTask is a device thread /proc showed as gone while a pidfd of it said it lives: hidepid hides it.
type hiddenTask struct {
	ino uint64
	tid int
}

// pidfdThread is PIDFD_THREAD (linux/pidfd.h): pidfd_open of any task, a thread too (Linux 6.9).
const pidfdThread = unix.O_EXCL

// taskAlive pins the task tid by a thread pidfd: its pidfs inode, or alive false when no task has that id.
func taskAlive(tid int) (ino uint64, alive bool, err error) {
	fd, err := unix.PidfdOpen(tid, pidfdThread)
	if errors.Is(err, unix.ESRCH) {
		return 0, false, nil
	}
	if err != nil {
		return 0, false, fmt.Errorf("pin thread %d: %w", tid, err)
	}
	defer func() { _ = unix.Close(fd) }()
	var st unix.Stat_t
	if err := unix.Fstat(fd, &st); err != nil {
		return 0, false, fmt.Errorf("pin thread %d: %w", tid, err)
	}
	return st.Ino, true, nil
}

// holdHidden holds the device threads hidepid hides to the mask, every one of them, on answers read for this check alone.
func (core *coreIOMountView) holdHidden(concealed []hiddenTask, target string, hidden HiddenThreads) error {
	if len(concealed) == 0 {
		return nil
	}
	tasks := make([]procfacts.Task, len(concealed))
	for i, task := range concealed {
		tasks[i] = procfacts.Task{Pid: int32(task.tid), Ino: task.ino} //nolint:gosec // a thread id
	}
	over := []string{target}
	if core.launcher != nil {
		over = core.launcher.places(target)
	}
	seen, err := hidden(tasks, over)
	if err != nil {
		return fmt.Errorf("%w: read %d hidden threads: %w", errUnmaskedCoreIO, len(tasks), err)
	}
	if len(seen) != len(tasks) {
		return fmt.Errorf("%w: %d hidden threads were read as %d", errUnmaskedCoreIO, len(tasks), len(seen))
	}
	for i := range seen {
		if err := core.holdSeen(concealed[i].tid, &seen[i], target); err != nil {
			return err
		}
	}
	return nil
}

// holdSeen holds a device thread hidepid hides to the mask as checkDeviceProcess holds a visible one, on what the namespace
// service read of it: an answer means all of its ids are the core account's (so it is held), unless it is a zombie, no longer in
// a device unit, or a stand-in the service vouches for; its mount table must carry the launcher's masks. A thread the service
// cannot read refuses, and so does one outside a launcher namespace (only the launcher's masks can be read from a mount table).
func (core *coreIOMountView) holdSeen(tid int, facts *procfacts.Seen, target string) error {
	if facts.Gone || facts.State == "Z" || !devicecg.InText("0::"+facts.Cgroup+"\n") {
		return nil
	}
	if core.launcher == nil {
		return fmt.Errorf("%w: thread %d is hidden from the dispatcher outside a launcher namespace", errUnmaskedCoreIO, tid)
	}
	if vouchedStandIn(strconv.Itoa(int(facts.Tgid)), facts.Start) {
		return nil
	}
	if !core.launcher.masks([]byte(facts.Mountinfo), target) {
		return processRefused{fmt.Errorf("thread %d: %w", tid, errViewUnmasked)}
	}
	return nil
}
