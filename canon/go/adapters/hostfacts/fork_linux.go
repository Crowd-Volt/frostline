package hostfacts

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"sync"
	"time"

	"golang.org/x/sys/unix"

	"frostline/adapters/guest"
	"frostline/domain/model"
	"frostline/domain/observe"
	"frostline/internal/devicecg"
	"frostline/internal/events"
	"frostline/internal/sampler"
	"frostline/ports"
)

// A fork copies a running device's app data without stopping the app (DESIGN-multidev 2b). Every process of the device's launch
// unit is frozen through the unit's cgroup (cgroup.freeze), so the copy is what the app would find after being killed at that
// instant: crash-consistent, SQLite and its WAL together. The live home is a tmpfs inside the device's own mount namespace
// (<prefix>/Users/runner); the host reaches it through /proc/PID/root of a process of the unit. MEASURED lab 7 and lab 4
// (4.38.12): freeze 1.1-4.1 ms, thaw 1.2-3.0 ms, a 95-100 MB home copied in 53-63 ms, the app answered a look 60 ms after the thaw.
//
// What is trusted: the unit name (the session record's unit, which the supervisor writes before it spawns the launch; never the
// run folder's launch.stdout, which the device may be able to write), the cgroup's process list (the kernel's),
// a process's executable link (the kernel's) and the prefix (the session record, which the core's runner writes). Never the
// device: not its environment, which a process can rewrite, and not frames/client-pid.txt, which the device writes. The process
// whose namespace is read is one of the runner's own (its executable is not mldr), so app code never chooses the view.

// forkFreezeWait bounds how long Hold waits for the kernel to report the unit frozen, and Release for thawed.
var forkFreezeWait = time.Second //nolint:gochecknoglobals // raised in tests only, whose fake kernel is a goroutine of the test process

// A hold is written down before the unit is frozen (STATE/fork-holds/UNIT) and the note is removed only once the kernel reports
// the unit thawed. A core that ends during a hold (a kill, an OOM, a panic, a host crash) leaves the note, and the next core thaws
// every noted unit when it starts (Recover), so no device stays frozen for longer than the core takes to restart. A thaw that
// cannot be confirmed is tried again in the background (thawRetryFor), its note kept meanwhile.
const (
	forkHoldsDir = "fork-holds"
	thawRetryFor = time.Minute
)

// ForkSource implements ports.ForkSource over the device's launch unit.
type ForkSource struct {
	born         time.Time                // when this core made its fork source: a hold note older than it is an earlier core's
	freezerState func(unit string) string // systemd's FreezerState of a unit (a test's); nil asks systemctl
	Owners       StateBook
	State        string
	roots        burstRoots
	UID          uint32
}

// liveHolds are the units this core holds still for a fork now (unit folder -> *held), from just before the freeze to the end of
// the thaw's first try: a unit whose cgroup.freeze is set and that is not one of them is stopped by something else (a pause, or a
// fork's thaw that gave up), and a pause or resume answers for it (Pauser).
var liveHolds sync.Map //nolint:gochecknoglobals // one core's holds: the fork source and the pauser are separate values

// unitLocks are the units' freeze locks (unit folder -> *sync.Mutex), one per core process.
var unitLocks sync.Map //nolint:gochecknoglobals // one lock per unit for the whole core: the fork source and the pauser are separate values

// lockUnit takes the unit's freeze lock: Hold and Pauser.Pause each read the unit's state and then freeze it, and two of them
// interleaved would let a fork's release thaw a pause. It returns the unlock.
func lockUnit(unit string) func() {
	held, _ := unitLocks.LoadOrStore(unit, &sync.Mutex{})
	mu, _ := held.(*sync.Mutex)
	mu.Lock()
	return mu.Unlock
}

var _ ports.ForkSource = (*ForkSource)(nil)

// NewForkSource is the fork source of the core's own state.
func NewForkSource(state string, uid uint32, owners StateBook) *ForkSource {
	return &ForkSource{State: state, UID: uid, Owners: owners, roots: hostRoots(), born: time.Now()}
}

