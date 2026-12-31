package hostfacts

import (
	"cmp"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"maps"
	"os"
	"path/filepath"
	"slices"
	"time"

	"golang.org/x/sys/unix"

	"frostline/adapters/pyruntime"
	"frostline/adapters/workspace"
	"frostline/domain/model"
	"frostline/internal/statelayout"
	"frostline/ports"
)

// asleepFile is the mark of a device the core put to sleep, in the device's folder: the session it was made for and when. It is
// written before the freeze and taken away after the thaw, so a core that ends in between leaves a mark without a frozen device (the
// device counts as awake) and never a frozen device without a mark (which nobody would wake).
const asleepFile = "asleep.json"

// asleepMarkMax bounds the mark: a session's id and a time.
const asleepMarkMax = 1024

type asleepMark struct {
	Session string  `json:"session"`
	Since   float64 `json:"since"`
}

// DeviceSleeper implements ports.DeviceSleeper: the setting is the session record's (sleep_idle_s, which `up` writes), the
// freeze is Pauser's.
type DeviceSleeper struct {
	Pauser *Pauser
	// Book reads one device's record, Sessions every record.
	Book     SessionBook
	Sessions func(ctx context.Context) (map[string]json.RawMessage, error)
	// Forwards are the device's open port forwards.
	Forwards interface {
		List(ctx context.Context, device string) ports.ForwardList
	}
	// held says a freeze or a frame-step take holds the device's clock (a test's); nil reads it as `look` does.
	held func(ctx context.Context, device model.DeviceID) bool
	// Root is the account's state folder.
	Root string
	UID  uint32
}

var _ ports.DeviceSleeper = (*DeviceSleeper)(nil)

var _ ports.SleepingPauser = (*Pauser)(nil)

// Sleeper implements ports.SleepingPauser.
func (p *Pauser) Sleeper(sessions func(ctx context.Context) (map[string]json.RawMessage, error)) ports.DeviceSleeper {
	return &DeviceSleeper{Pauser: p, Book: p.Fork.Owners, Sessions: sessions, Forwards: NewForwards(p.Fork.State, p.Fork.Owners), Root: p.Fork.State, UID: p.Fork.UID}
}

// sleepFacts is what of a session record sleeping reads.
type sleepFacts struct {
	ID    string `json:"id"`
	State string `json:"state"`
	Up    struct {
		Words struct {
			AppArg []json.RawMessage `json:"app_arg"` // a text, or {"secret": NAME}
		} `json:"words"`
	} `json:"up_words"`
	Launch     LaunchName      `json:"app_run"`
	Standby    json.RawMessage `json:"standby"` // false, null or the claim
	Idle       float64         `json:"sleep_idle_s"`
	UpAt       float64         `json:"t_up"`
	Relaunched float64         `json:"relaunch_t0"`
}

func (f *sleepFacts) over() bool { return f.ID == "" || f.State == "ended" || f.State == "failed" }

// onMetro says that the device's app was started to load its JavaScript from a Metro.
func (f *sleepFacts) onMetro() bool {
	return slices.ContainsFunc(f.Up.Words.AppArg, func(arg json.RawMessage) bool {
		var text string
		return json.Unmarshal(arg, &text) == nil && text == metroArg
	})
}

// began is when the device's app was last started: by its up, by taking a waiting device, or by a relaunch.
func (f *sleepFacts) began() time.Time {
	var claim struct {
		At float64 `json:"claimed_at"`
	}
	_ = json.Unmarshal(f.Standby, &claim) // false or null: no claim
	return time.UnixMilli(int64(max(f.UpAt, f.Relaunched, claim.At) * 1000))
}

// comesToRest: a start leaves things that end by themselves a little later and that a device asleep would hold until its next call: the
// services that the app asked while it started (30 s after their last question), the first check of the runtime's files (20 s after the
// start when it is overdue) and the launch script's Python, where that goes to rest so early. A time and not a look at each of them: some
// never end, and then the device would never sleep.
const comesToRest = ports.FirstSleep

