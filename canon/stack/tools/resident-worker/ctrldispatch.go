package main

// The control server's dispatch (frostline_core._control_server's dispatch, which this replaces): every call validates,
// with host-owned facts only, that the session is the one this supervisor serves and is ready, and that the frames
// directory it pins is the live generation's; then it runs the observer command or the tap plan through the device
// mailbox exactly as the Python file route does (the same locks, counters, names and receipts), so a call over the
// socket and one through files interleave safely.

import (
	"bytes"
	"encoding/binary"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"math"
	"os"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"
	"unsafe"
)

const (
	planMagic         = 0x4652504c
	stepDown, stepUp  = 1, 3
	controlNameProbes = 256
	textReceiptLimit  = 4 * 1024 * 1024
	planReceiptLimit  = 64 * 1024
	planTimeout       = 10 * time.Second
	planLateMax       = 3_600_000  // the longest stretch of a gesture that is believed, in ms
	actMagic          = 0x43414C46 // 'FLAC'
	actOffset         = 192
	actSize           = 4 + 4 + 8 + 8 + 8 + 4*4 + 8 + 4 + 4
)

// ctrlDevice is one supervised session as the control server sees it (fields from the handoff record's "ctrl").
type ctrlDevice struct {
	state       string             // STATE: locks and counters
	key         string             // the session key the server publishes (the capture receipt's "session")
	appScale    int                // the scale the app sees (1..3): native capture's scale 0
	nonces      map[int64]struct{} // native capture nonces issued by this server (its epoch)
	sessionKey  string
	coreSocket  string
	sid         string
	tUp         json.RawMessage
	frames      string // the live frames directory path (renamed to frames.g<N> by a relaunch)
	textTimeout time.Duration
	screenW     float64
	screenH     float64
	screens     [][2]float64 // a phone with two screens: both sizes (ctrlscreen.go)
	startGen    int
	log         *ridLog // the version-2 request-ID log (CTRL-SPEC.md)

	mu     sync.Mutex
	pinFd  int
	pinKey [4]uint64 // generation, dev, ino, and how many times this generation's app was replaced alone
	closed bool
}

func newCtrlDevice(rec map[string]any) (*ctrlDevice, error) {
	d := &ctrlDevice{state: rStr(rec, "state"), key: rStr(rec, "key"), appScale: int(rNum(rec, "app_scale")), sessionKey: rStr(rec, "session_key"), coreSocket: rStr(rec, "core_socket"), sid: rStr(rec, "sid"),
		frames: rStr(rec, "frames"), textTimeout: time.Duration(rNum(rec, "text_timeout_s") * float64(time.Second)),
		screenW: rNum(rec, "screen_w"), screenH: rNum(rec, "screen_h"), screens: twoScreens(rec), pinFd: -1, log: newRidLog()}
	if t, ok := rec["t_up"]; ok {
		d.tUp, _ = json.Marshal(t)
	}
	if d.state == "" || d.key == "" || d.appScale < 1 || d.appScale > 3 || d.sessionKey == "" || d.sid == "" || d.frames == "" || d.textTimeout <= 0 || d.screenW <= 0 || d.screenH <= 0 {
		return nil, errors.New("control record incomplete")
	}
	d.startGen = generation(d.frames)
	fd, err := openDirNoFollow(d.frames)
	if err != nil {
		return nil, fmt.Errorf("frames directory: %w", err)
	}
	var st syscall.Stat_t
	if err := syscall.Fstat(fd, &st); err != nil {
		_ = syscall.Close(fd)
		return nil, err
	}
	d.pinFd, d.pinKey = fd, [4]uint64{uint64(d.startGen), st.Dev, st.Ino, appSwaps(fdPath(fd))}
	d.log.app(d.pinKey[3])
	return d, nil
}

// generation: the runner keeps generation N's frames/ as frames.g<N>, so the live one is 1 + the number of archives.
func generation(frames string) int {
	entries, err := os.ReadDir(filepath.Dir(frames))
	if err != nil {
		return 1
	}
	n := 1
	for _, e := range entries {
		if rest, ok := strings.CutPrefix(e.Name(), "frames.g"); ok && rest != "" && isDigits(rest) {
			n++
		}
	}
	return n
}

func isDigits(s string) bool {
	for _, c := range s {
		if c < '0' || c > '9' {
			return false
		}
	}
	return s != ""
}

func unavailable(why string) *ctrlError { return cfail("unavailable", why, nil) }

// readSession is the session record (empty: none). It is unavailable only when the core never answered for it.
func (d *ctrlDevice) readSession() (map[string]any, error) {
	s, _, found, err := readStoredSession(d.coreSocket, d.sessionKey, d.sid)
	if err != nil {
		return nil, unavailable("the session store is not answering (" + err.Error() + ")")
	}
	if !found {
		return map[string]any{}, nil
	}
	return s, nil
}

// pin returns a duplicate of the descriptor of the frames directory of the session's current generation, and that
// generation, or a refusal.
func (d *ctrlDevice) pin(cur map[string]any) (int, int, error) {
	tUp, _ := json.Marshal(cur["t_up"])
	if rStr(cur, "id") != d.sid || !bytes.Equal(tUp, d.tUp) {
		return -1, 0, cfail("no-session", "the device session changed or ended", nil)
	}
	switch rStr(cur, "state") {
	case "relaunching":
		return -1, 0, unavailable("the device is relaunching")
	case "ready":
	default:
		return -1, 0, cfail("no-session", "the device session changed or ended", nil)
	}
	want := d.startGen
	if g, ok := cur["generation"].(float64); ok && g > 0 {
		want = int(g)
	}
	// The directory is opened first and its generation counted after; then the path must still name that directory. A
	// relaunch in between (frames/ archived as frames.gN, a fresh frames/ made) is refused, so a generation number is
	// never paired with another generation's mailbox (REVIEW-1422 H2).
	fresh, err := openDirNoFollow(d.frames)
	if err != nil {
		return -1, 0, unavailable("the device frames directory is not available (" + err.Error() + ")")
	}
	defer func() { _ = syscall.Close(fresh) }()
	var st syscall.Stat_t
	if err := syscall.Fstat(fresh, &st); err != nil {
		return -1, 0, unavailable("the device frames directory is not available")
	}
	if pinHook != nil {
		pinHook()
	}
	live := generation(d.frames)
	var now syscall.Stat_t
	if syscall.Stat(d.frames, &now) != nil || now.Dev != st.Dev || now.Ino != st.Ino || live != want {
		return -1, 0, unavailable("the device is switching generations")
	}
	key := [4]uint64{uint64(live), st.Dev, st.Ino, appSwaps(fdPath(fresh))}
	d.mu.Lock()
	defer d.mu.Unlock()
	if d.closed {
		return -1, 0, cfail("no-session", "the device supervisor is stopping", nil)
	}
	if d.pinKey != key {
		nfd, err := dupFD(fresh) // the replacement first: a failure keeps the old pin intact
		if err != nil {
			return -1, 0, unavailable("the device frames directory is not available")
		}
		syscall.CloseOnExec(nfd)
		if d.pinFd >= 0 {
			_ = syscall.Close(d.pinFd)
		}
		d.pinFd, d.pinKey = nfd, key
		d.log.app(key[3])
	}
	out, err := dupFD(d.pinFd)
	if err != nil {
		return -1, 0, unavailable("the device frames directory is not available")
	}
	syscall.CloseOnExec(out)
	return out, live, nil
}

