package hostfacts

import (
	"context"
	"encoding/json"
	"errors"
	"maps"
	"os"
	"path/filepath"
	"slices"
	"testing"
	"time"

	"golang.org/x/sys/unix"

	"frostline/domain/model"
	"frostline/internal/statelayout"
	"frostline/ports"
)

type sleepBook map[string]string

func (b sleepBook) SessionDoc(_ context.Context, key string) ([]byte, bool, error) {
	doc, ok := b[key]
	return []byte(doc), ok, nil
}

type openForwards int

func (n openForwards) List(context.Context, string) ports.ForwardList {
	return ports.ForwardList{Live: make([]json.RawMessage, n)}
}

func sleeperFor(t *testing.T, sd *fakeSystemd) (*DeviceSleeper, sleepBook) {
	t.Helper()
	pauser, _ := pauserFor(t, sd, "ios-linux-app-h85-I-a")
	book := sleepBook{"d1": sleepingRecord}
	s := &DeviceSleeper{Pauser: pauser, Book: book, Root: t.TempDir(), UID: uint32(os.Getuid()), //nolint:gosec // a uid
		held: func(context.Context, model.DeviceID) bool { return false },
		Sessions: func(context.Context) (map[string]json.RawMessage, error) {
			out := map[string]json.RawMessage{}
			for key, doc := range book {
				out[key] = json.RawMessage(doc)
			}
			return out, nil
		}}
	if err := os.MkdirAll(statelayout.DeviceRoot(s.Root, "d1"), 0o700); err != nil {
		t.Fatal(err)
	}
	return s, book
}

const sleepingRecord = `{"id":"I-a","state":"ready","sleep_idle_s":3}`

func asleepNow(t *testing.T, s *DeviceSleeper) bool {
	t.Helper()
	state, _, err := s.State(t.Context(), "d1")
	if err != nil {
		t.Fatal(err)
	}
	return state.Asleep
}

func TestADeviceIsPutToSleepAndWoken(t *testing.T) {
	sd := &fakeSystemd{state: systemdRunning}
	s, _ := sleeperFor(t, sd)
	ctx := t.Context()
	if woke, err := s.Wake(ctx, "d1"); woke || err != nil || len(sd.calls) != 0 {
		t.Fatalf("a device awake: woke %v, %v, systemd was asked %v", woke, err, sd.calls)
	}
	if err := s.Sleep(ctx, "d1"); err != nil {
		t.Fatal(err)
	}
	state, ok, err := s.State(ctx, "d1")
	if err != nil || !ok || !state.Asleep || state.Idle != 3*time.Second || time.Since(state.Since) > time.Minute || sd.state != systemdFrozen {
		t.Fatalf("asleep: %+v, systemd %s", state, sd.state)
	}
	if woke, err := s.Wake(ctx, "d1"); !woke || err != nil || sd.state != systemdRunning || asleepNow(t, s) {
		t.Fatalf("woke %v, %v, systemd %s", woke, err, sd.state)
	}
	if _, err := os.Lstat(s.markPath("d1")); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("the mark is still there: %v", err)
	}
}

// What a person paused is theirs: it is neither put to sleep nor woken, and a sleeping device they pause stays paused.
func TestAPersonsPauseIsNeverASleep(t *testing.T) {
	sd := &fakeSystemd{state: systemdRunning}
	s, _ := sleeperFor(t, sd)
	ctx := t.Context()
	if _, err := s.Pauser.Pause(ctx, "d1"); err != nil {
		t.Fatal(err)
	}
	if err := s.Sleep(ctx, "d1"); err == nil || asleepNow(t, s) {
		t.Fatalf("a paused device fell asleep (%v)", err)
	}
	if woke, err := s.Wake(ctx, "d1"); woke || err != nil || sd.state != systemdFrozen {
		t.Fatalf("a call woke a paused device: %v %v %s", woke, err, sd.state)
	}
	if _, err := s.Pauser.Resume(ctx, "d1"); err != nil {
		t.Fatal(err)
	}
	if err := s.Sleep(ctx, "d1"); err != nil {
		t.Fatal(err)
	}
	if err := s.Keep(ctx, "d1"); err != nil {
		t.Fatal(err)
	}
	if woke, _ := s.Wake(ctx, "d1"); woke || sd.state != systemdFrozen {
		t.Fatal("a device paused in its sleep was woken")
	}
}

