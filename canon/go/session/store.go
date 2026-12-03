// Package session keeps agent sessions: one agent = one session = its own device (a-<id>).
//
// A session is an MCP connection (the member's frostline mcp process) or a CLI caller with FROSTLINE_SESSION=ID in its
// environment. Every call of the session that names no device goes to the session's device. The records are the
// caller's own files (0600 in a 0700 folder) under the account's Frostline state, STATE/sessions (Open), where the core reads them
// for its custody check. The format is the one frostline_session.py writes, so both can run side by side while Python remains.
package session

import (
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"math"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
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

// Grace bounds, in seconds: how long a session's device outlives its connection.
const (
	GraceDefaultSeconds = 120
	GraceMinSeconds     = 5
	GraceMaxSeconds     = 3600
	devicePrefix        = "a-"
	maxRecordBytes      = 64 << 10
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
	GraceS   *int     `json:"grace_s,omitempty"`
	PIDStart *int64   `json:"pid_start,omitempty"`
	GoneAt   *float64 `json:"gone_at,omitempty"`
	LeftAt   *float64 `json:"left_at,omitempty"`
	ID       ID       `json:"id"`
	Device   string   `json:"device,omitempty"`
	Kind     Kind     `json:"kind,omitempty"`
	Created  float64  `json:"created"`
	PID      int      `json:"pid,omitempty"`
	LeftPID  int      `json:"left_pid,omitempty"`
	Anon     bool     `json:"anon,omitempty"`
	Keep     bool     `json:"keep,omitempty"`
}

// DeviceName is the session's device: its record's, or a-<id>.
func (r *Record) DeviceName() string {
	if r.Device != "" {
		return r.Device
	}
	return DeviceOf(r.ID)
}

// Grace is the record's grace in seconds.
func (r *Record) Grace() float64 {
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
	now  func() time.Time
	root string // this caller's records: base, or a scope's folder under it
	base string // every record of the account is here or in a scope folder under it (Owners)
	uid  int
}

// Open returns the account's store: the sessions folder of the account's Frostline state (FROSTLINE_STATE, else
// ~/.local/state/frostline: the folder the installer and the core's unit name), or the scope's folder under it. XDG_STATE_HOME is
// not asked: the core reads the records a harness writes whatever the harness sets (REVIEW-2006 G7).
func Open(getenv func(string) string) (*Store, error) {
	state := getenv("FROSTLINE_STATE")
	if state == "" {
		home := getenv("HOME")
		if home == "" {
			var err error
			if home, err = os.UserHomeDir(); err != nil {
				return nil, fmt.Errorf("find the home folder: %w", err)
			}
		}
		state = filepath.Join(home, ".local", "state", "frostline")
	}
	base := filepath.Join(filepath.Clean(state), "sessions")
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

// Read returns a session's record, or nil when it is unreadable, someone else's, or not a record.
func (s *Store) Read(id ID) *Record { return s.readIn(s.root, id) }

// readIn reads the record of id in folder dir.
func (s *Store) readIn(dir string, id ID) *Record {
	if !Valid(string(id)) {
		return nil
	}
	file, err := os.OpenFile(filepath.Join(dir, string(id)+".json"), os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0) // #nosec G304 -- a valid id in the account's own session folder
	if err != nil {
		return nil
	}
	defer func() { _ = file.Close() }()
	info, err := file.Stat()
	if err != nil {
		return nil
	}
	stat, ok := info.Sys().(*syscall.Stat_t)
	if !ok || !info.Mode().IsRegular() || int(stat.Uid) != s.uid {
		return nil
	}
	data, err := io.ReadAll(io.LimitReader(file, maxRecordBytes+1))
	if err != nil || len(data) > maxRecordBytes {
		return nil
	}
	var record Record
	if json.Unmarshal(data, &record) != nil || record.ID != id {
		return nil
	}
	return &record
}

// AccountBook is the store of the account this process runs as, for a reader that asks only who owns a device (the core's Code
// Mode custody check). With no home folder it is nil, and its Owners knows the a-ID names alone.
func AccountBook() *Store {
	store, err := Open(os.Getenv)
	if err != nil {
		return nil
	}
	return store
}

// Owners are the agent sessions that own device: the session an a-ID device is named for, and each session whose record names
// the device (the one its end stops). A device no session owns has none. Unreadable records own nothing.
func (s *Store) Owners(device string) []ID {
	var owners []ID
	if named, ok := NamedOwner(device); ok {
		owners = append(owners, named)
	}
	if s == nil {
		return owners
	}
	folders := []string{s.base}
	if scopes, err := os.ReadDir(filepath.Join(s.base, "scopes")); err == nil {
		for _, scope := range scopes {
			if scope.IsDir() && scopePattern.MatchString(scope.Name()) {
				folders = append(folders, filepath.Join(s.base, "scopes", scope.Name()))
			}
		}
	}
	for _, dir := range folders {
		entries, err := os.ReadDir(dir)
		if err != nil {
			continue
		}
		for _, entry := range entries {
			id, isRecord := strings.CutSuffix(entry.Name(), ".json")
			if !isRecord || !Valid(id) {
				continue
			}
			if record := s.readIn(dir, ID(id)); record != nil && record.DeviceName() == device && !slices.Contains(owners, record.ID) {
				owners = append(owners, record.ID)
			}
		}
	}
	return owners
}

// ForeignTo is the custody question for session own: which other agent session owns device, when one does and own does not.
func (s *Store) ForeignTo(own ID) func(device string) (ID, bool) {
	return func(device string) (ID, bool) {
		owners := s.Owners(device)
		if len(owners) == 0 || slices.Contains(owners, own) {
			return "", false
		}
		return owners[0], true
	}
}

// Lock holds a session's record lock; the connection and the keeper change the record one at a time.
func (s *Store) Lock(id ID) (func(), error) {
	if err := s.ensureRoot(); err != nil {
		return nil, err
	}
	file, err := os.OpenFile(filepath.Join(s.root, "."+string(id)+".lock"), os.O_RDWR|os.O_CREATE|syscall.O_NOFOLLOW, 0o600)
	if err != nil {
		return nil, fmt.Errorf("open the session lock: %w", err)
	}
	if err := syscall.Flock(int(file.Fd()), syscall.LOCK_EX); err != nil { // #nosec G115 -- a descriptor fits in int
		_ = file.Close()
		return nil, fmt.Errorf("lock session %s: %w", id, err)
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

// Update changes a record under its lock; nil when there is no such session.
func (s *Store) Update(id ID, change func(*Record)) (*Record, error) {
	unlock, err := s.Lock(id)
	if err != nil {
		return nil, err
	}
	defer unlock()
	record := s.Read(id)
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
	PID   int
	Keep  bool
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
	unlock, err := s.Lock(id)
	if err != nil {
		return nil, err
	}
	defer unlock()
	record := s.Read(id)
	if record == nil {
		record = &Record{ID: id, Created: roundSeconds(s.now()), Device: DeviceOf(id), Kind: options.Kind}
	}
	if !named {
		record.Anon = true
	}
	record.Kind = options.Kind
	if options.Keep {
		record.Keep = true
	}
	if options.Grace != nil {
		grace := *options.Grace
		record.GraceS = &grace
	}
	if options.PID > 0 {
		record.PID = options.PID
		record.PIDStart = nil
		if _, started, ok := processStat(options.PID); ok {
			record.PIDStart = &started
		}
		record.GoneAt, record.LeftAt, record.LeftPID = nil, nil, 0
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