// Test hooks: pinHook runs between opening the frames directory and counting its generation; dupFD is syscall.Dup;
// tapAdmitHook runs right after a version-2 tap is admitted to the log; publishHook right before the last checks of a
// mailbox publication.
var (
	pinHook      func()
	dupFD        = syscall.Dup
	tapAdmitHook func()
	publishHook  func()
)

// stillLive: the pinned directory fr is still the one at the frames path, and the app is still the one it was pinned for
// (checked right before a mailbox publication).
func (d *ctrlDevice) stillLive(fr string) bool {
	var a, b syscall.Stat_t
	if syscall.Stat(fr, &a) != nil || syscall.Stat(d.frames, &b) != nil || a.Dev != b.Dev || a.Ino != b.Ino {
		return false
	}
	swaps := appSwaps(fr)
	d.mu.Lock()
	defer d.mu.Unlock()
	return d.pinKey[3] == swaps
}

// appSwaps is how many times DisplayHost replaced this generation's app alone (`frostline relaunch`): the "cycle" of
// app-only.done, 0 before the first. The frames directory and the generation stay the same then.
func appSwaps(fr string) uint64 {
	raw, err := readGuestFile(fr+"/app-only.done", 4096)
	if err != nil {
		return 0
	}
	var done struct {
		Cycle uint64 `json:"cycle"`
	}
	if json.Unmarshal(raw, &done) != nil {
		return 0
	}
	return done.Cycle
}

// dupPinned is a duplicate of the pinned frames directory's descriptor while the path still names that directory.
func (d *ctrlDevice) dupPinned() (int, bool) {
	var st syscall.Stat_t
	if syscall.Stat(d.frames, &st) != nil {
		return -1, false
	}
	d.mu.Lock()
	if d.closed || d.pinFd < 0 || d.pinKey[1] != st.Dev || d.pinKey[2] != st.Ino {
		d.mu.Unlock()
		return -1, false
	}
	fd, err := syscall.Dup(d.pinFd)
	d.mu.Unlock()
	if err != nil {
		return -1, false
	}
	return fd, true
}

// sample is present_wait's probe: the activity count of the pinned directory while the path still names it.
func (d *ctrlDevice) sample() (uint64, bool) {
	fd, ok := d.dupPinned()
	if !ok {
		return 0, false
	}
	defer func() { _ = syscall.Close(fd) }()
	return activityCount(fdPath(fd))
}

func (d *ctrlDevice) close() {
	d.mu.Lock()
	defer d.mu.Unlock()
	d.closed = true
	if d.pinFd >= 0 {
		_ = syscall.Close(d.pinFd)
		d.pinFd = -1
	}
}

// activityCount is frostline_demand.activity(frames)["count"]: the seqlocked record at offset 192 of display.present.
func activityCount(frames string) (uint64, bool) {
	fd, err := openRegular(frames+"/display.present", syscall.O_RDONLY)
	if err != nil {
		return 0, false
	}
	defer func() { _ = syscall.Close(fd) }()
	raw := make([]byte, actSize)
	again := make([]byte, 16)
	for range 4 {
		if n, err := syscall.Pread(fd, raw, actOffset); err != nil || n != actSize {
			return 0, false
		}
		seq := binary.LittleEndian.Uint64(raw[8:16])
		if seq&1 == 1 {
			continue
		}
		if n, err := syscall.Pread(fd, again, actOffset); err != nil || n != 16 || binary.LittleEndian.Uint64(again[8:16]) != seq {
			continue
		}
		if binary.LittleEndian.Uint32(raw[0:4]) != actMagic || binary.LittleEndian.Uint32(raw[4:8]) != 1 {
			return 0, false
		}
		return binary.LittleEndian.Uint64(raw[16:24]), true
	}
	return 0, false
}

// openRegular opens a guest-written file: the one rule set for every guest read and page write in the control server
// (VERIFY-1436 F4; the same rules as canon/go/adapters/guest, #1418, GUEST-INPUT.md):
//   - path is DIR/NAME with NAME one component; DIR is opened as a directory (a pinned /proc/self/fd/N);
//   - NAME is resolved with openat2 beneath DIR: no symlinks, no magic links, no mount crossings, and opened O_PATH
//     first, so a FIFO or a device node is never opened for I/O;
//   - the inode must be a regular file with one link, on DIR's filesystem, owned by the service user (guestUID);
//   - it is then reopened for flags (O_NONBLOCK, O_NOCTTY, close-on-exec) through the checked descriptor, never by name.
func openRegular(path string, flags int) (int, error) {
	dir, name := filepath.Split(path)
	if name == "" || name == "." || name == ".." || strings.ContainsRune(name, 0) {
		return -1, errors.New("not a single path component")
	}
	dfd, err := syscall.Open(strings.TrimSuffix(dir, "/"), oPath|syscall.O_DIRECTORY|syscall.O_CLOEXEC, 0)
	if err != nil {
		return -1, err
	}
	defer func() { _ = syscall.Close(dfd) }()
	return openRegularAt(dfd, name, flags)
}

