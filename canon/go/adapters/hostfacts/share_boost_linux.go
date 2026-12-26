package hostfacts

import (
	"context"
	"encoding/json"
	"fmt"
	"log/slog"
	"math"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"

	"golang.org/x/sys/unix"

	"frostline/domain/lifecycle"
	"frostline/domain/model"
	"frostline/internal/devicecg"
	"frostline/internal/sampler"
)

// The share launch boost (canon/docs/ARBITER.md "Launch-boost tokens", root ruling 12-09). A `--cpus share` device runs its app on the box's app CPUs beside
// every other share device. MEASURED on an 8-vCPU box, 4.38.34: K2-ImageViewer booting 5 s after G8-PPSSPP (drawn at 3x) was ready
// in 11.6 s under share against 9.4 s under auto; a hand test that gave the booting unit cpu.weight 1000 and every host CPU for 12 s
// brought it to 9.7 s. ShareBoost does that from the core, from the `up` until the session says ready, for ShareBoostCap at most,
// and only with one of the box's tokens (the namespace service's boost.lease: one per 8 CPUs and one per account), so devices that
// start together never all crowd onto the CPUs apps are otherwise kept off. darlingserver keeps its CPUs, as LaunchBoost's does:
// the guest's active CPU count is its affinity (D110). The core's own unit has CPUWeight=1000 (kit frostline-core.service), so a
// booting device never outranks it, beside the devices' slice or in it.

const (
	// ShareBoostCap is the longest a boost holds a device; the namespace service's lease lasts as long (BOOST_TTL_S).
	ShareBoostCap    = 12 * time.Second
	shareBoostTick   = 100 * time.Millisecond
	shareBoostWeight = "1000"
	// shareBoostKeep is the process that keeps the CPUs it has (frostline_core.LaunchBoost.KEEP).
	shareBoostKeep = "darlingserver"
)

// BoostLeaser asks the box for one launch-boost token for device. A granted lease is held until release is called; release is nil
// and why says so when the box has none free. err is a lease that could not be asked for (the device then boots without the boost).
type BoostLeaser func(ctx context.Context, device string) (release func(), why string, err error)

// BoostBook is the session store as the boost uses it: one device's record, every record of the account and which of them changed
// since (the CPUs its `--cpus N` devices hold now), and the merge that files a launch's `boost` field in its own record.
type BoostBook interface {
	SessionBook
	Sessions(ctx context.Context) (map[string]json.RawMessage, error)
	SessionsChangedSince(mark uint64) (keys []string, now uint64)
	MergeSession(ctx context.Context, key string, doc []byte, fields []string, expect map[string]json.RawMessage,
		box ...lifecycle.BoxState) (wrote bool, rev int64, err error)
}

// BoostOutcome is what one boost did, for the core's journal (one line per share launch).
type BoostOutcome struct {
	Device, Session, Unit string
	// WhyNot is why the device was not boosted: "switch off", "not share", "standby" (an unclaimed warm-pool standby), "no
	// token: ...", "no record" ("" when it was).
	WhyNot string
	// EndedBy is what ended a boost: "ready", "cap", a terminal state, "replaced" (another session took the device), "gone",
	// "unclaimed" (a claim taken back) or "stopped" (the core is stopping).
	EndedBy string
	// Widened is the number of threads the boost moved onto the host CPUs.
	Widened int
	Held    time.Duration
	Granted bool
	// Weight is whether the unit's cpu.weight was raised (a user manager that does not delegate cpu leaves it).
	Weight bool
}

// ShareBoost is ports.LaunchBoost for the core. The zero value is not usable: NewShareBoost.
type ShareBoost struct {
	book    BoostBook
	stop    context.Context // ends every boost (Stop)
	lease   BoostLeaser
	active  map[string]bool
	done    func(BoostOutcome) // tests: called after each boost ends
	cancel  context.CancelFunc
	notes   string // the folder of the boosts' notes (shareBoostNotes)
	counted countedCPUs
	roots   burstRoots
	wg      sync.WaitGroup
	limit   time.Duration
	tick    time.Duration
	mu      sync.Mutex
	uid     uint32
	stopped bool
}

