// Package session keeps agent sessions: one agent = one session = its own device (a-<id>).
//
// A session is an MCP connection (the member's frostline mcp process) or a CLI caller with FROSTLINE_SESSION=ID in its
// environment. Every call of the session that names no device goes to the session's device. The records are the
// caller's own files (0600 in a 0700 folder) under the account's Frostline state, STATE/sessions (Open), where the core reads them
// for its custody check. The format is the one frostline_session.py writes, so both can run side by side while Python remains.
package session

import (
	"cmp"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"maps"
	"math"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"syscall"
	"time"
)

// Env names the caller's session.
const Env = "FROSTLINE_SESSION"

// PipeEnv marks the front that serve runs for a laptop's `frostline mcp`, and everything that front starts. Its value is
// the pipe's own id, by which serve finds the processes to stop when the session ends. It never changes a call's origin: a
// tool call in the pipe is an MCP child like any other.
const PipeEnv = "FROSTLINE_SERVE_PIPE"

// PipeKeeper is PipeEnv's value for a session keeper started from a pipe: it keeps what the mark means (it stays on the
// box) and is not one of the pipe's processes, because it must outlive the pipe to take the device down.
const PipeKeeper = "keeper"

// PipeAuditEnv names the descriptor on which a piped front reports its tool calls to serve, one ToolReport a line.
const PipeAuditEnv = "FROSTLINE_SERVE_PIPE_AUDIT"

// The outcomes of a ToolReport: the call began, ended well, or ended with an error of a known class ("error:CLASS").
// ToolCut is serve's own: the call had not ended well when serve cut its session, whatever the front then made of it.
const (
	ToolStarted = "start"
	ToolOK      = "ok"
	ToolFailed  = "error:"
	ToolCut     = "cut"
)

// ToolReport is one tool call of a piped session as it starts and as it ends. It carries names and numbers only: never
// arguments, results or any text a caller chose beyond a valid device name.
type ToolReport struct {
	Tool    string `json:"tool"`
	Device  string `json:"device"`
	Outcome string `json:"outcome"`
	MS      int64  `json:"ms"`
}

// PipeReport opens the descriptor serve named for the tool audit, closed to every child this front starts. Without one
// it drops the reports.
func PipeReport(name string) (report func(ToolReport), done func()) {
	fd, err := strconv.Atoi(name)
	if err != nil || fd < 3 {
		return nil, func() {}
	}
	syscall.CloseOnExec(fd)
	out := os.NewFile(uintptr(fd), "pipe-audit")
	return func(event ToolReport) {
		if line, err := json.Marshal(event); err == nil {
			_, _ = out.Write(append(line, '\n')) // a lost line must not stop the call; serve logs what it receives
		}
	}, func() { _ = out.Close() }
}

// Grace bounds, in seconds: how long a session's device outlives its connection.
const (
	GraceDefaultSeconds = 120
	GraceMinSeconds     = 5
	GraceMaxSeconds     = 3600
	// KeepHoldSeconds is a `--keep` session's grace, whatever --grace says: its devices, and the saved data of the devices its
	// runs started, stay its own for 7 days after its connection went; then its keeper ends it as any session's keeper does
	// (downs its devices, clears the data its runs made, ends the record), so no name is held for ever.
	KeepHoldSeconds = 7 * 24 * 3600
	devicePrefix    = "a-"
	maxRecordBytes  = 64 << 10
)

// ID names a session. Its device is a-<ID>, so it is at most 14 characters.
type ID string

// Kind says how a session is connected.
type Kind string

// Session kinds.
const (
	KindMCP Kind = "mcp"
)

var idPattern = regexp.MustCompile(`^[0-9A-Za-z][0-9A-Za-z-]{0,13}$`)

// Error is a refusal the caller can act on; its text is shown as is.
type Error struct{ message string }

func (e *Error) Error() string { return e.message }

func refuse(format string, args ...any) error { return &Error{message: fmt.Sprintf(format, args...)} }

// ErrInvalidEnv is a FROSTLINE_SESSION that is not a session id.
var ErrInvalidEnv = refuse("FROSTLINE_SESSION is a session id: letters, digits and hyphens, at most 14 characters")

// Record is one session's file.
type Record struct {
	// Client is the agent's MCP client and project, from its first run (Connection.BeforeRun): what a person sees the device as.
	Client   *Client  `json:"client,omitempty"`
	GraceS   *int     `json:"grace_s,omitempty"`
	PIDStart *int64   `json:"pid_start,omitempty"`
	GoneAt   *float64 `json:"gone_at,omitempty"`
	LeftAt   *float64 `json:"left_at,omitempty"`
	ID       ID       `json:"id"`
	Device   string   `json:"device,omitempty"`
	// Named is the device the connection named (frostline mcp --device NAME, or FROSTLINE_DEVICE): its calls go there and
	// it is the session's for the Code Mode custody check, but the session's end does not stop it.
	Named string `json:"named,omitempty"`
	Kind  Kind   `json:"kind,omitempty"`
	// PIDNS is the PID namespace PID was read in ("" in a record from before this field): a process of another namespace is
	// not judged gone by one that did not start its keeper (REVIEW-2180 F8).
	PIDNS string `json:"pid_ns,omitempty"`
	// Devices are the devices the session's runs started (Claim): the session owns each, and its end stops each.
	Devices []Started `json:"devices,omitempty"`
	Created float64   `json:"created"`
	PID     int       `json:"pid,omitempty"`
	LeftPID int       `json:"left_pid,omitempty"`
	Anon    bool      `json:"anon,omitempty"`
	Keep    bool      `json:"keep,omitempty"`
	// Unseen says the connection went while no keeper watched it (markUnseen): the session is held as long as a kept one.
	Unseen bool `json:"unseen,omitempty"`
	// Unused says no connection of the session has run a tool yet (Use): nothing of it can be up and no data of it saved, so it
	// has no keeper and its end stops nothing: an idle agent costs no process and no teardown (settleUnused).
	Unused bool `json:"unused,omitempty"`
}

// Started is one device a session's run started (DESIGN-multidev 4a.1). Ends says what ends it: "session", the session's end
// (the keeper's teardown), or "run", the end of the script run Script names (a fork's, which the core stops; the keeper too, at
// the session's end), or "down", no end of the agent's (EndsDown). Run is the device session its launch made ("" while the launch is under way): the claim holds only while
// that run is the device's newest, and only that run is ever stopped by it (REVIEW-2017 K1, K2; REVIEW-2028b G1, G2). Parent
// is the device a fork was copied from.
type Started struct {
	Name   string `json:"name"`
	Ends   string `json:"ends"`
	Run    string `json:"run,omitempty"`
	Parent string `json:"parent,omitempty"`
	Script string `json:"script,omitempty"`
	// Launch is the claim's launch token: the core hands it to the claim's launch, which writes it into the run's record, so a core
	// that starts after the claiming one ended binds the claim to that run by identity, never by time (SettleUnbound, #2089).
	Launch string `json:"launch,omitempty"`
	// Again is the launch token of the session's launch again of the device it holds from Run (claimAgain): the launch writes it
	// into its run's record, as Launch, so a core that starts after the claiming one ended binds the claim to that run (SettleUnbound)
	// when the ended core could not (Launched). Launched clears it.
	Again string `json:"again,omitempty"`
	// Found says the device held saved app data before the claim (a person's, or another session's that was left): the session's
	// end leaves that data where it is and clears only data the claim's own run made (REVIEW-2008c N1).
	Found bool `json:"found,omitempty"`
	// Owned asks ClaimStarted only to check, under the account's claims lock, that the session owns the device already, and to
	// record nothing: the session started without --device, which an agent session reaches only while it names it.
	Owned   bool    `json:"-"`
	Created float64 `json:"created"`
}

// MaxStarted bounds a record's started devices: a claim past it is refused (REVIEW-2017 K3).
const MaxStarted = 64

// launchWindow is how long a claim whose launch has recorded no run yet holds its device: an up that never got as far as a
// run (the core stopped mid-launch) leaves no lasting claim.
const launchWindow = 10 * time.Minute

// What ends a started device: the session's end, the end of the script run that started it (a fork's), or neither.
const (
	EndsSession = "session"
	EndsRun     = "run"
	// EndsDown is a device the agent's own shell started under a name (`frostline --device NAME up`): the session owns it while the agent
	// is there, and neither its end nor a run's stops the device or clears its data. It stays up as a person's does, until a down or
	// its own time limit, and is then no session's.
	EndsDown = "down"
)

