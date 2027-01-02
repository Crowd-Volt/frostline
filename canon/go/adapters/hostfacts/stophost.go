package hostfacts

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"syscall"
	"time"

	"frostline/domain/lifecycle"
	"frostline/domain/nextstep"
	"frostline/internal/events"
	"frostline/internal/lockwait"
	"frostline/internal/statelayout"
	"frostline/ports"
)

// The background build's pause (frostline_core BG_HOLD_S and BG_FROZEN_MAX_S, root's decision of 2026-11-19): during its cache
// generation the build stays paused this long after the user's last launch or down, for at most this long in all per build.
const (
	bgHoldS      = 25.0
	bgFrozenMaxS = 120.0
	// a launch whose pause record is younger than this (and whose process lives) is still booting
	bgBootingS = 180.0
	// PoolLockWait is how long a stop waits for a device's pool lock (frostline_warm_pool.POOL_LOCK_WAIT_S).
	PoolLockWait = 30 * time.Second
	bgDevice     = "bgcache"
	thawTimeout  = 15 * time.Second
)

// Stopper is ports.Stopper with the stop's begin and end done in the core itself: the device's pool (its refill request and
// epoch, under its pool lock) and the background build's pause (AGENT_ROOT/bgcache.frozen). These are the files the warm
// pool and the background worker share with it, written in the formats they read. What follows a clean stop's answer is a runtime
// job (Jobs).
type Stopper struct {
	// Jobs starts the job that follows a clean stop's answer (`_cache-kick --after-down`); nil starts none (the lab route).
	Jobs ports.RuntimeJobs
	// Records are the session records the stop is judged by (the core's `down`).
	Records StopRecords
	// Thaw resumes a paused systemd unit (systemctl --user thaw); nil runs systemctl.
	Thaw  func(ctx context.Context, unit string) error
	Now   func() time.Time
	State string
	// Stopped is the store's copy of a session's record under its run (ports.RunSession): the record of a session a newer one
	// replaced on the device. nil: there is none.
	Stopped func(ctx context.Context, sid string) ([]byte, bool, error)
	// PoolHost is what the pool's default reads of the host: MemTotal in GiB and whether it is a team box (the host's when nil).
	PoolHost func() (memGiB float64, team bool)
	// Orphan is why a record that is not over is orphaned (its boot or supervisor is gone: service.Judge), "" while it lives.
	Orphan func(raw []byte) string
	// Procs are the device processes the core's own process query (`_ps`) sees, for the wait on a session's prefix (the core's
	// own account's device cgroups when nil).
	Procs func(ctx context.Context) ([]lifecycle.DeviceProc, error)
	// Kit is the kit's own helpers a stop runs (its mount helper, the warm pool's refill launch). nil is a state with no kit
	// custody (the lab route): no mount is released, no run receipt is checked and no
	// refill is started.
	Kit StopHelpers
	// Systemctl runs `systemctl --user` (UserSystemctl when nil).
	Systemctl Systemctl
	// Runs is the folder of the session runs (STATE/runs when empty); BootID is this boot's id (read from /proc when empty).
	Runs, BootID string
	// Roots are the cgroup tree, /proc and the mount census the teardown reads (the host's when empty).
	Roots teardownRoots
	// Background runs the start of what follows a stop's answer as a task the core's stop waits for (service.Tasks.Go); false is a
	// core that is stopping, and nothing is started. nil runs it in a goroutine of its own.
	Background func(func()) bool
	// random is where a refill token's random part comes from (crypto/rand when nil).
	random io.Reader
	// PoolPolicy is the box's pool policy (WarmPoolFile when empty).
	PoolPolicy string
	// tidy is the records' retention pass somebody's launch or stop asked for (askTidy, tidyUp).
	tidy tidyAsk
	// LockWait is the pool lock's wait (PoolLockWait when zero).
	// JobHold is how long a running job holds the next one back (0: jobHoldMax): a job that hangs must not skip every later one.
	JobHold  time.Duration
	LockWait time.Duration
	// execGrace and execKillWait are stopExecs' waits (execGrace, execKillWait when zero).
	execGrace, execKillWait time.Duration
	// kicking is set from a job's start until it has ended.
	kicking atomic.Bool
	// bg makes each read, decision and write of the background build's records one step: the core is one process and two
	// devices' downs run in it at once, where Python ran each stop step as its own process.
	bg sync.Mutex
	// NoBackground is a stop that leaves any background build alone (the lab route: a tree's stop never paused, held or thawed
	// one, and the tree keeps its generation under STATE/frostline-state, not the installed layout generating() reads).
	NoBackground bool
}