// session is what device's session record says of sleeping; up false: the record says that no session is up. A record that cannot be
// read is an error and says nothing: the device may be up, and asleep.
func (s *DeviceSleeper) session(ctx context.Context, device model.DeviceID) (facts sleepFacts, up bool, err error) {
	doc, found, err := s.Book.SessionDoc(ctx, storeKey(string(device)))
	if err != nil {
		return sleepFacts{}, false, fmt.Errorf("read the device's session record: %w", err)
	}
	if !found {
		return sleepFacts{}, false, nil
	}
	if err := json.Unmarshal(doc, &facts); err != nil {
		return sleepFacts{}, false, fmt.Errorf("read the device's session record: %w", err)
	}
	return facts, !facts.over(), nil
}

// facts are session's for a device that is up and was asked to sleep, ok false for any other.
func (s *DeviceSleeper) facts(ctx context.Context, device model.DeviceID) (facts sleepFacts, ok bool, err error) {
	facts, up, err := s.session(ctx, device)
	return facts, up && facts.Idle > 0, err
}

// Sleepers implements ports.DeviceSleeper.
func (s *DeviceSleeper) Sleepers(ctx context.Context) ([]model.DeviceID, error) {
	all, err := s.Sessions(ctx)
	if err != nil {
		return nil, err
	}
	var out []model.DeviceID
	var unread []error
	for _, key := range slices.Sorted(maps.Keys(all)) { // always the same order: the core tells a reason once, and two in another order are no new one
		doc := all[key]
		var facts sleepFacts
		if err := json.Unmarshal(doc, &facts); err != nil { // it may be asleep, or be one that should sleep
			unread = append(unread, fmt.Errorf("read the session record of %s: %w", key, err))
			continue
		}
		if facts.over() || facts.Idle <= 0 {
			continue
		}
		if key == SoloSessionKey {
			key = ""
		}
		out = append(out, model.DeviceID(key))
	}
	return out, errors.Join(unread...)
}

func (s *DeviceSleeper) markPath(device model.DeviceID) string {
	return filepath.Join(statelayout.DeviceRoot(s.Root, string(device)), asleepFile)
}

// mark is device's mark, when it is session's. One that cannot be read is an error. One that names no session is session's: only the
// core writes marks, and one that counted for nothing would leave the device frozen.
func (s *DeviceSleeper) mark(device model.DeviceID, session string) (mark asleepMark, ok bool, err error) {
	raw, err := readOwnFile(s.markPath(device), s.UID, asleepMarkMax)
	if errors.Is(err, os.ErrNotExist) {
		return asleepMark{}, false, nil
	}
	if err != nil {
		return asleepMark{}, false, fmt.Errorf("read the mark of the sleep: %w", err)
	}
	if json.Unmarshal(raw, &mark) != nil || mark.Session == "" {
		return asleepMark{Session: session}, true, nil //nolint:nilerr // what it says is lost, not that it is there
	}
	return mark, mark.Session == session, nil
}

// marked says whether device has a mark at all, whosever it is.
func (s *DeviceSleeper) marked(device model.DeviceID) bool {
	_, err := os.Lstat(s.markPath(device))
	return !errors.Is(err, os.ErrNotExist)
}

func (s *DeviceSleeper) unmark(device model.DeviceID) error {
	if err := os.Remove(s.markPath(device)); err != nil && !errors.Is(err, os.ErrNotExist) {
		return fmt.Errorf("take the mark of the sleep away: %w", err)
	}
	return nil
}

// State implements ports.DeviceSleeper.
func (s *DeviceSleeper) State(ctx context.Context, device model.DeviceID) (ports.SleepState, bool, error) {
	facts, ok, err := s.facts(ctx, device)
	if err != nil || !ok {
		return ports.SleepState{}, false, err
	}
	state := ports.SleepState{Idle: time.Duration(facts.Idle * float64(time.Second))}
	if mark, marked, err := s.mark(device, facts.ID); err == nil && marked {
		if paused, err := s.Pauser.Paused(ctx, device); err == nil && paused {
			state.Asleep, state.Since = true, time.Unix(0, int64(mark.Since*1e9))
		}
	}
	return state, true, nil
}

// PutToSleep implements ports.DeviceSleeper. The mark is looked for first: a device without one is not the core's whatever its record
// says, and most devices have none.
func (s *DeviceSleeper) PutToSleep(ctx context.Context, device model.DeviceID) (bool, error) {
	if !s.marked(device) {
		return false, nil
	}
	facts, up, err := s.session(ctx, device)
	if err != nil || !up {
		return false, err
	}
	_, marked, err := s.mark(device, facts.ID)
	return marked, err
}

