package hostfacts

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
	"time"

	"golang.org/x/sys/unix"

	"frostline/adapters/guest"
	"frostline/adapters/pyruntime"
	"frostline/domain/appdata"
	"frostline/domain/model"
	"frostline/internal/sampler"
	"frostline/internal/statelayout"
	"frostline/ports"
)

// Prepared implements ports.PreparedHost over the fork source's reads (bet2 prepared devices): the live home of a running
// device and the home of a saved store, listed for the data check; the launch unit's CPU use, for a still first screen; the
// core's mark in a prepared device's folder; and the teardown save a swap names.
type Prepared struct {
	Fork *ForkSource
}

var _ ports.PreparedHost = (*Prepared)(nil)

// Prepared is the prepared-device host of the fork source's own state and account (lifecycle Preparing).
func (f *ForkSource) Prepared() ports.PreparedHost { return &Prepared{Fork: f} }

const (
	// homeEntriesMax bounds a listing: a home with more entries is not checked (and its prepared device not taken).
	homeEntriesMax = 200_000
	homeDepthMax   = 128
	// sqliteIndex is SQLite's shared-memory index beside a WAL database: rebuilt from the WAL and touched by reads, never data.
	sqliteIndex = "-shm"
	// settleWindow, settleQuiet and settleMax: a unit is still once it used under 5% of a core over one window (MEASURED, the
	// prototype's screen-still wait took about 1.1 s after the fork's up), looked at for at most settleMax.
	settleWindow = 250 * time.Millisecond
	settleQuiet  = settleWindow / 20
	settleMax    = 10 * time.Second
	// preparedMark is the core's record, in a device's own folder, that it prepared the device (its content: the app's bundle id).
	preparedMark = "prepared-by-core"
	// swapAppData is the control file run.sh reads at teardown for the store a swapped launch saves to.
	swapAppData = "swap-appdata.json"
)

// homeScope is the app's data in its home: what a launch must start from. The rest of the home is the system daemons' own state
// (trustd, the container manager, configuration profiles, system preferences), rewritten around every launch, native or prepared
// (MEASURED on the lab: a whole-home check found every prepared device stale).
var homeScope = [...]string{"Containers/Data/Application", "Containers/Shared/AppGroup", "Library/Group Containers", "Library/Keychains", //nolint:gochecknoglobals // a fixed table
	"Documents", "Media"}

// launchMetadata is the container manager's metadata of each container, rewritten at every launch.
const launchMetadata = ".com.apple.mobile_container_manager.metadata.plist"

// homeSkips are, inside the scope, what a relaunch does not keep either, in every app container of the home: the purgeable caches (iOS may drop
// them at any time), the system's launch snapshots and saved window state, and securityd's own telemetry databases.
var homeSkips = [...]string{"Library/Caches", "Library/SplashBoard", "Library/Saved Application State", "Library/Keychains/Analytics"} //nolint:gochecknoglobals // a fixed table

// savedState is where UIKit keeps what an app stored in its scenes. Of it only the scene that a later start opens again (kept_scene.h, KEPT_SCENE)
// is what a launch starts from: the rest is written anew around every launch.
const (
	savedState = "Library/Saved Application State"
	keptScene  = "org.ios-linux-lab.host.scene"
)

const beneath = unix.RESOLVE_BENEATH | unix.RESOLVE_NO_SYMLINKS | unix.RESOLVE_NO_MAGICLINKS

// LiveHome implements ports.PreparedHost: the home is found as Hold finds it (one of the unit's own non-device processes'
// root, beneath it, no link followed), with no hold: a listing is not a copy, and the check it serves reads names, sizes and times.
func (p *Prepared) LiveHome(ctx context.Context, device model.DeviceID) (ports.HomeListing, error) {
	f := p.Fork
	session, err := ReadControlSession(ctx, f.State, f.UID, device, f.Owners)
	if err != nil {
		return nil, ClassifyRead(err)
	}
	unit, err := f.unitDir(&session)
	if err != nil {
		return nil, err
	}
	if session.Prefix.IsZero() {
		return nil, &ports.ErrForkSource{Why: "the device's session record names no prefix"}
	}
	home, err := f.liveHome(unit, session.Prefix)
	if err != nil {
		return nil, err
	}
	defer func() { _ = home.Close() }()
	dir, err := unix.Openat(int(home.Fd()), ".", unix.O_RDONLY|unix.O_DIRECTORY|unix.O_CLOEXEC, 0) //nolint:gosec // a descriptor
	if err != nil {
		return nil, fmt.Errorf("open the live home: %w", err)
	}
	defer func() { _ = unix.Close(dir) }()
	return listHome(dir)
}