// openRegularAt is openRegular's rules for NAME in the folder DFD is open on.
func openRegularAt(dfd int, name string, flags int) (int, error) {
	var dst syscall.Stat_t
	if err := syscall.Fstat(dfd, &dst); err != nil {
		return -1, err
	}
	node, err := openat2(dfd, name, oPath|syscall.O_NOFOLLOW|syscall.O_CLOEXEC,
		resolveBeneath|resolveNoSymlinks|resolveNoMagiclinks|resolveNoXdev)
	if err != nil {
		return -1, err
	}
	defer func() { _ = syscall.Close(node) }()
	var st syscall.Stat_t
	if err := syscall.Fstat(node, &st); err != nil {
		return -1, err
	}
	switch {
	case st.Mode&syscall.S_IFMT != syscall.S_IFREG:
		return -1, errors.New("not a regular file")
	case st.Nlink != 1:
		return -1, errors.New("a file with more than one link")
	case st.Dev != dst.Dev:
		return -1, errors.New("a file on another filesystem")
	case int(st.Uid) != guestUID():
		return -1, errors.New("a file of another owner")
	}
	for {
		fd, err := syscall.Open(fdPath(node), flags|syscall.O_NONBLOCK|syscall.O_NOCTTY|syscall.O_CLOEXEC, 0)
		if errors.Is(err, syscall.EINTR) {
			continue
		}
		return fd, err
	}
}

// guestUID is the owner every guest-written file must have: the service user the devices run as (this process's euid).
var guestUID = os.Geteuid

const (
	resolveNoXdev       = 0x01
	resolveNoMagiclinks = 0x02
	resolveNoSymlinks   = 0x04
	resolveBeneath      = 0x08
	sysOpenat2          = 437 // linux/arm64 and linux/amd64
)

func openat2(dirfd int, name string, flags int, resolve uint64) (int, error) {
	how := struct{ flags, mode, resolve uint64 }{uint64(flags), 0, resolve}
	p, err := syscall.BytePtrFromString(name)
	if err != nil {
		return -1, err
	}
	for {
		r, _, e := syscall.Syscall6(sysOpenat2, uintptr(dirfd), uintptr(unsafe.Pointer(p)), uintptr(unsafe.Pointer(&how)),
			unsafe.Sizeof(how), 0, 0)
		if e == syscall.EINTR || e == syscall.EAGAIN {
			continue
		}
		if e != 0 {
			return -1, e
		}
		return int(r), nil
	}
}

// errMalformedReceipt: a guest reply that is there but not a strict JSON object within its limit.
var errMalformedReceipt = errors.New("device reply is not a strict JSON object within its limit")

// receipt reads a guest reply (frostline_core._control_receipt): a regular file, no link, at most limit bytes, a JSON object.
func receipt(path string, limit int) (map[string]any, error) {
	out, _, err := receiptFile(path, limit)
	return out, err
}

// receiptFile is receipt that also reports the modification time of the file it read, taken from the opened descriptor, so
// the time and the bytes are those of one file. opened is false when nothing regular was opened (the error says why).
func receiptFile(path string, limit int) (out map[string]any, modified time.Time, err error) {
	fd, err := openRegular(path, syscall.O_RDONLY)
	if err != nil {
		return nil, time.Time{}, err
	}
	f := os.NewFile(uintptr(fd), path)
	defer func() { _ = f.Close() }()
	size := 0
	if info, statErr := f.Stat(); statErr == nil {
		modified, size = info.ModTime(), int(min(info.Size(), int64(limit)))
	}
	var buf bytes.Buffer // as large as the file: the limit is 4 MB, an answer a few KB, and every tap reads several
	buf.Grow(size + bytes.MinRead)
	if _, err := buf.ReadFrom(io.LimitReader(f, int64(limit)+1)); err != nil { // os.File retries EINTR
		return nil, modified, err // a read error is never a short reply
	}
	if buf.Len() > limit {
		return nil, modified, errMalformedReceipt
	}
	if ctrlValidate(buf.Bytes()) != nil { // strict: one value, no duplicate keys, valid UTF-8, bounded depth (F3)
		return nil, modified, errMalformedReceipt
	}
	if json.Unmarshal(buf.Bytes(), &out) != nil || out == nil {
		return nil, modified, errMalformedReceipt
	}
	return out, modified, nil
}

// flock is frostline_core.Flock with a deadline: a busy or abandoned lock is a typed refusal before anything was sent.
func (d *ctrlDevice) flock(name string, deadline time.Time, cancelled func() bool) (func(), error) {
	fd, err := syscall.Open(filepath.Join(d.state, name), syscall.O_RDWR|syscall.O_CREAT|syscall.O_CLOEXEC, 0o600)
	if err != nil {
		return nil, cfail("internal", "device lock unavailable", nil)
	}
	for {
		if cancelled() { // checked before the lock is granted, available or not (REVIEW-1422 M2)
			_ = syscall.Close(fd)
			return nil, cfail("no-session", "the device control server is stopping; nothing was sent", nil)
		}
		if !time.Now().Before(deadline) {
			_ = syscall.Close(fd)
			return nil, cfail("busy", "the device input is busy; nothing was sent", nil)
		}
		if syscall.Flock(fd, syscall.LOCK_EX|syscall.LOCK_NB) == nil {
			return func() { _ = syscall.Close(fd) }, nil
		}
		time.Sleep(5 * time.Millisecond)
	}
}

func (d *ctrlDevice) counterPath(name string) string {
	return filepath.Join(d.state, name+"-"+d.sid+".n")
}

func (d *ctrlDevice) counterGet(name string) int64 {
	b, err := os.ReadFile(d.counterPath(name))
	if err != nil {
		return 1
	}
	n, err := strconv.ParseInt(strings.TrimSpace(string(b)), 10, 64)
	if err != nil {
		return 1
	}
	return n
}

func (d *ctrlDevice) counterSet(name string, v int64) error {
	p := d.counterPath(name)
	tmp := strings.TrimSuffix(p, ".n") + ".tmp"
	if err := os.WriteFile(tmp, []byte(strconv.FormatInt(v, 10)), 0o644); err != nil {
		return err
	}
	return os.Rename(tmp, p)
}