// holds says whether a started device's claim still holds: its launch is under way (no run yet, within launchWindow) or the
// device's newest run is still the one it launched, live or ended. A claim with no run yet holds over a live run only while this
// core has its launch under way (launching): a core that ended before its launch settled the claim leaves it unbound, and the
// next run of the name (a person's up) is not the session's (REVIEW-2028b H1). That run's saved app data stays the session's until the
// session ends and clears it (REVIEW-2008b L2: as J3 for ids); a device that runs another run since (a person's) is no longer the
// session's (REVIEW-2017 K1, K2). An ended run's claim holds while the session is connected, and while the keeper ends a
// session whose connection went (GoneAt, until its grace ends and the keeper clears the data: REVIEW-2008d N4). A `--keep`
// session's ended runs' claims hold while its record lasts, connected or not, keeper running or not: no other agent session
// reaches their data while it is away. Its keeper ends it KeepHoldSeconds after its connection went; before that only its
// reconnect or a person frees them: a person's run of the device (K1) or a person's write of its saved data (Release). This
// reverses root's REVIEW-2008c N2 ruling for the 0.1 seal: a kept session that left holds the names it started, at most
// MaxStarted, for at most KeepHoldSeconds. Only the core knows a device's runs (WithCurrent):
// without a Current a started claim holds nothing, and the front leaves started devices to the core, which checks every call
// (REVIEW-2008b L4).
func (s *Store) holds(r *Record, d *Started) bool { return s.holdsIf(r, d, unsettledNow(d.Name)) }

// holdsIf is holds with the mark of d's device (unsettledNow) that its reader took: one that reads records without the claims lock
// takes it before them (owners).
func (s *Store) holdsIf(r *Record, d *Started, marked bool) bool {
	if s.current == nil {
		return false
	}
	run, live := s.current(d.Name)
	// a launch this core made whose claim it could not write (Launched) is newer than the record: a Launched that writes clears
	// it, so it wins over the run the record names
	settled := cmp.Or(s.launching.bound(r.ID, d.Name), d.Run)
	if settled == "" {
		if marked && !s.launching.has(r.ID, d.Name) {
			return true // an ended core's claim this core could not settle yet: its device may be the ended launch's
		}
		return s.now().Sub(time.Unix(int64(d.Created), 0)) < launchWindow && (!live || s.launching.has(r.ID, d.Name))
	}
	if run != settled {
		// the session's launch again under way in this core: the live run is its new one, which Launched has not named yet; no
		// other session reaches it meanwhile. Launched ends the launch, and with it this hold, however it ends;
		// a launch that never answers holds launchWindow at most. It needs no launch-again token: a pass
		// that settled the record since may have cleared it, and the launch is still this core's (F-A).
		return live && s.launchingNow(r.ID, d.Name)
	}
	connected, _ := Connected(r)
	if d.Ends == EndsDown {
		return live && connected // it was no session's before its agent's shell started it, and is none's again after either
	}
	return live || connected || r.Keep || r.GoneAt != nil || r.PID > 0 // a watched record its keeper has not marked yet holds too (REVIEW-2180 F7)
}

// launches is the claims whose launch this core has under way: from the claim (ClaimStarted) to its settling (Launched). It is
// the core's memory, not the record's: a core that ends forgets them, so their claims stop holding over a live run (holds).
type launches struct {
	on map[string]launchMark // by session id NUL device
	mu sync.Mutex
}

// launchMark is one launch of launches: run "" while it is under way, the run it made once bound (bind); at is when it began, by
// the store's clock (Store.now).
type launchMark struct {
	at  time.Time
	run string
}

func (l *launches) set(id ID, device string, on bool, at time.Time) {
	if l == nil {
		return
	}
	l.mu.Lock()
	defer l.mu.Unlock()
	if on {
		l.on[string(id)+"\x00"+device] = launchMark{at: at}
	} else {
		delete(l.on, string(id)+"\x00"+device)
	}
}

// bind keeps the claim of id's launch of device as a claim of run, the run that launch made, which its record could not take
// (Launched): the claim holds as a settled one, in this core's memory.
func (l *launches) bind(id ID, device, run string, at time.Time) {
	if l == nil {
		return
	}
	l.mu.Lock()
	defer l.mu.Unlock()
	l.on[string(id)+"\x00"+device] = launchMark{at: at, run: run}
}

func (l *launches) has(id ID, device string) bool {
	if l == nil {
		return false
	}
	l.mu.Lock()
	defer l.mu.Unlock()
	_, on := l.on[string(id)+"\x00"+device]
	return on
}

// underWay says whether id's launch of device is under way in this core: claimed and neither settled nor bound (Launched), and
// since when.
func (l *launches) underWay(id ID, device string) (since time.Time, on bool) {
	if l == nil {
		return time.Time{}, false
	}
	l.mu.Lock()
	defer l.mu.Unlock()
	mark, on := l.on[string(id)+"\x00"+device]
	return mark.at, on && mark.run == ""
}

// launchingNow says whether id's launch of device is under way in this core and began within launchWindow: a launch whose Launched
// never came (a call that never settled it) stops counting then, as a claim that recorded no run does.
func (s *Store) launchingNow(id ID, device string) bool {
	since, on := s.launching.underWay(id, device)
	return on && s.now().Sub(since) < launchWindow
}

// bound is the run bind kept for id's claim of device, "" for none.
func (l *launches) bound(id ID, device string) string {
	if l == nil {
		return ""
	}
	l.mu.Lock()
	defer l.mu.Unlock()
	return l.on[string(id)+"\x00"+device].run
}

// holdsNot is a claim that no longer holds (holds), for prune. A claim an ended core may have launched again, which this core
// could not settle yet (unsettled), is kept: its launch token is what binds it once a settle pass reads and writes every record.
func (s *Store) holdsNot(r *Record, d *Started) bool { return !s.holds(r, d) && !s.unsettled(r, d) }

// unsettled says whether d is a claim an ended core's launch may have left unsettled, which this core could not settle yet
// (endedUnsettled): one no launch settled (Run ""), or one whose session launched its device again (Again), and which this core
// neither has under way nor bound (launches). Who owns its
// device is then not known: owners answer unreadableID, so no session, the claim's included, reaches it.
func (s *Store) unsettled(r *Record, d *Started) bool {
	return s.unsettledIf(r, d, unsettledNow(d.Name))
}

// unsettledIf is unsettled with the mark that its reader took (holdsIf).
func (s *Store) unsettledIf(r *Record, d *Started, marked bool) bool {
	if s.current == nil || !marked || s.launching.has(r.ID, d.Name) {
		return false
	}
	return d.Run == "" || d.Again != ""
}

// DeviceName is the session's device: its record's, or a-<id>.
func (r *Record) DeviceName() string {
	if r.Device != "" {
		return r.Device
	}
	return DeviceOf(r.ID)
}

// Grace is the record's grace in seconds: KeepHoldSeconds for a `--keep` session, and for one whose connection went unwatched.
func (r *Record) Grace() float64 {
	if r.Keep || r.Unseen {
		return KeepHoldSeconds
	}
	if r.GraceS != nil && *r.GraceS > 0 {
		return float64(*r.GraceS)
	}
	return GraceDefaultSeconds
}

// Valid reports whether value is a session id.
func Valid(value string) bool { return idPattern.MatchString(value) }

// DeviceOf is a session's own device name.
func DeviceOf(id ID) string { return devicePrefix + string(id) }

// NamedOwner is the session an a-ID device is named for: the device is that session's whatever its record says.
func NamedOwner(device string) (ID, bool) {
	id, named := strings.CutPrefix(device, devicePrefix)
	return ID(id), named && Valid(id)
}

// IsSessionDevice says whether a device name is an agent session's own device (a-ID).
func IsSessionDevice(device string) bool { return strings.HasPrefix(device, devicePrefix) }

// deviceNote is the sentence a session's MCP server adds to its instructions: the one place a front on another machine learns
// which device the box gave the session.
var deviceNote = regexp.MustCompile(`Agent session ([0-9A-Za-z][0-9A-Za-z-]{0,13}) uses device ([0-9A-Za-z][0-9A-Za-z-]{0,39})\. Reconnect with`)

// DeviceNote says which device a session uses and how to reconnect to it.
func DeviceNote(id ID, device string) string {
	return fmt.Sprintf("Agent session %s uses device %s. Reconnect with frostline mcp --session %s.", id, device, id)
}

// ParseDeviceNote reads a session and its device from instructions DeviceNote is part of.
func ParseDeviceNote(instructions string) (id ID, device string, found bool) {
	m := deviceNote.FindStringSubmatch(instructions)
	if m == nil {
		return "", "", false
	}
	return ID(m[1]), m[2], true
}

// ScopeEnv names a scope of sessions of their own (a serve token's): its records are a folder under the account's, which the core
// reads too. A session id in one scope is another session than the same id in another.
const ScopeEnv = "FROSTLINE_SESSION_SCOPE"

