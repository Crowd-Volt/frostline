package serve

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"os"
	"sync"
	"syscall"
	"time"
	"unicode/utf8"

	"frostline/api/https"
)

const (
	auditFile = "audit.jsonl"
	auditOld  = "audit.jsonl.1"
	// auditRotate is the size at which the log moves to audit.jsonl.1 (replacing the one before), so the log is bounded at
	// twice this per member (ruling 36).
	auditRotate = 16 << 20
	auditField  = 64
)

// ErrAudit reports an audit log that is not private to this account or cannot be opened.
var ErrAudit = errors.New("serve: the audit log is not private or not writable")

// Audit appends one JSON line per finished call or blob request to dir/audit.jsonl: when, token name, route, verb, device,
// outcome, exit and milliseconds, and for a blob request its sha, range and bytes. It never writes arguments, typed text, file names or a secret. The file and directory are this
// account's alone (0600 in 0700); a symlink in place of the file is refused. A failed write is counted and logged, never
// blocks or fails the call; Dropped reports how many lines were lost.
type Audit struct {
	log     *slog.Logger
	f       *os.File
	dir     string
	size    int64
	dropped uint64
	mu      sync.Mutex
	closed  bool
}

// OpenAudit opens the log in dir, which must exist, be private and be owned by this account.
func OpenAudit(dir string, log *slog.Logger) (*Audit, error) {
	if err := private(dir, true); err != nil {
		return nil, fmt.Errorf("%w: %w", ErrAudit, err)
	}
	a := &Audit{dir: dir, log: log}
	if err := a.open(); err != nil {
		return nil, err
	}
	return a, nil
}

func (a *Audit) open() error {
	path := a.dir + "/" + auditFile
	f, err := os.OpenFile(path, os.O_WRONLY|os.O_APPEND|os.O_CREATE|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0o600) //nolint:gosec // the member's own log
	if err != nil {
		return fmt.Errorf("%w: %w", ErrAudit, err)
	}
	info, err := f.Stat()
	if err != nil || info == nil {
		_ = f.Close()
		return fmt.Errorf("%w: %w", ErrAudit, err)
	}
	if !info.Mode().IsRegular() {
		_ = f.Close()
		return fmt.Errorf("%w: not a regular file", ErrAudit)
	}
	if err = privateInfo(path, info, false); err != nil {
		_ = f.Close()
		return fmt.Errorf("%w: %w", ErrAudit, err)
	}
	a.f, a.size = f, info.Size()
	return nil
}

type auditLine struct {
	At      string `json:"at"`
	Token   string `json:"token"`
	Route   string `json:"route"`
	Verb    string `json:"verb"`
	Device  string `json:"device"`
	Outcome string `json:"outcome"`
	Sha     string `json:"sha,omitempty"`
	Range   string `json:"range,omitempty"`
	Exit    int    `json:"exit"`
	MS      int64  `json:"ms"`
	Bytes   int64  `json:"bytes,omitempty"`
	Repeats int    `json:"repeats,omitempty"`
}

// Record appends the event.
func (a *Audit) Record(ev *https.Event) {
	line, err := json.Marshal(auditLine{At: ev.At.UTC().Format(time.RFC3339Nano), Token: clip(string(ev.Token)), Route: clip(ev.Route),
		Verb: clip(string(ev.Verb)), Device: clip(string(ev.Device)), Outcome: clip(ev.Outcome), Exit: ev.Exit, MS: ev.Elapsed.Milliseconds(),
		Sha: clip(ev.Sha), Range: clip(ev.Range), Bytes: ev.Bytes, Repeats: ev.Repeats})
	if err == nil {
		err = a.append(append(line, '\n'))
	}
	if err != nil {
		a.fail(err)
	}
}

func (a *Audit) append(line []byte) error {
	a.mu.Lock()
	defer a.mu.Unlock()
	if a.f == nil {
		if a.closed {
			return ErrAudit
		}
		if err := a.open(); err != nil { // a failed rotation left no file: the next line tries again
			return err
		}
	}
	if a.size+int64(len(line)) > auditRotate {
		if err := a.rotate(); err != nil {
			return err
		}
	}
	n, err := a.f.Write(line)
	a.size += int64(n)
	if err != nil {
		return fmt.Errorf("serve: audit write: %w", err)
	}
	return nil
}

// rotate moves the full log to audit.jsonl.1 and starts a new one, under a.mu.
func (a *Audit) rotate() error {
	if err := a.f.Close(); err != nil {
		a.f = nil
		return fmt.Errorf("serve: audit close: %w", err)
	}
	a.f = nil
	if err := os.Rename(a.dir+"/"+auditFile, a.dir+"/"+auditOld); err != nil {
		return fmt.Errorf("serve: audit rotate: %w", err)
	}
	return a.open()
}

// fail counts a lost line and logs when the count reaches a power of two, so a full disk does not flood the journal.
func (a *Audit) fail(err error) {
	a.mu.Lock()
	a.dropped++
	n := a.dropped
	a.mu.Unlock()
	if n&(n-1) == 0 && a.log != nil {
		a.log.ErrorContext(context.Background(), "audit line lost", "lost", n, "err", err)
	}
}

// Dropped is the number of lines that could not be written.
func (a *Audit) Dropped() uint64 {
	a.mu.Lock()
	defer a.mu.Unlock()
	return a.dropped
}

// Close closes the log.
func (a *Audit) Close() error {
	a.mu.Lock()
	defer a.mu.Unlock()
	a.closed = true
	if a.f == nil {
		return nil
	}
	err := a.f.Close()
	a.f = nil
	if err != nil {
		return fmt.Errorf("serve: audit close: %w", err)
	}
	return nil
}

// clip bounds a name to auditField bytes at a rune boundary.
func clip(s string) string {
	if len(s) <= auditField {
		return s
	}
	s = s[:auditField]
	for !utf8.ValidString(s) {
		s = s[:len(s)-1]
	}
	return s
}