func exists(path string) bool {
	var st syscall.Stat_t
	return syscall.Stat(path, &st) == nil
}

// stopBefore: the call's deadline or the server's cancellation, checked inside bounded scans before anything is
// sent (VERIFY-1422 M2, M5).
func stopBefore(deadline time.Time, cancelled func() bool) error {
	if cancelled() {
		return cfail("no-session", "the device control server is stopping; nothing was sent", nil)
	}
	if !time.Now().Before(deadline) {
		return cfail("timeout", "the deadline elapsed before the command was sent; nothing was sent", nil)
	}
	return nil
}

// probeFree is frostline_core._probe_free in bounded mode, within the call's deadline.
func probeFree(fr string, patterns []string, n int64, deadline time.Time, cancelled func() bool) (int64, error) {
	start := n
	for {
		if err := stopBefore(deadline, cancelled); err != nil {
			return 0, err
		}
		taken := false
		for _, p := range patterns {
			if exists(fr + "/" + fmt.Sprintf(p, n)) {
				taken = true
				break
			}
		}
		if !taken {
			return n, nil
		}
		n++
		if n-start > controlNameProbes {
			return 0, cfail("busy", "the device mailbox has too many occupied names; nothing was sent", nil)
		}
	}
}

// stopping refuses once the server stops: before publication nothing was sent; after it the command was (its outcome is
// unknown to the caller).
func stopping(cancelled func() bool, sent bool) error {
	if !cancelled() {
		return nil
	}
	if sent {
		return cfail("outcome-unknown", "the device control server stopped after the command was sent; its outcome is unknown", nil)
	}
	return cfail("no-session", "the device control server is stopping; nothing was sent", nil)
}

// beforePublish is the last check before a mailbox write: the call's deadline, the server's cancellation and the pinned
// directory still being the live one. Any failure sends nothing.
func (d *ctrlDevice) beforePublish(fr string, deadline time.Time, cancelled func() bool) error {
	if publishHook != nil {
		publishHook()
	}
	switch {
	case cancelled():
		return cfail("no-session", "the device control server is stopping; nothing was sent", nil)
	case !time.Now().Before(deadline):
		return cfail("timeout", "the deadline elapsed before the command was sent; nothing was sent", nil)
	case !d.stillLive(fr):
		return unavailable("the device is switching generations")
	}
	return nil
}

// dispatch runs one tree, look or tap call. session is the core's own word on the session's record, read as it sent the call:
// only the core can send one here (the channel). Without it the record is asked for.
func (d *ctrlDevice) dispatch(method string, p map[string]json.RawMessage, session map[string]any, deadline time.Time, cancelled func() bool) (map[string]any, error) {
	cur, err := session, error(nil)
	if cur == nil {
		if cur, err = d.readSession(); err != nil {
			return nil, err
		}
	}
	fd, gen, err := d.pin(cur)
	if err != nil {
		return nil, err
	}
	defer func() { _ = syscall.Close(fd) }()
	fr := fdPath(fd)
	switch method {
	case "ping": // version 2: the request-ID log's identities
		return map[string]any{"epoch": d.log.current(), "generation": gen}, nil
	case "seen":
		rid, _ := isString(p["rid"])
		return d.log.seen(gen, rid)
	case "frame.capture": // a read, not an effect: fenced, not logged
		want, err := d.fence(p)
		if err != nil {
			return nil, err
		}
		if want != gen {
			return nil, staleGeneration(gen)
		}
		ms, _ := isInt(p["timeout_ms"], 1, 5000)
		if raw, ok := p["native"]; ok {
			var n map[string]json.RawMessage
			_ = json.Unmarshal(raw, &n)
			scale, _ := isInt(n["scale"], 0, 3)
			return d.captureNative(fr, gen, int(scale), time.Duration(ms)*time.Millisecond, deadline, cancelled)
		}
		held, _ := isBool(p["held"])
		return d.capture(fr, gen, held, time.Duration(ms)*time.Millisecond, deadline, cancelled)
	case "tombstone":
		want, err := d.fence(p)
		if err != nil {
			return nil, err // a replacement server: nothing recorded
		}
		rid, _ := isString(p["rid"])
		return d.log.tombstone(gen, want, rid) // the generation is fenced under the log's lock
	case "tree", "look":
		all, _ := isBool(p["all_nodes"])
		hit, _ := isBool(p["hit"])
		arg := ""
		if all {
			arg = "all"
		}
		if hit {
			arg += " hit"
		}
		if reader, ok := isInt(p["reader"], 1, 1<<31-1); ok {
			arg += fmt.Sprintf(" on=%d", reader)
		}
		// the observer ends the look well before the caller gives up, and says what it had no time for (text_input.m, ax_budget)
		wait := time.Until(deadline)
		if ms, ok := isInt(p["wait_ms"], 1, ctrlCallBudget.Milliseconds()); ok {
			wait -= ctrlCallBudget - time.Duration(ms)*time.Millisecond // the deadline is ctrlCallBudget after the request came
		}
		arg += fmt.Sprintf(" wait=%d", max(1, wait.Milliseconds()))
		return d.textCmd(fr, "tree", arg, deadline, cancelled)
	case "plan":
		await, _ := isInt(p["await_ms"], 0, ctrlMaxAwaitMS)
		return d.logged(cur, fr, gen, p, planBytes(p["steps"]), time.Duration(await)*time.Millisecond, deadline, cancelled)
	case "tap":
		x, _ := isCoord(p["x"])
		y, _ := isCoord(p["y"])
		hold, _ := isInt(p["hold_ms"], 0, ctrlMaxHoldMS)
		w, h := d.screen(fr)
		if err := pointCheck(w, h, x, y, d.appScale); err != nil {
			return nil, err
		}
		// version 2: the request enters the log before its plan can be written; its plan is published at most once
		_, logged := isString(p["rid"])
		if logged {
			return d.logged(cur, fr, gen, p, tapSteps(x, y, hold), planTimeout, deadline, cancelled)
		}
		// version 1: frostline_core._send_plan's one retry on an abort of which the app has nothing (no request ID, no at-most-once)
		n, status, _, _, err := d.sendPlan(cur, fr, tapSteps(x, y, hold), 2, planTimeout, deadline, cancelled,
			func() error { return expireRows(cur) })
		if err != nil {
			return nil, err
		}
		if err := notDone(n, status); err != nil {
			return nil, err
		}
		return map[string]any{"plan": int(n), "injector": status}, nil
	}
	return nil, cfail("internal", "unknown method", nil)
}