// Clock implements ports.ForkSource.
func (f *ForkSource) Clock(ctx context.Context, device model.DeviceID) (bool, ports.DeviceClock, error) {
	session, err := ReadControlSession(ctx, f.State, f.UID, device, f.Owners)
	if err != nil {
		return false, ports.DeviceClock{}, ClassifyRead(err)
	}
	_, held := HeldClock(&session, f.UID)
	return held, DeviceClock(&session, f.UID), nil
}

// Hold implements ports.ForkSource.
func (f *ForkSource) Hold(ctx context.Context, device model.DeviceID, maxHold time.Duration) (ports.Held, error) {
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
	defer lockUnit(unit)()
	h, err := f.freeze(ctx, unit, maxHold)
	if err != nil {
		return nil, err
	}
	go h.noteReflects(f) //nolint:contextcheck // read beside the copy, on the hold's own context (h.bg)
	// The home is picked while the unit is frozen: no process of it can start another, so the pid read stays the process it
	// names until the root it opened is pinned.
	h.root, err = f.liveHome(unit, session.Prefix)
	if err != nil {
		_, _, _ = h.Release() //nolint:contextcheck // the thaw's retry is the hold's (h.bg), not this call's
		return nil, err
	}
	h.home = "/proc/self/fd/" + strconv.Itoa(int(h.root.Fd())) + "/."
	return h, nil
}

// freeze begins a hold of unit (its cgroup folder), which ends at its Release or after maxHold. The caller holds lockUnit(unit).
func (f *ForkSource) freeze(ctx context.Context, unit string, maxHold time.Duration) (*held, error) {
	if frozen, readErr := readFreeze(unit); readErr != nil || frozen != "0" {
		return nil, &ports.ErrForkSource{Why: "the device is held still by something else (a freeze that is not this fork's): it cannot be forked now"}
	}
	systemd := f.systemdState(ctx, filepath.Base(unit)) // REVIEW-2028b H2: what systemd says of the unit before the hold
	if systemd != systemdRunning && systemd != systemdUnknown {
		return nil, &ports.ErrForkSource{Why: "systemd holds the device's unit " + systemd + ": it cannot be forked now"}
	}
	h := &held{unit: unit, bg: context.WithoutCancel(ctx), state: f.State, uid: f.UID, fork: f, ended: make(chan struct{})}
	var err error
	if h.note, err = writeHoldNote(f.State, f.UID, unit, systemd); err != nil { // no note, no freeze: a core that died now would leave it frozen for good
		return nil, fmt.Errorf("note the hold: %w", err)
	}
	h.started = time.Now() // the hold is the freeze: the note's sync is before it
	liveHolds.Store(unit, h)
	if err = freezeUnit(unit, true); err != nil {
		_ = h.thaw() //nolint:contextcheck // a half-applied write leaves nothing frozen; its retry is the hold's (h.bg)
		return nil, err
	}
	h.timer = time.AfterFunc(maxHold, h.expire)
	return h, nil
}

// FlushPrefs implements ports.ForkSource: FlushPreferences at the prefix the device's own session record names (the core's
// reading of it, as Hold's), never one a request gives.
func (f *ForkSource) FlushPrefs(ctx context.Context, device model.DeviceID) error {
	session, err := ReadControlSession(ctx, f.State, f.UID, device, f.Owners)
	if err != nil {
		return ClassifyRead(err)
	}
	if session.Prefix.IsZero() {
		return &ports.ErrForkSource{Why: "the device's session record names no prefix"}
	}
	return FlushPreferences(ctx, f.State, f.UID, session.Prefix)
}

