package main

import (
	"bytes"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strconv"
	"strings"

	"golang.org/x/sys/unix"
)

var errUnmaskedCoreIO = errors.New("private caller I/O is unavailable while a service process has an unmasked mount namespace")

func protectCoreProcess() error {
	if err := unix.Prctl(unix.PR_SET_DUMPABLE, 0, 0, 0, 0); err != nil {
		return fmt.Errorf("disable dispatcher dumpability: %w", err)
	}
	return nil
}

func checkCoreIONamespaces(proc, target string, uid int) error {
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
	core := coreIOMountView{mounts: hostMounts, root: hostRoot, state: stateMount, mountNS: hostNS, userNS: userNS, initialMaps: fullIdentityMaps(host)}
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
	root        os.FileInfo
	mountNS     string
	userNS      string
	state       mountLocation
	mounts      []byte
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
	ns, nsErr := os.Readlink(filepath.Join(dir, "ns", "mnt"))
	if errors.Is(nsErr, unix.ESRCH) {
		return nil
	}
	if nsErr == nil && ns == core.mountNS {
		return nil
	}
	mounts, err := os.ReadFile(filepath.Join(dir, "mountinfo")) //nolint:gosec // fixed procfs entry in a numeric process directory
	if processGone(err) {
		return nil // exited, including zombies which no longer hold a mount namespace
	}
	if err != nil {
		return fmt.Errorf("%w: read process mount table: %w", errUnmaskedCoreIO, err)
	}
	// A nondumpable same-UID host child denies ns/mnt. Its mount table
	// remains readable. Require an exact host table in that case.
	if nsErr != nil && bytes.Equal(core.mounts, mounts) {
		return nil
	}
	userNS, userErr := os.Readlink(filepath.Join(dir, "ns", "user"))
	if errors.Is(userErr, unix.ESRCH) {
		return nil
	}
	state := filepath.Dir(target)
	sameUserNS := userErr == nil && userNS == core.userNS
	if hasCoreIOMask(mounts, target) {
		// Runtime resources are bind-mounted elsewhere under state. A
		// sibling bind cannot expose the masked core I/O subtree.
		private, known := stateMountAt(core.mounts, target)
		if !known || stateHasMountAlias(mounts, target, private) {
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
	if !sameUserNS || stateHasMountAlias(mounts, state, core.state) {
		return errUnmaskedCoreIO
	}
	differentRoot, absent := stateAbsentInProcessRoot(dir, state, core.root, os.OpenRoot)
	if differentRoot || !absent {
		return errUnmaskedCoreIO
	}
	return nil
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

var mountinfoUnescape = strings.NewReplacer(`\134`, `\`, `\040`, " ", `\011`, "\t", `\012`, "\n")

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

var mountinfoEscape = strings.NewReplacer(`\`, `\134`, " ", `\040`, "\t", `\011`, "\n", `\012`)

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