var _ ports.Stopper = (*Stopper)(nil)

// StopHelpers are the kit's own helpers a stop runs (adapters/pyruntime.StopHelpers).
type StopHelpers interface {
	// Unmount runs the kit mount helper's umount of a mount a dead runner left.
	Unmount(ctx context.Context, target string) error
	// StartRefill starts the warm pool's refill of the caller's device for a request token as the core's own step; it
	// outlives the stop.
	StartRefill(ctx context.Context, as ports.RunAs, token string)
	// ReleaseStable releases the shared stable roots no launch uses (`down --all`'s last step) and answers the targets released.
	ReleaseStable(ctx context.Context) json.RawMessage
	// KitHome is the installed kit's folder (the warm pool's kit id).
	KitHome() string
}

// StopRecords are the session records a stop's begin reads: a device's own ("" is the solo device), and whether a foreground
// session (any device but the background one) is booting or running.
type StopRecords interface {
	OfDevice(ctx context.Context, device string) ([]byte, bool, error)
	ForegroundLive(ctx context.Context) (bool, error)
	// DeviceUp is ForegroundLive without the warm pool's standbys nobody took.
	DeviceUp(ctx context.Context) (bool, error)
	// Starting is whether a foreground device is between its start and its first picture.
	Starting(ctx context.Context) (bool, error)
}

func (s *Stopper) now() time.Time {
	if s.Now != nil {
		return s.Now()
	}
	return time.Now()
}

func (s *Stopper) agent() string { return statelayout.AgentRoot(s.State) }

// Begin implements ports.Stopper (frostline_commands.lifecycle.down_step "begin"): the device's refill is withdrawn and its
// epoch bumped under its pool lock, unless the session is a developer overlay or the stop means another session; then the
// background build is thawed (its own device: a frozen unit takes no stop signal) or released when its pause is due.
func (s *Stopper) Begin(ctx context.Context, as ports.RunAs, w ports.StopSpec) (ports.StopBegin, error) {
	var out ports.StopBegin
	doc, epoch, err := s.cancelRefill(ctx, as.Device, w)
	if err != nil {
		return out, err
	}
	out.PoolEpoch = epoch
	if truthy(doc["dev_overlay"]) {
		out.Overlay = true
		return out, nil
	}
	if s.NoBackground {
		return out, nil
	}
	s.bg.Lock()
	defer s.bg.Unlock()
	if as.Device == bgDevice {
		s.thaw(ctx)
	} else {
		s.releaseIfDue(ctx)
	}
	return out, nil
}

// End implements ports.Stopper (down_step "end", frostline_core._bg_hold): the hold counts from the user's last down.
func (s *Stopper) End(ctx context.Context, _ ports.RunAs) error {
	if s.NoBackground {
		return nil
	}
	s.bg.Lock()
	defer s.bg.Unlock()
	rec := s.frozen()
	if rec == nil || s.held(ctx, rec) {
		return nil
	}
	end := s.holdEnd(rec)
	if !s.generating() || end <= epochS(s.now()) {
		s.thaw(ctx)
		return nil
	}
	rec["launching"], rec["hold_until"] = false, end
	s.writeFrozen(rec)
	return nil
}