// fence refuses a version-2 effect (tap, tombstone) meant for another server epoch, and returns the generation the caller
// means (the log checks it against its own under its lock).
func (d *ctrlDevice) fence(p map[string]json.RawMessage) (int, error) {
	epoch, _ := isString(p["epoch"])
	want, _ := isInt(p["generation"], 1, 1<<31-1)
	if now := d.log.current(); epoch != now {
		return 0, cfail("stale-epoch", "this control server, or the app it serves, is not the one the request was meant for; nothing was done",
			map[string]any{"epoch": now})
	}
	return int(want), nil
}

func tapSteps(x, y float64, hold int64) []byte {
	return append(step(stepDown, x, y, uint32(hold)), step(stepUp, x, y, 0)...)
}

// outcomeUnknown: a version-2 tap whose plan was published but whose end is not a reported "done" (the injector may have
// sent part of it). The injector's status is the guest's word, evidence only.
func outcomeUnknown(cause error, n int64, status string) *ctrlError {
	data := map[string]any{"plan": n}
	if status != "" {
		data["guest_status"] = status
	}
	msg := "the plan was published; its outcome is unknown"
	var ce *ctrlError
	if errors.As(cause, &ce) {
		msg += " (" + ce.Message + ")"
	}
	return cfail("outcome-unknown", msg, data)
}

// textCmd is frostline_core.text_cmd on a pinned directory.
func (d *ctrlDevice) textCmd(fr, verb, arg string, deadline time.Time, cancelled func() bool) (map[string]any, error) {
	n, err := d.publishText(fr, verb, arg, deadline, cancelled)
	if err != nil {
		return nil, err
	}
	result := fr + fmt.Sprintf("/frostline-text-result-%d.json", n)
	out, err := d.awaitText(fr, result, n, verb, deadline, cancelled)
	if err == nil {
		pruneAt(fr, "text", n)
	}
	return out, err
}

// The mailbox keeps its newest commands' files: every mailboxPruneEvery-th answered command removes the consumed names of the
// mailboxReach numbers below n-mailboxKeep. frostline_core.prune_mailbox, with the same numbers and names (density-6: a frames
// folder that only grew made every guest lookup of a missing name list more of it). The names come from the counter, never a
// listing, so a guest that floods its folder cannot stop the prune or make it cost more.
const (
	mailboxKeep       = 64
	mailboxPruneEvery = 32
	mailboxReach      = 128
)

var mailboxConsumed = map[string][]string{ //nolint:gochecknoglobals // a fixed table
	"text": {"frostline-text-cmd-%d.taken", "frostline-text-cmd-%d.started", "frostline-text-result-%d.json"},
	"plan": {"frostline-plan-result-%d.json"},
}

// pinnedFd is the descriptor FR names: the control server names its pinned frames directory /proc/self/fd/N (fdPath). Any
// other string is refused, so the prune never resolves a path a guest could have swapped for a link.
func pinnedFd(fr string) (int, bool) {
	num, ok := strings.CutPrefix(fr, "/proc/self/fd/")
	if !ok {
		return -1, false
	}
	fd, err := strconv.Atoi(num)
	return fd, err == nil && fd >= 0
}

// pruneAt prunes the pinned directory FR names (fdPath of the descriptor dispatch holds); any other string prunes nothing.
func pruneAt(fr, kind string, n int64) {
	if fd, ok := pinnedFd(fr); ok {
		pruneMailbox(fd, kind, n)
	}
}

// pruneMailbox runs after command n of kind was answered and read, on the pinned directory DFD that command went through:
// unlinkat by that descriptor, so a link the guest put at a name is removed, never followed, and a relaunch's new folder is
// never reached.
func pruneMailbox(dfd int, kind string, n int64) {
	if dfd < 0 || n%mailboxPruneEvery != 0 || n <= mailboxKeep {
		return
	}
	for k := max(1, n-mailboxKeep-mailboxReach); k < n-mailboxKeep; k++ {
		for _, name := range mailboxConsumed[kind] {
			_ = syscall.Unlinkat(dfd, fmt.Sprintf(name, k))
		}
	}
}

// publishText writes the observer command under text.lock (released by defer, so a recovered panic never keeps it).
// After the write, a failure says the command was sent.
func (d *ctrlDevice) publishText(fr, verb, arg string, deadline time.Time, cancelled func() bool) (int64, error) {
	unlock, err := d.flock("text.lock", deadline, cancelled)
	if err != nil {
		return 0, err
	}
	defer unlock()
	n, err := probeFree(fr, []string{"frostline-text-cmd-%d.txt", "frostline-text-cmd-%d.taken", "frostline-text-cmd-%d.started", "frostline-text-result-%d.json"}, d.counterGet("text"), deadline, cancelled)
	if err == nil {
		err = d.beforePublish(fr, deadline, cancelled)
	}
	if err != nil {
		return 0, err
	}
	if err := writeReplace(fr, fmt.Sprintf("frostline-text-cmd-%d.txt", n), []byte(verb+"\n"+arg)); err != nil {
		return 0, cfail("internal", "could not write the observer command; nothing was sent", nil)
	}
	if err := d.counterSet("text", n+1); err != nil {
		return 0, cfail("internal", "the observer command was sent, but its counter could not be advanced", map[string]any{"sent": true, "text_cmd": n})
	}
	return n, nil
}