// A freeze that fails leaves a running device without a mark; a core that ended between mark and freeze leaves one that counts for
// nothing; a mark of an earlier session wakes nobody.
func TestAMarkAloneIsNoSleep(t *testing.T) {
	sd := &fakeSystemd{state: systemdRunning}
	s, book := sleeperFor(t, sd)
	ctx := t.Context()
	refuse := s.Pauser.systemctl
	s.Pauser.systemctl = func(ctx context.Context, verb, name string) error {
		if verb == "freeze" {
			return &ports.ErrPause{Why: "ran out of time", Acted: true}
		}
		return refuse(ctx, verb, name)
	}
	if err := s.Sleep(ctx, "d1"); err == nil {
		t.Fatal("a refused freeze is no sleep")
	}
	if _, err := os.Lstat(s.markPath("d1")); !errors.Is(err, os.ErrNotExist) || sd.state != systemdRunning {
		t.Fatalf("after a refused freeze: mark %v, systemd %s", err, sd.state)
	}
	s.Pauser.systemctl = refuse
	if err := writeMark(s.markPath("d1"), []byte(`{"session":"I-a","since":1}`)); err != nil {
		t.Fatal(err)
	}
	if asleepNow(t, s) {
		t.Fatal("a mark without a frozen device says asleep")
	}
	if err := s.Sleep(ctx, "d1"); err != nil { // over the old mark
		t.Fatal(err)
	}
	book["d1"] = `{"id":"I-b","state":"ready","sleep_idle_s":3}`
	if woke, err := s.Wake(ctx, "d1"); woke || err != nil {
		t.Fatalf("another session's mark: woke %v, %v", woke, err)
	}
}

func TestOnlyDevicesThatWereAskedToAreSleepers(t *testing.T) {
	s, book := sleeperFor(t, &fakeSystemd{state: systemdRunning})
	maps.Copy(book, sleepBook{"@solo": sleepingRecord, "plain": `{"id":"I-c","state":"ready"}`, "off": `{"id":"I-d","state":"ready","sleep_idle_s":0}`,
		"over": `{"id":"I-e","state":"ended","sleep_idle_s":3}`})
	got, err := s.Sleepers(t.Context())
	slices.Sort(got)
	if err != nil || !slices.Equal(got, []model.DeviceID{"", "d1"}) {
		t.Fatalf("%q, %v", got, err)
	}
	for _, device := range []model.DeviceID{"plain", "off", "over", "none"} {
		if _, ok, err := s.State(t.Context(), device); ok || err != nil || s.Sleep(t.Context(), device) == nil {
			t.Errorf("%s sleeps", device)
		}
	}
}