// unitDir is the cgroup folder of the session's launch unit: the unit the session record names (see ControlSession.Unit).
func (f *ForkSource) unitDir(session *ControlSession) (string, error) {
	if !unitRE.MatchString(session.Unit) || strings.Contains(session.Unit, "..") || strings.HasSuffix(session.Unit, ".service") {
		return "", &ports.ErrForkSource{Why: "the device's session record names no launch unit"}
	}
	dir := f.appSlice(session.Unit + ".service")
	if info, statErr := os.Stat(dir); statErr != nil || !info.IsDir() {
		return "", &ports.ErrForkSource{Why: "the device's launch unit is not running", Gone: errors.Is(statErr, os.ErrNotExist)}
	}
	return dir, nil
}

// appSlice is the cgroup folder of one of the account's app units.
func (f *ForkSource) appSlice(unit string) string {
	return devicecg.UnitDir(devicecg.ManagerDir(f.roots.cgroup, uint64(f.UID)), unit)
}

// Recover implements ports.ForkSource: every unit a hold of an earlier core noted and no core thawed (that core ended during the
// hold) is thawed now, and its note removed once the kernel reports it thawed. Only what a hold wrote is acted on (REVIEW-2028b
// G4): the notes folder is the account's own, mode 0700, never reached through a link; a name that is not a note's is left
// alone; a note acts only on the very cgroup it names (its inode), and never on a unit systemd itself froze since (a freeze that is
// not a fork's: thawable). A note this core wrote (after it began) is a live hold's, and is left to it. A core runs it before it
// serves.
func (f *ForkSource) Recover(ctx context.Context) (int, error) {
	dir, err := holdNotes(f.State, f.UID, false)
	if err != nil {
		if errors.Is(err, unix.ENOENT) {
			return 0, nil
		}
		return 0, fmt.Errorf("open the fork holds: %w", err)
	}
	defer func() { _ = dir.Close() }()
	names, err := dir.Readdirnames(-1)
	if err != nil {
		return 0, fmt.Errorf("read the fork holds: %w", err)
	}
	thawed := 0
	var failed []error
	for _, name := range names {
		note, ok := readHoldNote(dir, name, f.UID)
		if !ok || !note.at.Before(f.born) {
			continue
		}
		drop := func() { _ = unix.Unlinkat(int(dir.Fd()), name, 0) }
		unit := f.appSlice(note.unit)
		var st unix.Stat_t
		if unix.Lstat(unit, &st) != nil || st.Mode&unix.S_IFMT != unix.S_IFDIR || st.Ino != note.ino {
			drop() // the unit it froze is gone: nothing of it is frozen
			continue
		}
		if note.systemdFrozeSince(f.systemdState(ctx, note.unit)) {
			drop() // frozen by systemd (systemctl freeze) since the hold, not by a fork: not a hold's to thaw
			continue
		}
		if thawErr := freezeUnit(unit, false); thawErr != nil {
			failed = append(failed, fmt.Errorf("%s: %w", note.unit, thawErr))
			continue
		}
		drop()
		thawed++
	}
	return thawed, errors.Join(failed...)
}

// holdNote is one hold's note: the unit it froze (UNIT.service), that unit's cgroup inode, and when it was written. Systemd is
// systemd's FreezerState of the unit before the hold (systemdRunning, or systemdUnknown when systemctl could not say); Reflects
// says whether systemd, asked during the hold, showed the hold's own freeze (nil: not asked yet, as when the core ended first).
type holdNote struct {
	at       time.Time
	reflects *bool
	unit     string
	systemd  string
	ino      uint64
}

// What systemd says of a unit's freezer (systemctl show -p FreezerState): a unit it runs, and a unit systemctl could not be asked of.
const (
	systemdRunning = "running"
	systemdUnknown = "unknown"
)

// systemdFrozeSince says whether systemd's state NOW of the noted unit is a freeze of systemd's own that began after the hold
// (REVIEW-2028b H2): systemd had the unit running before the hold (or could not say), says something else now, and during the
// hold it did not show the hold's own raw freeze (systemd 255 does not). A systemd that showed the hold's freeze (Reflects) says
// "frozen" of the hold itself, and a note whose hold was not asked yet (the core ended first) is the hold's: both are thawed,
// so no core that ends mid-hold leaves a device frozen for good.
func (n *holdNote) systemdFrozeSince(now string) bool {
	if now == systemdRunning || now == systemdUnknown {
		return false
	}
	return n.reflects != nil && !*n.reflects
}