// awaitText waits for the observer's answer to command n.
func (d *ctrlDevice) awaitText(fr, result string, n int64, verb string, deadline time.Time, cancelled func() bool) (map[string]any, error) {
	waitFrom := time.Now()
	until := waitFrom.Add(d.textTimeout)
	if deadline.Before(until) {
		until = deadline
	}
	for !textWaitOver(until) {
		if out, err := receipt(result, textReceiptLimit); err == nil {
			return out, nil
		}
		time.Sleep(min(5*time.Millisecond, max(0, time.Until(until))))
		if err := stopping(cancelled, true); err != nil {
			return nil, err
		}
	}
	stall := textStall(fr, n, time.Since(waitFrom), d.textTimeout)
	data := map[string]any{"text_cmd": n, "taken": stall.taken, "started": stall.started, "read_state": stall.state,
		"waited_ms": stall.waitedMS, "read_why": stall.why, "next": stall.next}
	if stall.queuedMS >= 0 {
		data["queued_ms"] = stall.queuedMS
	}
	return nil, cfail("timeout", fmt.Sprintf("no observer result for text command %d (%s): %s", n, verb, stall.why), data)
}

// textWaitOver reports whether the wait for an observer answer due by until has ended: at until. A variable only so that a
// test can also hold the wait open until its fake observer has claimed or marked the command, so the timeout answer it
// checks is about a known state whatever the host's load.
var textWaitOver = func(until time.Time) bool { return !time.Now().Before(until) }

// textStallInfo is why observer command n has no answer (frostline_core.text_cmd_stall; soak 11-25): the in-app observer
// claims a command (.taken), runs it on the app's main queue and marks the moment it starts (.started, queued_ms), then
// answers. no-pickup: no .taken, the observer is not polling. walking: .started, the app's main thread began the read (after
// queuedMS) and has not finished it. blocked: .taken, no .started, and the command before it is in the same state (claimed, not
// started, no result): the main thread has not started two reads in a row. queued: .taken and no .started, the main thread has
// not started it (busy or blocked). Nothing here measures the host's load.
type textStallInfo struct {
	state, why, next string
	waitedMS         int64
	queuedMS         int64 // -1 when the marker does not say
	taken, started   bool
}

// startedMarker reads the observer's .started marker, which the guest writes: a regular file or nothing (a link, pipe or
// folder is not the observer's mark), opened once without following a link, so the modification time and the bytes are the
// same file's. Only a finite non-negative queued_ms survives (else -1). ok is false when there is no such file.
func startedMarker(path string) (modified time.Time, queuedMS int64, ok bool) {
	out, modified, err := receiptFile(path, 256)
	if err != nil && errors.Is(err, errMalformedReceipt) {
		return modified, -1, true // a regular file that says nothing usable still means the read started
	}
	if err != nil {
		return time.Time{}, -1, false
	}
	v, isNumber := out["queued_ms"].(float64)
	if !isNumber || math.IsNaN(v) || math.IsInf(v, 0) || v < 0 || v > 86_400_000 {
		return modified, -1, true
	}
	return modified, int64(math.Round(v)), true
}

// stuckBefore: the command before n was claimed, never started and never answered.
func stuckBefore(fr string, n int64) bool {
	previous := fr + fmt.Sprintf("/frostline-text-cmd-%d", n-1)
	if !lexists(previous + ".taken") {
		return false
	}
	if _, _, started := startedMarker(previous + ".started"); started {
		return false
	}
	return !lexists(fr + fmt.Sprintf("/frostline-text-result-%d.json", n-1))
}

func textStall(fr string, n int64, waited, timeout time.Duration) textStallInfo {
	base := fr + fmt.Sprintf("/frostline-text-cmd-%d", n)
	taken := lexists(base + ".taken")
	modified, queued, started := startedMarker(base + ".started")
	info := textStallInfo{taken: taken, started: started, queuedMS: queued, waitedMS: max(0, waited.Milliseconds())}
	const relaunch = "if reads keep timing out, frostline relaunch restarts the app and keeps its data"
	switch {
	case !taken && !started:
		info.state = "no-pickup"
		info.why = "the in-app observer did not pick it up in " + strconv.FormatFloat(timeout.Seconds(), 'g', -1, 64) + "s (it is not running)"
		info.next = "frostline look --out PATH (to see the screen), then frostline relaunch (restarts the app, keeps its data)"
	case started:
		info.state = "walking"
		lead := ""
		if queued >= 0 {
			lead = fmt.Sprintf("started after %.1f s in the main-thread queue and ", float64(queued)/1000)
		}
		walked := min(max(0, time.Since(modified).Seconds()), max(0, waited.Seconds())) // an old mtime cannot out-wait the wait
		info.why = fmt.Sprintf("read %shas not finished walking the tree after %.1f s (the app's main thread is busy or blocked)", lead, walked)
		info.next = "retry with a longer timeout (frostline wait LABEL --timeout 20), or look (it reads less); " + relaunch
	case n > 1 && stuckBefore(fr, n):
		info.state = "blocked"
		info.why = "the app's main thread has not started this read or the one before it (blocked)"
		info.next = "frostline relaunch (restarts the app, keeps its data); a longer wait (frostline wait LABEL --timeout 20) only helps if the app is busy rather than blocked"
	default:
		info.state = "queued"
		info.why = fmt.Sprintf("the app's main thread has not started the read after %.1f s (busy or blocked)", waited.Seconds())
		info.next = "retry with a longer timeout (frostline wait LABEL --timeout 20); frostline status shows how busy the host is; " + relaunch
	}
	return info
}

// writeReplace writes a private temporary file in dir and renames it over name (os.replace).
func writeReplace(dir, name string, body []byte) error {
	f, err := os.CreateTemp(dir, ".frostline-text-")
	if err != nil {
		return err
	}
	tmp := f.Name()
	defer func() { _ = os.Remove(tmp) }()
	if _, err := f.Write(body); err != nil {
		_ = f.Close()
		return err
	}
	if err := f.Close(); err != nil {
		return err
	}
	return os.Rename(tmp, dir+"/"+name)
}

func step(kind uint32, x, y float64, delay uint32) []byte {
	b := make([]byte, 32)
	binary.LittleEndian.PutUint32(b[0:], kind)
	binary.LittleEndian.PutUint32(b[4:], delay)
	binary.LittleEndian.PutUint64(b[8:], math.Float64bits(x))
	binary.LittleEndian.PutUint64(b[16:], math.Float64bits(y))
	return b // arg, reserved: 0
}

