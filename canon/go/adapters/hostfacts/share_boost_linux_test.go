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
	"slices"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"testing"
	"time"

	"golang.org/x/sys/unix"

	"frostline/domain/lifecycle"
)

// boostBook is a session store holding one device's record, changed by the test while the boost reads it.
type boostBook struct {
	others  map[string][]byte // the account's other devices' records
	changed map[string]uint64 // each record's last change, counted by changes
	reads   map[string]int    // how often each record was read on its own
	stall   chan struct{}     // non-nil: every read of a ready record after the first waits for it to close (a slow store)
	refuse  error             // non-nil: the other devices' records cannot be read
	doc     []byte
	changes uint64
	ready   int
	lists   int // how often all records were read
	mu      sync.Mutex
}

// change notes a change to key's record; the caller holds mu.
func (b *boostBook) change(key string) {
	if b.changed == nil {
		b.changed = map[string]uint64{}
	}
	b.changes++
	b.changed[key] = b.changes
}

func (b *boostBook) SessionsChangedSince(mark uint64) (keys []string, now uint64) {
	b.mu.Lock()
	defer b.mu.Unlock()
	for key, at := range b.changed {
		if at > mark {
			keys = append(keys, key)
		}
	}
	return keys, b.changes
}

// MergeSession files the named fields of doc into the device's record while it is doc's session, as the store does.
func (b *boostBook) MergeSession(_ context.Context, key string, doc []byte, fields []string, _ map[string]json.RawMessage,
	_ ...lifecycle.BoxState) (bool, int64, error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	in, cur := map[string]json.RawMessage{}, map[string]json.RawMessage{}
	if key != "d1" || b.doc == nil || json.Unmarshal(doc, &in) != nil || json.Unmarshal(b.doc, &cur) != nil || cur == nil ||
		string(in["id"]) != string(cur["id"]) {
		return false, 0, nil
	}
	for _, f := range fields {
		cur[f] = in[f]
	}
	merged, err := json.Marshal(cur)
	if err != nil {
		return false, 0, fmt.Errorf("merge: %w", err)
	}
	b.doc = merged
	b.change(key)
	return true, 1, nil
}

// boost is the record's boost field as the boost filed it (nil: none).
func (b *boostBook) boost(t *testing.T) *boostField {
	t.Helper()
	b.mu.Lock()
	defer b.mu.Unlock()
	var rec struct {
		Boost *boostField `json:"boost"`
	}
	if err := json.Unmarshal(b.doc, &rec); err != nil {
		t.Fatal(err)
	}
	return rec.Boost
}

func (b *boostBook) Sessions(context.Context) (map[string]json.RawMessage, error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	b.lists++
	if b.refuse != nil {
		return nil, b.refuse
	}
	out := map[string]json.RawMessage{}
	for k, v := range b.others {
		out[k] = v
	}
	if b.doc != nil {
		out["d1"] = b.doc
	}
	return out, nil
}

// other files another device's record (nil removes it).
func (b *boostBook) other(device string, doc []byte) {
	b.mu.Lock()
	defer b.mu.Unlock()
	b.change(device)
	if b.others == nil {
		b.others = map[string][]byte{}
	}
	if doc == nil {
		delete(b.others, device)
		return
	}
	b.others[device] = doc
}

func (b *boostBook) SessionDoc(ctx context.Context, key string) ([]byte, bool, error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	if b.reads == nil {
		b.reads = map[string]int{}
	}
	b.reads[key]++
	if key != "d1" {
		return b.others[key], b.others[key] != nil, b.refuse
	}
	if b.doc == nil {
		return nil, false, nil
	}
	if b.stall != nil && strings.Contains(string(b.doc), `"state":"ready"`) {
		if b.ready++; b.ready > 1 {
			stall := b.stall
			b.mu.Unlock()
			select {
			case <-stall:
			case <-ctx.Done():
			}
			b.mu.Lock()
		}
	}
	return b.doc, true, nil
}

func (b *boostBook) set(state, mode, dedicated string) {
	b.mu.Lock()
	defer b.mu.Unlock()
	b.change("d1")
	b.doc = []byte(fmt.Sprintf(`{"id":"s1","state":%q,"unit":%q,"cpus":null,"cpu_budget":{"mode":%q,"dedicated":%q}}`,
		state, strings.TrimSuffix(burstUnit, ".service"), mode, dedicated))
}

// boostLeases is the box's tokens as the test plays them: how many were asked for and given back.
type boostLeases struct {
	why             string
	mu              sync.Mutex
	asked, released int
	refuse          bool
}

func (l *boostLeases) lease(_ context.Context, device string) (func(), string, error) {
	l.mu.Lock()
	defer l.mu.Unlock()
	l.asked++
	if l.refuse || device != "d1" {
		return nil, l.why, nil
	}
	return func() { l.mu.Lock(); l.released++; l.mu.Unlock() }, "", nil
}

func (l *boostLeases) counts() (asked, released int) {
	l.mu.Lock()
	defer l.mu.Unlock()
	return l.asked, l.released
}

type boostFixture struct {
	*burstFixture
	book   *boostBook
	leases *boostLeases
	boost  *ShareBoost
	ended  chan BoostOutcome
	weight string
	notes  string
}

// noteCount is the number of notes the fixture's boosts have left.
func (f *boostFixture) noteCount(t *testing.T) int {
	t.Helper()
	entries, err := os.ReadDir(f.notes)
	if err != nil {
		return 0
	}
	return len(entries)
}