// holdNoteRE is a note's name: the unit, then the hold's own number.
var holdNoteRE = regexp.MustCompile(`^(ios-linux-app-[A-Za-z0-9_.@-]+\.service)\.[0-9]{1,20}$`)

// holdNotes opens STATE/fork-holds, made when create says so: a folder of uid's, mode 0700, opened through no link.
func holdNotes(state string, uid uint32, create bool) (*os.File, error) {
	path := filepath.Join(state, forkHoldsDir)
	if create {
		if err := unix.Mkdir(path, 0o700); err != nil && !errors.Is(err, unix.EEXIST) {
			return nil, fmt.Errorf("make %s: %w", forkHoldsDir, err)
		}
	}
	fd, err := unix.Open(path, unix.O_RDONLY|unix.O_DIRECTORY|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0)
	if err != nil {
		return nil, err //nolint:wrapcheck // ENOENT is read by Recover
	}
	var st unix.Stat_t
	if unix.Fstat(fd, &st) != nil || st.Uid != uid || st.Mode&0o077 != 0 {
		_ = unix.Close(fd)
		return nil, errors.New(forkHoldsDir + " is not a private folder of the account's")
	}
	return os.NewFile(uintptr(fd), path), nil
}

// readHoldNote reads the note name in dir: a regular file of uid's, through no link, at most 1 KiB, whose name and content agree.
func readHoldNote(dir *os.File, name string, uid uint32) (holdNote, bool) {
	m := holdNoteRE.FindStringSubmatch(name)
	if len(m) < 2 || strings.Contains(m[1], "..") {
		return holdNote{}, false
	}
	fd, err := unix.Openat(int(dir.Fd()), name, unix.O_RDONLY|unix.O_NOFOLLOW|unix.O_NONBLOCK|unix.O_CLOEXEC, 0)
	if err != nil {
		return holdNote{}, false
	}
	file := os.NewFile(uintptr(fd), name)
	defer func() { _ = file.Close() }()
	var st unix.Stat_t
	if unix.Fstat(fd, &st) != nil || st.Mode&unix.S_IFMT != unix.S_IFREG || st.Uid != uid || st.Size > 1024 {
		return holdNote{}, false
	}
	var body holdNoteBody
	raw, err := io.ReadAll(io.LimitReader(file, 1024))
	if err != nil || json.Unmarshal(raw, &body) != nil || body.Unit != m[1] || body.Ino == 0 ||
		(body.Systemd != systemdRunning && body.Systemd != systemdUnknown) {
		return holdNote{}, false
	}
	return holdNote{unit: m[1], ino: body.Ino, systemd: body.Systemd, reflects: body.Reflects, at: time.Unix(st.Mtim.Unix())}, true
}

// holdNoteBody is a note's content.
type holdNoteBody struct {
	Reflects *bool  `json:"systemd_reflects,omitempty"`
	Unit     string `json:"unit"`
	Systemd  string `json:"systemd"`
	Ino      uint64 `json:"cgroup_ino"`
}