// NewShareBoost is the boost of the account uid's devices, reading their session records from book and taking tokens with lease.
// It touches no device: Start does.
func NewShareBoost(book BoostBook, uid uint32, lease BoostLeaser) *ShareBoost {
	return &ShareBoost{book: book, uid: uid, lease: lease, roots: shareBoostRoots(), limit: ShareBoostCap, tick: shareBoostTick,
		notes: shareBoostNotes(uid)}
}

// Start puts back what a core that stopped mid-boot left (Sweep). The core calls it when it holds its socket and before it serves:
// from then on it is the account's only core, so no note belongs to a boost that still runs.
func (b *ShareBoost) Start(ctx context.Context) {
	ctx, cancel := context.WithTimeout(ctx, 10*time.Second)
	defer cancel()
	b.Sweep(ctx)
}

// Stop ends every boost (each puts its unit back and gives its token back) and waits for them for bound at most. A Begin after it
// does nothing. The core calls it when it stops.
func (b *ShareBoost) Stop(bound time.Duration) {
	if b == nil {
		return
	}
	b.mu.Lock()
	b.stopped = true
	if b.cancel != nil {
		b.cancel()
	}
	b.mu.Unlock()
	done := make(chan struct{})
	go func() { b.wg.Wait(); close(done) }()
	timer := time.NewTimer(bound)
	defer timer.Stop()
	select {
	case <-done:
	case <-timer.C:
	}
}

func shareBoostRoots() burstRoots {
	roots := hostRoots()
	roots.optIn = "/etc/frostline/share-boost"
	return roots
}

// shareBoostEnabled says whether the boost is on. It is on by default: the admin's /etc/frostline/share-boost holding 0 turns it off
// for the box (the namespace service reads the same file and gives no token), and FROSTLINE_SHARE_BOOST=0 in the core's environment
// turns it off for the account. The environment can only turn it off: the core is the account's own unit, so its environment is the
// account's, never the admin's.
//
// The words are 0/off/false/no and 1/on/true/yes, in any case. An environment value that is neither turns the boost off
// (the environment can only turn it off) and a file that is neither leaves it on (the file fails open); each says so once. A file
// its group or others may write is off, and says so once: anyone could have written it.
func shareBoostEnabled(roots burstRoots) bool {
	if env, set := os.LookupEnv("FROSTLINE_SHARE_BOOST"); set {
		off, on := switchWord(env)
		if !off && !on {
			boostEnvWarned.Do(func() {
				slog.Warn("FROSTLINE_SHARE_BOOST is none of 0/off/false/no or 1/on/true/yes: the launch boost is off", "value", clip(env))
			})
		}
		if !on {
			return false
		}
	}
	text, writable, ok := readSwitchFile(roots)
	if !ok {
		return true
	}
	if writable { // another account could flip a box-wide switch: an admin's mistake, so the boost is off
		boostFileWarned.Do(func() {
			slog.Warn("the share-boost switch file is group- or other-writable: the launch boost is off", "file", roots.optIn)
		})
		return false
	}
	off, on := switchWord(text)
	if !off && !on {
		boostFileWarned.Do(func() {
			slog.Warn("the share-boost switch file holds none of 0/off/false/no or 1/on/true/yes: the launch boost stays on",
				"file", roots.optIn, "value", clip(text))
		})
	}
	return !off
}

//nolint:gochecknoglobals // each unrecognised switch is said once per core
var boostEnvWarned, boostFileWarned sync.Once

// switchWord reads an off-switch value: off for 0/off/false/no, on for 1/on/true/yes (any case, spaces trimmed), neither else.
func switchWord(text string) (off, on bool) {
	switch strings.ToLower(strings.TrimSpace(text)) {
	case "0", "off", "false", "no":
		return true, false
	case "1", "on", "true", "yes":
		return false, true
	}
	return false, false
}