func TestWhatKeepsADeviceAwake(t *testing.T) {
	s, book := sleeperFor(t, &fakeSystemd{state: systemdRunning})
	s.Forwards = openForwards(0)
	awake := func(want string) {
		t.Helper()
		if got := s.KeptAwake(t.Context(), "d1"); got != want {
			t.Fatalf("kept awake by %q, want %q", got, want)
		}
	}
	awake("")
	for state, want := range map[string]string{"launch-pending": "it is launch-pending", "relaunching": "it is relaunching"} {
		book["d1"] = `{"id":"I-a","state":"` + state + `","sleep_idle_s":3}`
		awake(want)
	}
	book["d1"] = `{"id":"I-a","state":"ready","sleep_idle_s":3,"up_words":{"words":{"app_arg":["-RCT_jsLocation","localhost:8081"]}}}`
	awake("its app is connected to Metro")
	book["d1"] = sleepingRecord
	s.Forwards = openForwards(1)
	awake("a port forward is open")
	s.Forwards = openForwards(0)
	s.held = func(context.Context, model.DeviceID) bool { return true }
	awake("its clock is held")
	s.held = func(context.Context, model.DeviceID) bool { return false }

	lock, record := statelayout.ScriptLock(s.Root, "d1")
	fd, err := unix.Open(lock, unix.O_WRONLY|unix.O_CREAT, 0o600)
	if err != nil {
		t.Fatal(err)
	}
	if err = errors.Join(unix.Flock(fd, unix.LOCK_EX), os.WriteFile(record, []byte(`{"run_id":"r-1"}`), 0o600)); err != nil {
		t.Fatal(err)
	}
	awake("a script runs on it")
	_ = unix.Close(fd) // the script was killed: its record stays, its lock goes
	awake("")

	take := filepath.Join(s.Root, "core-io", "take-"+itoa(int(s.UID))+"-abc")
	if err = errors.Join(os.MkdirAll(take, 0o700), os.WriteFile(filepath.Join(take, "identity.json"), []byte(`{"device":"d1"}`), 0o600)); err != nil {
		t.Fatal(err)
	}
	awake("a recording runs")
	if err = os.WriteFile(filepath.Join(take, "identity.json"), []byte(`{"device":"d2"}`), 0o600); err != nil {
		t.Fatal(err)
	}
	awake("") // another device's
	if err = os.WriteFile(filepath.Join(take, "identity.json"), []byte(`{"device":"`+ports.SoloDevice+`"}`), 0o600); err != nil {
		t.Fatal(err)
	}
	s.Book.(sleepBook)["@solo"] = sleepingRecord //nolint:forcetypeassert // sleeperFor's
	if why := s.KeptAwake(t.Context(), ""); why != "a recording runs" {
		t.Errorf("the device without a name is recorded: kept awake by %q", why)
	}
	if err = errors.Join(os.WriteFile(filepath.Join(take, "identity.json"), []byte(`{"device":"d1"}`), 0o600), os.WriteFile(filepath.Join(take, "exported"), nil, 0o600)); err != nil {
		t.Fatal(err)
	}
	awake("")
}

// busyBook is a store that cannot be read for a moment, or a record cut short.
type busyBook struct {
	SessionBook
	err error
	doc string
}

func (b *busyBook) SessionDoc(ctx context.Context, key string) ([]byte, bool, error) {
	if b.err != nil || b.doc != "" {
		return []byte(b.doc), b.err == nil, b.err
	}
	return b.SessionBook.SessionDoc(ctx, key) //nolint:wrapcheck // the book it stands for
}

// What cannot be read when a call wakes its device is an error and changes nothing: the mark stays, so the device is still one that the
// core put to sleep and not one that a person paused, and the next call wakes it.
func TestAReadThatFailsAtAWakeLeavesTheSleepToTheNextCall(t *testing.T) {
	for name, breaks := range map[string]func(t *testing.T, s *DeviceSleeper, book *busyBook) (mend func()){
		"the store is locked": func(_ *testing.T, _ *DeviceSleeper, book *busyBook) func() {
			book.err = errors.New("database is locked")
			return func() { book.err = nil }
		},
		"the record is cut short": func(_ *testing.T, _ *DeviceSleeper, book *busyBook) func() {
			book.doc = `{"id":"I-a","sta`
			return func() { book.doc = "" }
		},
		"the mark cannot be opened": func(t *testing.T, s *DeviceSleeper, _ *busyBook) func() {
			t.Helper()
			s.UID++ // a file that is not the account's is not read
			return func() { s.UID-- }
		},
	} {
		sd := &fakeSystemd{state: systemdRunning}
		s, _ := sleeperFor(t, sd)
		book := &busyBook{SessionBook: s.Book}
		s.Book = book
		ctx := t.Context()
		if err := s.Sleep(ctx, "d1"); err != nil {
			t.Fatal(err)
		}
		mend := breaks(t, s, book)
		if woke, err := s.Wake(ctx, "d1"); woke || err == nil || sd.state != systemdFrozen {
			t.Errorf("%s: woke %v, %v, systemd %s", name, woke, err, sd.state)
		}
		if ours, err := s.PutToSleep(ctx, "d1"); ours || err == nil {
			t.Errorf("%s: nobody can tell who froze it now, and it says ours %v, %v", name, ours, err)
		}
		mend()
		if ours, err := s.PutToSleep(ctx, "d1"); !ours || err != nil {
			t.Errorf("%s: the sleep is no longer the core's: %v, %v", name, ours, err)
		}
		if woke, err := s.Wake(ctx, "d1"); !woke || err != nil || sd.state != systemdRunning || s.marked("d1") {
			t.Errorf("%s: the next call: woke %v, %v, systemd %s", name, woke, err, sd.state)
		}
	}
}