// StoreHome implements ports.PreparedHost: STATE/appdata/KEY/BUNDLE/home, opened beneath the state folder through no link, and
// only when it is the account's.
func (p *Prepared) StoreHome(_ context.Context, store ports.StoreRef) (ports.HomeListing, error) {
	if appdata.StorePath(p.Fork.State, store.Key, store.Bundle) == "" {
		return nil, &ports.ErrForkSource{Why: "no saved data can be named " + store.Key + "/" + store.Bundle}
	}
	dir, err := p.openBeneath(filepath.Join("appdata", store.Key, store.Bundle, "home"), unix.O_RDONLY|unix.O_DIRECTORY)
	if err != nil {
		return nil, err
	}
	defer func() { _ = unix.Close(dir) }()
	return listHome(dir)
}

// openBeneath opens rel beneath the state folder through no link, and only when what it opens is the account's.
func (p *Prepared) openBeneath(rel string, flags int) (int, error) {
	state, err := unix.Open(p.Fork.State, unix.O_PATH|unix.O_DIRECTORY|unix.O_CLOEXEC, 0)
	if err != nil {
		return -1, fmt.Errorf("open the state folder: %w", err)
	}
	defer func() { _ = unix.Close(state) }()
	how := &unix.OpenHow{Flags: uint64(flags) | unix.O_CLOEXEC | unix.O_NOFOLLOW, Resolve: beneath} //nolint:gosec // flags are this file's
	if flags&unix.O_CREAT != 0 {
		how.Mode = 0o600
	}
	fd, err := unix.Openat2(state, rel, how)
	if err != nil {
		return -1, fmt.Errorf("open %s: %w", rel, err)
	}
	var st unix.Stat_t
	if unix.Fstat(fd, &st) != nil || st.Uid != p.Fork.UID {
		_ = unix.Close(fd)
		return -1, &ports.ErrForkSource{Why: rel + " is not this account's"}
	}
	return fd, nil
}

// listHome is every entry of the app's data below the folder dir (homeScope), by path relative to it, but what a launch remakes
// (ports.HomeListing). Each
// folder is opened beneath its parent, and no link is followed: the device writes this tree.
func listHome(dir int) (ports.HomeListing, error) {
	out := ports.HomeListing{}
	return out, walkHome(dir, "", 0, out)
}

// inHomeScope says whether path is app data (inside homeScope), and whether it is a folder on the way to it.
func inHomeScope(path string) (inside, onTheWay bool) {
	for _, scope := range homeScope {
		inside = inside || path == scope || strings.HasPrefix(path, scope+"/")
		onTheWay = onTheWay || strings.HasPrefix(scope, path+"/")
	}
	if below, ok := strings.CutPrefix(path+"/", savedState+"/"); ok {
		parts := strings.Split(below, "/") // APP.savedState, the scene, ..., ""
		return len(parts) > 2 && parts[1] == keptScene, len(parts) <= 2
	}
	return inside, onTheWay
}

// homeSkipped says whether the entry name at path (rel/name), inside the scope, is left out of a listing.
func homeSkipped(path, name string) bool {
	if strings.HasSuffix(name, sqliteIndex) || name == launchMetadata {
		return true
	}
	if path == savedState { // the home's own, which inHomeScope reads as far as a kept scene
		return false
	}
	for _, skip := range homeSkips {
		if path == skip || strings.HasSuffix(path, "/"+skip) {
			return true
		}
	}
	return false
}