// clip keeps a logged value short.
func clip(text string) string {
	if len(text) > 32 {
		return text[:32] + "..."
	}
	return text
}

// Begin answers ports.LaunchBoost: it looks after device's boot on its own goroutine and returns at once. A device already being
// looked after is left to that one.
func (b *ShareBoost) Begin(device string) {
	if b == nil || !deviceRE.MatchString(device) {
		return // the solo device ("") is never boosted
	}
	b.mu.Lock()
	if b.active == nil {
		b.active = map[string]bool{}
		b.stop, b.cancel = context.WithCancel(context.Background())
	}
	if b.active[device] || b.stopped {
		b.mu.Unlock()
		return
	}
	b.active[device] = true
	b.wg.Add(1)
	stop := b.stop
	b.mu.Unlock()
	go func() {
		defer b.wg.Done()
		out := b.run(stop, device)
		b.keep(stop, &out)
		b.mu.Lock()
		delete(b.active, device)
		b.mu.Unlock()
		if !out.newBoot() { // an up of a running device, or a standby's own boot, boosts nothing new
			slog.Info("share launch boost", "device", out.Device, "session", out.Session, "granted", out.Granted, //nolint:gosec // the core's own record
				"why_not", out.WhyNot, "ended_by", out.EndedBy, "held_s", out.Held.Seconds(), "weight", out.Weight, "widened", out.Widened)
		}
		if b.done != nil {
			b.done(out)
		}
	}()
}

// boostField is the session record's `boost`: whether the launch had a token, why not, how it ended and for how long (design
// section 8). CI and the benches tell a launch that booted boosted from one that did not by it; `status` shows it later.
type boostField struct {
	WhyNot  string  `json:"why_not,omitempty"`
	EndedBy string  `json:"ended_by,omitempty"`
	HeldS   float64 `json:"held_s"`
	Widened int     `json:"widened"`
	Granted bool    `json:"granted"`
	Weight  bool    `json:"weight"`
}

// newBoot is whether the boost looked at a launch's boot: not a device that is not share, already past its boot, or an unclaimed
// standby (whose claim, a boot, is boosted on its own).
func (o *BoostOutcome) newBoot() bool {
	switch o.WhyNot {
	case "not share", "already booted", "standby":
		return false
	}
	return true
}

// keep files the outcome in the launch's own session record (a merge that writes nothing once another session has the device).
// A look that saw no launch's boot (newBoot) has nothing to say.
func (b *ShareBoost) keep(parent context.Context, out *BoostOutcome) {
	if !out.newBoot() {
		return
	}
	ctx, cancel := context.WithTimeout(context.WithoutCancel(parent), 2*time.Second)
	defer cancel()
	if out.Session == "" { // the switch was off before the record was read
		rec, ok := b.record(ctx, out.Device)
		if !ok || rec.Budget.Mode != "share" {
			return
		}
		out.Session = rec.ID
	}
	doc, err := json.Marshal(map[string]any{"id": out.Session, "boost": boostField{Granted: out.Granted, WhyNot: out.WhyNot,
		EndedBy: out.EndedBy, HeldS: math.Round(out.Held.Seconds()*100) / 100, Weight: out.Weight, Widened: out.Widened}})
	if err != nil {
		return
	}
	_, _, _ = b.book.MergeSession(ctx, out.Device, doc, []string{"boost"}, nil)
}

// boostRecord is what the boost reads of a session record.
type boostRecord struct { //nolint:govet // read order
	ID      string          `json:"id"`
	State   string          `json:"state"`
	Unit    string          `json:"unit"`
	Standby json.RawMessage `json:"standby"` // a warm-pool standby's (absent, null or false for any other launch)
	CPUs    []int           `json:"cpus"`
	Budget  struct {
		Mode      string `json:"mode"`
		Dedicated string `json:"dedicated"`
	} `json:"cpu_budget"`
}