// Nothing is put to sleep, and nothing forgotten, while its record cannot be read.
func TestADeviceWhoseRecordCannotBeReadStaysAwake(t *testing.T) {
	sd := &fakeSystemd{state: systemdRunning}
	s, _ := sleeperFor(t, sd)
	s.Book = &busyBook{SessionBook: s.Book, err: errors.New("database is locked")}
	if _, ok, err := s.State(t.Context(), "d1"); ok || err == nil {
		t.Errorf("it is said to be down or never to sleep: %v, %v", ok, err)
	}
	if why := s.KeptAwake(t.Context(), "d1"); why == "" {
		t.Error("nothing keeps it awake")
	}
	if err := s.Sleep(t.Context(), "d1"); err == nil || sd.state != systemdRunning || s.marked("d1") {
		t.Errorf("it was put to sleep: %v, systemd %s", err, sd.state)
	}
}

// The mark says who froze a device, not the setting: one whose setting went while it slept, or whose mark says nothing, is woken; one
// that sleeps nowhere is not the core's.
func TestAFrozenDeviceWithAMarkIsAlwaysWoken(t *testing.T) {
	for name, change := range map[string]struct {
		record string
		mark   []byte
	}{
		"the setting went": {record: `{"id":"I-a","state":"ready"}`, mark: []byte(`{"session":"I-a","since":1}`)},
		"an empty mark":    {record: sleepingRecord},
		"a mark cut short": {record: sleepingRecord, mark: []byte(`{"ses`)},
	} {
		sd := &fakeSystemd{state: systemdRunning}
		s, book := sleeperFor(t, sd)
		if err := errors.Join(s.Sleep(t.Context(), "d1"), os.WriteFile(s.markPath("d1"), change.mark, 0o600)); err != nil {
			t.Fatal(err)
		}
		book["d1"] = change.record
		if ours, err := s.PutToSleep(t.Context(), "d1"); !ours || err != nil {
			t.Errorf("%s: ours %v, %v", name, ours, err)
		}
		if woke, err := s.Wake(t.Context(), "d1"); !woke || err != nil || sd.state != systemdRunning {
			t.Errorf("%s: woke %v, %v, systemd %s", name, woke, err, sd.state)
		}
		if ours, err := s.PutToSleep(t.Context(), "d1"); ours || err != nil {
			t.Errorf("%s: awake and still the core's: %v, %v", name, ours, err)
		}
	}
}

// A freeze that systemd made and whose answer never came is undone before the mark goes. When that fails too the mark stays, and the next
// call wakes the device.
func TestAFreezeThatWasCutOffLeavesNoFrozenDeviceBehind(t *testing.T) {
	for name, thawFails := range map[string]bool{"the thaw works": false, "the thaw fails too": true} {
		sd := &fakeSystemd{state: systemdRunning}
		s, _ := sleeperFor(t, sd)
		answers := s.Pauser.systemctl
		s.Pauser.systemctl = func(ctx context.Context, verb, unit string) error {
			if verb == "thaw" && thawFails {
				return &ports.ErrPause{Why: "systemd did not answer", Acted: true}
			}
			err := answers(ctx, verb, unit)
			if verb == "freeze" && err == nil {
				err = &ports.ErrPause{Why: "ran out of time", Acted: true}
			}
			return err
		}
		if err := s.Sleep(t.Context(), "d1"); err == nil {
			t.Fatalf("%s: a freeze nobody answered for is no sleep", name)
		}
		if frozen := sd.state != systemdRunning; frozen != thawFails || s.marked("d1") != thawFails {
			t.Errorf("%s: systemd %s, mark %v", name, sd.state, s.marked("d1"))
		}
		s.Pauser.systemctl = answers
		if woke, err := s.Wake(t.Context(), "d1"); woke != thawFails || err != nil || sd.state != systemdRunning || s.marked("d1") {
			t.Errorf("%s: the next call: woke %v, %v, systemd %s", name, woke, err, sd.state)
		}
	}
}