func newBoostFixture(t *testing.T) *boostFixture {
	t.Helper()
	t.Setenv("FROSTLINE_SHARE_BOOST", "1")
	f := &boostFixture{burstFixture: newBurstFixture(t), book: &boostBook{}, leases: &boostLeases{why: "every launch boost of this box is taken"},
		ended: make(chan BoostOutcome, 4)}
	f.weight = filepath.Join(f.roots.cgroup, "user.slice", fmt.Sprintf("user-%d.slice", f.uid), fmt.Sprintf("user@%d.service", f.uid), "app.slice", burstUnit, "cpu.weight")
	if err := os.WriteFile(f.weight, []byte("100\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	f.notes = filepath.Join(t.TempDir(), "share-boost")
	f.boost = &ShareBoost{book: f.book, uid: f.uid, lease: f.leases.lease, roots: f.roots, limit: 2 * time.Minute, tick: 10 * time.Millisecond, // the cap is TestShareBoostEndsAtItsCap's own; here it must never race the test
		done: func(o BoostOutcome) { f.ended <- o }, notes: f.notes}
	return f
}

func (f *boostFixture) outcome(t *testing.T) BoostOutcome {
	t.Helper()
	select {
	case o := <-f.ended:
		return o
	case <-time.After(30 * time.Second):
		t.Fatal("the boost did not end")
	}
	return BoostOutcome{}
}

func (f *boostFixture) weightNow(t *testing.T) string {
	t.Helper()
	raw, err := os.ReadFile(f.weight)
	if err != nil {
		t.Fatal(err)
	}
	return strings.TrimSpace(string(raw))
}

// until waits for cond, for at most 30 s: a bound for a state the boost reaches at once, never a time the test measures (a loaded
// check box took over 5 s, while the old 3 s cap ended the boost first).
func until(t *testing.T, what string, cond func() bool) {
	t.Helper()
	for deadline := time.Now().Add(30 * time.Second); !cond(); {
		if time.Now().After(deadline) {
			t.Fatalf("never: %s", what)
		}
		time.Sleep(5 * time.Millisecond)
	}
}

func (f *boostFixture) block() unix.CPUSet {
	var block unix.CPUSet
	block.Set(f.first)
	return block
}

func TestShareBoostHoldsABootUntilReadyThenGivesEverythingBack(t *testing.T) {
	f := newBoostFixture(t)
	f.book.set("launching", "share", "")
	f.boost.Begin("d1")
	until(t, "the device on every host CPU", func() bool { return f.affinity(t) == f.host })
	if got := f.weightNow(t); got != shareBoostWeight {
		t.Fatalf("cpu.weight during the boot = %s, want %s", got, shareBoostWeight)
	}
	f.book.set("ready", "share", "")
	o := f.outcome(t)
	if !o.Granted || o.EndedBy != "ready" || !o.Weight || o.Session != "s1" || o.Unit != burstUnit || o.Widened != 1 {
		t.Fatalf("outcome %+v", o)
	}
	if got := f.affinity(t); got != f.block() {
		t.Fatalf("after the boot the device has %v, want the CPUs it had %v", got, f.block())
	}
	if got := f.weightNow(t); got != "100" {
		t.Fatalf("cpu.weight after the boot = %s, want 100 back", got)
	}
	if asked, released := f.leases.counts(); asked != 1 || released != 1 {
		t.Fatalf("leases asked %d, released %d; want 1 and 1", asked, released)
	}
	if n := f.noteCount(t); n != 0 {
		t.Fatalf("%d notes left after a normal end", n)
	}
	waitBoostField(t, f.book, func(got *boostField) bool {
		return got.Granted && got.EndedBy == "ready" && got.Weight && got.Widened == 1
	})
}

// waitBoostField waits for the boost field the boost files after it ends (its goroutine files it just after the outcome).
func waitBoostField(t *testing.T, book *boostBook, ok func(*boostField) bool) {
	t.Helper()
	until(t, "the session record's boost field", func() bool { got := book.boost(t); return got != nil && ok(got) })
}

// Every state that ends a boot ends the boost, and the unit is put back.
func TestShareBoostEndsOnEveryEndingState(t *testing.T) {
	for _, state := range []string{"failed", "stopped", "ended", "orphaned", "failing", "stopping", "interrupted"} {
		t.Run(state, func(t *testing.T) {
			f := newBoostFixture(t)
			f.book.set("launching", "share", "")
			f.boost.Begin("d1")
			until(t, "the device on every host CPU", func() bool { return f.affinity(t) == f.host })
			f.book.set(state, "share", "")
			if o := f.outcome(t); o.EndedBy != state || !o.Granted {
				t.Fatalf("outcome %+v", o)
			}
			if f.affinity(t) != f.block() || f.weightNow(t) != "100" {
				t.Fatal("the unit was not put back")
			}
		})
	}
}

// An up of a device that is already running reads a record past its boot on the first look: nothing to boost, and nothing logged
// as a missed token.
func TestShareBoostLeavesARunningDeviceAlone(t *testing.T) {
	f := newBoostFixture(t)
	f.book.set("ready", "share", "")
	f.boost.Begin("d1")
	if o := f.outcome(t); o.WhyNot != "already booted" || o.Granted {
		t.Fatalf("outcome %+v", o)
	}
	if asked, _ := f.leases.counts(); asked != 0 {
		t.Fatal("a running device asked for a token")
	}
}

// A unit already at the boost's weight (a boost a stopped core left, with no note to sweep) gets the weight its note recorded, else
// the default, never 1000 back.
func TestShareBoostNeverTakesItsOwnWeightAsTheOriginal(t *testing.T) {
	f := newBoostFixture(t)
	if err := os.WriteFile(f.weight, []byte(shareBoostWeight+"\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	f.book.set("launching", "share", "")
	f.boost.Begin("d1")
	until(t, "the device on every host CPU", func() bool { return f.affinity(t) == f.host })
	f.book.set("ready", "share", "")
	f.outcome(t)
	if got := f.weightNow(t); got != "100" {
		t.Fatalf("cpu.weight after the boot = %s, want the default 100", got)
	}
	note := &boostNote{Weight: "250", path: filepath.Join(t.TempDir(), "n.json")}
	data, err := json.Marshal(note)
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(note.path, data, 0o600); err != nil {
		t.Fatal(err)
	}
	if got := originalWeight(shareBoostWeight, note, f.uid); got != "250" {
		t.Fatalf("with a note of 250 the original is %s", got)
	}
	if got := originalWeight("300", note, f.uid); got != "300" {
		t.Fatalf("a weight that is not the boost's is the original: got %s", got)
	}
}

// A core that stops (SIGTERM: a kit switch, a restart) ends every boost before it exits: the unit is put back, then the token.
func TestShareBoostStopPutsEverythingBack(t *testing.T) {
	f := newBoostFixture(t)
	f.book.set("launching", "share", "")
	f.boost.Begin("d1")
	until(t, "the device on every host CPU", func() bool { return f.affinity(t) == f.host })
	if f.noteCount(t) != 1 {
		t.Fatal("a boost that holds a unit has written no note")
	}
	f.boost.Stop(2 * time.Second)
	if o := f.outcome(t); o.EndedBy != "stopped" {
		t.Fatalf("outcome %+v", o)
	}
	if f.affinity(t) != f.block() || f.weightNow(t) != "100" || f.noteCount(t) != 0 {
		t.Fatal("Stop did not put the unit back")
	}
	if _, released := f.leases.counts(); released != 1 {
		t.Fatal("Stop did not give the token back")
	}
	f.boost.Begin("d1") // after Stop nothing starts
	select {
	case o := <-f.ended:
		t.Fatalf("a boost ran after Stop: %+v", o)
	case <-time.After(100 * time.Millisecond):
	}
}

// A core killed mid-boot (SIGKILL: no defer runs) leaves the unit boosted; the next core's start puts it back from the note
// The killed core is this test binary run as TestShareBoostHelperCore.
func TestShareBoostSweepPutsBackWhatAKilledCoreLeft(t *testing.T) {
	f := newBoostFixture(t)
	helper := exec.CommandContext(t.Context(), os.Args[0], "-test.run=^TestShareBoostHelperCore$", "-test.count=1") //nolint:gosec // this test binary
	helper.Env = append(os.Environ(), "BOOST_HELPER=1", "BOOST_CGROUP="+f.roots.cgroup, "BOOST_NOTES="+f.notes,
		fmt.Sprintf("BOOST_PID=%d", f.pid), "FROSTLINE_SHARE_BOOST=1")
	out, err := helper.StdoutPipe()
	if err != nil {
		t.Fatal(err)
	}
	if err := helper.Start(); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = helper.Process.Kill(); _ = helper.Wait() })
	line := make([]byte, 64)
	read := make(chan string, 1)
	go func() { n, _ := io.ReadAtLeast(out, line, len("widened")); read <- string(line[:n]) }()
	select {
	case got := <-read:
		if !strings.Contains(got, "widened") {
			t.Fatalf("helper said %q", got)
		}
	case <-time.After(20 * time.Second):
		t.Fatal("the helper core never widened the device")
	}
	if err := helper.Process.Signal(syscall.SIGKILL); err != nil {
		t.Fatal(err)
	}
	_ = helper.Wait()
	if f.affinity(t) != f.host || f.weightNow(t) != shareBoostWeight || f.noteCount(t) != 1 {
		t.Fatal("the killed core did not leave the boost behind: the test proves nothing")
	}
	next := &ShareBoost{book: f.book, uid: f.uid, roots: f.roots, notes: f.notes} // the next core's start
	if n := next.Sweep(t.Context()); n != 1 {
		t.Fatalf("swept %d units, want 1", n)
	}
	if got := f.affinity(t); got != f.block() {
		t.Fatalf("after the sweep the device has %v, want %v", got, f.block())
	}
	if f.weightNow(t) != "100" || f.noteCount(t) != 0 {
		t.Fatal("the sweep did not put the weight back or left its note")
	}
}

// TestShareBoostHelperCore is the core TestShareBoostSweepPutsBackWhatAKilledCoreLeft kills: it boosts the fixture's device, says
// "widened", and waits to be killed.
func TestShareBoostHelperCore(t *testing.T) {
	if os.Getenv("BOOST_HELPER") != "1" {
		t.Skip("run by TestShareBoostSweepPutsBackWhatAKilledCoreLeft")
	}
	pid, err := strconv.Atoi(os.Getenv("BOOST_PID"))
	if err != nil {
		t.Fatal(err)
	}
	book := &boostBook{}
	book.set("launching", "share", "")
	roots := burstRoots{cgroup: os.Getenv("BOOST_CGROUP"), proc: "/proc", optIn: filepath.Join(t.TempDir(), "none")}
	grant := func(context.Context, string) (func(), string, error) { return func() {}, "", nil }
	b := &ShareBoost{book: book, uid: rootUID(), lease: grant, roots: roots, limit: time.Minute, tick: 10 * time.Millisecond,
		notes: os.Getenv("BOOST_NOTES")}
	b.Begin("d1")
	var host unix.CPUSet
	if err := unix.SchedGetaffinity(0, &host); err != nil {
		t.Fatal(err)
	}
	until(t, "the device widened", func() bool {
		var now unix.CPUSet
		return unix.SchedGetaffinity(pid, &now) == nil && now == host
	})
	_, _ = os.Stdout.WriteString("widened\n")
	time.Sleep(time.Minute) //nolint:forbidigo // waits to be killed
}

func TestShareBoostEndsAtItsCap(t *testing.T) {
	f := newBoostFixture(t)
	f.boost.limit = 200 * time.Millisecond
	f.book.set("launching", "share", "")
	start := time.Now()
	f.boost.Begin("d1")
	o := f.outcome(t)
	if o.EndedBy != "cap" || !o.Granted {
		t.Fatalf("outcome %+v", o)
	}
	if took := time.Since(start); took > 2*time.Second {
		t.Fatalf("a 200 ms cap held %v", took)
	}
	if f.affinity(t) != f.block() || f.weightNow(t) != "100" {
		t.Fatal("the cap did not give the CPUs and the weight back")
	}
	if _, released := f.leases.counts(); released != 1 {
		t.Fatal("the token was not given back")
	}
}

func TestShareBoostLeavesOtherBudgetsAlone(t *testing.T) {
	f := newBoostFixture(t)
	f.book.set("launching", "auto", "")
	f.boost.Begin("d1")
	if o := f.outcome(t); o.WhyNot != "not share" || o.Granted {
		t.Fatalf("outcome %+v", o)
	}
	if asked, _ := f.leases.counts(); asked != 0 {
		t.Fatal("an auto device asked for a token")
	}
}

func TestShareBoostWithoutATokenBootsAsBefore(t *testing.T) {
	f := newBoostFixture(t)
	f.leases.refuse = true
	f.book.set("launching", "share", "")
	f.boost.Begin("d1")
	o := f.outcome(t)
	if o.Granted || !strings.Contains(o.WhyNot, "every launch boost") {
		t.Fatalf("outcome %+v", o)
	}
	waitBoostField(t, f.book, func(got *boostField) bool { return !got.Granted && strings.Contains(got.WhyNot, "every launch boost") })
	if f.affinity(t) != f.block() || f.weightNow(t) != "100" {
		t.Fatal("a device with no token was changed")
	}
}

func TestShareBoostSwitchOff(t *testing.T) {
	f := newBoostFixture(t)
	f.book.set("launching", "share", "")
	t.Setenv("FROSTLINE_SHARE_BOOST", "0")
	f.boost.Begin("d1")
	if o := f.outcome(t); o.WhyNot != "switch off" {
		t.Fatalf("outcome %+v", o)
	}
	// the admin's file: 0 turns it off, anything else (or none) leaves it on; the account's environment cannot turn it back on
	t.Setenv("FROSTLINE_SHARE_BOOST", "1")
	for text, on := range map[string]bool{"0\n": false, "1\n": true} {
		if err := os.WriteFile(f.roots.optIn, []byte(text), 0o600); err != nil {
			t.Fatal(err)
		}
		if got := shareBoostEnabled(f.roots); got != on {
			t.Fatalf("file %q: on = %v, want %v", text, got, on)
		}
	}
	missing := f.roots
	missing.optIn = filepath.Join(t.TempDir(), "none")
	if !shareBoostEnabled(missing) {
		t.Fatal("no file must leave the boost on")
	}
	// REV-2500 N5: the words, in any case; an unknown environment value is off, an unknown file value is on
	for value, on := range map[string]bool{"0": false, "off": false, "OFF": false, "False": false, "no": false, " No\n": false, //nolint:gocritic // the whitespace around the word is the case
		"1": true, "on": true, "TRUE": true, "yes": true, "": false, "xyz": false, "2": false} {
		t.Setenv("FROSTLINE_SHARE_BOOST", value)
		if got := shareBoostEnabled(missing); got != on {
			t.Errorf("FROSTLINE_SHARE_BOOST=%q: on = %v, want %v", value, got, on)
		}
	}
	t.Setenv("FROSTLINE_SHARE_BOOST", "on") // never over the admin's off
	for text, on := range map[string]bool{"Off\n": false, "NO": false, "false": false, "garbage": true, "yes": true} {
		if err := os.WriteFile(f.roots.optIn, []byte(text), 0o600); err != nil {
			t.Fatal(err)
		}
		if got := shareBoostEnabled(f.roots); got != on {
			t.Errorf("file %q: on = %v, want %v", text, got, on)
		}
	}
	// SEC-REV-2500 (d): a switch its group or others may write is off, whatever it says
	for _, mode := range []os.FileMode{0o620, 0o602} {
		if err := os.WriteFile(f.roots.optIn, []byte("1\n"), 0o600); err != nil {
			t.Fatal(err)
		}
		if err := os.Chmod(f.roots.optIn, mode); err != nil {
			t.Fatal(err)
		}
		if shareBoostEnabled(f.roots) {
			t.Errorf("a switch file of mode %o left the boost on", mode)
		}
	}
}

func TestShareBoostKeepsDedicatedCPUsOff(t *testing.T) {
	f := newBoostFixture(t)
	f.book.other("d2", []byte(fmt.Sprintf(`{"id":"s2","state":"ready","cpus":[%d],"cpu_budget":{"mode":"count"}}`, f.second)))
	f.book.set("launching", "share", fmt.Sprint(f.second))
	f.boost.Begin("d1")
	want := f.host
	want.Clear(f.second)
	until(t, "the device on the host CPUs but the dedicated one", func() bool { return f.affinity(t) == want })
	f.book.set("ready", "share", fmt.Sprint(f.second))
	f.outcome(t)
}

// A --cpus N device started during the boost keeps its CPUs: the boost reads the account's --cpus N devices on every look and never
// moves the booting device back onto them; one that ends gives its CPUs back to the boost.
func TestShareBoostFollowsADedicatedDeviceStartedMidBoot(t *testing.T) {
	f := newBoostFixture(t)
	f.book.set("launching", "share", "")
	f.boost.Begin("d1")
	until(t, "the device on every host CPU", func() bool { return f.affinity(t) == f.host })
	f.book.other("d2", []byte(fmt.Sprintf(`{"id":"s2","state":"launching","cpus":[%d],"cpu_budget":{"mode":"count"}}`, f.second)))
	want := f.host
	want.Clear(f.second)
	until(t, "the device off the new --cpus N device's CPU", func() bool { return f.affinity(t) == want })
	f.book.other("d2", []byte(fmt.Sprintf(`{"id":"s2","state":"ended","cpus":[%d],"cpu_budget":{"mode":"count"}}`, f.second)))
	until(t, "the device back on every host CPU once it ended", func() bool { return f.affinity(t) == f.host })
	f.book.set("ready", "share", "")
	f.outcome(t)
	if got := f.affinity(t); got != f.block() {
		t.Fatalf("after the boot the device has %v, want %v", got, f.block())
	}
}

// readOf is how often the boost has read the device's own record, all records at once, and the record of other.
func (b *boostBook) readOf(other string) (own, all, one int) {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.reads["d1"], b.lists, b.reads[other]
}

func (b *boostBook) refusing(err error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	b.refuse = err
}

// An account keeps a record of every device name it ever used: the first boost of a core reads them all once, every look and every
// boost after that only what changed.
func TestShareBoostReadsTheOldRecordsOnce(t *testing.T) {
	f := newBoostFixture(t)
	const old = 300
	for i := range old {
		f.book.other(fmt.Sprint("old", i), []byte(`{"id":"s0","state":"ended","cpus":[1],"cpu_budget":{"mode":"count"}}`))
	}
	oldReads := func() (all, single int) {
		for i := range old {
			var one int
			_, all, one = f.book.readOf(fmt.Sprint("old", i))
			single += one
		}
		return all, single
	}
	looks := func(n int) {
		t.Helper()
		from, _, _ := f.book.readOf("")
		until(t, "more looks", func() bool { own, _, _ := f.book.readOf(""); return own >= from+n })
	}
	for boost := range 2 {
		f.book.set("launching", "share", "")
		f.boost.Begin("d1")
		until(t, "the device on every host CPU", func() bool { return f.affinity(t) == f.host })
		looks(20)
		if all, single := oldReads(); all != 1 || single != 0 {
			t.Fatalf("boost %d: all records were read %d times and old ones %d times on their own", boost, all, single)
		}
		f.book.set("ready", "share", "")
		f.outcome(t)
	}
	f.book.set("launching", "share", "")
	f.boost.Begin("d1")
	until(t, "the device on every host CPU", func() bool { return f.affinity(t) == f.host })
	f.book.other("old7", []byte(fmt.Sprintf(`{"id":"s7","state":"launching","cpus":[%d],"cpu_budget":{"mode":"count"}}`, f.second)))
	want := f.host
	want.Clear(f.second)
	until(t, "the device off the CPU an old device name was started on", func() bool { return f.affinity(t) == want })
	looks(20)
	f.book.set("ready", "share", "")
	f.outcome(t)
	if all, single := oldReads(); all != 1 || single != 1 {
		t.Fatalf("after one change in three boosts all records were read %d times and old ones %d times on their own", all, single)
	}
}

// Only `--cpus N` devices keep the others off their CPUs, and none keeps itself off.
func TestShareBoostCountsOnlyDedicatedCPUs(t *testing.T) {
	book := &boostBook{}
	for device, rec := range map[string]string{
		"count":  `{"state":"ready","cpus":[1],"cpu_budget":{"mode":"count"}}`,
		"itself": `{"state":"launching","cpus":[2],"cpu_budget":{"mode":"count"}}`,
		"share":  `{"state":"ready","cpus":[3],"cpu_budget":{"mode":"share"}}`,
		"auto":   `{"state":"ready","cpus":[4]}`,
		"over":   `{"state":"ended","cpus":[5],"cpu_budget":{"mode":"count"}}`,
	} {
		book.other(device, []byte(rec))
	}
	var counted countedCPUs
	for range 2 {
		if held, err := counted.read(t.Context(), book, "itself"); err != nil || !slices.Equal(held, []int{1}) {
			t.Fatalf("the other devices hold %v (%v), want CPU 1", held, err)
		}
	}
}

// A first reading that fails is no reading: the store names only what changed since the core began, so a record from before that
// would never be asked for again.
func TestShareBoostReadsAllRecordsAgainWhenTheFirstReadingFailed(t *testing.T) {
	book := &boostBook{refuse: errors.New("database is locked"), others: map[string][]byte{
		"before": []byte(`{"state":"ready","cpus":[1],"cpu_budget":{"mode":"count"}}`),
	}}
	if changed, _ := book.SessionsChangedSince(0); len(changed) != 0 {
		t.Fatalf("the store names %v as changed, want nothing", changed)
	}
	var counted countedCPUs
	for look := range 2 {
		if held, err := counted.read(t.Context(), book, "d1"); err == nil {
			t.Fatalf("look %d: the records cannot be read, and the answer is %v", look, held)
		}
	}
	book.refusing(nil)
	if held, err := counted.read(t.Context(), book, "d1"); err != nil || !slices.Equal(held, []int{1}) {
		t.Fatalf("the other devices hold %v (%v), want CPU 1", held, err)
	}
}

// While the records cannot be read, the CPUs its own launch wrote down as taken are the ones a device stays off.
func TestShareBoostGoesByItsLaunchWhenTheRecordsCannotBeRead(t *testing.T) {
	f := newBoostFixture(t)
	f.book.refusing(errors.New("database is locked"))
	f.book.set("launching", "share", fmt.Sprint(f.second))
	f.boost.Begin("d1")
	want := f.host
	want.Clear(f.second)
	until(t, "the device off the CPU its launch wrote down", func() bool { return f.affinity(t) == want })
	f.book.set("ready", "share", fmt.Sprint(f.second))
	f.outcome(t)
}

// A device that died without a word keeps its CPUs until its record is settled: only a record that is over is passed by.
func TestShareBoostKeepsTheCPUsOfADeviceThatDied(t *testing.T) {
	f := newBoostFixture(t)
	f.book.other("dead", []byte(fmt.Sprintf(`{"id":"s9","state":"ready","pid":1,"cpus":[%d],"cpu_budget":{"mode":"count"}}`, f.second)))
	f.book.set("launching", "share", "")
	f.boost.Begin("d1")
	want := f.host
	want.Clear(f.second)
	until(t, "the device off the dead device's CPU", func() bool { return f.affinity(t) == want })
	f.book.other("dead", []byte(fmt.Sprintf(`{"id":"s9","state":"failed","orphaned":true,"cpus":[%d],"cpu_budget":{"mode":"count"}}`, f.second)))
	until(t, "the device on every host CPU once the record is settled", func() bool { return f.affinity(t) == f.host })
	f.book.set("ready", "share", "")
	f.outcome(t)
}

// A change the store could not tell the boost about is asked for again, both for all records and for one that changed.
func TestShareBoostAsksAgainForARecordItCouldNotRead(t *testing.T) {
	f := newBoostFixture(t)
	held := func(state string) []byte {
		return []byte(fmt.Sprintf(`{"id":"s2","state":%q,"cpus":[%d],"cpu_budget":{"mode":"count"}}`, state, f.second))
	}
	broken := errors.New("database is locked")
	f.book.refusing(broken)
	f.book.other("d2", held("ready"))
	f.book.set("launching", "share", "") // the launch's own snapshot names no CPU
	f.boost.Begin("d1")
	until(t, "the device on the CPUs of its launch's snapshot", func() bool { return f.affinity(t) == f.host })
	f.book.refusing(nil)
	want := f.host
	want.Clear(f.second)
	until(t, "the device off the --cpus N device's CPU once the records can be read", func() bool { return f.affinity(t) == want })
	f.book.refusing(broken)
	f.book.other("d2", held("ended"))
	until(t, "a look that could not read the changed record", func() bool { _, _, one := f.book.readOf("d2"); return one > 0 })
	f.book.refusing(nil)
	f.book.other("d3", []byte(`{"id":"s3","state":"ended"}`))
	until(t, "a look that read both changed records", func() bool { _, _, one := f.book.readOf("d3"); return one > 0 })
	until(t, "the device on every host CPU once the other ended", func() bool { return f.affinity(t) == f.host })
	f.book.set("ready", "share", "")
	f.outcome(t)
}

func TestShareBoostLeavesDarlingserverAlone(t *testing.T) {
	f := newBoostFixture(t)
	sleep, err := exec.LookPath("sleep")
	if err != nil {
		t.Skip("no sleep")
	}
	body, err := os.ReadFile(sleep) //nolint:gosec // the system's sleep
	if err != nil {
		t.Fatal(err)
	}
	named := filepath.Join(t.TempDir(), shareBoostKeep)
	if err := os.WriteFile(named, body, 0o700); err != nil { //nolint:gosec // an executable copy for the test
		t.Fatal(err)
	}
	ds := exec.CommandContext(t.Context(), named, "60") //nolint:gosec // the copy of sleep this test made
	if err := ds.Start(); err != nil {
		t.Skip("cannot run a copy of sleep here:", err)
	}
	t.Cleanup(func() { _ = ds.Process.Kill(); _, _ = ds.Process.Wait() })
	block := f.block()
	if err := unix.SchedSetaffinity(ds.Process.Pid, &block); err != nil {
		t.Fatal(err)
	}
	procs := filepath.Join(filepath.Dir(f.weight), "cgroup.procs")
	if err := os.WriteFile(procs, []byte(fmt.Sprintf("%d\n%d\n", f.pid, ds.Process.Pid)), 0o600); err != nil {
		t.Fatal(err)
	}
	f.book.set("launching", "share", "")
	f.boost.Begin("d1")
	until(t, "the app on every host CPU", func() bool { return f.affinity(t) == f.host })
	var got unix.CPUSet
	if err := unix.SchedGetaffinity(ds.Process.Pid, &got); err != nil || got != block {
		t.Fatalf("darlingserver has %v, want its own %v", got, block)
	}
	f.book.set("ready", "share", "")
	f.outcome(t)
}

func TestShareBoostLooksAfterADeviceOnce(t *testing.T) {
	f := newBoostFixture(t)
	f.book.set("launching", "share", "")
	f.boost.Begin("d1")
	f.boost.Begin("d1") // a second up of the same device while the first is looked after
	f.boost.Begin("")   // the solo device is never boosted
	until(t, "the device on every host CPU", func() bool { return f.affinity(t) == f.host })
	f.book.set("ready", "share", "")
	f.outcome(t)
	select {
	case o := <-f.ended:
		t.Fatalf("a second boost ran: %+v", o)
	case <-time.After(100 * time.Millisecond):
	}
	if asked, _ := f.leases.counts(); asked != 1 {
		t.Fatalf("leases asked %d, want 1", asked)
	}
}

func TestShareBoostWaitsForTheRecordAndTheUnit(t *testing.T) {
	f := newBoostFixture(t)
	f.boost.Begin("d1") // `up --no-wait` answered before the supervisor wrote the record
	time.Sleep(50 * time.Millisecond)
	f.book.set("launching", "share", "")
	until(t, "the device on every host CPU", func() bool { return f.affinity(t) == f.host })
	f.book.set("ready", "share", "")
	if o := f.outcome(t); !o.Granted || o.EndedBy != "ready" {
		t.Fatalf("outcome %+v", o)
	}
}

// setDoc replaces the device's record (nil: removed).
func (b *boostBook) setDoc(doc []byte) {
	b.mu.Lock()
	defer b.mu.Unlock()
	b.doc = doc
}

// startBoosted begins a boost of d1 and waits for its thread on every host CPU.
func (f *boostFixture) startBoosted(t *testing.T) {
	t.Helper()
	f.book.set("launching", "share", "")
	f.boost.Begin("d1")
	until(t, "the device on every host CPU", func() bool { return f.affinity(t) == f.host })
}

// putBack checks the unit has its weight and CPUs back.
func (f *boostFixture) putBack(t *testing.T, want *unix.CPUSet) {
	t.Helper()
	if got := f.affinity(t); got != *want {
		t.Fatalf("the device has %v after the boost, want %v", got, *want)
	}
	if got := f.weightNow(t); got != "100" {
		t.Fatalf("cpu.weight after the boost = %s, want 100 back", got)
	}
}

// Another session taking the device mid-boot ends the boost: the new session's record is not the boost's.
func TestShareBoostEndsWhenAnotherSessionTakesTheDevice(t *testing.T) {
	f := newBoostFixture(t)
	f.startBoosted(t)
	f.book.setDoc([]byte(fmt.Sprintf(`{"id":"s2","state":"launching","unit":%q,"cpus":null,"cpu_budget":{"mode":"share"}}`,
		strings.TrimSuffix(burstUnit, ".service"))))
	if o := f.outcome(t); o.EndedBy != "replaced" || !o.Granted {
		t.Fatalf("outcome %+v", o)
	}
	block := f.block()
	f.putBack(t, &block)
	if got := f.book.boost(t); got != nil {
		t.Fatalf("the boost filed %+v in the session that replaced it", got)
	}
}

// A record removed mid-boot ends the boost.
func TestShareBoostEndsWhenTheRecordGoes(t *testing.T) {
	f := newBoostFixture(t)
	f.startBoosted(t)
	f.book.setDoc(nil)
	if o := f.outcome(t); o.EndedBy != "gone" || !o.Granted {
		t.Fatalf("outcome %+v", o)
	}
	block := f.block()
	f.putBack(t, &block)
}

// A device repinned during the boot (a --cpus N device took its CPUs) ends on the list its record names now, not the one the boost
// first saw.
func TestShareBoostPutsTheDeviceOnTheCPUsItsRecordNamesNow(t *testing.T) {
	f := newBoostFixture(t)
	f.startBoosted(t)
	f.book.setDoc([]byte(fmt.Sprintf(`{"id":"s1","state":"ready","unit":%q,"cpus":[%d],"cpu_budget":{"mode":"share"}}`,
		strings.TrimSuffix(burstUnit, ".service"), f.second)))
	if o := f.outcome(t); o.EndedBy != "ready" {
		t.Fatalf("outcome %+v", o)
	}
	var want unix.CPUSet
	want.Set(f.second)
	f.putBack(t, &want)
}

// The unit the record names is a launch unit's name, never a path out of app.slice: a folder that exists by a bad name is not
// boosted.
func TestShareBoostUnitNameCheck(t *testing.T) {
	f := newBoostFixture(t)
	slice := filepath.Dir(filepath.Dir(f.weight))
	for _, name := range []string{"foo.service", "ios-linux-app-x..y.service"} {
		if err := os.MkdirAll(filepath.Join(slice, name), 0o750); err != nil {
			t.Fatal(err)
		}
	}
	for _, unit := range []string{"", "foo", "ios-linux-app-x..y", "../app.slice/" + burstUnit, "ios-linux-app-a/../" + burstUnit} {
		if dir, ok := f.boost.unitDir(unit); ok {
			t.Errorf("unitDir(%q) = %s, want refused", unit, dir)
		}
	}
	for _, unit := range []string{burstUnit, strings.TrimSuffix(burstUnit, ".service")} {
		if dir, ok := f.boost.unitDir(unit); !ok || filepath.Base(dir) != burstUnit {
			t.Errorf("unitDir(%q) = %s, %v; want the unit", unit, dir, ok)
		}
	}
}

// Only the account's own processes in the unit are moved.
func TestShareBoostMovesOnlyTheAccountsOwnThreads(t *testing.T) {
	f := newBoostFixture(t)
	dir, ok := f.boost.unitDir(burstUnit)
	if !ok {
		t.Fatal("no unit")
	}
	stranger := beginUnitBoost(f.roots, dir, f.uid+1, nil)
	stranger.setWide(nil)
	stranger.widen()
	if got := f.affinity(t); got != f.block() {
		t.Fatalf("another account's boost moved the device to %v", got)
	}
	stranger.end(func() []int { return nil })
	own := beginUnitBoost(f.roots, dir, f.uid, nil)
	own.setWide(nil)
	own.widen()
	if got := f.affinity(t); got != f.host {
		t.Fatalf("the account's own boost left the device on %v", got)
	}
	own.end(func() []int { return nil })
	block := f.block()
	f.putBack(t, &block)
}

// A CPU list text from a record is kept only when it cannot name more CPUs than a CPU set holds: parseCPUList expands ranges
func TestBoundedCPUText(t *testing.T) {
	limit := len(unix.CPUSet{}) * 64
	for text, want := range map[string]string{
		"0-3":                          "0-3",
		"1,4-6":                        "1,4-6",
		fmt.Sprint(limit - 1):          fmt.Sprint(limit - 1),
		fmt.Sprint(limit):              "",
		"0-99999999":                   "",
		"0-3,x":                        "",
		"0-" + strings.Repeat("9", 30): "",
	} {
		if got := boundedCPUText(text); got != want {
			t.Errorf("boundedCPUText(%q) = %q, want %q", text, got, want)
		}
	}
}

// A store that stalls when the boost reads the record at its end does not hold up the put-back: the weight and CPUs go back first,
// within any stop bound, and the record is read after.
func TestShareBoostPutsBackBeforeItReadsTheRecord(t *testing.T) {
	f := newBoostFixture(t)
	f.book.stall = make(chan struct{})
	f.startBoosted(t)
	f.book.set("ready", "share", "")
	for deadline := time.Now().Add(time.Second); f.weightNow(t) != "100" || f.affinity(t) != f.block(); time.Sleep(5 * time.Millisecond) {
		if time.Now().After(deadline) { // well inside the end's 2 s read bound: the put-back did not wait for the read
			close(f.book.stall)
			t.Fatal("the unit was not put back while the record read stalled")
		}
	}
	close(f.book.stall)
	if o := f.outcome(t); o.EndedBy != "ready" || o.Widened != 1 {
		t.Fatalf("outcome %+v", o)
	}
}

// The notes folder is trusted only as a real folder of the core's own account that nobody else may write in.
func TestShareBoostNotesFolderGuards(t *testing.T) {
	uid := uint32(os.Getuid()) //nolint:gosec // a user id
	dir := filepath.Join(t.TempDir(), "share-boost")
	if !notesFolder(dir, uid, true) {
		t.Fatal("a fresh 0700 folder of the account's was refused")
	}
	if notesFolder(dir, uid+1, false) {
		t.Error("a folder of another account was trusted")
	}
	for _, mode := range []os.FileMode{0o770, 0o702} {
		if err := os.Chmod(dir, mode); err != nil {
			t.Fatal(err)
		}
		if notesFolder(dir, uid, false) {
			t.Errorf("a folder of mode %o was trusted", mode)
		}
	}
	if err := os.Chmod(dir, 0o700); err != nil { //nolint:gosec // the folder's own mode back
		t.Fatal(err)
	}
	link := filepath.Join(filepath.Dir(dir), "link")
	if err := os.Symlink(dir, link); err != nil {
		t.Fatal(err)
	}
	if notesFolder(link, uid, false) {
		t.Error("a link to a folder was trusted")
	}
}

// A note is read only as a regular file of the core's own account, never through a link.
func TestShareBoostReadNoteGuards(t *testing.T) {
	uid := uint32(os.Getuid()) //nolint:gosec // a user id
	dir := t.TempDir()
	note := filepath.Join(dir, "real.json")
	if err := os.WriteFile(note, []byte(`{"threads":{},"unit":"ios-linux-app-x","weight":"100"}`), 0o600); err != nil {
		t.Fatal(err)
	}
	if n, err := readNote(note, uid); err != nil || n.Weight != "100" {
		t.Fatalf("the account's own note: %+v, %v", n, err)
	}
	if _, err := readNote(note, uid+1); err == nil {
		t.Error("a note of another account was read")
	}
	link := filepath.Join(dir, "link.json")
	if err := os.Symlink(note, link); err != nil {
		t.Fatal(err)
	}
	if _, err := readNote(link, uid); err == nil {
		t.Error("a note was read through a link")
	}
}

// setStandby files a warm-pool standby's record in state: unclaimed while claimedAt is 0 (its standby names no claimed_at, as the
// pool's `up --standby` writes it), else claimed at that time (frostline_warm_pool._up_warm's publication).
func (b *boostBook) setStandby(state string, claimedAt float64) {
	claim := ""
	if claimedAt > 0 {
		claim = fmt.Sprintf(`,"claimed_at":%v`, claimedAt)
	}
	b.setDoc([]byte(fmt.Sprintf(`{"id":"s1","state":%q,"unit":%q,"cpus":null,"cpu_budget":{"mode":"share"},"standby":{"idle_s":1800%s}}`,
		state, strings.TrimSuffix(burstUnit, ".service"), claim)))
}

// An unclaimed standby is background work the pool boots ahead of an up: it is never boosted, in any state before its claim, and
// nothing is filed in its record (the claim's boost files its own).
func TestShareBoostNeverBoostsAnUnclaimedStandby(t *testing.T) {
	for _, state := range []string{"booting", "launching", "standby"} {
		t.Run(state, func(t *testing.T) {
			f := newBoostFixture(t)
			f.book.setStandby(state, 0)
			f.boost.Begin("d1")
			if o := f.outcome(t); o.WhyNot != "standby" || o.Granted {
				t.Fatalf("outcome %+v", o)
			}
			if asked, _ := f.leases.counts(); asked != 0 {
				t.Fatal("an unclaimed standby asked for a token")
			}
			if f.weightNow(t) != "100" || f.affinity(t) != f.block() {
				t.Fatal("an unclaimed standby's unit was changed")
			}
			if got := f.book.boost(t); got != nil {
				t.Fatalf("the standby's record has a boost field %+v", got)
			}
		})
	}
}

// A claimed standby boots its claimed app as a plain launch boots: the boost holds it from the claim until ready, and files the
// same boost field.
func TestShareBoostHoldsAClaimUntilReady(t *testing.T) {
	f := newBoostFixture(t)
	f.book.setStandby("launching", 1.7e9)
	f.boost.Begin("d1")
	until(t, "the device on every host CPU", func() bool { return f.affinity(t) == f.host })
	if got := f.weightNow(t); got != shareBoostWeight {
		t.Fatalf("cpu.weight during the claim = %s, want %s", got, shareBoostWeight)
	}
	f.book.setStandby("ready", 1.7e9)
	if o := f.outcome(t); !o.Granted || o.EndedBy != "ready" || o.Session != "s1" {
		t.Fatalf("outcome %+v", o)
	}
	block := f.block()
	f.putBack(t, &block)
	waitBoostField(t, f.book, func(got *boostField) bool { return got.Granted && got.EndedBy == "ready" })
}

// A claim taken back (its record unclaimed again: _up_warm's rollback when its request could not be written) ends the boost at
// once and puts the unit back: the standby it is again is never boosted.
func TestShareBoostEndsWhenAClaimIsTakenBack(t *testing.T) {
	f := newBoostFixture(t)
	f.book.setStandby("launching", 1.7e9)
	f.boost.Begin("d1")
	until(t, "the device on every host CPU", func() bool { return f.affinity(t) == f.host })
	f.book.setStandby("launching", 0)
	if o := f.outcome(t); !o.Granted || o.EndedBy != "unclaimed" {
		t.Fatalf("outcome %+v", o)
	}
	block := f.block()
	f.putBack(t, &block)
	if asked, released := f.leases.counts(); asked != 1 || released != 1 {
		t.Fatalf("leases asked %d, released %d; want 1 and 1", asked, released)
	}
}