// Sleep implements ports.DeviceSleeper.
func (s *DeviceSleeper) Sleep(ctx context.Context, device model.DeviceID) error {
	facts, ok, err := s.facts(ctx, device)
	if err != nil {
		return err
	}
	if !ok {
		return ErrNoControlSession
	}
	if paused, pausedErr := s.Pauser.Paused(ctx, device); pausedErr != nil || paused {
		return errors.Join(pausedErr, errPausedAlready)
	}
	raw, err := json.Marshal(asleepMark{Session: facts.ID, Since: float64(time.Now().UnixMilli()) / 1000})
	if err != nil {
		return fmt.Errorf("mark the sleep: %w", err)
	}
	if markErr := writeMark(s.markPath(device), raw); markErr != nil {
		return markErr
	}
	s.tellLaunchScript(ctx, &facts)
	already, err := s.Pauser.Pause(ctx, device)
	if err == nil && already { // a person's pause came between: it is theirs
		return errors.Join(errPausedAlready, s.unmark(device))
	}
	if err == nil { // looked at once more now that nothing of it can begin any more: what began since KeptAwake looked is seen here
		if why := s.inUse(ctx, device, &facts); why != "" {
			err = errors.New(why)
		}
	}
	if err != nil {
		// refused, or cut off with the freeze sent: running again for certain before the mark goes
		if _, thawErr := s.thaw(context.WithoutCancel(ctx), device); thawErr != nil {
			return errors.Join(err, thawErr) // the mark stays: the next call tries the thaw again
		}
		return errors.Join(err, s.unmark(device))
	}
	return nil
}

// tellLaunchScript leaves the word in the launch's control folder that this device sleeps between calls, once for a launch. The launch
// script takes a gap in its own time for the end of a person's pause and then stays awake beside that person (run.py, asked_since_pause);
// with this word a gap is a sleep, and the script goes to rest as in any other device. Without the word it only does not rest.
func (s *DeviceSleeper) tellLaunchScript(ctx context.Context, facts *sleepFacts) {
	if facts.Launch.IsZero() {
		return
	}
	if _, err := os.Lstat(filepath.Join(s.control(facts), sleepsWord)); err == nil {
		return
	}
	_ = pyruntime.PublishControl(ctx, ports.ControlRef{Root: s.Root, Launch: facts.Launch.name, UID: s.UID}, sleepsWord, []byte("{}"))
}

// sleepsWord is that word; run.py reads the same name.
const sleepsWord = "sleeps-between-calls"

func (s *DeviceSleeper) control(facts *sleepFacts) string {
	return filepath.Join(s.Root, "control", facts.Launch.name)
}

// inUse is why device must not stand still at this moment though no call is on it and nothing of its own needs it: it is being stopped, or
// it does something that other devices wait for. "" when neither.
func (s *DeviceSleeper) inUse(ctx context.Context, device model.DeviceID, facts *sleepFacts) string {
	if !facts.Launch.IsZero() {
		if _, err := os.Lstat(filepath.Join(s.control(facts), "teardown")); err == nil { // run.sh, before it saves the app's data
			return "it is being stopped"
		}
	}
	dir, _, err := s.Pauser.unit(ctx, device)
	if err != nil {
		return "" // the freeze finds the same and says so
	}
	return sharedWork(cmp.Or(s.Pauser.proc, "/proc"), pids(dir))
}

// errPausedAlready is a device a person paused: it is not the core's to put to sleep, nor to wake.
var errPausedAlready = errors.New("the device is paused (device pause)")

// Wake implements ports.DeviceSleeper. The mark goes only once the device runs, or once its record says that the mark's session is
// over: what cannot be read is an error that leaves the mark, and the next call tries again. A device whose setting went meanwhile is
// woken too: the mark alone says who froze it. One whose launch unit is gone has nothing to wake: its mark goes, and the call finds what
// is left of the device.
func (s *DeviceSleeper) Wake(ctx context.Context, device model.DeviceID) (bool, error) {
	if !s.marked(device) {
		return false, nil
	}
	facts, up, err := s.session(ctx, device)
	if err != nil {
		return false, err
	}
	if !up {
		return false, s.unmark(device)
	}
	switch _, marked, markErr := s.mark(device, facts.ID); {
	case markErr != nil:
		return false, markErr
	case !marked: // an earlier session's
		return false, s.unmark(device)
	}
	woke, err := s.thaw(ctx, device)
	if err != nil {
		return false, err
	}
	return woke, s.unmark(device)
}