// cancelRefill is frostline_warm_pool._pool_down_cancel: the record, and the epoch when the refill was withdrawn.
func (s *Stopper) cancelRefill(ctx context.Context, device string, w ports.StopSpec) (map[string]any, *int, error) {
	dir := statelayout.DeviceRoot(s.State, device)
	if st, err := os.Stat(dir); device == "" || err != nil || !st.IsDir() {
		doc, _, err := s.record(ctx, device)
		return doc, nil, err
	}
	unlock, err := s.lock(ctx, filepath.Join(dir, "pool.lock"), device)
	if err != nil {
		return nil, nil, err
	}
	defer unlock()
	doc, raw, err := s.record(ctx, device)
	if err != nil {
		return nil, nil, err
	}
	ask := lifecycle.DownAsk{Session: w.Session, StartedBefore: w.StartedBefore, Unclaimed: w.Unclaimed}
	if truthy(doc["dev_overlay"]) || lifecycle.DownMismatch(ask, device, lifecycle.DownSessionOf(raw)) != "" {
		return doc, nil, nil
	}
	if rmErr := os.Remove(filepath.Join(dir, "pool-refill.json")); rmErr != nil && !errors.Is(rmErr, os.ErrNotExist) {
		return nil, nil, fmt.Errorf("withdraw the device's refill: %w", rmErr)
	}
	n, err := bumpEpoch(dir)
	if err != nil {
		return nil, nil, err
	}
	return doc, &n, nil
}

// AllBegin implements ports.Stopper: `down --all` withdraws every pending refill of the account's devices and bumps each
// device's epoch under its pool lock, before the verb's snapshot, so a refill still deciding finishes first (and its standby is in
// the snapshot) and none starts after (lab 3 v198, REVIEW-1266 P1-3; the deleted frostline_warm_pool._pool_withdraw_all,
// testdata/stop_withdraw_golden.json). A device whose lock cannot be opened or stays held past the wait is left as it is, and is
// named in the answer with why (root ruling 12-08: Python raised on an unopenable lock; skipping it in silence would hide a
// refill that may still start a standby), so the verb fails the call; the other devices are still withdrawn. It answers the
// devices whose request it removed.
func (s *Stopper) AllBegin(ctx context.Context, _ ports.RunAs) (ports.AllBegun, error) {
	reqs, err := refillRequests(s.State)
	if err != nil {
		return ports.AllBegun{}, err
	}
	withdrawn := []string{}
	var left []ports.Unwithdrawn
	for _, req := range reqs { // sorted, as Python's sorted glob
		dir := filepath.Dir(req)
		unlock, why, lerr := s.take(ctx, filepath.Join(dir, "pool.lock"))
		if lerr != nil {
			return ports.AllBegun{}, lerr // the call was cancelled
		}
		if why != "" {
			left = append(left, ports.Unwithdrawn{Device: filepath.Base(dir), Why: why})
			continue // that device is left as it is
		}
		if syscall.Unlink(req) == nil { // a file only, as Python's unlink
			withdrawn = append(withdrawn, filepath.Base(dir))
		}
		_, err = bumpEpoch(dir)
		unlock()
		if err != nil {
			return ports.AllBegun{}, err
		}
	}
	out, err := json.Marshal(withdrawn)
	if err != nil {
		return ports.AllBegun{}, fmt.Errorf("the withdrawn devices: %w", err)
	}
	return ports.AllBegun{Withdrawn: out, Unwithdrawn: left}, nil
}

// refillRequests lists the warm pool's pending refill requests of the core's own devices, sorted.
func refillRequests(state string) ([]string, error) {
	reqs, err := filepath.Glob(filepath.Join(statelayout.AgentRoot(state), "devices", "*", "pool-refill.json"))
	if err != nil {
		return nil, fmt.Errorf("list the refill requests: %w", err)
	}
	return reqs, nil
}

// ReleaseStable implements ports.Stopper: the kit's release of the shared stable roots no launch uses, after `down --all` stopped
// its devices. A stop with no kit (the lab tree's) releases none.
func (s *Stopper) ReleaseStable(ctx context.Context, _ ports.RunAs) json.RawMessage {
	if s.Kit == nil {
		return json.RawMessage("[]")
	}
	return s.Kit.ReleaseStable(ctx)
}

func (s *Stopper) record(ctx context.Context, device string) (map[string]any, []byte, error) {
	raw, found, err := s.Records.OfDevice(ctx, device)
	if err != nil {
		return nil, nil, fmt.Errorf("read the device's session record: %w", err)
	}
	var doc map[string]any
	if !found || json.Unmarshal(raw, &doc) != nil {
		return nil, nil, nil //nolint:nilerr // a record that is not a session is none, as the verb reads it
	}
	return doc, raw, nil
}

// unusablePoolLock is take's why for a lock that cannot be opened as a regular file.
const unusablePoolLock = "its pool lock could not be opened (a link, a folder or a file the core cannot use is in its place)"

