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

	"frostline/internal/devicecg"

	"golang.org/x/sys/unix"
)

var errUnmaskedCoreIO = errors.New("private caller I/O is unavailable while a device process has an unmasked mount namespace")

// ProtectProcess makes the core process non-dumpable, so no other process of the box can read its memory.
func ProtectProcess() error {
	if err := unix.Prctl(unix.PR_SET_DUMPABLE, 0, 0, 0, 0); err != nil {
		return fmt.Errorf("disable dispatcher dumpability: %w", err)
	}
	return nil
}

// CheckNamespaces refuses private staging while a device process (a process of the core's account in a device launch unit) sees
// target through a mount namespace the core's mask does not cover: it could read what the core stages.
func CheckNamespaces(proc, target string, uid int) error {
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
	pids, err := os.ReadDir(proc)
	if err != nil {
		return fmt.Errorf("list processes for caller I/O: %w", err)
	}
	userNS, err := os.Readlink(filepath.Join(host, "ns", "user"))
	if err != nil {
		return fmt.Errorf("identify dispatcher user namespace: %w", err)
	}
	hostRoot, err := os.Stat(filepath.Join(host, "root"))
	if err != nil {
		return fmt.Errorf("identify dispatcher root: %w", err)
	}
	state := filepath.Dir(target)
	stateMount, ok := stateMountAt(hostMounts, state)
	if !ok {
		return errUnmaskedCoreIO
	}
	core := coreIOMountView{launcher: launcher, mounts: hostMounts, root: hostRoot, state: stateMount, mountNS: hostNS, userNS: userNS, initialMaps: fullIdentityMaps(host), coverage: mountCoverage(hostMounts, target)}
	uidText := strconv.Itoa(uid)
	for _, pid := range pids {
		if _, parseErr := strconv.ParseUint(pid.Name(), 10, 32); parseErr != nil {
			continue
		}
		group := filepath.Join(proc, pid.Name(), "task")
		threads, listErr := os.ReadDir(group)
		if processGone(listErr) {
			continue
		}
		if listErr != nil {
			return fmt.Errorf("list process threads: %w", listErr)
		}
		for _, thread := range threads {
			if _, parseErr := strconv.ParseUint(thread.Name(), 10, 32); parseErr != nil {
				continue
			}
			dir := filepath.Join(group, thread.Name())
			if checkErr := checkCoreIOProcess(dir, target, uidText, &core); checkErr != nil {
				return fmt.Errorf("check process %s thread %s for caller I/O: %w", pid.Name(), thread.Name(), checkErr)
			}
		}
	}
	return nil
}

type coreIOMountView struct {
	launcher    *launcherRecord
	root        os.FileInfo
	mountNS     string
	userNS      string
	state       mountLocation
	mounts      []byte
	coverage    []string
	initialMaps bool
}

func checkCoreIOProcess(dir, target, uid string, core *coreIOMountView) error {
	return inspectPinnedThread(dir, func(pinned string) error {
		return inspectCoreIOProcess(pinned, target, uid, core)
	})
}

func inspectPinnedThread(dir string, inspect func(string) error) (result error) {
	peer, err := os.Open(dir) //nolint:gosec // thread directory under procfs
	if processGone(err) {
		return nil
	}
	if err != nil {
		return fmt.Errorf("pin process directory: %w", err)
	}
	defer func() { _ = peer.Close() }()
	// Proc entries reached through this directory fd belong to the original
	// task even if the numeric TID is reused during the inspection.
	dir = fmt.Sprintf("/proc/self/fd/%d", peer.Fd())
	defer func() {
		if result != nil {
			if _, statErr := os.Stat(filepath.Join(dir, "status")); processGone(statErr) {
				result = nil
			}
		}
	}()
	return inspect(dir)
}

