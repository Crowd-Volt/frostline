// Package session keeps agent sessions: one agent = one session = its own device (a-<id>).
//
// A session is an MCP connection (the member's frostline mcp process) or a CLI caller with FROSTLINE_SESSION=ID in its
// environment. Every call of the session that names no device goes to the session's device. The records are the
// caller's own files (0600 in a 0700 folder) under $XDG_STATE_HOME/frostline/sessions; the service user never reads
// them. The format is the one frostline_session.py writes, so both can run side by side while Python remains.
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
	KindCLI Kind = "cli"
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

// Store is the caller's session folder.
type Store struct {
	now  func() time.Time
	root string
	uid  int
}

// Open returns the store under XDG_STATE_HOME (or ~/.local/state).
func Open(getenv func(string) string) (*Store, error) {
	base := getenv("XDG_STATE_HOME")
	if base == "" {
		home, err := os.UserHomeDir()
		if err != nil {
			return nil, fmt.Errorf("find the home folder: %w", err)
		}
		base = filepath.Join(home, ".local", "state")
	}
	return &Store{root: filepath.Join(base, "frostline", "sessions"), uid: os.Getuid(), now: time.Now}, nil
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
func (s *Store) Read(id ID) *Record {
	if !Valid(string(id)) {
		return nil
	}
	file, err := os.OpenFile(s.path(id), os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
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

// Current is the session named by FROSTLINE_SESSION, created when it has no record yet; nil without one.
func (s *Store) Current(getenv func(string) string) (*Record, error) {
	id := getenv(Env)
	if id == "" {
		return nil, nil //nolint:nilnil // no session is not an error
	}
	if !Valid(id) {
		return nil, ErrInvalidEnv
	}
	if record := s.Read(ID(id)); record != nil {
		return record, nil
	}
	return s.Start(ID(id), StartOptions{Kind: KindCLI})
}

// SetDevice makes name the session's device; an empty name puts it back to a-<id>.
func (s *Store) SetDevice(id ID, name string) (bool, error) {
	if name == "" {
		name = DeviceOf(id)
	}
	record, err := s.Update(id, func(r *Record) { r.Device = name })
	return record != nil, err
}

// List returns the caller's sessions, sorted by id.
func (s *Store) List() []*Record {
	entries, err := os.ReadDir(s.root)
	if err != nil {
		return nil
	}
	var names []string
	for _, entry := range entries {
		name := entry.Name()
		if strings.HasSuffix(name, ".json") && !strings.HasPrefix(name, ".") {
			names = append(names, strings.TrimSuffix(name, ".json"))
		}
	}
	slices.Sort(names)
	var records []*Record
	for _, name := range names {
		if record := s.Read(ID(name)); record != nil {
			records = append(records, record)
		}
	}
	return records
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