// lock takes the pool lock (frostline_warm_pool._pool_lock), waiting up to LockWait for its holder to let go.
func (s *Stopper) lock(ctx context.Context, path, device string) (func(), error) {
	unlock, why, err := s.take(ctx, path)
	if err != nil {
		return nil, err
	}
	if why == unusablePoolLock {
		// Not busy: no retry clears it. The next step names the path, so whoever reads it can see what is there.
		hint, _ := json.Marshal("look at " + path + " (a link, a folder or a pipe there is no lock): remove it, then stop the device again")
		return nil, &ports.StopFailure{Class: "error", Message: "device " + device + ": " + why + "; nothing was stopped",
			Fields: map[string]json.RawMessage{"hint": hint}}
	}
	if why != "" {
		return nil, busy(device)
	}
	return unlock, nil
}

// take is the pool lock's open and wait. It answers the unlock, or why the lock was not taken (plain words: it could not be opened
// or a link, or its holder kept it past the wait), or an error when the call was cancelled while it waited.
func (s *Stopper) take(ctx context.Context, path string) (func(), string, error) {
	// O_NONBLOCK so that a device planted in the lock's place cannot hold the open (a pipe opened for reading and writing never
	// waits on Linux; the regular-file check refuses it), O_NOCTTY so that a terminal there never becomes the core's; flock does not
	// mind either, and a regular file is never blocked by them. Only a regular file is a lock.
	f, err := os.OpenFile(path, os.O_RDWR|os.O_CREATE|syscall.O_NOFOLLOW|syscall.O_NONBLOCK|syscall.O_NOCTTY, 0o600) //nolint:gosec // the device's own pool lock in the core's state
	if err != nil {
		return nil, unusablePoolLock, nil //nolint:nilerr // the why is the answer; the caller names the device and goes on
	}
	if info, statErr := f.Stat(); statErr != nil || !info.Mode().IsRegular() {
		_ = f.Close()
		return nil, unusablePoolLock, nil //nolint:nilerr // the same why: a lock that is not a regular file is not one
	}
	wait := s.LockWait
	if wait <= 0 {
		wait = PoolLockWait
	}
	if err := lockwait.Within(ctx, f, syscall.LOCK_EX, wait); err != nil {
		_ = f.Close()
		if ctx.Err() != nil {
			return nil, "", fmt.Errorf("wait for the pool lock: %w", ctx.Err())
		}
		return nil, fmt.Sprintf("its pool lock stayed held for %s s (a refill, up or down is deciding)", pyFloat(wait.Seconds())), nil
	}
	return func() { _ = f.Close() }, "", nil
}

// busy is the refusal of a stop that never got the pool lock (lab 3 v198, REVIEW-1266 P1-4): it stopped nothing.
func busy(device string) error {
	fields := map[string]json.RawMessage{}
	for key, value := range wayOn(nextstep.Frostline("down").Hint("again, when the other call has decided"), device) {
		fields[key] = jsonOf(value)
	}
	return &ports.StopFailure{Class: "busy", Message: fmt.Sprintf(
		"this device's pool lock stayed held for %s s (a refill, up or down is deciding); nothing was stopped", pyFloat(PoolLockWait.Seconds())), Fields: fields}
}

// bumpEpoch is frostline_warm_pool._pool_epoch(bump=True): STATE/pool-epoch, one more, replaced whole.
func bumpEpoch(dir string) (int, error) {
	p := filepath.Join(dir, "pool-epoch")
	n := 0
	if b, err := os.ReadFile(p); err == nil { //nolint:gosec // the device's own epoch file
		if v, err := strconv.Atoi(strings.TrimSpace(string(b))); err == nil {
			n = v
		}
	}
	n++
	if err := replace(p, ".pool-epoch.*", []byte(strconv.Itoa(n))); err != nil {
		return 0, fmt.Errorf("bump the device's pool epoch: %w", err)
	}
	return n, nil
}