var scopePattern = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$`)

// Store is the caller's session folder.
type Store struct {
	now     func() time.Time
	current Current // which run each device runs now (WithCurrent); nil counts every claim as held
	// launching is the launches of this core (WithCurrent): the views of one store share it with their folders' stores, and every
	// AccountBook of one account shares the process's (launchesOf)
	launching *launches
	readDir   func(string) ([]os.DirEntry, error) // reads a folder for records and folders; nil is os.ReadDir (a test counts reads)
	openFile  func(string) (recordFile, error)    // opens a record (open); nil is os.OpenFile (a test fails it)
	root      string                              // this caller's records: base, or a scope's folder under it
	base      string                              // every record of the account is here or in a scope folder under it (Owners)
	uid       int
}

// Current says which run a device runs now (its device record's session id) and whether that run is live: the core's reading
// of its own device records (hostfacts.DeviceScope.Current).
type Current func(device string) (run string, live bool)

// WithCurrent is the store that asks current whether a started device's claim still holds (Started.Run): the core's view. It
// counts the launches of s (launches): every view of one store, and every view of an AccountBook of the account, shares them, so
// a fork's or a relaunch's own view sees the claims the server's view has under way or bound. A store of no
// launches (Open's) gets its own: another core, such as one started since, does not count them as under way.
func (s *Store) WithCurrent(current Current) *Store {
	if s == nil {
		s = &Store{now: time.Now} // no store (AccountBook's nil): its view is none either (unopened), whose owners are unreadable
	}
	copied := *s
	copied.current = current
	if copied.launching == nil {
		copied.launching = newLaunches()
	}
	return &copied
}

func newLaunches() *launches { return &launches{on: map[string]launchMark{}} }

// processLaunches are the launches of this process's core, by the account's record folder (Store.base): the core is one process,
// so what it has under way or bound is the process's memory, whichever AccountBook's view made the claim.
var processLaunches = struct { //nolint:gochecknoglobals // the core's memory, as endedUnsettled
	of map[string]*launches
	mu sync.Mutex
}{of: map[string]*launches{}}

// launchesOf is the process's launches of the account whose records are in base.
func launchesOf(base string) *launches {
	processLaunches.mu.Lock()
	defer processLaunches.mu.Unlock()
	l := processLaunches.of[base]
	if l == nil {
		l = newLaunches()
		processLaunches.of[base] = l
	}
	return l
}

// State is the account's Frostline state folder: FROSTLINE_STATE, else ~/.local/state/frostline (the folder the installer
// and the core's unit name). XDG_STATE_HOME is not asked: the core reads the records a harness writes whatever the harness
// sets (REVIEW-2006 G7).
func State(getenv func(string) string) (string, error) {
	if state := getenv("FROSTLINE_STATE"); state != "" {
		return filepath.Clean(state), nil
	}
	home := getenv("HOME")
	if home == "" {
		var err error
		if home, err = os.UserHomeDir(); err != nil {
			return "", fmt.Errorf("find the home folder: %w", err)
		}
	}
	return filepath.Join(home, ".local", "state", "frostline"), nil
}

// Open returns the account's store: the sessions folder of the account's Frostline state (State), or the scope's folder
// under it.
func Open(getenv func(string) string) (*Store, error) {
	state, err := State(getenv)
	if err != nil {
		return nil, err
	}
	base := filepath.Join(state, "sessions")
	root := base
	if scope := getenv(ScopeEnv); scope != "" {
		if !scopePattern.MatchString(scope) {
			return nil, refuse("%s is a scope name: letters, digits, '.', '_' and '-'", ScopeEnv)
		}
		root = filepath.Join(base, "scopes", scope)
	}
	return &Store{root: root, base: base, uid: os.Getuid(), now: time.Now}, nil
}

// Root is the store's folder.
func (s *Store) Root() string { return s.root }

func (s *Store) path(id ID) string { return filepath.Join(s.root, string(id)+".json") }

func (s *Store) ensureRoot() error {
	if err := os.MkdirAll(s.root, 0o700); err != nil {
		return fmt.Errorf("create %s: %w", s.root, err)
	}
	info, err := os.Lstat(s.root)
	if err != nil {
		return fmt.Errorf("check %s: %w", s.root, err)
	}
	stat, ok := info.Sys().(*syscall.Stat_t)
	if info.Mode()&fs.ModeSymlink != 0 || !info.IsDir() || !ok || int(stat.Uid) != s.uid {
		return refuse("%s is not a folder of yours", s.root)
	}
	err = os.Chmod(s.root, 0o700) // #nosec G302 -- a private folder needs its search bit
	if err != nil {
		return fmt.Errorf("protect %s: %w", s.root, err)
	}
	return nil
}

// Has says whether session id has a record file in this store's folder, readable or not.
func (s *Store) Has(id ID) bool {
	_, err := os.Lstat(s.path(id))
	return err == nil
}

// Read returns a session's record, or nil when it is unreadable, someone else's, or not a record.
func (s *Store) Read(id ID) *Record { return s.readIn(s.root, id) }

// readIn reads the record of id in folder dir: nil when there is none, it is not one, or it cannot be read.
func (s *Store) readIn(dir string, id ID) *Record {
	record, _ := s.readRecord(dir, id)
	return record
}

// readRecord reads the record of id in folder dir. A file that is not there, or is not a record (a link, not a regular file, not
// the account's, too big, not its id's JSON), is nil and no error; one that cannot be opened or read otherwise is the error
// (records: who owns a device is then not known).
func (s *Store) readRecord(dir string, id ID) (*Record, error) {
	if !Valid(string(id)) {
		return nil, nil //nolint:nilnil // not a session id: no record
	}
	file, err := s.open(filepath.Join(dir, string(id)+".json"))
	if errors.Is(err, fs.ErrNotExist) || errors.Is(err, syscall.ELOOP) {
		return nil, nil //nolint:nilnil // gone since its listing, or a link (O_NOFOLLOW): no record
	}
	if err != nil {
		return nil, fmt.Errorf("open agent session record %s: %w", id, err)
	}
	defer func() { _ = file.Close() }()
	info, err := file.Stat()
	if err != nil {
		return nil, fmt.Errorf("read agent session record %s: %w", id, err)
	}
	stat, ok := info.Sys().(*syscall.Stat_t)
	if !ok || !info.Mode().IsRegular() || int(stat.Uid) != s.uid {
		return nil, nil //nolint:nilnil // not the account's record
	}
	data, err := io.ReadAll(io.LimitReader(file, maxRecordBytes+1))
	if err != nil {
		return nil, fmt.Errorf("read agent session record %s: %w", id, err)
	}
	var record Record
	if len(data) > maxRecordBytes || json.Unmarshal(data, &record) != nil || record.ID != id {
		return nil, nil //nolint:nilnil // not a record
	}
	return &record, nil
}

// recordFile is an open record: an *os.File, or a test's whose read fails (openFile).
type recordFile interface {
	Stat() (fs.FileInfo, error)
	Read(p []byte) (int, error)
	Close() error
}

// open opens a record file for reading, never through a link (s.openFile; a test's store fails it).
func (s *Store) open(path string) (recordFile, error) {
	if s.openFile != nil {
		return s.openFile(path)
	}
	file, err := os.OpenFile(path, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0) //nolint:gosec // path is a valid id's record in the account's own session folder
	if err != nil {
		return nil, err //nolint:wrapcheck // readRecord says which record
	}
	return file, nil
}

// AccountBook is the store of the account this process runs as, for a reader that asks only who owns a device (the core's Code
// Mode custody check). With no home folder it is nil: its Owners knows the a-ID names alone and answers unreadableID for every other
// device, its claims and marks are ErrUnreadable, so the custody check fails closed.
func AccountBook() *Store {
	store, err := Open(os.Getenv)
	if err != nil {
		return nil
	}
	store.launching = launchesOf(store.base) // the server's view and a fork's or a relaunch's share this core's launches
	return store
}

// folders are the account's record folders: the base and every scope's.
func (s *Store) folders() []string {
	folders, err := s.foldersRead()
	if err != nil {
		return []string{s.base} // the scopes folder cannot be listed: the base alone
	}
	return folders
}

// unopened says whether s is no opened store: nil (Open failed: AccountBook) or a view of one (WithCurrent), which has no record
// folder. Who owns a device is then not known (unreadableID).
func (s *Store) unopened() bool { return s == nil || s.base == "" }

// foldersRead are folders, or the error of a scopes folder that is there but cannot be listed: records then fails (who owns a device is not known while a scope's records cannot be read).
func (s *Store) foldersRead() ([]string, error) {
	folders := []string{s.base}
	scopes, err := s.list(filepath.Join(s.base, "scopes"))
	if errors.Is(err, fs.ErrNotExist) {
		return folders, nil // no scope yet
	}
	if err != nil {
		return nil, fmt.Errorf("list the agent session scopes: %w", err)
	}
	for _, scope := range scopes {
		if scope.IsDir() && scopePattern.MatchString(scope.Name()) {
			folders = append(folders, filepath.Join(s.base, "scopes", scope.Name()))
		}
	}
	return folders, nil
}

// home is the account's record folders and the index of the first that has a record of id (-1 for none), or the error of a
// folder or a record of id that cannot be read: who id is, and so what it claims, is then not known.
func (s *Store) home(id ID) (folders []string, home int, err error) {
	folders, err = s.foldersRead()
	if err != nil {
		return nil, -1, err
	}
	for i, dir := range folders {
		record, err := s.readRecord(dir, id)
		if err != nil {
			return nil, -1, err
		}
		if record != nil {
			return folders, i, nil
		}
	}
	return folders, -1, nil
}

// walk visits every readable record of the account, folder by folder (foldersRead, list, readRecord), and says the first folder or
// record it could not read, wrapped in ErrUnreadable: the walk goes on past it, so what can be read is still visited.
func (s *Store) walk(visit func(dir string, record *Record)) error {
	folders, err := s.foldersRead()
	if err != nil {
		err = fmt.Errorf("%w (%w)", ErrUnreadable, err)
		folders = []string{s.base}
	}
	for _, dir := range folders {
		entries, listErr := s.list(dir)
		if errors.Is(listErr, fs.ErrNotExist) {
			continue
		}
		if listErr != nil {
			if err == nil {
				err = fmt.Errorf("%w (list %s: %w)", ErrUnreadable, dir, listErr)
			}
			continue
		}
		for _, entry := range entries {
			id, isRecord := strings.CutSuffix(entry.Name(), ".json")
			if !isRecord || !Valid(id) {
				continue
			}
			record, readErr := s.readRecord(dir, ID(id))
			if readErr != nil {
				if err == nil {
					err = fmt.Errorf("%w (%w)", ErrUnreadable, readErr)
				}
				continue
			}
			if record != nil {
				visit(dir, record)
			}
		}
	}
	return err
}

// endedUnsettled says this core could not read every record when it settled the claims an ended core's launches left
// (SettleUnbound of every device): until a pass that reads them all, a claim no launch settled and this core did not make holds
// whatever its device runs (holds), so a device the ended core launched for an agent is never read as no session's.
// It is the core's memory, as launches is, and the core is one process.
var endedUnsettled atomic.Bool //nolint:gochecknoglobals // the core's memory of its own start, read by every view of its store

// devicesUnsettled are the devices whose own settle pass (SettleUnbound of one device: the start's watcher of a record the ended
// core's launch writes late) could not read or write their claims: each stays unsettled, as endedUnsettled keeps every device, until
// a pass of it does.
var devicesUnsettled = struct { //nolint:gochecknoglobals // the core's memory, as endedUnsettled
	on map[string]bool
	mu sync.Mutex
}{on: map[string]bool{}}

// settledOn records whether the last settle pass of device read and wrote its claims.
func settledOn(device string, settled bool) {
	devicesUnsettled.mu.Lock()
	defer devicesUnsettled.mu.Unlock()
	if settled {
		delete(devicesUnsettled.on, device)
	} else {
		devicesUnsettled.on[device] = true
	}
}

// unsettledNow says whether an ended core's claims of device may be unsettled: a pass over every device, or one of device, could
// not read or write them (endedUnsettled, devicesUnsettled).
func unsettledNow(device string) bool {
	if endedUnsettled.Load() {
		return true
	}
	devicesUnsettled.mu.Lock()
	defer devicesUnsettled.mu.Unlock()
	return devicesUnsettled.on[device]
}

// marks are the devices for which unsettledNow answers yes at one moment, for a reader that asks of many devices (Book).
type marks struct {
	devices map[string]bool
	every   bool
}

func marksNow() marks {
	every := endedUnsettled.Load() // first: a pass over every device marks what still waits before it takes this one away
	devicesUnsettled.mu.Lock()
	defer devicesUnsettled.mu.Unlock()
	return marks{devices: maps.Clone(devicesUnsettled.on), every: every}
}

func (m marks) has(device string) bool { return m.every || m.devices[device] }

// ended says whether a pass has taken one of these marks away since.
func (m marks) ended() bool {
	now := marksNow()
	if m.every && !now.every {
		return true
	}
	for device := range m.devices {
		if !now.has(device) {
			return true
		}
	}
	return false
}

// takenElsewhere says whether another scope (or the base, for a scope's store) has a record of id. A session id is the account's
// once: its a-ID device and the custody check name the id alone, so the same id in two scopes would be one owner of one device.
func (s *Store) takenElsewhere(id ID) bool {
	for _, dir := range s.folders() {
		if dir != s.root && s.readIn(dir, id) != nil {
			return true
		}
	}
	return false
}

// claimID binds id to this store's scope for good (REVIEW-2008 J3): what a session leaves when it ends (snapshots, its a-ID
// device's data, artifacts) is keyed by the bare id, so an id one scope used is never another scope's, even after its record is
// gone. Anonymous ids are bound too (REVIEW-2008b L5): another scope that learns one must not start it once its session ends. The
// binding is a file ids/ID in the base holding the scope's name, written under the base's lock of id, which every start of id
// takes, and only by a start that goes ahead. It appears whole or not at all (a temporary file linked into place). EXISTING says
// this scope already has a record of id: one from before the binding is backfilled, never refused.
func (s *Store) claimID(id ID, existing bool) (bool, error) {
	scope := s.scope()
	dir := filepath.Join(s.base, "ids")
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return false, fmt.Errorf("make the session id folder: %w", err)
	}
	if bound, found, err := s.binding(id); err != nil || found {
		return existing || bound == scope, err
	}
	temp, err := os.CreateTemp(dir, ".bind-*")
	if err != nil {
		return false, fmt.Errorf("record session id %s: %w", id, err)
	}
	defer func() { _ = os.Remove(temp.Name()) }()
	_, writeErr := temp.WriteString(scope)
	if closeErr := temp.Close(); writeErr != nil || closeErr != nil {
		return false, fmt.Errorf("record session id %s: %w", id, errors.Join(writeErr, closeErr))
	}
	if err := os.Link(temp.Name(), filepath.Join(dir, string(id))); err != nil {
		return false, fmt.Errorf("record session id %s: %w", id, err)
	}
	return true, nil
}

// binding is the scope id is bound to ("" for the base), and whether it is bound.
func (s *Store) binding(id ID) (string, bool, error) {
	data, err := os.ReadFile(filepath.Join(s.base, "ids", string(id))) // #nosec G304 -- a valid id inside the account's own folder
	if errors.Is(err, os.ErrNotExist) {
		return "", false, nil
	}
	if err != nil {
		return "", false, fmt.Errorf("read session id %s: %w", id, err)
	}
	return string(data), true, nil
}

// Unbind frees an anonymous id whose session ended and whose device's saved data is cleared: nothing keyed by it is left to
// inherit, so its binding need not stay (one file per connection otherwise). A named id stays bound for good.
func (s *Store) Unbind(id ID) {
	if bound, found, err := s.binding(id); err == nil && found && bound == s.scope() {
		_ = os.Remove(filepath.Join(s.base, "ids", string(id)))
	}
}

// scope is the store's scope name, "" for the base.
func (s *Store) scope() string {
	if s.root == s.base {
		return ""
	}
	return filepath.Base(s.root)
}

// namedRefusal says why session id may not name device (mcp --device NAME), or nil. Naming a device is shared within a scope and
// exclusive across scopes (root's ruling on REVIEW-2008b L1): the sessions of one scope are one person's or one token's (several
// agent threads on one device is the founder's own setup), so each of them that names the device shares it; a session of another
// scope (the base, a serve token, another token) is refused while any session of this one names it, which keeps J2's protection.
// A device a session owns otherwise (its a-ID, its own device) is that session's alone. The caller holds the account's claims lock.
func (s *Store) namedRefusal(id ID, device string) error {
	for _, owner := range s.owners(device) {
		if owner.id == unreadableID {
			return ErrUnreadable
		}
		if owner.id != id && (!owner.named || owner.dir != s.root) {
			return refuse("device %s is another agent session's: name another device, or none", device)
		}
	}
	return nil
}

// claims holds the account's one lock of device ownership (claimsLock): claims are rare and quick, and one file serves every
// device name (REVIEW-2017 K4). It is taken before any session's lock, everywhere (REVIEW-2008b L3: one order).
func (s *Store) claims() (func(), error) { return s.in(s.base).Lock(claimsLock) }

// claimsLock is the account's one lock of device ownership: no session id can take its name (Valid starts with a letter or digit),
// and one file serves every device name.
const claimsLock ID = "_claims"

var namedDevice = regexp.MustCompile(`^[0-9A-Za-z][0-9A-Za-z-]{0,39}$`)

// Owners are the agent sessions that own device: the session an a-ID device is named for, and each session whose record names
// the device (the one its end stops, or the one its connection named). A device no session owns has none. unreadableID records own nothing.
func (s *Store) Owners(device string) []ID {
	var ids []ID
	for _, owner := range s.owners(device) {
		if !slices.Contains(ids, owner.id) {
			ids = append(ids, owner.id)
		}
	}
	return ids
}

// owner is one session that owns a device: its id, the folder of its record ("" for an a-ID's session) and whether it owns the
// device only by naming it.
type owner struct {
	id    ID
	dir   string
	named bool
}

func (s *Store) owners(device string) []owner {
	if device == "" {
		return nil // a row of no device is no session's
	}
	if named, ok := NamedOwner(device); ok {
		return []owner{{id: named}} // an a-ID is its session's alone: a record that names it co-owns nothing (REVIEW-2006b H4)
	}
	if s == nil || s.unopened() { // s == nil spelled out for nilaway
		return unreadable // no store: who owns the device is not known
	}
	// The mark is asked before the records are read: a settle pass writes its claims and takes its mark away after that. A pass that
	// ended during the read has written, so the records are read once more.
	marked := unsettledNow(device)
	records, err := s.records()
	if err == nil && marked && !unsettledNow(device) {
		marked = false
		records, err = s.records()
	}
	if err != nil {
		return unreadable
	}
	return s.ownersIn(records, device, marked || unsettledNow(device))
}

// unreadable is the owners of a device whose owners could not be read (unreadableID).
var unreadable = []owner{{id: unreadableID}} //nolint:gochecknoglobals // a fixed answer, never changed

// filed is a readable record of the account and the folder it is in.
type filed struct {
	record *Record
	dir    string
}

// records are the account's readable records, folder by folder (foldersRead) and in name order within one: one read of each
// folder. A folder that is not there holds none; a folder that cannot be listed, or a listed record that cannot be opened or
// read, is an error: who owns a device is then not known (unreadableID). A record that is not one (not the account's, not a regular
// file, not its id's JSON) owns nothing.
func (s *Store) records() ([]filed, error) {
	folders, err := s.foldersRead()
	if err != nil {
		return nil, err
	}
	var all []filed
	for _, dir := range folders {
		entries, err := s.list(dir)
		if errors.Is(err, fs.ErrNotExist) {
			continue // no folder yet (an account with no session) or a scope gone since its listing
		}
		if err != nil {
			return nil, fmt.Errorf("list the agent session records in %s: %w", dir, err)
		}
		for _, entry := range entries {
			id, isRecord := strings.CutSuffix(entry.Name(), ".json")
			if !isRecord || !Valid(id) {
				continue
			}
			record, err := s.readRecord(dir, ID(id))
			if err != nil {
				return nil, err
			}
			if record != nil {
				all = append(all, filed{record: record, dir: dir})
			}
		}
	}
	return all, nil
}

// ownersIn is owners of a device no a-ID names, read from records; marked is the device's mark as owners takes it.
func (s *Store) ownersIn(records []filed, device string, marked bool) []owner {
	var found, starters []owner
	for _, f := range records {
		record := f.record
		switch {
		case slices.ContainsFunc(record.Devices, func(d Started) bool { return d.Name == device && s.unsettledIf(record, &d, marked) }):
			return unreadable // an ended core's claim this core could not settle yet: the device may be that launch's
		case slices.ContainsFunc(record.Devices, func(d Started) bool { return d.Name == device && s.holdsIf(record, &d, marked) }):
			starters = append(starters, owner{id: record.ID, dir: f.dir})
		case record.DeviceName() == device:
			found = append(found, owner{id: record.ID, dir: f.dir})
		case record.Named == device:
			found = append(found, owner{id: record.ID, dir: f.dir, named: true})
		}
	}
	if len(starters) > 0 {
		return starters // a device a session's run started is that session's alone while its claim holds: naming it shares nothing (REVIEW-2008b L4)
	}
	return found
}

// list reads folder dir (os.ReadDir; a test's store counts the reads).
func (s *Store) list(dir string) ([]os.DirEntry, error) {
	if s.readDir != nil {
		return s.readDir(dir)
	}
	return os.ReadDir(dir) //nolint:wrapcheck // the caller skips a folder it cannot read
}

// Holding says how session id holds device: role "session" for its own device (a-ID, its record's, or the one its connection
// named) and "started" for one its runs started, with what ends it ("session"; "" for a named device, which its end leaves
// up). An empty role is a device the session does not hold.
func (s *Store) Holding(id ID, device string) (role, ends string) {
	if device == "" {
		return "", ""
	}
	if named, ok := NamedOwner(device); ok {
		if named == id {
			return "session", EndsSession
		}
		return "", ""
	}
	if s == nil || s.unopened() { // s == nil spelled out for nilaway
		return "", "" // no store: no record says the session holds it
	}
	marked := unsettledNow(device) // before the record is read (owners)
	for _, dir := range s.folders() {
		if record := s.readIn(dir, id); record != nil {
			return s.holdingOf(record, device, marked || unsettledNow(device))
		}
	}
	return "", ""
}

// holdingOf is Holding of a device no a-ID names, by the session's record; marked is the device's mark as owners takes it.
func (s *Store) holdingOf(record *Record, device string, marked bool) (role, ends string) {
	switch {
	case record.DeviceName() == device:
		return "session", EndsSession
	case record.Named == device:
		return "session", ""
	}
	for i := range record.Devices {
		if started := &record.Devices[i]; started.Name == device && s.holdsIf(record, started, marked) {
			return "started", started.Ends
		}
	}
	return "", ""
}

// unreadableID is the one owner of a device whose owners could not be read: a record folder that could not be listed or a record
// that could not be opened (too many open files, permissions, an I/O error), or a store that could not be opened at all (a nil
// Store). No session is it (Valid starts with a letter or digit), so every reader of owners refuses such a device: custody, claims,
// forks and restarts fail closed, never reading the device as ownerless.
const unreadableID ID = "!unreadable"

// IsUnreadable says whether id is the owner of a device whose owners could not be read (unreadableID): no session's id. The
// sentinel itself is not exported, so it is no member of ID's values for a caller (an exhaustive map of ids need not name it).
func IsUnreadable(id ID) bool { return id == unreadableID }

// ErrUnreadable is a claim or mark refused because the account's agent session records could not be read (unreadableID).
var ErrUnreadable = refuse("the agent session records could not be read, so no agent session's ownership of a device is known: " +
	"try again; if it repeats, the account cannot read its Frostline state's sessions folder (its open file limit, or the folder's permissions)")

// ErrOwned is a claim on a device another agent session owns.
var ErrOwned = refuse("the device belongs to another agent session: an agent starts only devices no other session owns")

// ErrNotNamed is an owned-only claim (Started.Owned) of a device the session does not own: the session started without --device,
// which an agent session reaches only while it names it.
var ErrNotNamed = refuse("this agent session does not name the device: it reaches it only while it names it")

// ErrLaunching is a claim of a device whose launch by the same session is under way in this core.
var ErrLaunching = refuse("this agent session's launch of the device is under way: wait for its answer, then try again")

// ErrTooMany is a claim past MaxStarted.
var ErrTooMany = refuse("this agent session holds %d started devices: down some before it starts another", MaxStarted)

// Claim records device in session id's record as one its run started, before the launch: from then on the session owns it and
// its end stops it. It runs under the account's claims lock, so two sessions never both claim one device. A device the session
// owns already is left as it is; one another session owns is ErrOwned; a session with no record claims nothing. Claims that no
// longer hold (holds) are dropped first: the session's own, and every session's of this device. FOUND says the device held saved
// app data before this launch: the session's end then leaves it (Started.Found).
func (s *Store) Claim(id ID, device string, found bool) error {
	return s.ClaimStarted(id, &Started{Name: device, Ends: EndsSession, Found: found})
}

// ClaimStarted is Claim with what ends the device and where it came from. A device the session owns already is left as it is,
// except that a fork's claim (one naming its parent) gives a started device the session holds started's Ends, Parent and
// Script; its Run stays until the fork's launch settles it. On return started.Launch is the launch token the launch must write
// into its run's record: a new claim's own, or that of the session's claim of the device no launch has settled yet (a fork's
// claim, before the fork's own up, which joins it by passing that token in started.Launch: Caller.JoinClaim); a new one for a
// launch again of a device the session holds from an earlier run (Again); "" when the device is the session's by name.
func (s *Store) ClaimStarted(id ID, started *Started) error {
	joins := started.Launch // the token of the fork's claim a fork's own up joins, "" for none
	started.Launch = ""
	if s == nil || s.unopened() { // s == nil spelled out for nilaway
		return ErrUnreadable
	}
	device := started.Name
	if started.Owned {
		unlock, err := s.claims()
		if err != nil {
			return err
		}
		defer unlock()
		owners := s.Owners(device)
		if slices.Contains(owners, unreadableID) {
			return ErrUnreadable
		}
		if !slices.Contains(owners, id) {
			return ErrNotNamed
		}
		return nil
	}
	if _, named := NamedOwner(device); named || device == "" {
		if owners := s.Owners(device); len(owners) > 0 && !slices.Contains(owners, id) {
			return ErrOwned
		}
		return nil // an a-ID is its session's by name
	}
	folders, home, err := s.home(id)
	if err != nil {
		return ErrUnreadable // the caller's own record cannot be read: a claim answered as made would write nothing
	}
	if home < 0 {
		return nil
	}
	unlock, err := s.claims()
	if err != nil {
		return err
	}
	defer unlock()
	_ = s.prune(device, s.holdsNot) // a claim that cannot be dropped now is dropped by a later Claim
	owners := s.Owners(device)
	if slices.Contains(owners, unreadableID) {
		return ErrUnreadable
	}
	if slices.Contains(owners, id) {
		return s.claimAgain(folders[home], id, joins, started)
	} else if len(owners) > 0 {
		return ErrOwned
	}
	launch, err := newLaunch()
	if err != nil {
		return err
	}
	full := false
	updated, err := s.in(folders[home]).Update(id, func(r *Record) {
		r.Devices = slices.DeleteFunc(r.Devices, func(d Started) bool { return s.holdsNot(r, &d) })
		if full = len(r.Devices) >= MaxStarted; !full {
			claimed := *started
			claimed.Run, claimed.Launch, claimed.Created = "", launch, roundSeconds(s.now())
			r.Devices = append(r.Devices, claimed)
		}
	})
	if err == nil && updated == nil {
		return ErrUnreadable // home read the record and Update did not: never a claim answered as made that wrote nothing (M-a)
	}
	if err == nil && full {
		return ErrTooMany
	}
	if err == nil {
		started.Launch = launch
	}
	if err == nil {
		s.launching.set(id, device, true, s.now())
	}
	return err
}

// Launched settles session id's claim of device once its launch has an answer: run is the device session the launch made, and
// "" is a launch that failed, whose claim is dropped (REVIEW-2017 K2). A claim the session held from an earlier run of the device
// (its data, REVIEW-2008b L2) takes the new run, or keeps the earlier one when this launch made none. The launch is no longer
// under way either way (launching).
//
// A claim it cannot write (the record cannot be read, locked or written) does not stop holding: a launch that made
// run is bound to it in this core's memory (launches.bind), so the claim holds as a settled claim of run would (holds) until a
// later Launched writes it or a core that starts binds it by its launch token (SettleUnbound); one that made none lapses as before.
func (s *Store) Launched(id ID, device, run string) (err error) {
	if s == nil || s.unopened() { // s == nil spelled out for nilaway
		return ErrUnreadable // no claim was made (ClaimStarted)
	}
	defer func() {
		if err != nil && run != "" {
			s.launching.bind(id, device, run, s.now())
			return
		}
		s.launching.set(id, device, false, time.Time{})
	}()
	folders, home, err := s.home(id)
	if err != nil {
		return ErrUnreadable
	}
	if home < 0 {
		return nil // no record: the session ended, and its claims with it
	}
	unlock, err := s.claims()
	if err != nil {
		return err
	}
	defer unlock()
	updated, err := s.in(folders[home]).Update(id, func(r *Record) {
		for i := range r.Devices {
			d := &r.Devices[i]
			if d.Name != device {
				continue
			}
			if run != "" {
				d.Run, d.Launch = run, cmp.Or(d.Again, d.Launch) // the launch again's token is the run's now
			}
			d.Again = "" // settled: a launch again that made no run keeps the earlier run (REVIEW-2008b L2)
		}
		r.Devices = slices.DeleteFunc(r.Devices, func(d Started) bool { return d.Name == device && d.Run == "" })
	})
	if err == nil && updated == nil {
		return ErrUnreadable // home read the record and Update did not: the claim is not written, so it is bound (M-a)
	}
	return err
}

// claimAgain is ClaimStarted of a device session id already owns, whose record is in dir. A claim no launch settled yet (Run "")
// is shared: a fork's claim and its own up's are one launch, with one token (Caller.JoinClaim). A claim the session holds from
// an earlier run of the device takes a new launch token (Again), written before the launch, so a core that starts since binds the
// new launch's run by it (SettleUnbound), and the launch is under way in this core (launches) until Launched.
// Another launch of the device by the session while one is under way here is refused (ErrLaunching): both would settle one
// claim (N-b). A session that owns the device by its record alone (its own device, or the one it names) has nothing to claim.
func (s *Store) claimAgain(dir string, id ID, joins string, started *Started) error {
	device := started.Name
	r, err := s.readRecord(dir, id)
	if err != nil || r == nil {
		return ErrUnreadable // home read the record: a claim answered as made would write nothing (M-a)
	}
	i := slices.IndexFunc(r.Devices, func(d Started) bool { return d.Name == device && d.Run == "" })
	if i < 0 {
		i = slices.IndexFunc(r.Devices, func(d Started) bool { return d.Name == device && s.holds(r, &d) })
	}
	if i < 0 {
		return nil
	}
	held := r.Devices[i]
	launch := held.Launch // the launch of a claim no launch settled
	if held.Run != "" {
		launch = held.Again // the launch again of a device held from an earlier run, "" for none
	}
	if s.launchingNow(id, device) && joins != launch {
		return ErrLaunching
	}
	again := held.Run != "" && joins == "" // a new launch, not one joining its fork's claim
	if again {
		if launch, err = newLaunch(); err != nil {
			return err
		}
	}
	if !again && started.Parent == "" {
		started.Launch = launch
		return nil
	}
	bound := s.launching.bound(id, device)
	updated, err := s.in(dir).Update(id, func(r *Record) {
		for i := range r.Devices {
			d := &r.Devices[i]
			if d.Name != device || d.Launch != held.Launch || d.Run != held.Run {
				continue
			}
			if again {
				d.Run, d.Again = cmp.Or(bound, d.Run), launch // a bound run is newer than the record (M-b): it is written now
			}
			if started.Parent != "" {
				d.Ends, d.Parent, d.Script = started.Ends, started.Parent, started.Script
			}
		}
	})
	if err != nil || updated == nil {
		return ErrUnreadable // the new token is not written: the launch must not go ahead under it (M-a)
	}
	started.Launch = launch
	if again {
		s.launching.set(id, device, true, s.now())
	}
	return nil
}

// Newest reads a device's newest run as its record names it; ok false while the device has no record.
type Newest func(device string) (run NewestRun, ok bool)

// NewestRun is a device's newest run: its id, the launch token its launch wrote into its record ("" for a launch no agent's claim
// made), and whether it is the record the device had as this core started (Before): an ended core's launch may still replace that
// one with its own.
type NewestRun struct {
	ID     string
	Launch string
	Before bool
}

// SettleUnbound settles the claims no launch has settled (Run ""), of DEVICE or of every device for "": only a core that ended
// mid-launch leaves one (REVIEW-2028b N1). A core runs it as it starts, before it serves. A claim is bound to the device's newest
// run when that run's record carries the claim's launch token: the ended core's own launch, which stays its session's (#2089). It
// is dropped when the newest run is another launch's (a person's up, another session's), and when it has no token (a claim made
// before claims carried one). One whose device has no record yet, or only the one it had as this core started, is left and named
// in WAITING, unless FINAL: the ended core's launch can still write its record, and the caller settles it again then. It says how
// many it bound and dropped, and the first record it could not change (the others are still settled). A claim the session held
// from an earlier run and launched again (Again) is bound the same way to the newest run its token made, which the ended core's
// Launched could not write; one whose token made no run keeps its earlier run. Until a pass over every device reads
// and writes every record, such claims make their devices unreadable (unsettled), never free.
func (s *Store) SettleUnbound(device string, final bool, newest Newest) (bound, dropped int, waiting []string, err error) {
	if s == nil || s.unopened() { // s == nil spelled out for nilaway
		if device == "" {
			endedUnsettled.Store(true)
		} else {
			settledOn(device, false)
		}
		return 0, 0, nil, ErrUnreadable
	}
	unlock, err := s.claims()
	if err != nil {
		return 0, 0, nil, err
	}
	defer unlock()
	// this core's own launches (launching) are never an ended core's to wait on, bind or drop: their Launched settles them
	mine := func(id ID, d Started) bool { return s.launching.has(id, d.Name) }
	unsettled := func(id ID, d Started) bool { return d.Run == "" && (device == "" || d.Name == device) && !mine(id, d) }
	// a claim a session's new launch of a device it held took a token for (claimAgain), whose run the record does not name yet: the
	// ended core's launch made the device's newest run, and could not write it (Launched's binding, which a core forgets)
	again := func(id ID, d Started) bool {
		return d.Run != "" && d.Again != "" && (device == "" || d.Name == device) && !mine(id, d)
	}
	walkErr := s.walk(func(dir string, record *Record) {
		if !slices.ContainsFunc(record.Devices, func(d Started) bool { return unsettled(record.ID, d) || again(record.ID, d) }) {
			return
		}
		b, d, w := 0, 0, []string(nil)
		if _, upErr := s.in(dir).Update(record.ID, func(r *Record) {
			b, d, w = 0, 0, nil
			kept := r.Devices[:0]
			for i := range r.Devices {
				started := r.Devices[i]
				if again(record.ID, started) {
					switch settleAgain(&started, newest) {
					case settleBind:
						b++
					case settleWait:
						if final {
							started.Again = ""
							d++
						} else {
							w = append(w, started.Name)
						}
					case settleDrop:
						d++
					}
				}
				if unsettled(record.ID, started) {
					switch settleOne(&started, newest) {
					case settleBind:
						b++
					case settleWait:
						if final {
							d++
							continue
						}
						w = append(w, started.Name)
					case settleDrop:
						d++
						continue
					}
				}
				kept = append(kept, started)
			}
			r.Devices = kept
		}); upErr != nil {
			if err == nil {
				err = upErr
			}
			return
		}
		bound, dropped, waiting = bound+b, dropped+d, append(waiting, w...)
	})
	// A device left waiting stays unsettled until a pass of it settles it: the ended core's launch can write its record, and its run
	// go live, before the device's next pass, and the device is never free in between. Marked here, under the claims lock, so no
	// claim of the device comes between this pass and the mark.
	if device == "" { // a pass over every device: the ended core's claims are settled only when every record was read and written
		for _, name := range waiting { // marked first: no reader finds a waiting device free between the two
			settledOn(name, false)
		}
		endedUnsettled.Store(walkErr != nil || err != nil)
	} else { // a pass of one device: its claims stay unsettled until one of its passes reads, writes and settles them (F2)
		settledOn(device, walkErr == nil && err == nil && len(waiting) == 0)
	}
	return bound, dropped, waiting, errors.Join(walkErr, err)
}

// What SettleUnbound does with one claim no launch settled.
const (
	settleDrop = iota
	settleBind
	settleWait
)

// settleOne binds started to the newest run of its device when that run's record carries the claim's launch token; it waits while
// the device has no record, or only the one it had as this core started (the launch may not have written its own yet), and drops
// it otherwise. Time decides nothing: a clock step cannot move a person's run into the ended core's launch (#2089).
func settleOne(started *Started, newest Newest) int {
	if started.Launch == "" {
		return settleDrop
	}
	run, ok := newest(started.Name)
	switch {
	case ok && run.ID != "" && run.Launch == started.Launch:
		started.Run = run.ID
		return settleBind
	case !ok || run.Before:
		return settleWait
	default:
		return settleDrop
	}
}

// settleAgain settles the launch again (Again) of a device a claim holds from an earlier run as settleOne a claim no launch
// settled: bound to the newest run that carries its token; waiting while the device has no record or only the one it had as this
// core started; else that launch made no run, and the claim keeps its earlier run, which a run of another since ends (holds).
func settleAgain(started *Started, newest Newest) int {
	run, ok := newest(started.Name)
	switch {
	case ok && run.ID != "" && run.Launch == started.Again:
		started.Run, started.Launch, started.Again = run.ID, started.Again, ""
		return settleBind
	case !ok || run.Before:
		return settleWait
	default:
		started.Again = ""
		return settleDrop
	}
}

// Release ends every session's claim of device whose run has ended, under the claims lock: a person wrote the device's saved
// data (a state restore or clear from a shell), so that data is the person's now and no session's end clears it (REVIEW-2008d
// N5), as a person's own run of the device ends the claim (REVIEW-2017 K1). A claim whose run is live, or whose launch is under
// way, stays. An a-ID is its session's by name and has no started claims.
func (s *Store) Release(device string) error {
	if _, named := NamedOwner(device); named || device == "" {
		return nil
	}
	if s == nil || s.unopened() { // s == nil spelled out for nilaway
		return ErrUnreadable // the claims of device are not known, so none is ended
	}
	if s.current == nil {
		return nil
	}
	unlock, err := s.claims()
	if err != nil {
		return err
	}
	defer unlock()
	run, live := s.current(device)
	return s.prune(device, func(r *Record, d *Started) bool {
		if s.launchingNow(r.ID, d.Name) || s.unsettled(r, d) {
			return false // its launch is under way, or an ended core's launch may be its: it stays
		}
		settled := cmp.Or(s.launching.bound(r.ID, d.Name), d.Run) // a claim bound in memory (Launched) is newer than its record (M-b)
		return settled != "" && (!live || run != settled)
	})
}

// prune drops every session's claim of device that drop says goes, under the claims lock (the caller's), and says the first
// record it could not change. Claim drops those that no longer hold (holds): an ended device's name is free again. Release
// drops those whose run ended.
func (s *Store) prune(device string, drop func(r *Record, d *Started) bool) error {
	if s.current == nil {
		return nil
	}
	var failed error
	walkErr := s.walk(func(dir string, record *Record) { // a record it cannot read keeps its claims (fail closed)
		if slices.ContainsFunc(record.Devices, func(d Started) bool { return d.Name == device && drop(record, &d) }) {
			if _, err := s.in(dir).Update(record.ID, func(r *Record) {
				r.Devices = slices.DeleteFunc(r.Devices, func(d Started) bool { return d.Name == device && drop(r, &d) })
			}); err != nil && failed == nil {
				failed = err // the other records are still pruned
			}
		}
	})
	return cmp.Or(failed, walkErr)
}

// AllStarted is every agent session's started devices whose claims still hold, by session: what a core that starts must end.
func (s *Store) AllStarted() map[ID][]Started {
	all := map[ID][]Started{}
	if s == nil || s.unopened() { // s == nil spelled out for nilaway
		return all
	}
	// a record it cannot read leaves its devices up: a leak the next start ends, never a device stopped under another session
	_ = s.walk(func(_ string, record *Record) {
		for i := range record.Devices {
			if d := &record.Devices[i]; s.holds(record, d) {
				all[record.ID] = append(all[record.ID], *d)
			}
		}
	})
	return all
}

// in is this store over the record folder dir (the base, or a scope's).
func (s *Store) in(dir string) *Store {
	copied := *s
	copied.root = dir
	return &copied
}

// ForeignTo is the custody question for session own: whether another agent session owns device and own does not. The answer
// names no owner: a refusal says only "another agent session" (REVIEW-2006b H5).
func (s *Store) ForeignTo(own ID) func(device string) bool {
	return func(device string) bool {
		owners := s.Owners(device)
		return len(owners) > 0 && !slices.Contains(owners, own)
	}
}

// Lock holds a session's record lock; the connection and the keeper change the record one at a time.
func (s *Store) Lock(id ID) (func(), error) {
	if s == nil || s.unopened() { // s == nil spelled out for nilaway
		return nil, ErrUnreadable // no record folder to lock in
	}
	if err := s.ensureRoot(); err != nil {
		return nil, err
	}
	return lockFile(s.root, "."+string(id)+".lock")
}

// lockFile holds an exclusive lock on the file name in dir until the returned function runs.
func lockFile(dir, name string) (func(), error) {
	file, err := os.OpenFile(filepath.Join(dir, name), os.O_RDWR|os.O_CREATE|syscall.O_NOFOLLOW, 0o600) // #nosec G304 -- a lock in the account's own folder
	if err != nil {
		return nil, fmt.Errorf("open the session lock: %w", err)
	}
	if err := syscall.Flock(int(file.Fd()), syscall.LOCK_EX); err != nil { // #nosec G115 -- a descriptor fits in int
		_ = file.Close()
		return nil, fmt.Errorf("lock %s: %w", name, err)
	}
	return func() { _ = file.Close() }, nil
}

func (s *Store) write(record *Record) (*Record, error) {
	if err := s.ensureRoot(); err != nil {
		return nil, err
	}
	data, err := json.Marshal(record)
	if err != nil {
		return nil, fmt.Errorf("encode session %s: %w", record.ID, err)
	}
	if len(data) > maxRecordBytes { // a record past what Read reads would own nothing and end nothing (REVIEW-2017 K3)
		return nil, refuse("session %s: its record would pass %d bytes", record.ID, maxRecordBytes)
	}
	tmp := filepath.Join(s.root, "."+string(record.ID)+"."+strconv.Itoa(os.Getpid())+".tmp")
	file, err := os.OpenFile(tmp, os.O_WRONLY|os.O_CREATE|os.O_TRUNC|syscall.O_NOFOLLOW, 0o600) // #nosec G304 -- inside the caller's own folder
	if err != nil {
		return nil, fmt.Errorf("write session %s: %w", record.ID, err)
	}
	_, writeErr := file.Write(data)
	closeErr := file.Close()
	if writeErr != nil || closeErr != nil {
		_ = os.Remove(tmp)
		return nil, fmt.Errorf("write session %s: %w", record.ID, errors.Join(writeErr, closeErr))
	}
	if err := os.Rename(tmp, s.path(record.ID)); err != nil {
		return nil, fmt.Errorf("write session %s: %w", record.ID, err)
	}
	return record, nil
}

// Client is the MCP client of the agent session that owns device (its first owner, as custody reads them), nil for none.
func (s *Store) Client(device string) *Client {
	if s == nil || s.unopened() { // s == nil spelled out for nilaway
		return nil
	}
	return s.clientOf(s.owners(device), func(o owner) *Record { return s.readIn(o.dir, o.id) })
}

// clientOf is the MCP client of the first of owners whose record (read) has one. An a-ID's owner has no folder: its record is
// the caller's own (root).
func (s *Store) clientOf(owners []owner, read func(owner) *Record) *Client {
	for _, o := range owners {
		if o.dir == "" {
			o.dir = s.root
		}
		if record := read(o); record != nil && record.Client != nil {
			return record.Client
		}
	}
	return nil
}

// Update changes a record under its lock; nil when there is no such session. A record there that cannot be read (too many open
// files, permissions, an I/O error) is ErrUnreadable, never "no such session": a caller must not take it as a session that
// ended.
func (s *Store) Update(id ID, change func(*Record)) (*Record, error) {
	if s == nil || s.unopened() { // s == nil spelled out for nilaway
		return nil, ErrUnreadable
	}
	unlock, err := s.Lock(id)
	if err != nil {
		return nil, err
	}
	defer unlock()
	record, err := s.readRecord(s.root, id)
	if err != nil {
		return nil, fmt.Errorf("%w (%w)", ErrUnreadable, err)
	}
	if record == nil {
		return nil, nil //nolint:nilnil // no such session is not an error
	}
	change(record)
	return s.write(record)
}

// StartOptions describe a connection.
type StartOptions struct {
	Grace *int
	Kind  Kind
	// Named is the device the connection names, "" for none (Record.Named).
	Named string
	PID   int
	Keep  bool
}

// newLaunch makes a claim's launch token (Started.Launch): 128 random bits as hex, which no other launch's record carries.
func newLaunch() (string, error) {
	var b [16]byte
	if _, err := rand.Read(b[:]); err != nil {
		return "", fmt.Errorf("make a launch token: %w", err)
	}
	return hex.EncodeToString(b[:]), nil
}

// NewID makes an anonymous session's id.
func NewID() (ID, error) {
	var b [4]byte
	if _, err := rand.Read(b[:]); err != nil {
		return "", fmt.Errorf("make a session id: %w", err)
	}
	return ID(hex.EncodeToString(b[:])), nil
}

// Start creates the named session (or returns the existing one, as a reconnect does) and records where it is
// connected from. An empty name is refused, as any other invalid name.
func (s *Store) Start(id ID, options StartOptions) (*Record, error) {
	if !Valid(string(id)) {
		return nil, refuse("a session name is letters, digits and hyphens, at most 14 characters, starting with a letter or digit")
	}
	return s.start(id, true, options)
}

// StartAnonymous creates a session nobody named. When it leaves, its device's saved data goes too.
func (s *Store) StartAnonymous(options StartOptions) (*Record, error) {
	id, err := NewID()
	if err != nil {
		return nil, err
	}
	return s.start(id, false, options)
}

func (s *Store) start(id ID, named bool, options StartOptions) (*Record, error) {
	if options.Grace != nil && (*options.Grace < GraceMinSeconds || *options.Grace > GraceMaxSeconds) {
		return nil, refuse("--grace takes %d to %d seconds", GraceMinSeconds, GraceMaxSeconds)
	}
	if options.Named != "" { // the claims lock comes first, as everywhere (REVIEW-2008b L3), and is held until the record is written
		if !namedDevice.MatchString(options.Named) {
			return nil, refuse("--device takes a device name: letters, digits and hyphens")
		}
		release, err := s.claims()
		if err != nil {
			return nil, err
		}
		defer release()
	}
	unlock, err := s.Lock(id)
	if err != nil {
		return nil, err
	}
	defer unlock()
	if s.root != s.base { // a new id is checked against the other scopes under the base's lock of it, which every scope's start takes
		account, lockErr := (&Store{now: s.now, root: s.base, base: s.base, uid: s.uid}).Lock(id)
		if lockErr != nil {
			return nil, lockErr
		}
		defer account()
	}
	record := s.Read(id)
	if record == nil && s.takenElsewhere(id) {
		return nil, refuse("session %s is another scope's session of this account: start this one with another --session", id)
	}
	if options.Named != "" {
		if err := s.namedRefusal(id, options.Named); err != nil {
			return nil, err
		}
	}
	// The id is bound last, after every refusal: a start that is refused binds nothing (REVIEW-2008b L5).
	if mine, err := s.claimID(id, record != nil); err != nil || !mine {
		if err != nil {
			return nil, err
		}
		return nil, refuse("session %s is another scope's session of this account: start this one with another --session", id)
	}
	if record == nil {
		record = &Record{ID: id, Created: roundSeconds(s.now()), Device: DeviceOf(id), Kind: options.Kind, Unused: true}
	}
	if !named {
		record.Anon = true
	}
	record.Kind, record.Named = options.Kind, options.Named // each connection says what it names; none clears an earlier one
	if options.Keep {
		record.Keep = true
	}
	if options.Grace != nil {
		grace := *options.Grace
		record.GraceS = &grace
	}
	if options.PID > 0 {
		record.PID, record.PIDNS = options.PID, pidNamespace(options.PID)
		record.PIDStart = nil
		if _, started, ok := processStat(options.PID); ok {
			record.PIDStart = &started
		}
		record.GoneAt, record.LeftAt, record.LeftPID, record.Unseen = nil, nil, 0, false
	}
	return s.write(record)
}

// MarkLeft records that the connection PID is leaving: the moment it left, from the connection itself.
func (s *Store) MarkLeft(id ID, pid int) error {
	unlock, err := s.Lock(id)
	if err != nil {
		return err
	}
	defer unlock()
	record := s.Read(id)
	if record == nil || record.PID != pid || record.LeftPID == pid {
		return nil
	}
	left := roundSeconds(s.now())
	record.LeftAt, record.LeftPID = &left, pid
	_, err = s.write(record)
	return err
}

// ErrSessionEnded is a launch of an a-ID whose agent session ended unused a moment ago (endedHold), maybe as the launch started:
// nothing would ever stop the device. The launch is refused, whoever asks.
var ErrSessionEnded = errors.New("agent session ended")

// MarkUsed marks used (Record.Unused) the sessions a launch of device starts something of: caller, the call's own session ("" for
// none), the a-ID's session and a session whose device it is (up --device auto). The core runs it before every launch, a person's,
// a laptop's and the runtime's own (a flow's cold launch) included, so a session is never ended unused with a device of it up. A
// device a session only names (Named) is not stopped by its end and marks nothing.
//
// An unused record is marked under its record lock, which LeaveUnused and the revive and expire passes take to end it, and an
// unused end leaves its mark (markEnded) before the record goes: a launch either marks the session first (and no unused end
// follows) or finds it ended (ErrSessionEnded for an a-ID), never both. An a-ID with no record and no fresh mark (a session that
// ended otherwise or long ago, or never had one: a script's FROSTLINE_SESSION) launches as a person's device.
func (s *Store) MarkUsed(device string, caller ID) error {
	if s == nil || s.unopened() { // s == nil spelled out for nilaway
		return ErrUnreadable // no store: the sessions a launch starts something of are not known
	}
	var ids []ID
	var failed []error
	var ended error // the one answer for a launch of a session that just ended
	switch {
	case caller == "":
	case s.anyHas(caller):
		ids = append(ids, caller)
	default:
		// an agent's launch for a session with no record (it ended, maybe a moment ago as it left unused) starts a device
		// nothing would stop: said, and the device's sessions are still marked (a person's call may carry a stale id)
		failed = append(failed, refuse("agent session %s has no record (it ended): reconnect with frostline mcp --session %s", caller, caller))
	}
	named, isSessionDevice := NamedOwner(device)
	if isSessionDevice {
		ids = append(ids, named)
	} else {
		for _, o := range s.owners(device) {
			if o.id == unreadableID {
				return ErrUnreadable
			}
			if !o.named {
				ids = append(ids, o.id)
			}
		}
	}
	for _, id := range ids {
		found := false // a record of id was there: used, marked now, or one that cannot be read (kept as it is)
		for _, dir := range s.folders() {
			folder := s.in(dir)
			record := folder.Read(id)
			switch {
			case record == nil:
				found = found || folder.Has(id)
				continue
			case !record.Unused: // a used session (every one with a keeper): a read only
				found = true
				continue
			}
			marked, err := folder.Update(id, func(r *Record) { r.Unused = false })
			if err != nil {
				failed = append(failed, fmt.Errorf("session %s: %w", id, err))
			}
			found = found || marked != nil
		}
		if !found && isSessionDevice && id == named {
			if ago, fresh := s.endedLately(id); fresh {
				ended = fmt.Errorf("%w: agent session %s ended %ds ago without running anything, and device %s is its own: nothing would stop that device", ErrSessionEnded, named, int(ago.Seconds()), device)
			}
		}
	}
	if ended != nil {
		return ended
	}
	return errors.Join(failed...)
}

// endedLately is endedAgo of session id in whichever folder of the account ended it within endedHold.
func (s *Store) endedLately(id ID) (time.Duration, bool) {
	for _, dir := range s.folders() {
		if ago, fresh := s.in(dir).endedAgo(id); fresh {
			return ago, true
		}
	}
	return 0, false
}

// anyHas reports whether a record of id is in any folder of the account.
func (s *Store) anyHas(id ID) bool {
	return slices.ContainsFunc(s.folders(), func(dir string) bool { return s.in(dir).Has(id) })
}

// End removes a session's record.
func (s *Store) End(id ID) bool { return os.Remove(s.path(id)) == nil }

// Connected reports whether the process the session is connected through is still the one that started it.
// The second result is false when the session has no connection to watch, or the platform cannot inspect processes
// (then only session end ends it). A zombie is gone.
func Connected(record *Record) (connected, watched bool) {
	if record.PID <= 0 || !canWatchProcesses {
		return false, false
	}
	state, started, ok := processStat(record.PID)
	return ok && state != "Z" && state != "X" && record.PIDStart != nil && started == *record.PIDStart, true
}

func roundSeconds(t time.Time) float64 {
	return math.Round(float64(t.UnixNano())/1e6) / 1e3
}