// over is a state that ends the boot: the app is ready, or the session is ending or ended (REV-2500 N4: failing, stopping and
// interrupted too).
func (r *boostRecord) over() bool {
	switch r.State {
	case "ready", "ended", "failed", "stopped", "orphaned", "failing", "stopping", "interrupted":
		return true
	}
	return false
}

// unclaimed is a warm-pool standby that no `up` has claimed (frostline_warm_pool: claimed_at is written by the claim): the pool's
// background boot, never boosted. Its claim is a launch like any other, boosted from the claim on (the _session merge that
// publishes it calls Begin).
func (r *boostRecord) unclaimed() bool {
	var sb map[string]any
	if json.Unmarshal(r.Standby, &sb) != nil || len(sb) == 0 {
		return false
	}
	at, _ := sb["claimed_at"].(float64)
	return at == 0
}

// gone is a session that holds nothing any more (its CPUs are free).
func (r *boostRecord) gone() bool {
	switch r.State {
	case "ended", "failed", "stopped", "orphaned":
		return true
	}
	return false
}

func (b *ShareBoost) record(ctx context.Context, device string) (boostRecord, bool) {
	var rec boostRecord
	raw, err := sessionRecord(ctx, b.book, model.DeviceID(device))
	if err != nil || json.Unmarshal(raw, &rec) != nil || rec.ID == "" {
		return boostRecord{}, false
	}
	return rec, true
}

func (b *ShareBoost) run(stop context.Context, device string) (out BoostOutcome) {
	out.Device = device
	if !shareBoostEnabled(b.roots) {
		out.WhyNot = "switch off"
		return out
	}
	ctx, cancel := context.WithTimeout(stop, b.limit)
	defer cancel()
	look := &boostLook{boost: b, device: device, out: &out}
	defer look.end(stop)
	if err := sampler.Until(ctx, sampler.BootThreads, b.tick, look.step); err != nil && out.EndedBy == "" && out.WhyNot == "" {
		out.EndedBy = "cap"
		if stop.Err() != nil {
			out.EndedBy = "stopped"
		}
		if look.hold == nil {
			out.WhyNot = "no record"
		}
	}
	return out
}

// boostLook is one boost's state between looks.
type boostLook struct {
	boost   *ShareBoost
	out     *BoostOutcome
	hold    *unitBoost
	release func()
	device  string
	seen    bool // a record of the session was read on an earlier look
}

// step is one look: the record read, the token asked for once the unit exists, new threads widened. True when the boost is over.
func (l *boostLook) step(ctx context.Context) (bool, error) {
	out := l.out
	rec, found := l.boost.record(ctx, l.device)
	switch {
	case !found && l.hold != nil:
		out.EndedBy = "gone"
		return true, nil
	case !found:
		return false, nil // `up --no-wait` can answer before the supervisor writes the record
	case out.Session == "":
		if rec.Budget.Mode != "share" {
			out.WhyNot = "not share"
			return true, nil
		}
		out.Session = rec.ID
	case rec.ID != out.Session:
		out.EndedBy = "replaced"
		return true, nil
	}
	if rec.over() {
		switch {
		case l.hold == nil && !l.seen:
			out.WhyNot = "already booted" // the first record read was past its boot: an up of a running device
		case l.hold == nil:
			out.WhyNot = "booted before a token was asked for"
		}
		out.EndedBy = rec.State
		return true, nil
	}
	if rec.unclaimed() {
		if l.hold == nil {
			out.WhyNot = "standby"
		} else {
			out.EndedBy = "unclaimed" // the claim was taken back (_up_warm's rollback): a free standby again
		}
		return true, nil
	}
	l.seen = true
	if l.hold == nil {
		dir, ok := l.boost.unitDir(rec.Unit)
		if !ok {
			return false, nil // the runner has not started the app unit yet
		}
		out.Unit = filepath.Base(dir)
		release, why := l.boost.ask(ctx, l.device)
		if release == nil {
			out.WhyNot = "no token: " + why
			return true, nil
		}
		l.release, out.Granted = release, true
		l.hold = beginUnitBoost(l.boost.roots, dir, l.boost.uid, l.boost.note(l.device, out.Session, rec.Unit))
		out.Weight = l.hold.weighted
	}
	l.hold.setWide(l.boost.dedicated(ctx, l.device, &rec))
	l.hold.widen()
	return false, nil
}