// releaseIfDue is frostline_core._bg_release_if_due: resume the build when no launch is booting and it is outside its
// generation, or its frozen time is used up, or its hold ended with no foreground session.
func (s *Stopper) releaseIfDue(ctx context.Context) {
	rec := s.frozen()
	if rec == nil {
		return
	}
	now := epochS(s.now())
	if truthy(rec["launching"]) && now-num(rec["t"]) < bgBootingS && events.Runs(int(num(rec["pid"])), recordedInode(rec)) {
		return
	}
	if s.held(ctx, rec) { // the build's watchdog ends it past its bound (frostline_bgbuild.preempt_over)
		return
	}
	if !s.generating() || now >= s.holdEnd(rec) {
		s.thaw(ctx)
		return
	}
	if now >= num(rec["hold_until"]) {
		if live, err := s.Records.ForegroundLive(ctx); err == nil && !live {
			s.thaw(ctx)
		}
	}
}

// held is frostline_bgbuild.preempt_live (onboarding-3, root 12-16): a device's up that fitted only with the build paused
// (the core's `_admit` answered preempt pause) holds it paused while that session lives; its record names the session by device
// ("" solo). A down of any other device neither thaws nor holds it then.
func (s *Stopper) held(ctx context.Context, rec map[string]any) bool {
	holders, _ := rec["preempt"].(map[string]any)
	for sid, device := range holders {
		dev, _ := device.(string)
		raw, ok, err := s.Records.OfDevice(ctx, dev)
		if err != nil || !ok {
			continue
		}
		var doc struct {
			Standby   map[string]any
			ID, State string
		}
		_ = json.Unmarshal(raw, &doc) // a standby that is not an object (false) is no standby
		// An unclaimed warm-pool standby is the host's, not a device someone uses: it yields to any up and never holds the build.
		free := len(doc.Standby) > 0 && doc.Standby["claimed_at"] == nil
		if doc.ID == sid && doc.State != "ended" && doc.State != "failed" && !free && (s.Orphan == nil || s.Orphan(raw) == "") {
			return true
		}
	}
	return false
}

// thaw is frostline_core._bg_thaw: the unit resumed, the pause record removed, its time added to the build's frozen time.
func (s *Stopper) thaw(ctx context.Context) {
	rec := s.frozen()
	if rec == nil {
		return
	}
	if unit, ok := rec["unit"].(string); ok {
		_ = s.thawUnit(ctx, unit)
	}
	_ = os.Remove(filepath.Join(s.agent(), "bgcache.frozen"))
	b := s.build()
	if len(b) == 0 || num(rec["since"]) == 0 {
		return
	}
	frozen := num(b["frozen_s"]) + max(0, epochS(s.now())-num(rec["since"]))
	b["frozen_s"] = json.Number(pyFloat(roundTenth(frozen)))
	s.writeBuild(b)
}

func (s *Stopper) thawUnit(ctx context.Context, unit string) error {
	if s.Thaw != nil {
		return s.Thaw(ctx, unit)
	}
	ctx, done := context.WithTimeout(ctx, thawTimeout)
	defer done()
	if err := exec.CommandContext(ctx, "systemctl", "--user", "thaw", unit).Run(); err != nil { //nolint:gosec // a unit name the pause record holds
		return fmt.Errorf("thaw %s: %w", unit, err)
	}
	return nil
}

// holdEnd is frostline_core._bg_hold_end: BG_HOLD_S from now, within the build's BG_FROZEN_MAX_S.
func (s *Stopper) holdEnd(rec map[string]any) float64 {
	now := epochS(s.now())
	left := bgFrozenMaxS - num(s.build()["frozen_s"])
	since := now
	if v, ok := rec["since"]; ok {
		since = num(v)
	}
	return min(now+bgHoldS, since+left)
}

// generating is frostline_core._bg_generating: the build is inside its cache generation while protected/dyld holds a staging
// directory.
func (s *Stopper) generating() bool {
	entries, err := os.ReadDir(filepath.Join(s.State, "protected", "dyld"))
	if err != nil {
		return false
	}
	for _, e := range entries {
		if strings.Contains(e.Name(), ".staging-") {
			return true
		}
	}
	return false
}

func (s *Stopper) frozen() map[string]any {
	return readJSON(filepath.Join(s.agent(), "bgcache.frozen"))
}

func (s *Stopper) build() map[string]any {
	if m := readJSON(filepath.Join(s.agent(), "bgcache.json")); m != nil {
		return m
	}
	return map[string]any{}
}