func inspectCoreIOProcess(dir, target, uid string, core *coreIOMountView) error {
	status, err := os.ReadFile(filepath.Join(dir, "status")) //nolint:gosec // fixed procfs entry in a numeric process directory
	if processGone(err) {
		return nil // the process exited while /proc was being enumerated
	}
	if err != nil {
		return fmt.Errorf("read process credentials: %w", err)
	}
	service, seenUID, zombie := false, false, false
	for _, line := range strings.Split(string(status), "\n") {
		if fields, ok := strings.CutPrefix(line, "State:"); ok {
			zombie = strings.HasPrefix(strings.TrimSpace(fields), "Z ")
		}
		if fields, ok := strings.CutPrefix(line, "Uid:"); ok {
			seenUID = true
			ids := strings.Fields(fields)
			if len(ids) != 4 {
				return errUnmaskedCoreIO
			}
			for _, id := range ids {
				service = service || id == uid
			}
		}
	}
	if !seenUID {
		return errUnmaskedCoreIO
	}
	if !service || zombie {
		return nil
	}
	// Only a device's own processes are held to the mask. The account's other processes (its shell, its session manager, the core's
	// steps) are the account itself: they read what the core stages as the account may. A device tree is the one thing in the
	// account the core keeps its staging from, and every process of one runs in a device launch unit.
	cgroup, cgErr := os.ReadFile(filepath.Join(dir, "cgroup")) //nolint:gosec // fixed procfs entry in a numeric process directory
	if processGone(cgErr) {
		return nil
	}
	if cgErr != nil {
		return fmt.Errorf("%w: read process cgroup: %w", errUnmaskedCoreIO, cgErr)
	}
	if !devicecg.InText(string(cgroup)) {
		return nil
	}
	if core.launcher != nil {
		return core.launcher.inspect(dir, string(status), target)
	}
	ns, nsErr := os.Readlink(filepath.Join(dir, "ns", "mnt"))
	if errors.Is(nsErr, unix.ESRCH) {
		return nil
	}
	if nsErr == nil && ns == core.mountNS {
		return nil
	}
	mounts, err := os.ReadFile(filepath.Join(dir, "mountinfo")) //nolint:gosec // fixed procfs entry in a numeric process directory
	if processGone(err) || errors.Is(err, unix.EINVAL) {
		return nil // exited: a zombie holds no mount namespace, and a task in its exit path (still R, D or X) answers EINVAL
	}
	if err != nil {
		return fmt.Errorf("%w: read process mount table: %w", errUnmaskedCoreIO, err)
	}
	state := filepath.Dir(target)
	// Overlay layers can expose the host tree without sharing its mount
	// device number. FUSE, NFS, 9p and virtiofs remain root-only residuals:
	// nsguard does not create them and mountinfo cannot identify their backing.
	if overlayUsesState(mounts, state) {
		return errUnmaskedCoreIO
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
			return errUnmaskedCoreIO
		}
		// A nondumpable resident conceals its namespace symlinks. Without
		// initial-namespace privileges its descendants cannot install full
		// identity UID and GID maps in a separate user namespace.
		if sameUserNS || (errors.Is(userErr, unix.EACCES) && core.initialMaps && fullIdentityMaps(dir)) {
			return nil
		}
		return errUnmaskedCoreIO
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
		return errUnmaskedCoreIO
	}
	differentRoot, absent := stateAbsentInProcessRoot(dir, state, core.root, os.OpenRoot)
	if differentRoot || !absent {
		return errUnmaskedCoreIO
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
	vouchRoot, procRoot := standInLocations()
	vouch, err := os.ReadFile(filepath.Join(vouchRoot, strconv.Itoa(os.Getuid()), tgid)) //nolint:gosec // the account's own folder under the service's
	if err != nil {
		return false
	}
	stat, err := os.ReadFile(filepath.Join(procRoot, tgid, "stat")) //nolint:gosec // fixed procfs entry
	if err != nil {
		return false
	}
	_, after, found := strings.Cut(string(stat), ") ")
	if !found {
		return false
	}
	fields := strings.Fields(after)
	return len(fields) > 19 && strings.TrimSpace(string(vouch)) == fields[19]
}

// inspect holds a device-unit process to the launcher's masks. The namespace service builds a mount namespace for the account (no
// user namespace), so the core can read every mount table of its own account's processes. What the service guarantees: every
// process of a launch tree has, in its own mount table, exactly one tmpfs mask (frostline-nsguard) at core-io under both paths of
// the state, and holds no capability. The exceptions are the stand-ins systemd starts in the unit's cgroup (the clients of
// `supervise`, `tree` and `enter`): the service vouches for them by name and start time (standInVouched). A process the core may not
// read at all (the resident worker makes itself non-dumpable) is kit code that cannot have left the masks.
func (l *launcherRecord) inspect(dir, status, target string) error {
	if standInVouched(status) {
		return nil
	}
	mounts, err := os.ReadFile(filepath.Join(dir, "mountinfo")) //nolint:gosec // fixed procfs entry in a numeric process directory
	if processGone(err) || errors.Is(err, unix.EINVAL) || errors.Is(err, os.ErrPermission) {
		return nil
	}
	if err != nil {
		return fmt.Errorf("%w: read process mount table: %w", errUnmaskedCoreIO, err)
	}
	for _, masked := range []string{target, filepath.Join(l.RealState, "core-io")} {
		if !hasCoreIOMask(mounts, masked) || !maskReachesRoot(mounts, masked) {
			return errUnmaskedCoreIO
		}
	}
	return nil
}