// sendPlan is frostline_core._send_plan on a pinned directory: up to attempts publications (version 1 retries once with
// a re-read context id on an abort of which the app has nothing; version 2 passes 1). sent reports whether any plan was published: after that, a
// failure leaves the outcome unknown. late is by how many milliseconds the gesture was stretched. prePublish (the screen refs' expiry) runs only once every check before the first
// publication has passed, immediately before it (VERIFY-1422 L1).
func (d *ctrlDevice) sendPlan(cur map[string]any, fr string, steps []byte, attempts int, awaitFor time.Duration, deadline time.Time, cancelled func() bool, prePublish func() error) (n int64, status string, late int, sent bool, err error) {
	for attempt := 1; attempt <= attempts; attempt++ {
		n, err = d.publishPlan(cur, fr, steps, deadline, cancelled, prePublish)
		prePublish = nil
		if n > 0 {
			sent = true
		}
		if err != nil {
			return n, status, late, sent, err
		}
		result := fr + fmt.Sprintf("/frostline-plan-result-%d.json", n)
		until := time.Now().Add(awaitFor)
		var value map[string]any
		for time.Now().Before(until) && time.Now().Before(deadline) {
			if v, rerr := receipt(result, planReceiptLimit); rerr == nil {
				value = v
				break
			}
			time.Sleep(5 * time.Millisecond)
			if serr := stopping(cancelled, true); serr != nil {
				return n, status, late, sent, serr
			}
		}
		if value == nil {
			return n, status, late, sent, cfail("timeout", fmt.Sprintf("no injector result for plan %d", n), map[string]any{"plan": n})
		}
		pruneAt(fr, "plan", n)
		st, ok := value["status"].(string)
		if !ok || st == "" || len(st) > 64 {
			return n, status, late, sent, cfail("device-failed", fmt.Sprintf("the injector result for plan %d has no usable status", n), map[string]any{"plan": n})
		}
		status = st
		if ms, ok := value["stretched_ms"].(float64); ok && ms >= 1 && ms <= planLateMax { // guest-written: bounded
			late = int(ms)
		}
		// a plan of which the app has a part is not sent again: a tap whose finger was down would be two taps. An injector that does not say
		// how much it sent may have sent some.
		begun := st == "abort" && value["sent"] != 0.0
		if st == "done" || begun || attempt == attempts {
			return n, status, late, sent, nil
		}
		if c, cerr := contextFromFrames(fr, deadline, cancelled); cerr == nil && c > 0 {
			if err := d.withLock("input.lock", deadline, cancelled, func() error { return d.counterSet("context", c) }); err != nil {
				return n, status, late, sent, err
			}
		}
	}
	return n, status, late, sent, nil
}

// withLock runs fn holding the named mailbox lock, released by defer (a recovered panic never keeps it: VERIFY-1422 M4).
func (d *ctrlDevice) withLock(name string, deadline time.Time, cancelled func() bool, fn func() error) error {
	unlock, err := d.flock(name, deadline, cancelled)
	if err != nil {
		return err
	}
	defer unlock()
	return fn()
}

// publishPlan writes one plan under input.lock. It returns the plan's number once the plan file exists (n > 0 means
// sent, even with an error after it), or 0 and why nothing was sent.
func (d *ctrlDevice) publishPlan(cur map[string]any, fr string, steps []byte, deadline time.Time, cancelled func() bool, prePublish func() error) (int64, error) {
	var published int64
	err := d.withLock("input.lock", deadline, cancelled, func() error {
		n, err := probeFree(fr, []string{"frostline-input-plan-%d.bin"}, d.counterGet("plan"), deadline, cancelled)
		if err != nil {
			return err
		}
		if n < 1 || n > 2147483646 {
			return cfail("session", fmt.Sprintf("plan sequence exhausted (the input plan numbers ran out at %d); start a new session", n),
				map[string]any{"next": "frostline down; frostline up APP"})
		}
		ctx, err := d.contextID(cur, fr, deadline, cancelled)
		if err != nil {
			return err
		}
		if ctx < 0 || ctx > math.MaxUint32 {
			return cfail("internal", "the CA context id does not fit a plan", nil)
		}
		if err := d.beforePublish(fr, deadline, cancelled); err != nil {
			return err
		}
		if prePublish != nil {
			if err := prePublish(); err != nil {
				return err
			}
		}
		payload := make([]byte, 16, 16+len(steps))
		binary.LittleEndian.PutUint32(payload[0:], planMagic)
		binary.LittleEndian.PutUint32(payload[4:], 2)
		binary.LittleEndian.PutUint32(payload[8:], uint32(ctx))
		binary.LittleEndian.PutUint32(payload[12:], uint32(len(steps)/32))
		payload = append(payload, steps...)
		if err := writeExclusive(fr+fmt.Sprintf("/frostline-input-plan-%d.bin", n), payload); err != nil {
			return cfail("internal", "could not write the input plan; nothing was sent", nil)
		}
		published = n
		if err := d.counterSet("plan", n+1); err != nil {
			return cfail("internal", "the input plan was sent, but its counter could not be advanced", map[string]any{"sent": true, "plan": n})
		}
		return nil
	})
	return published, err
}

func writeExclusive(path string, b []byte) error {
	fd, err := syscall.Open(path, syscall.O_WRONLY|syscall.O_CREAT|syscall.O_EXCL|syscall.O_CLOEXEC, 0o600)
	if err != nil {
		return err
	}
	defer func() { _ = syscall.Close(fd) }()
	for len(b) > 0 {
		k, err := syscall.Write(fd, b)
		if err != nil {
			return err
		}
		b = b[k:]
	}
	return nil
}

// contextID: the session's context counter, else the session record's, else the newest uis-initialization row's.
func (d *ctrlDevice) contextID(cur map[string]any, fr string, deadline time.Time, cancelled func() bool) (int64, error) {
	if b, err := os.ReadFile(d.counterPath("context")); err == nil {
		if v, err := strconv.ParseInt(strings.TrimSpace(string(b)), 10, 64); err == nil {
			return v, nil
		}
	}
	if v, ok := cur["context"].(float64); ok && v != 0 {
		return int64(v), nil
	}
	c, err := contextFromFrames(fr, deadline, cancelled)
	if err != nil {
		return 0, err
	}
	if c > 0 {
		return c, nil
	}
	return 0, cfail("not-found", "no CA context id yet (the app has not logged a uis-initialization row with a level-0 context)",
		map[string]any{"next": "frostline wait --still, then repeat the call"})
}