// writeFrozen is frostline_core._bg_frozen_write: replaced whole; a write that fails is skipped, as there.
func (s *Stopper) writeFrozen(rec map[string]any) {
	b, err := json.Marshal(rec)
	if err != nil {
		return
	}
	_ = replace(filepath.Join(s.agent(), "bgcache.frozen"), "bgcache.frozen.*", append(b, '\n'))
}

// writeBuild is frostline_core._bg_write: the build record, indented by one space with its keys sorted, replaced whole.
func (s *Stopper) writeBuild(rec map[string]any) {
	var buf bytes.Buffer
	enc := json.NewEncoder(&buf)
	enc.SetEscapeHTML(false)
	enc.SetIndent("", " ")
	if enc.Encode(rec) != nil {
		return
	}
	_ = replace(filepath.Join(s.agent(), "bgcache.json"), "bgcache.json.*", asciiOnly(buf.Bytes()))
}

// replace writes path whole through a temporary file of its own (os.CreateTemp's pattern), then renames it over: the core's
// concurrent stops never share one.
func replace(path, pattern string, data []byte) error {
	f, err := os.CreateTemp(filepath.Dir(path), pattern)
	if err != nil {
		return fmt.Errorf("write %s: %w", path, err)
	}
	tmp := f.Name()
	_, err = f.Write(data)
	if err == nil {
		err = f.Chmod(0o644) //nolint:gosec // read by the warm pool and the background worker as this user
	}
	if closeErr := f.Close(); err == nil {
		err = closeErr
	}
	if err == nil {
		err = os.Rename(tmp, path)
	}
	if err != nil {
		_ = os.Remove(tmp)
		return fmt.Errorf("replace %s: %w", path, err)
	}
	return nil
}

// readJSON reads a JSON object with its numbers kept as written (a record the Python worker writes back keeps its ints).
func readJSON(path string) map[string]any {
	b, err := os.ReadFile(path) //nolint:gosec // a record in the core's own agent folder
	if err != nil {
		return nil
	}
	dec := json.NewDecoder(bytes.NewReader(b))
	dec.UseNumber()
	var m map[string]any
	if dec.Decode(&m) != nil {
		return nil
	}
	return m
}

// asciiOnly escapes every non-ASCII rune as \uXXXX (Python's json.dumps(ensure_ascii=True)); only JSON strings hold any.
func asciiOnly(b []byte) []byte {
	out := make([]byte, 0, len(b))
	for _, r := range string(b) {
		switch {
		case r < 0x80:
			out = append(out, byte(r))
		case r > 0xffff:
			r -= 0x10000
			out = fmt.Appendf(out, `\u%04x\u%04x`, 0xd800+(r>>10), 0xdc00+(r&0x3ff))
		default:
			out = fmt.Appendf(out, `\u%04x`, r)
		}
	}
	return out
}

func num(v any) float64 {
	switch n := v.(type) {
	case json.Number:
		f, _ := n.Float64()
		return f
	case float64:
		return n
	}
	return 0
}

// truthy is Python's truth of a JSON value.
func truthy(v any) bool {
	switch x := v.(type) {
	case nil:
		return false
	case bool:
		return x
	case string:
		return x != ""
	case float64:
		return x != 0
	case json.Number:
		return num(x) != 0
	case map[string]any:
		return len(x) > 0
	case []any:
		return len(x) > 0
	}
	return true
}

// recordedInode is the pidfs inode a record of Python's keeps beside a pid ("ino"), 0 when it has none or it is no whole number.
func recordedInode(rec map[string]any) uint64 {
	n, isNum := rec["ino"].(json.Number)
	if !isNum {
		return 0
	}
	ino, err := strconv.ParseUint(n.String(), 10, 64)
	if err != nil {
		return 0
	}
	return ino
}

func epochS(t time.Time) float64 { return float64(t.UnixNano()) / 1e9 }

func roundTenth(v float64) float64 {
	f, _ := strconv.ParseFloat(strconv.FormatFloat(v, 'f', 1, 64), 64)
	return f
}

// pyFloat is Python's repr of a float: the shortest form, with ".0" when it is whole.
func pyFloat(v float64) string {
	s := strconv.FormatFloat(v, 'f', -1, 64)
	if !strings.ContainsAny(s, ".eE") {
		s += ".0"
	}
	return s
}
