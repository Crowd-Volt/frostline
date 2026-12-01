package lforward

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"sync/atomic"
	"syscall"
	"time"

	"frostline/internal/lockwait"
)

var tmpCounter atomic.Uint64

// maxStateFile bounds every file this package reads back.
const maxStateFile = 1 << 20

// ErrFiles reports a forward file this machine will not trust or cannot write.
var ErrFiles = errors.New("lforward: forward files")

// Store is where this machine keeps its forward state, under the contexts' own configuration directory: one state file per
// forward and one allowlist per context, all in forward/. That folder is private to the account that runs the client and is
// the only one checked: the configuration folder itself may have any mode, as it does for the context store.
type Store struct{ Root string }

// NameRE is what a context or device name must match to be part of a file name here: the context store's own rule.
var NameRE = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$`)

// allowPath is one context's allowlist: what is allowed for one box is not allowed for another.
func (s Store) allowPath(contextName string) string {
	return filepath.Join(s.Dir(), "allow."+safeName(contextName)+".targets")
}

// safeName keeps a name inside the forward folder whatever it holds (callers validate it with NameRE as well).
func safeName(name string) string {
	return strings.Map(func(r rune) rune {
		if r >= 'a' && r <= 'z' || r >= 'A' && r <= 'Z' || r >= '0' && r <= '9' || r == '-' || r == '_' || r == '.' {
			return r
		}
		return '_'
	}, name)
}

// Dir is the folder of per-forward files.
func (s Store) Dir() string { return filepath.Join(s.Root, "forward") }

// StatePath is the state file of one forward: CONTEXT.DEVICE.ID.json (an empty device is "_").
func (s Store) StatePath(contextName, device, id string) string {
	if device == "" {
		device = "_"
	}
	return filepath.Join(s.Dir(), safeName(contextName)+"."+safeName(device)+"."+safeName(id)+".json")
}

// AddedByEnv is the variable a front sets for the one command an agent's MCP tool runs, so an entry that command puts on the
// allowlist is marked as the agent's: "agent:SESSION". It records who added the entry; it is not a permission.
const AddedByEnv = "FROSTLINE_FORWARD_ADDED_BY"

// Added says who put an entry on the allowlist when it was not the person: an agent, and the session it ran in.
type Added struct {
	Source  string `json:"source"`
	Session string `json:"session,omitempty"`
}

// SourceAgent is the Added source of an entry an agent's tool added.
const SourceAgent = "agent"

// AddedFrom reads the value of AddedByEnv: nil for a person's own command (and for any value that is not an agent's).
func AddedFrom(value string) *Added {
	source, session, _ := strings.Cut(value, ":")
	if source != SourceAgent {
		return nil
	}
	if !NameRE.MatchString(session) {
		session = ""
	}
	return &Added{Source: SourceAgent, Session: session}
}

// allowDoc is a context's allowlist file: the targets, and who added the ones the person did not.
type allowDoc struct {
	Added   map[string]Added `json:"added_by,omitempty"`
	Targets []string         `json:"targets"`
}

// readAllow reads the allowlist; Targets is never nil, so an empty list prints as [] and not null.
func (s Store) readAllow(contextName string) allowDoc {
	data, err := readPrivate(s.allowPath(contextName))
	var doc allowDoc
	if err != nil || json.Unmarshal(data, &doc) != nil {
		return allowDoc{Targets: []string{}}
	}
	if doc.Targets == nil {
		doc.Targets = []string{}
	}
	return doc
}

// AllowedLine is the line `forward status` adds when an agent put targets on the allowlist (empty otherwise).
func (s Store) AllowedLine(contextName string) string {
	if len(s.AddedBy(contextName)) == 0 {
		return ""
	}
	return "Allowed targets: " + s.Describe(contextName) + "\n"
}

// Allowed is the targets this machine may carry connections to for one context. A file that is missing, damaged, or writable
// by others allows nothing.
func (s Store) Allowed(contextName string) []string { return s.readAllow(contextName).Targets }

// AddedBy is who added the entries of a context's allowlist that a person did not (keyed by target).
func (s Store) AddedBy(contextName string) map[string]Added {
	doc := s.readAllow(contextName)
	by := map[string]Added{}
	for target, added := range doc.Added {
		if slices.Contains(doc.Targets, target) {
			by[target] = added
		}
	}
	return by
}

// Allow adds targets (already checked by ParseTarget) to a context's allowlist as the person's own and returns the whole list.
// A target an agent added is the person's from here on.
func (s Store) Allow(contextName string, add ...string) ([]string, error) {
	return s.AllowAs(contextName, nil, add...)
}

// AllowAs is Allow with the entries it newly adds marked as by's (nil: the person's). An entry already on the list keeps its
// origin when by is set, so an agent never takes over the person's entry, and the person's own allow clears an agent's mark.
func (s Store) AllowAs(contextName string, by *Added, add ...string) ([]string, error) {
	doc := s.readAllow(contextName)
	if doc.Added == nil {
		doc.Added = map[string]Added{}
	}
	for _, target := range add {
		switch {
		case by == nil:
			delete(doc.Added, target)
		case !slices.Contains(doc.Targets, target):
			doc.Added[target] = *by
		}
	}
	doc.Targets = append(doc.Targets, add...)
	slices.Sort(doc.Targets)
	doc.Targets = slices.Compact(doc.Targets)
	return s.writeAllow(contextName, &doc)
}

// Describe is the allowlist as a person reads it: each target, and beside the ones an agent added the session that added it.
func (s Store) Describe(contextName string) string {
	by := s.AddedBy(contextName)
	targets := s.Allowed(contextName)
	parts := make([]string, 0, len(targets))
	for _, target := range targets {
		if added, marked := by[target]; marked {
			target += " (added by an agent)"
			if added.Session != "" {
				target = strings.TrimSuffix(target, ")") + " session " + added.Session + ")"
			}
		}
		parts = append(parts, target)
	}
	return Clean(strings.Join(parts, ", "))
}

// Disallow removes targets from a context's allowlist and returns what is left.
func (s Store) Disallow(contextName string, drop ...string) ([]string, error) {
	doc := s.readAllow(contextName)
	doc.Targets = slices.DeleteFunc(slices.Clone(doc.Targets), func(t string) bool { return slices.Contains(drop, t) })
	return s.writeAllow(contextName, &doc)
}

func (s Store) writeAllow(contextName string, doc *allowDoc) ([]string, error) {
	if doc.Targets == nil {
		doc.Targets = []string{}
	}
	for target := range doc.Added {
		if !slices.Contains(doc.Targets, target) {
			delete(doc.Added, target)
		}
	}
	data, err := json.MarshalIndent(doc, "", " ")
	if err != nil {
		return nil, fmt.Errorf("%w: %w", ErrFiles, err)
	}
	if derr := ensurePrivateDir(s.Dir()); derr != nil {
		return nil, derr
	}
	return doc.Targets, writePrivate(s.allowPath(contextName), data)
}

// State is what one forward's daemon records about itself, and what `forward status` reads.
type State struct {
	LastRefused      *Refused `json:"last_refused,omitempty"`
	Name             string   `json:"name,omitempty"`
	Context          string   `json:"context"`
	Device           string   `json:"device,omitempty"`
	ID               string   `json:"id"`
	To               string   `json:"to"`
	Address          string   `json:"address,omitempty"`
	Reach            string   `json:"reach,omitempty"`
	Session          string   `json:"session,omitempty"`
	Health           string   `json:"health,omitempty"`
	LastError        string   `json:"last_error,omitempty"`
	LocalhostWhy     string   `json:"localhost_why,omitempty"`
	NameWhy          string   `json:"name_why,omitempty"`
	BoxNote          string   `json:"box_note,omitempty"`
	TargetHealth     string   `json:"target_health,omitempty"`
	BytesToDevice    int64    `json:"bytes_to_device"`
	BytesFromDevice  int64    `json:"bytes_from_device"`
	Since            float64  `json:"since"`
	EndedAt          float64  `json:"ended_at,omitempty"`
	LastReconnect    float64  `json:"last_reconnect,omitempty"`
	ReconnectingFrom float64  `json:"reconnecting_since,omitempty"`
	TargetCheckedAt  float64  `json:"target_checked_at,omitempty"`
	Connections      int      `json:"connections"`
	Failed           int      `json:"failed"`
	Refused          int      `json:"refused"`
	Open             int      `json:"open"`
	Reconnects       int      `json:"reconnects"`
	Limited          int      `json:"limited,omitempty"`
	LimitedOnBox     int      `json:"limited_on_box,omitempty"`
	Port             int      `json:"port"`
	PID              int      `json:"pid"`
	Armed            bool     `json:"armed"`
	LocalhostMapped  bool     `json:"localhost_mapped,omitempty"`
	NameMapped       bool     `json:"name_mapped,omitempty"`
}

// Refused is the last peer the box end turned away.
type Refused struct {
	Why string  `json:"why"`
	UID int     `json:"uid"`
	At  float64 `json:"at"`
}

// Now is the clock the state files use: seconds since the epoch, to a tenth.
func Now() float64 { return float64(time.Now().UnixMilli()/100) / 10 }

// Save writes a forward's state file.
func (s Store) Save(path string, st *State) error {
	data, err := json.Marshal(st)
	if err != nil {
		return fmt.Errorf("%w: %w", ErrFiles, err)
	}
	return writePrivate(path, data)
}

// List is the live forwards of a context (and device, when one is named): a state file whose daemon no longer holds its lock
// is a dead one and is removed. Recent returns the ones that ended within the last hour.
func (s Store) List(contextName, device string) []State {
	return s.read(".json", contextName, device, true)
}

// Recent is the forwards of a context that ended within the last hour (older records are removed).
func (s Store) Recent(contextName, device string) []State {
	return s.read(".json.ended", contextName, device, false)
}

func (s Store) read(suffix, contextName, device string, live bool) []State {
	var out []State
	for _, name := range listNames(s.Dir()) {
		if !strings.HasSuffix(name, suffix) || (suffix == ".json" && strings.HasSuffix(name, ".ended")) {
			continue
		}
		path := filepath.Join(s.Dir(), name)
		data, err := readPrivate(path)
		if err != nil {
			continue
		}
		var st State
		if json.Unmarshal(data, &st) != nil {
			continue
		}
		switch {
		case live && !LockHeld(lockPath(path)):
			_ = os.Remove(path)
			continue
		case !live && Now()-st.EndedAt > 3600:
			_ = os.Remove(path)
			continue
		case st.Context != contextName || (device != "" && st.Device != device):
			continue
		}
		out = append(out, st)
	}
	return out
}

func lockPath(statePath string) string { return strings.TrimSuffix(statePath, ".json") + ".lock" }

// ensurePrivateDir makes dir (0700) and refuses one another account owns or can write.
func ensurePrivateDir(dir string) error {
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return fmt.Errorf("%w: %w", ErrFiles, err)
	}
	info, err := os.Lstat(dir)
	if err != nil {
		return fmt.Errorf("%w: %w", ErrFiles, err)
	}
	owner, known := info.Sys().(*syscall.Stat_t)
	if !info.IsDir() || !known || int(owner.Uid) != os.Getuid() || info.Mode().Perm()&0o077 != 0 {
		return fmt.Errorf("%w: %s must be a folder only your account can use", ErrFiles, dir)
	}
	return nil
}

// readPrivate reads a file this account owns that nobody else can write, never through a link.
func readPrivate(path string) ([]byte, error) {
	f, err := os.OpenFile(path, os.O_RDONLY|syscall.O_NOFOLLOW, 0) // #nosec G304 -- the client's own forward file
	if err != nil {
		return nil, err //nolint:wrapcheck // callers only test for absence
	}
	defer func() { _ = f.Close() }()
	info, err := f.Stat()
	if err != nil {
		return nil, fmt.Errorf("%w: %w", ErrFiles, err)
	}
	owner, known := info.Sys().(*syscall.Stat_t)
	if !info.Mode().IsRegular() || !known || int(owner.Uid) != os.Getuid() || info.Mode().Perm()&0o022 != 0 {
		return nil, fmt.Errorf("%w: %s is not a private file of yours", ErrFiles, path)
	}
	return io.ReadAll(io.LimitReader(f, maxStateFile))
}

// writePrivate replaces path with data (0600) atomically; it never follows a link.
func writePrivate(path string, data []byte) error {
	tmp := path + ".tmp" + strconv.Itoa(os.Getpid()) + "." + strconv.FormatUint(tmpCounter.Add(1), 10) // unique per write, so two writers never collide
	f, err := os.OpenFile(tmp, os.O_WRONLY|os.O_CREATE|os.O_EXCL|syscall.O_NOFOLLOW, 0o600)            // #nosec G304 -- the client's own forward file
	if err != nil {
		return fmt.Errorf("%w: %w", ErrFiles, err)
	}
	_, werr := f.Write(data)
	cerr := f.Close()
	if err = errors.Join(werr, cerr); err != nil {
		_ = os.Remove(tmp)
		return fmt.Errorf("%w: %w", ErrFiles, err)
	}
	if err = os.Rename(tmp, path); err != nil {
		_ = os.Remove(tmp)
		return fmt.Errorf("%w: %w", ErrFiles, err)
	}
	return nil
}

// Remove deletes a state file's companions (the error note, the lock) when a forward is over.
func removeAll(paths ...string) {
	for _, p := range paths {
		_ = os.Remove(p)
	}
}

func listNames(dir string) []string {
	entries, err := os.ReadDir(dir)
	if err != nil {
		return nil
	}
	names := make([]string, 0, len(entries))
	for _, e := range entries {
		if e.Type().IsRegular() {
			names = append(names, e.Name())
		}
	}
	return names
}

// AcquireLock takes the daemon's lock: it is held for as long as the process lives, so a state file whose lock is free names
// a dead forward (and a pid in it is never killed by mistake).
func AcquireLock(path string) (*os.File, error) {
	f, err := os.OpenFile(path, os.O_RDWR|os.O_CREATE|syscall.O_NOFOLLOW, 0o600) // #nosec G304 -- the client's own forward file
	if err != nil {
		return nil, fmt.Errorf("%w: %w", ErrFiles, err)
	}
	if err = syscall.Flock(int(f.Fd()), syscall.LOCK_EX|syscall.LOCK_NB); err != nil { // #nosec G115 -- a file descriptor
		_ = f.Close()
		return nil, fmt.Errorf("%w: %s is already forwarded from this machine", ErrFiles, path)
	}
	return f, nil
}

// LockHeld says whether a daemon holds the lock.
func LockHeld(path string) bool {
	f, err := os.OpenFile(path, os.O_RDONLY|syscall.O_NOFOLLOW, 0) // #nosec G304 -- the client's own forward file
	if err != nil {
		return false
	}
	defer func() { _ = f.Close() }()
	return syscall.Flock(int(f.Fd()), syscall.LOCK_SH|syscall.LOCK_NB) != nil // #nosec G115 -- a file descriptor
}

// awaitLockFree returns when nobody holds the lock at path any more, or when ctx ends.
func awaitLockFree(ctx context.Context, path string) {
	f, err := os.OpenFile(path, os.O_RDONLY|syscall.O_NOFOLLOW, 0) // #nosec G304 -- the client's own forward file
	if err != nil {
		return
	}
	defer func() { _ = f.Close() }()
	_ = lockwait.File(ctx, f, syscall.LOCK_SH)
}

// OpenLog opens a forward's log for the daemon's standard streams.
func OpenLog(path string) (*os.File, error) {
	f, err := os.OpenFile(path, os.O_WRONLY|os.O_CREATE|os.O_TRUNC|syscall.O_NOFOLLOW, 0o600) // #nosec G304 -- the client's own forward file
	if err != nil {
		return nil, fmt.Errorf("%w: %w", ErrFiles, err)
	}
	return f, nil
}

// Missing reports a file that is not there.
func Missing(err error) bool { return errors.Is(err, fs.ErrNotExist) }