// writeHoldNote writes the note of a hold of unit (its cgroup folder) durably, before the unit is frozen: the file and the folder
// are synced. SYSTEMD is systemd's FreezerState of the unit now. It answers the note's name.
func writeHoldNote(state string, uid uint32, unit, systemd string) (string, error) {
	var st unix.Stat_t
	if err := unix.Lstat(unit, &st); err != nil {
		return "", fmt.Errorf("stat the unit: %w", err)
	}
	dir, err := holdNotes(state, uid, true)
	if err != nil {
		return "", err
	}
	defer func() { _ = dir.Close() }()
	name := filepath.Base(unit) + "." + strconv.FormatInt(time.Now().UnixNano(), 10)
	fd, err := unix.Openat(int(dir.Fd()), name, unix.O_WRONLY|unix.O_CREAT|unix.O_EXCL|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0o600)
	if err != nil {
		return "", fmt.Errorf("write the note: %w", err)
	}
	file := os.NewFile(uintptr(fd), name)
	body, _ := json.Marshal(holdNoteBody{Unit: filepath.Base(unit), Ino: st.Ino, Systemd: systemd}) //nolint:errchkjson // plain values
	_, err = file.Write(append(body, '\n'))
	if err = errors.Join(err, file.Sync(), file.Close(), dir.Sync()); err != nil {
		_ = unix.Unlinkat(int(dir.Fd()), name, 0)
		return "", err //nolint:wrapcheck // the caller says what failed
	}
	return name, nil
}

// dropHoldNote removes the note name, once its unit is thawed.
func dropHoldNote(state string, uid uint32, name string) {
	if dir, err := holdNotes(state, uid, false); err == nil {
		_ = unix.Unlinkat(int(dir.Fd()), name, 0)
		_ = dir.Close()
	}
}

// systemdState is systemd's FreezerState of unit (systemctl --user show): "running", "frozen" (systemctl --user freeze), or
// another state of its freezer; systemdUnknown when systemctl could not say.
func (f *ForkSource) systemdState(ctx context.Context, unit string) string {
	if f.freezerState != nil {
		return f.freezerState(unit)
	}
	ctx, cancel := context.WithTimeout(ctx, 5*time.Second)
	defer cancel()
	cmd := exec.CommandContext(ctx, "systemctl", "--user", "show", unit, "-p", "FreezerState", "--value") // #nosec G204 -- fixed program, the unit is one argument
	cmd.WaitDelay = pipeWait                                                                              // bounded after the kill, as run's calls are
	out, err := cmd.Output()
	if state := strings.TrimSpace(string(out)); err == nil && state != "" {
		return state
	}
	return systemdUnknown
}

// markHoldNote records in the note name whether systemd showed its hold's freeze (holdNote.reflects). The note is rewritten in
// place, never made: a note its thaw removed stays gone. It is not synced: a note that lost it is one whose hold was not asked,
// which Recover thaws.
func markHoldNote(state string, uid uint32, name string, reflects bool) {
	dir, err := holdNotes(state, uid, false)
	if err != nil {
		return
	}
	defer func() { _ = dir.Close() }()
	note, ok := readHoldNote(dir, name, uid)
	if !ok {
		return
	}
	fd, err := unix.Openat(int(dir.Fd()), name, unix.O_WRONLY|unix.O_TRUNC|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0)
	if err != nil {
		return
	}
	file := os.NewFile(uintptr(fd), name)
	body, _ := json.Marshal(holdNoteBody{Unit: note.unit, Ino: note.ino, Systemd: note.systemd, Reflects: &reflects}) //nolint:errchkjson // plain values
	_, _ = file.Write(append(body, '\n'))
	_ = file.Close()
}

// liveHome is prefix/Users/runner as one of the unit's own (non-device) processes sees it: the first process of the unit's cgroup
// whose executable is not mldr and whose mount namespace holds that folder on a tmpfs. The process's root is opened, the pid is
// read in the unit again after the open (so the root is that process's even if the pid ends and is reused), and the home is
// pinned beneath it through adapters/guest, through no link. The caller closes the home.
func (f *ForkSource) liveHome(unit string, prefix model.GuestPath) (*os.File, error) {
	pids := func() []string {
		procs, readErr := os.ReadFile(filepath.Join(unit, "cgroup.procs")) //nolint:gosec // the unit's own cgroup file
		if readErr != nil {
			return nil
		}
		return strings.Fields(string(procs))
	}
	listed := pids()
	if listed == nil {
		return nil, &ports.ErrForkSource{Why: "the device's processes cannot be listed"}
	}
	for _, field := range listed {
		if pid, convErr := strconv.Atoi(field); convErr != nil || pid <= 1 {
			continue
		}
		proc := filepath.Join(f.roots.proc, field)
		if exe, linkErr := os.Readlink(filepath.Join(proc, "exe")); linkErr != nil || filepath.Base(exe) == "mldr" {
			continue // a device process: its view is never the one read
		}
		fd, openErr := unix.Open(filepath.Join(proc, "root"), unix.O_PATH|unix.O_DIRECTORY|unix.O_CLOEXEC, 0)
		if openErr != nil {
			continue
		}
		root := os.NewFile(uintptr(fd), "device root") //nolint:gosec // a descriptor
		if !slices.Contains(pids(), field) {           // it ended between the list and the open: its pid may name another process now
			_ = root.Close()
			continue
		}
		home, homeErr := guest.OpenLiveHome(root, prefix, f.UID)
		_ = root.Close()
		if homeErr != nil {
			continue
		}
		return home, nil
	}
	return nil, &ports.ErrForkSource{Why: "the device's live app home was not found"}
}