// dedicated is the CPUs the account's `--cpus N` devices hold now, asked on every look: a `--cpus N` device started during the boost
// moves this device off its CPUs (repin_device), and the boost must not move it back. When the records cannot be
// read, the snapshot the device's launch recorded.
func (b *ShareBoost) dedicated(ctx context.Context, device string, rec *boostRecord) []int {
	held, err := b.counted.read(ctx, b.book, device)
	if err != nil {
		return parseCPUList(boundedCPUText(rec.Budget.Dedicated))
	}
	return held
}

// countedCPUs are the CPUs of each `--cpus N` device of the account that is not over, kept for the core's life: an account keeps a
// record of every device name it ever used, so all of them are read once, for the first boost, and after that only those that
// changed (MEASURED on a box with many old devices: reading them all on every look was 2.1 of the 23 CPU seconds of a start). A record
// that is over holds nothing until it changes. One whose device died without a word is not over, and holds its CPUs, until somebody
// settles it (a down, or the next core's service.Reconcile), which is a change.
type countedCPUs struct {
	by   map[string][]int // nil: not read yet
	mark uint64           // SessionsChangedSince
	mu   sync.Mutex       // held while the records are read, at most for the time of the boost that reads
}

// read brings the list up to date and answers the CPUs of every device but one. A record that could not be read is asked for again
// on the next look.
func (c *countedCPUs) read(ctx context.Context, book BoostBook, but string) (held []int, err error) {
	c.mu.Lock()
	defer c.mu.Unlock()
	changed, now := book.SessionsChangedSince(c.mark) // before the reads: a change during them is read again
	if c.by == nil {
		docs, err := book.Sessions(ctx)
		if err != nil {
			return nil, fmt.Errorf("read the account's records: %w", err)
		}
		c.by, changed = map[string][]int{}, nil
		for key, raw := range docs {
			c.file(key, raw)
		}
	}
	for _, key := range changed {
		raw, _, err := book.SessionDoc(ctx, key)
		if err != nil {
			return nil, fmt.Errorf("read a changed record: %w", err)
		}
		c.file(key, raw)
	}
	c.mark = now
	for key, cpus := range c.by {
		if key != but {
			held = append(held, cpus...)
		}
	}
	return held, nil
}

// file notes what the record raw of the device key says it holds.
func (c *countedCPUs) file(key string, raw []byte) {
	delete(c.by, key)
	var rec boostRecord
	if json.Unmarshal(raw, &rec) == nil && !rec.gone() && rec.Budget.Mode == "count" {
		c.by[key] = rec.CPUs
	}
}

// note is a new note for a boost of device's session on unit, or nil when the notes folder cannot be had (the boost then holds
// without one: only a core that stops mid-boot leaves it behind).
func (b *ShareBoost) note(device, session, unit string) *boostNote {
	if !notesFolder(b.notes, b.uid, true) {
		return nil
	}
	name := strings.TrimSuffix(unit, ".service") + ".service.json"
	return &boostNote{Device: device, Session: session, Unit: unit, path: filepath.Join(b.notes, name)}
}

// ask is the box's answer for a token: the release, or why there is none (a service that cannot be asked is a reason too).
func (b *ShareBoost) ask(ctx context.Context, device string) (release func(), why string) {
	release, why, err := b.lease(ctx, device)
	if err != nil {
		return nil, err.Error()
	}
	return release, why
}

// end gives back what the boost held: the unit's weight and CPUs, then the token.
func (l *boostLook) end(parent context.Context) {
	if l.hold != nil {
		ctx, cancel := context.WithTimeout(context.WithoutCancel(parent), 2*time.Second) // a stopped boost still reads the record
		defer cancel()
		l.out.Widened = l.hold.end(func() []int { return l.boost.current(ctx, l.device, l.out.Session) })
		l.out.Held = time.Since(l.hold.since)
	}
	if l.release != nil {
		l.release()
	}
}