// thaw is the end of a sleep: nil means that nothing of device stands still any more. A launch unit that ended (the machine ran out of
// memory, say) can leave a record that still says ready for a while, or for good when the unit's supervisor went with it.
func (s *DeviceSleeper) thaw(ctx context.Context, device model.DeviceID) (woke bool, err error) {
	already, err := s.Pauser.Resume(ctx, device)
	var why *ports.ErrPause
	if errors.As(err, &why) && why.Gone {
		return false, nil
	}
	return err == nil && !already, err
}

// Keep implements ports.DeviceSleeper.
func (s *DeviceSleeper) Keep(_ context.Context, device model.DeviceID) error { return s.unmark(device) }

// metroArg is the launch argument that names the Metro an app loads its JavaScript from (`rn up` passes it).
const metroArg = "-RCT_jsLocation"

// KeptAwake implements ports.DeviceSleeper. What cannot be read keeps nothing awake but a recording and the session record: a sleep
// costs a phone nothing that the next call does not give back, and would leave a hole in a film; the record is what a wake reads.
func (s *DeviceSleeper) KeptAwake(ctx context.Context, device model.DeviceID) string {
	facts, ok, err := s.facts(ctx, device)
	if err != nil {
		return err.Error()
	}
	if !ok {
		return ""
	}
	if facts.State != "ready" {
		return "it is " + facts.State
	}
	if since := time.Since(facts.began()); since >= 0 && since < comesToRest {
		return "it comes to rest after its start"
	}
	if facts.onMetro() {
		return "its app is connected to Metro"
	}
	if s.scriptRuns(device) {
		return "a script runs on it"
	}
	if s.clockHeld(ctx, device) {
		return "its clock is held"
	}
	if s.Forwards != nil && len(s.Forwards.List(ctx, string(device)).Live) > 0 {
		return "a port forward is open"
	}
	if Recorded(s.Root, s.UID)(device) {
		return "a recording runs"
	}
	return s.inUse(ctx, device, &facts)
}

// Recorded says whether a recording of a device of uid's runs now, by its folder below the account's state.
func Recorded(state string, uid uint32) func(model.DeviceID) bool {
	return func(device model.DeviceID) bool {
		name := string(device)
		if name == "" {
			name = ports.SoloDevice
		}
		return workspace.TakeRuns(state, uid, name)
	}
}

// scriptRuns says a script holds the device (`frostline run`, an agent's execute): it may be between two of its steps. Its record is
// looked at first, so that the lock is never touched while a script could want it.
func (s *DeviceSleeper) scriptRuns(device model.DeviceID) bool {
	lock, record := statelayout.ScriptLock(s.Root, string(device))
	if _, err := os.Lstat(record); err != nil {
		return false
	}
	return lockHeld(lock)
}

func (s *DeviceSleeper) clockHeld(ctx context.Context, device model.DeviceID) bool {
	if s.held != nil {
		return s.held(ctx, device)
	}
	session, err := ReadControlSession(ctx, s.Root, s.UID, device, s.Pauser.Fork.Owners)
	if err != nil {
		return false
	}
	_, held := HeldClock(&session, s.UID)
	return held
}

// writeMark writes a small file whole, or not at all.
func writeMark(path string, raw []byte) error {
	tmp := path + ".new"
	_ = os.Remove(tmp)                                                                      // one that a core left when it ended
	file, err := os.OpenFile(tmp, os.O_WRONLY|os.O_CREATE|os.O_EXCL|unix.O_NOFOLLOW, 0o600) //nolint:gosec // a name the core made, in a device folder it owns
	if err != nil {
		return fmt.Errorf("mark the sleep: %w", err)
	}
	_, err = file.Write(raw)
	if err = errors.Join(err, file.Close()); err == nil {
		err = os.Rename(tmp, path)
	}
	if err != nil {
		_ = os.Remove(tmp)
		return fmt.Errorf("mark the sleep: %w", err)
	}
	return nil
}