// freezeUnit sets the unit's cgroup.freeze and waits for the kernel to report it: cgroup.events changes when the state does. The
// value is written first, so a watch that cannot be made never keeps a thaw from being written; the state is read after the
// watch is made, so a change between the write and the watch is not missed.
func freezeUnit(unit string, on bool) error {
	value, want := "0", "frozen 0"
	if on {
		value, want = "1", "frozen 1"
	}
	if err := os.WriteFile(filepath.Join(unit, "cgroup.freeze"), []byte(value), 0); err != nil { //nolint:gosec // the unit's own cgroup file
		return fmt.Errorf("set cgroup.freeze %s: %w", value, err)
	}
	eventsFile := filepath.Join(unit, "cgroup.events")
	watch, err := events.WatchPath(eventsFile, events.Modified)
	if err != nil {
		if now, readErr := os.ReadFile(eventsFile); readErr == nil && strings.Contains(string(now), want) { //nolint:gosec // the unit's own cgroup file
			return nil
		}
		return fmt.Errorf("could not confirm %s: watch cgroup.events: %w", want, err)
	}
	defer watch.Close()
	timeout := time.NewTimer(forkFreezeWait)
	defer timeout.Stop()
	changed := watch.Changes()
	for {
		now, err := os.ReadFile(eventsFile) //nolint:gosec // the unit's own cgroup file
		if err != nil {
			return fmt.Errorf("read cgroup.events: %w", err)
		}
		if strings.Contains(string(now), want) {
			return nil
		}
		select {
		case <-changed:
		case <-timeout.C:
			return errors.New("the device's unit did not report " + want)
		}
	}
}

// held is one hold: thawed at the first Release or when its timer ends it, whichever comes first.
type held struct {
	started time.Time
	bg      context.Context // the hold's call, without its end: a thaw retried after the call returns
	err     error
	timer   *time.Timer
	ended   chan struct{} // closed once the unit is no longer the fork's to hold (thaw)
	root    *os.File      // the pinned live home the copy reads through; nil before it is open
	fork    *ForkSource   // asks systemd whether a pause owns the unit's freeze now (a thaw retried in the background)
	// reflects is whether systemd showed this hold's own raw freeze (noteReflects): nil before it was asked or when it could not say
	reflects *bool
	unit     string
	note     string // the hold's note (see forkHoldsDir), removed once the unit is thawed
	state    string // the state folder that holds the note
	home     string // root as a path: /proc/self/fd/N/.
	took     time.Duration
	mu       sync.Mutex
	uid      uint32
	done     bool
	expired  bool
}

func (h *held) Home() string { return h.home }

// noteReflects asks systemd, while the unit is held, whether it shows the hold's freeze, and records the answer in the note
// (REVIEW-2028b H2): Recover then knows whether a "frozen" from systemd is the hold's own (thaw) or a systemd freeze since (leave).
// An answer read after the hold ended is not recorded.
func (h *held) noteReflects(f *ForkSource) {
	state := f.systemdState(h.bg, filepath.Base(h.unit))
	if state == systemdUnknown {
		return
	}
	reflects := state != systemdRunning
	h.mu.Lock()
	defer h.mu.Unlock()
	h.reflects = &reflects
	if !h.done {
		markHoldNote(h.state, h.uid, h.note, reflects)
	}
}