// current is the CPU list the session record names now for the boosted session (nil when it names none: the share list the runner
// gave each thread, which the boost kept).
func (b *ShareBoost) current(ctx context.Context, device, session string) []int {
	if rec, ok := b.record(ctx, device); ok && rec.ID == session {
		return rec.CPUs
	}
	return nil
}

// unitDir is the cgroup folder of the launch unit the session record names (the supervisor's own word, without .service).
func (b *ShareBoost) unitDir(unit string) (string, bool) {
	name := strings.TrimSuffix(unit, ".service") + ".service"
	if unit == "" || !unitRE.MatchString(name) || strings.Contains(name, "..") {
		return "", false
	}
	dir := devicecg.UnitDir(devicecg.ManagerDir(b.roots.cgroup, uint64(b.uid)), name)
	if info, err := os.Stat(dir); err != nil || !info.IsDir() {
		return "", false
	}
	return dir, true
}

// unitBoost is one unit's boost: its weight raised, its threads on the host CPUs, and what each thread had before.
type unitBoost struct {
	since    time.Time
	orig     map[int]unix.CPUSet // each thread's CPUs when the boost first saw it
	note     *boostNote          // what the boost changed, for a core that stops mid-boot (nil: none)
	unit     string
	weight   string // the unit's cpu.weight before the boost
	roots    burstRoots
	born     map[int]bool  // threads first seen already wide: born during the boost, they take base at the end
	wides    []unix.CPUSet // every list the boost has widened to (setWide)
	base     unix.CPUSet
	wide     unix.CPUSet
	host     unix.CPUSet // the CPUs the core may use: wide is host less the account's --cpus N CPUs
	uid      uint32
	haveBase bool
	weighted bool
}

func beginUnitBoost(roots burstRoots, unit string, uid uint32, note *boostNote) *unitBoost {
	h := &unitBoost{since: time.Now(), roots: roots, unit: unit, uid: uid, orig: map[int]unix.CPUSet{}, born: map[int]bool{}, note: note}
	if err := unix.SchedGetaffinity(0, &h.host); err != nil {
		h.host = unix.CPUSet{}
	}
	if old, err := os.ReadFile(filepath.Join(unit, "cpu.weight")); err == nil { //nolint:gosec // the device's own unit cgroup
		h.weight, h.weighted = originalWeight(strings.TrimSpace(string(old)), note, uid), true
		h.save() // the old weight is written down before the unit has the new one
		h.weighted = writeCgroupFile(filepath.Join(unit, "cpu.weight"), shareBoostWeight) == nil
	}
	h.save()
	return h
}

// boundedCPUText keeps a CPU list text that cannot name more than the kernel's CPU set holds (parseCPUList expands ranges).
func boundedCPUText(text string) string {
	for _, part := range strings.FieldsFunc(text, func(r rune) bool { return r == ',' || r == '-' }) {
		if n, err := strconv.Atoi(part); err != nil || n < 0 || n >= len(unix.CPUSet{})*64 {
			return ""
		}
	}
	return text
}

// setWide makes the widen target the host less dedicated (the account's --cpus N CPUs now).
func (h *unitBoost) setWide(dedicated []int) {
	wide := h.host
	for _, cpu := range dedicated {
		if cpu >= 0 && cpu < len(wide)*64 {
			wide.Clear(cpu)
		}
	}
	h.wide = wide
	if !h.wasWide(&wide) {
		h.wides = append(h.wides, wide)
	}
}

// wasWide is whether set is a list the boost has widened to.
func (h *unitBoost) wasWide(set *unix.CPUSet) bool {
	for i := range h.wides {
		if h.wides[i] == *set {
			return true
		}
	}
	return false
}