// contextFromFrames is frostline_framelogs.context_id in its bounded mode: the 512 first uis-initialization rows, newest
// 200 by mtime, snapshots preferred over scene-layer-set receipts.
func contextFromFrames(fr string, deadline time.Time, cancelled func() bool) (int64, error) {
	names := readNamesCapped(fr, ctrlScanNames) // bounded enumeration (REVIEW-1422 M5)
	type row struct {
		name  string
		mtime int64
	}
	var rows []row
	for _, n := range names {
		if !strings.HasPrefix(n, "uis-initialization-") || !strings.HasSuffix(n, ".json") {
			continue
		}
		if len(rows) >= 512 {
			break
		}
		if err := stopBefore(deadline, cancelled); err != nil {
			return 0, err
		}
		var st syscall.Stat_t
		if syscall.Lstat(fr+"/"+n, &st) != nil {
			continue
		}
		rows = append(rows, row{n, st.Mtim.Nano()})
	}
	sort.SliceStable(rows, func(i, j int) bool { return rows[i].mtime > rows[j].mtime })
	if len(rows) > 200 {
		rows = rows[:200]
	}
	var fallback int64
	for _, r := range rows {
		if err := stopBefore(deadline, cancelled); err != nil {
			return 0, err
		}
		v, err := receipt(fr+"/"+r.name, 256*1024)
		if err != nil {
			continue
		}
		for _, h := range []any{v["frame"], v} {
			holder, ok := h.(map[string]any)
			if !ok {
				continue
			}
			layers := holder["scene_layers"]
			if layers == nil || layers == false {
				if snap, ok := holder["snapshot"].(map[string]any); ok {
					layers = snap["layers"]
				}
			}
			if c := levelZero(layers, "context_id", true); c != 0 {
				return c, nil
			}
		}
		if fallback == 0 && v["event"] == "scene-layer-set" {
			fallback = levelZero(v["layers"], "context", false)
		}
	}
	return fallback, nil
}

func levelZero(layers any, key string, snapshot bool) int64 {
	list, ok := layers.([]any)
	if !ok {
		return 0
	}
	for _, l := range list {
		layer, ok := l.(map[string]any)
		if !ok || (snapshot && !truthy(layer["is_ca_context"])) {
			continue
		}
		level, ok1 := intOf(layer["level"], 0)
		ctx, ok2 := intOf(layer[key], 0)
		if ok1 && ok2 && level == 0 && ctx != 0 {
			return ctx
		}
	}
	return 0
}

func truthy(v any) bool {
	switch t := v.(type) {
	case bool:
		return t
	case float64:
		return t != 0
	case string:
		return t != ""
	case []any:
		return len(t) > 0
	case map[string]any:
		return len(t) > 0
	}
	return false
}

// intOf is Python's int(v or default) for the JSON values a layer row holds.
func intOf(v any, def int64) (int64, bool) {
	switch t := v.(type) {
	case nil:
		return def, true
	case bool:
		if t {
			return 1, true
		}
		return def, true
	case float64:
		if math.IsInf(t, 0) || math.IsNaN(t) {
			return 0, false
		}
		if t == 0 {
			return def, true
		}
		return int64(t), true
	case string:
		if t == "" {
			return def, true
		}
		i, err := strconv.ParseInt(strings.TrimSpace(t), 10, 64)
		return i, err == nil
	}
	return 0, false
}

// pointCheck is frostline_core.point_check for a tap; scale is how many pixels a point has in the device's own pictures.
func pointCheck(w, h, x, y float64, scale int) error {
	if x >= 0 && x < w && y >= 0 && y < h {
		return nil
	}
	msg := fmt.Sprintf("point %s,%s is outside the %dx%d screen (points, not pixels)", pyG(x), pyG(y), int(w), int(h))
	screen := []int{int(w), int(h)}
	if k := float64(scale); x/k >= 0 && x/k < w && y/k >= 0 && y/k < h {
		fixed := fmt.Sprintf("%d %d", roundEven(x/k), roundEven(y/k))
		return cfail("usage", fmt.Sprintf("%s: these look like pixels of a %dx picture; in points they are %s", msg, scale, fixed),
			map[string]any{"next": fmt.Sprintf("frostline tap %s   (pixels / %d; look gives points)", fixed, scale), "screen": screen})
	}
	return cfail("usage", msg, map[string]any{"next": "frostline look   (the frames of what is on screen, in points)", "screen": screen})
}

// pyG is Python's '%g'.
func pyG(v float64) string { return strconv.FormatFloat(v, 'g', 6, 64) }

// roundEven is Python's round(): halves to even.
func roundEven(v float64) int64 { return int64(math.RoundToEven(v)) }

// expireRows is frostline_core.expire_rows: invalidate the session's active ref frame before a mutating input.
func expireRows(cur map[string]any) error {
	if rStr(cur, "run") == "" {
		return nil // a session without a run publishes no ref frame
	}
	path := filepath.Join(rStr(cur, "run"), "rows.json")
	b, err := os.ReadFile(path)
	if err != nil {
		return nil //nolint:nilerr // no rows file to read: nothing to expire
	}
	var doc map[string]json.RawMessage
	if json.Unmarshal(b, &doc) != nil || doc == nil {
		return nil //nolint:nilerr // not a rows file this worker can rewrite (or `null`): nothing to expire
	}
	var active bool
	if json.Unmarshal(doc["active"], &active) != nil || !active {
		return nil //nolint:nilerr // no active frame: nothing to expire
	}
	doc["active"] = json.RawMessage("false")
	out, err := json.Marshal(doc)
	if err == nil {
		f, cerr := os.CreateTemp(filepath.Dir(path), ".rows-")
		if cerr != nil {
			err = cerr
		} else {
			tmp := f.Name()
			_, err = f.Write(out)
			if cerr := f.Close(); err == nil {
				err = cerr
			}
			if err == nil {
				err = os.Rename(tmp, path)
			}
			_ = os.Remove(tmp)
		}
	}
	if err != nil {
		return cfail("internal", "could not invalidate the screen ref frame", map[string]any{"next": "frostline look --only buttons"})
	}
	return nil
}