func walkHome(dir int, rel string, depth int, out ports.HomeListing) error {
	names, err := dirNames(dir)
	if err != nil {
		return err
	}
	for _, name := range names {
		path := name
		if rel != "" {
			path = rel + "/" + name
		}
		inside, onTheWay := inHomeScope(path)
		if (!inside && !onTheWay) || homeSkipped(path, name) {
			continue // neither app data nor a folder on the way to it
		}
		if len(out) >= homeEntriesMax {
			return fmt.Errorf("the home has more than %d entries", homeEntriesMax)
		}
		var st unix.Stat_t
		if err := unix.Fstatat(dir, name, &st, unix.AT_SYMLINK_NOFOLLOW); errors.Is(err, unix.ENOENT) {
			continue // gone since the folder was read
		} else if err != nil {
			return fmt.Errorf("stat %s: %w", path, err)
		}
		switch mode := st.Mode & unix.S_IFMT; {
		case mode == unix.S_IFLNK:
			target, err := readLinkAt(dir, name)
			if err != nil {
				return fmt.Errorf("read the link %s: %w", path, err)
			}
			if !inside { // a link on the way to the scope (the runner's top-level var link among them) is never data, nor followed
				continue
			}
			out[path] = ports.HomeEntry{Kind: ports.HomeLink, Target: target}
		case mode == unix.S_IFDIR:
			if inside {
				out[path] = ports.HomeEntry{Kind: ports.HomeDir}
			}
			if depth >= homeDepthMax {
				continue
			}
			if err := walkBelow(dir, name, path, depth, out); err != nil {
				return err
			}
		case !inside:
		case mode == unix.S_IFREG:
			out[path] = ports.HomeEntry{Kind: ports.HomeFile, Size: st.Size, MtimeNS: st.Mtim.Nano()}
		default:
			out[path] = ports.HomeEntry{Kind: ports.HomeOther}
		}
	}
	return nil
}

// walkBelow lists the folder name of dir, opened beneath dir through no link.
func walkBelow(dir int, name, path string, depth int, out ports.HomeListing) error {
	sub, err := unix.Openat2(dir, name, &unix.OpenHow{Flags: unix.O_RDONLY | unix.O_DIRECTORY | unix.O_NOFOLLOW | unix.O_CLOEXEC, Resolve: beneath})
	if errors.Is(err, unix.ENOENT) {
		return nil
	}
	if err != nil {
		return fmt.Errorf("open %s: %w", path, err)
	}
	defer func() { _ = unix.Close(sub) }()
	return walkHome(sub, path, depth+1, out)
}

// dirNames are the names in the folder dir (read through a copy of its descriptor, so dir itself is left as it was).
func dirNames(dir int) ([]string, error) {
	dup, err := unix.Dup(dir)
	if err != nil {
		return nil, fmt.Errorf("list a folder: %w", err)
	}
	f := os.NewFile(uintptr(dup), "home folder") //nolint:gosec // a descriptor
	defer func() { _ = f.Close() }()
	names, err := f.Readdirnames(-1)
	if err != nil && !errors.Is(err, io.EOF) {
		return nil, fmt.Errorf("list a folder: %w", err)
	}
	return names, nil
}

func readLinkAt(dir int, name string) (string, error) {
	buf := make([]byte, unix.PathMax)
	n, err := unix.Readlinkat(dir, name, buf)
	if err != nil {
		return "", err //nolint:wrapcheck // the caller names the path
	}
	return string(buf[:n]), nil
}

// Settle implements ports.PreparedHost: the CPU the device's launch unit used (its cgroup's usage_usec) is read every
// settleWindow, until one window used under settleQuiet, for at most settleMax.
func (p *Prepared) Settle(ctx context.Context, device model.DeviceID) (bool, error) {
	f := p.Fork
	session, err := ReadControlSession(ctx, f.State, f.UID, device, f.Owners)
	if err != nil {
		return false, ClassifyRead(err)
	}
	unit, err := f.unitDir(&session)
	if err != nil {
		return false, err
	}
	bounded, cancel := context.WithTimeout(ctx, settleMax)
	defer cancel()
	last := int64(-1)
	err = sampler.Until(bounded, sampler.CPURate, settleWindow, func(context.Context) (bool, error) {
		used, readErr := cpuUsed(unit)
		if readErr != nil {
			return false, readErr
		}
		still := last >= 0 && time.Duration(used-last)*time.Microsecond < settleQuiet
		last = used
		return still, nil
	})
	switch {
	case err == nil:
		return true, nil
	case bounded.Err() != nil && ctx.Err() == nil: // never still within the bound: it is frozen as it is
		return false, nil
	}
	return false, fmt.Errorf("wait for the device to be still: %w", err)
}