// expire is the watchdog: the hold outlived its bound, so the device is thawed now and the copy under it is torn.
func (h *held) expire() {
	h.mu.Lock()
	defer h.mu.Unlock()
	if h.done {
		return
	}
	h.done, h.expired = true, true
	h.err = h.thaw()
	h.took = time.Since(h.started)
}

// thaw thaws the unit and removes the hold's note once the kernel reports it thawed. A thaw that cannot be confirmed is tried again
// in the background, apart from the copy and its caller, and the note stays until one is confirmed (a core that ends first
// thaws the unit at its next start).
func (h *held) thaw() error {
	defer func() { // the hold ends here: a unit still frozen after this try is no longer the fork's, and a resume waiting for it goes on
		if liveHolds.CompareAndDelete(h.unit, h) {
			close(h.ended)
		}
	}()
	err := freezeUnit(h.unit, false)
	if err == nil {
		dropHoldNote(h.state, h.uid, h.note)
		return nil
	}
	go func() {
		ctx, cancel := context.WithTimeout(h.bg, thawRetryFor)
		defer cancel()
		_ = sampler.Until(ctx, sampler.Retry, 100*time.Millisecond, func(ctx context.Context) (bool, error) { return h.thawOnce(ctx), nil })
	}()
	return err
}

// thawOnce is one try of a thaw retried in the background, under the unit's freeze lock (a pause's check-then-freeze is never
// between its read and its write). It is done when the unit is gone, thawed, or frozen by a pause since: a write of an earlier
// try that landed unconfirmed let a pause freeze the unit through systemd, and that freeze is not this hold's to undo. systemd
// "frozen" is a pause's only when systemd did not show this hold's own raw freeze (systemd 255 does not; holdNote.systemdFrozeSince).
func (h *held) thawOnce(ctx context.Context) bool {
	defer lockUnit(h.unit)()
	gone := true
	if info, statErr := os.Stat(h.unit); statErr == nil {
		gone = !info.IsDir()
	}
	if gone || h.pausedOver(ctx) || freezeUnit(h.unit, false) == nil {
		dropHoldNote(h.state, h.uid, h.note)
		return true
	}
	return false
}

// pausedOver says a pause owns the unit's freeze now: systemd says frozen, and it did not show this hold's own freeze.
func (h *held) pausedOver(ctx context.Context) bool {
	h.mu.Lock()
	reflects := h.reflects
	h.mu.Unlock()
	if h.fork == nil || reflects == nil || *reflects {
		return false
	}
	return h.fork.systemdState(ctx, filepath.Base(h.unit)) == systemdFrozen
}

// Release implements ports.Held.
func (h *held) Release() (time.Duration, bool, error) {
	h.mu.Lock()
	defer h.mu.Unlock()
	if !h.done {
		h.timer.Stop()
		h.done = true
		h.err = h.thaw()
		h.took = time.Since(h.started)
	}
	if h.root != nil {
		_ = h.root.Close()
		h.root = nil
	}
	return h.took, !h.expired, h.err
}

// forkLabels is how many of a screen's labels the fork's landing check compares.
const forkLabels = 30

// Labels implements ports.ForkSource: the device's visible labels, as look reads them.
func (f *ForkSource) Labels(ctx context.Context, device model.DeviceID) ([]string, error) {
	obs, err := OpenObservation(ctx, f.State, f.UID, device, f.Owners)
	if err != nil {
		return nil, err
	}
	limit := forkLabels
	summary, _, err := obs.Labels(ctx, observe.LabelOptions{Limit: &limit})
	if err != nil {
		return nil, err
	}
	out := make([]string, 0, len(summary.Labels))
	for i := range summary.Labels {
		out = append(out, summary.Labels[i].Label)
	}
	return out, nil
}