// widen puts every thread of the unit's processes (darlingserver's left as it is) on the host CPUs, remembering what each had.
func (h *unitBoost) widen() {
	if h.wide.Count() == 0 {
		return
	}
	var fresh []int // threads seen for the first time: written down before they are moved
	h.eachThread(func(tid int, now unix.CPUSet) {
		if _, seen := h.orig[tid]; !seen && !h.born[tid] {
			if !h.wasWide(&now) {
				h.orig[tid] = now
				if !h.haveBase {
					h.base, h.haveBase = now, true // the list the device's threads are born with
				}
				fresh = append(fresh, tid)
				return
			}
			h.born[tid] = true // born during the boost, from a widened thread
		}
		if now != h.wide {
			_ = unix.SchedSetaffinity(tid, &h.wide)
		}
	})
	if len(fresh) > 0 {
		h.save()
		for _, tid := range fresh {
			_ = unix.SchedSetaffinity(tid, &h.wide)
		}
	}
}

// end gives the unit its weight back and puts each thread on the CPUs it had when the boost first saw it (a thread born during the
// boost takes the list the others were born with), then removes the note. Only then does it read the list the record names now
// (current) and put the threads on it: a slow store read never holds up the put-back, which a core's 2 s stop bound must cover
// It returns the threads it moved.
func (h *unitBoost) end(current func() []int) int {
	if h.weighted {
		_ = writeCgroupFile(filepath.Join(h.unit, "cpu.weight"), h.weight)
	}
	moved := map[int]bool{}
	h.eachThread(func(tid int, have unix.CPUSet) {
		back, seen := h.orig[tid]
		if !seen {
			if !h.haveBase {
				return
			}
			back = h.base
		}
		if have != back && unix.SchedSetaffinity(tid, &back) == nil {
			moved[tid] = true
		}
	})
	h.forget()
	var now unix.CPUSet
	for _, cpu := range current() {
		if cpu >= 0 && cpu < len(now)*64 {
			now.Set(cpu)
		}
	}
	if now.Count() > 0 { // the device was repinned during the boot (a --cpus N device took its CPUs): the record's list now
		h.eachThread(func(tid int, have unix.CPUSet) {
			if have != now && unix.SchedSetaffinity(tid, &now) == nil {
				moved[tid] = true
			}
		})
	}
	return len(moved)
}

// eachThread calls fn for every thread of every process of the unit that the account owns, but darlingserver's.
func (h *unitBoost) eachThread(fn func(tid int, now unix.CPUSet)) {
	raw, err := os.ReadFile(filepath.Join(h.unit, "cgroup.procs")) //nolint:gosec // the device's own unit cgroup
	if err != nil {
		return
	}
	for _, field := range strings.Fields(string(raw)) {
		pid, err := strconv.Atoi(field)
		if err != nil || !ownedBy(h.roots, pid, h.uid) {
			continue
		}
		if comm, readErr := os.ReadFile(filepath.Join(h.roots.proc, field, "comm")); readErr == nil && strings.TrimSpace(string(comm)) == shareBoostKeep { //nolint:gosec // /proc
			continue
		}
		tasks, err := os.ReadDir(filepath.Join(h.roots.proc, field, "task"))
		if err != nil {
			continue
		}
		for _, task := range tasks {
			tid, err := strconv.Atoi(task.Name())
			if err != nil {
				continue
			}
			var now unix.CPUSet
			if unix.SchedGetaffinity(tid, &now) == nil {
				fn(tid, now)
			}
		}
	}
}

// writeCgroupFile writes one value to an existing cgroup control file, never creating or following a link to one.
func writeCgroupFile(path, value string) error {
	fd, err := syscall.Open(path, syscall.O_WRONLY|syscall.O_TRUNC|syscall.O_NOFOLLOW|syscall.O_CLOEXEC, 0)
	if err != nil {
		return err //nolint:wrapcheck // the caller only asks whether it worked
	}
	file := os.NewFile(uintptr(fd), filepath.Base(path))
	defer func() { _ = file.Close() }()
	_, err = file.WriteString(value)
	return err //nolint:wrapcheck // as above
}