// cpuUsed is the CPU time the unit's processes have used, in microseconds (cgroup v2 cpu.stat usage_usec).
func cpuUsed(unit string) (int64, error) {
	data, err := readCapped(filepath.Join(unit, "cpu.stat"), loadFileLimit)
	if err != nil {
		return 0, fmt.Errorf("read the unit's CPU use: %w", err)
	}
	if usec, ok := keyed(string(data), "usage_usec"); ok {
		return int64(usec), nil
	}
	return 0, errors.New("the unit's cpu.stat names no usage_usec")
}

// markPath is the mark's place beneath the state folder: the device's own folder (statelayout.DeviceRoot).
func (p *Prepared) markPath(device string) (string, bool) {
	if !deviceRE.MatchString(device) {
		return "", false
	}
	rel, err := filepath.Rel(p.Fork.State, filepath.Join(statelayout.DeviceRoot(p.Fork.State, device), preparedMark))
	return rel, err == nil
}

// Mark implements ports.PreparedHost: a private file in the device's folder, written through no link.
func (p *Prepared) Mark(device, bundle string) error {
	rel, ok := p.markPath(device)
	if !ok || !appdata.ValidBundleID(bundle) {
		return fmt.Errorf("no mark can be made for %s/%s", device, bundle)
	}
	fd, err := p.openBeneath(rel, unix.O_WRONLY|unix.O_CREAT|unix.O_TRUNC)
	if err != nil {
		return err
	}
	file := os.NewFile(uintptr(fd), preparedMark) //nolint:gosec // a descriptor
	_, werr := file.WriteString(bundle)
	if cerr := file.Close(); werr != nil || cerr != nil {
		return fmt.Errorf("write the prepared mark: %w", errors.Join(werr, cerr))
	}
	return nil
}

// Marked implements ports.PreparedHost: the device's folder holds the core's mark, a regular file of the account's, for bundle.
func (p *Prepared) Marked(device, bundle string) bool {
	rel, ok := p.markPath(device)
	if !ok {
		return false
	}
	fd, err := p.openBeneath(rel, unix.O_RDONLY|unix.O_NONBLOCK)
	if err != nil {
		return false
	}
	file := os.NewFile(uintptr(fd), preparedMark) //nolint:gosec // a descriptor
	defer func() { _ = file.Close() }()
	if info, statErr := file.Stat(); statErr != nil || !info.Mode().IsRegular() {
		return false
	}
	data, err := io.ReadAll(io.LimitReader(file, 256))
	return err == nil && string(data) == bundle
}

// Unmark implements ports.PreparedHost.
func (p *Prepared) Unmark(device string) {
	rel, ok := p.markPath(device)
	if !ok {
		return
	}
	dir, err := p.openBeneath(filepath.Dir(rel), unix.O_RDONLY|unix.O_DIRECTORY)
	if err != nil {
		return
	}
	defer func() { _ = unix.Close(dir) }()
	_ = unix.Unlinkat(dir, preparedMark, 0)
}

// SaveAfterSwap implements ports.PreparedHost: {"store": STORE, "t": NOW} published in the launch's control folder as the
// runtime publishes there (pyruntime.PublishControl: the folder's lock, a private temporary file renamed into place, no link).
func (p *Prepared) SaveAfterSwap(ctx context.Context, run model.GuestPath, store string) error {
	body, err := json.Marshal(struct {
		Store string  `json:"store"`
		T     float64 `json:"t"`
	}{store, float64(time.Now().UnixNano()) / 1e9})
	if err != nil {
		return fmt.Errorf("encode %s: %w", swapAppData, err)
	}
	ref := ports.ControlRef{Root: p.Fork.State, Launch: filepath.Base(guest.Describe(run, "")), UID: p.Fork.UID}
	if err := pyruntime.PublishControl(ctx, ref, swapAppData, body); err != nil {
		return fmt.Errorf("name the teardown save of %s: %w", ref.Launch, err)
	}
	return nil
}