// Mono implements ports.ForkSource: the host's CLOCK_MONOTONIC.
func (*ForkSource) Mono() model.MonotonicNS {
	var ts unix.Timespec
	_ = unix.ClockGettime(unix.CLOCK_MONOTONIC, &ts)
	return model.MonotonicNS(ts.Nano())
}

// runRecordMax bounds a run's lock record (run_id, pid, started, session).
const runRecordMax = 4096

// RunEnd implements ports.ForkSource. A script run (frostline_run.acquire_run_locks) holds an flock on run-dev-KEY.lock in the
// state folder for as long as it runs and names itself in run-dev-KEY.json: {run_id, pid, session}. The record whose run_id is run
// is found, its lock must be held (else the run is over), its session must be the caller's, and the channel closes when its pid
// exits. The run is alive while it waits for the fork call that asks, so the pid cannot have been reused yet.
func (f *ForkSource) RunEnd(_ context.Context, run, session string) (<-chan struct{}, error) {
	notRunning := &ports.ErrForkSource{Why: "run " + run + " is not running: a fork ends with a run only while that run is running"}
	names, err := os.ReadDir(f.State)
	if err != nil {
		return nil, notRunning
	}
	for _, entry := range names {
		key, ok := strings.CutSuffix(entry.Name(), ".json")
		if !ok || !strings.HasPrefix(key, "run-dev-") || strings.Count(key, ".") > 0 {
			continue
		}
		var rec struct {
			RunID   string `json:"run_id"`
			Session string `json:"session"`
			PID     int    `json:"pid"`
		}
		body, readErr := readOwnFile(filepath.Join(f.State, entry.Name()), f.UID, runRecordMax)
		if readErr != nil || json.Unmarshal(body, &rec) != nil || rec.RunID != run || rec.PID <= 1 {
			continue
		}
		if rec.Session != session || !lockHeld(filepath.Join(f.State, key+".lock")) {
			return nil, notRunning
		}
		fd, gone, pidErr := events.Pidfd(rec.PID)
		if gone || pidErr != nil {
			return nil, notRunning
		}
		_ = unix.Close(fd)
		ended, _ := events.ExitChan(rec.PID)
		return ended, nil
	}
	return nil, notRunning
}

// readOwnFile reads a regular file of uid's, at most limit bytes, through no link.
func readOwnFile(path string, uid uint32, limit int64) ([]byte, error) {
	fd, err := unix.Open(path, unix.O_RDONLY|unix.O_NOFOLLOW|unix.O_NONBLOCK|unix.O_CLOEXEC, 0)
	if err != nil {
		return nil, err //nolint:wrapcheck // the caller only skips the file
	}
	file := os.NewFile(uintptr(fd), path) //nolint:gosec // a descriptor
	defer func() { _ = file.Close() }()
	var st unix.Stat_t
	if unix.Fstat(fd, &st) != nil || st.Mode&unix.S_IFMT != unix.S_IFREG || st.Uid != uid || st.Size > limit {
		return nil, errors.New("not a record of the account's")
	}
	body, err := io.ReadAll(io.LimitReader(file, limit))
	if err != nil {
		return nil, fmt.Errorf("read %s: %w", path, err)
	}
	return body, nil
}

// lockHeld says whether another process holds the flock on path (a run holds its run lock while it runs).
func lockHeld(path string) bool {
	fd, err := unix.Open(path, unix.O_RDONLY|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0)
	if err != nil {
		return false
	}
	defer func() { _ = unix.Close(fd) }()
	if unix.Flock(fd, unix.LOCK_SH|unix.LOCK_NB) == nil {
		_ = unix.Flock(fd, unix.LOCK_UN)
		return false
	}
	return true
}

// heldByFork says a fork of this core holds the unit still now (liveHolds).
func heldByFork(unit string) bool {
	_, held := liveHolds.Load(unit)
	return held
}