// A sleeping device whose launch unit ended while its record still says ready has nothing that stands still: a call takes the mark away
// and goes on, so that an up or a relaunch reaches it. Nor does the end of an idle time leave a new mark.
func TestASleeperWhoseUnitIsGoneIsNoSleeper(t *testing.T) {
	sd := &fakeSystemd{state: systemdRunning}
	s, _ := sleeperFor(t, sd)
	ctx := t.Context()
	if err := s.Sleep(ctx, "d1"); err != nil {
		t.Fatal(err)
	}
	dir, _, err := s.Pauser.unit(ctx, "d1")
	if err != nil {
		t.Fatal(err)
	}
	away := dir + ".away"
	if err := errors.Join(os.Rename(dir, away), os.WriteFile(dir, nil, 0o600)); err != nil {
		t.Fatal(err)
	}
	if woke, err := s.Wake(ctx, "d1"); woke || err == nil || !s.marked("d1") {
		t.Fatalf("a unit that is there and cannot be used is not gone: woke %v, %v, mark %v", woke, err, s.marked("d1"))
	}
	if err := os.Remove(dir); err != nil {
		t.Fatal(err)
	}
	if woke, err := s.Wake(ctx, "d1"); woke || err != nil || s.marked("d1") {
		t.Fatalf("the unit is gone: woke %v, %v, mark %v", woke, err, s.marked("d1"))
	}
	if err := s.Sleep(ctx, "d1"); err == nil || s.marked("d1") {
		t.Fatalf("a device without a unit was put to sleep: %v, mark %v", err, s.marked("d1"))
	}
}

// A thaw that fails leaves the mark whatever the reason: the device still stands still, and without a mark nobody would wake it.
func TestAThawThatFailsLeavesTheSleepToTheNextCall(t *testing.T) {
	for name, breaks := range map[string]func(sd *fakeSystemd) (mend func()){
		"systemd refuses": func(sd *fakeSystemd) func() {
			sd.fails = errors.New("systemd did not answer")
			return func() { sd.fails = nil }
		},
		"the thaw changes nothing": func(sd *fakeSystemd) func() {
			sd.stuck = true
			return func() { sd.stuck = false }
		},
		"systemd is in the middle of something": func(sd *fakeSystemd) func() {
			sd.state = systemdThawing
			return func() { sd.state = systemdFrozen }
		},
	} {
		sd := &fakeSystemd{state: systemdRunning}
		s, _ := sleeperFor(t, sd)
		ctx := t.Context()
		if err := s.Sleep(ctx, "d1"); err != nil {
			t.Fatal(err)
		}
		mend := breaks(sd)
		for range 2 {
			if woke, err := s.Wake(ctx, "d1"); woke || err == nil || !s.marked("d1") {
				t.Errorf("%s: woke %v, %v, mark %v", name, woke, err, s.marked("d1"))
			}
		}
		mend()
		if woke, err := s.Wake(ctx, "d1"); !woke || err != nil || sd.state != systemdRunning || s.marked("d1") {
			t.Errorf("%s: the next call: woke %v, %v, systemd %s, mark %v", name, woke, err, sd.state, s.marked("d1"))
		}
	}
}

// A person's pause that lands between the sleep's look and its freeze is theirs: the core takes its mark back, and no call wakes the device.
func TestAPauseThatComesBetweenIsThePersons(t *testing.T) {
	sd := &fakeSystemd{state: systemdRunning}
	s, _ := sleeperFor(t, sd)
	ctx := t.Context()
	read, asked := s.Pauser.session, 0
	s.Pauser.session = func(ctx context.Context, device model.DeviceID) (ControlSession, error) {
		if asked++; asked == 2 { // the sleep has seen it run, written its mark and is about to freeze
			if err := s.Pauser.systemctl(ctx, "freeze", "a person's"); err != nil {
				t.Error(err)
			}
		}
		return read(ctx, device)
	}
	if err := s.Sleep(ctx, "d1"); !errors.Is(err, errPausedAlready) || asked != 2 {
		t.Fatalf("the sleep over a person's pause: %v, asked %d times", err, asked)
	}
	if woke, err := s.Wake(ctx, "d1"); woke || err != nil || sd.state != systemdFrozen || s.marked("d1") {
		t.Fatalf("the next call: woke %v, %v, systemd %s, mark %v", woke, err, sd.state, s.marked("d1"))
	}
}
