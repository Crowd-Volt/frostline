package brokercmd

// What the type check keeps for the whole account, in its runtime folder: how many checkers run at once, and which causes
// of a check that could not be made were already logged.

import (
	"context"
	"crypto/sha256"
	"errors"
	"fmt"
	"log/syslog"
	"os"
	"path/filepath"
	"regexp"
	"time"

	"golang.org/x/sys/unix"

	"frostline/session"
)

const (
	// checkers is how many type checks of one account run at once: each may take 512 MiB and two CPUs.
	checkers = 2
)

// placeWait bounds the wait for a place. The broker gives the whole command 15 s, and a check itself under 3. A test that
// counts checkers at once raises it: it measures the places, not how fast a loaded box runs the checks.
var placeWait = 5 * time.Second

var (
	errPlaces = errors.New("two checks are already running for this account")
	errFolder = errors.New("the account has no runtime folder (XDG_RUNTIME_DIR)")
)

// takePlace locks one of the account's checker places in folder, waiting up to wait. release gives it back. It blocks on
// every place at once: a place that comes free after another was taken, or after the wait, is given straight back.
func takePlace(ctx context.Context, folder string, wait time.Duration) (release func(), err error) {
	if folder == "" {
		return nil, errFolder
	}
	bounded, cancel := context.WithTimeout(ctx, wait)
	defer cancel()
	var files [checkers]*os.File
	for place := range files {
		files[place], err = os.OpenFile(filepath.Join(folder, fmt.Sprintf("frostline-typecheck-%d.lock", place)), // #nosec G304 -- the account's own runtime folder
			os.O_RDWR|os.O_CREATE|unix.O_NOFOLLOW, 0o600)
		if err != nil {
			for _, open := range files[:place] {
				err = errors.Join(err, open.Close())
			}
			return nil, fmt.Errorf("a checker place: %w", err)
		}
	}
	taken, over := make(chan *os.File), make(chan struct{})
	defer close(over)
	for _, file := range files {
		go func() {
			if unix.Flock(int(file.Fd()), unix.LOCK_EX) == nil { // #nosec G115 -- a descriptor
				select {
				case taken <- file:
					return
				case <-over:
				}
			}
			_ = file.Close() // closing it releases the lock
		}()
	}
	select {
	case file := <-taken:
		return func() { _ = file.Close() }, nil
	case <-bounded.Done():
		return nil, errPlaces
	}
}

// WarmSeat takes, without waiting, one of the account's checkers seats for a warm checker's life (typecheck.Warm.Seat): an
// account keeps at most checkers compilers resident however many sessions it opens, and a session past them checks cold
// The seats are locks in folder, the account's runtime folder; the lock is this process's, so a session that
// ends frees its seat with it.
func WarmSeat(folder string) func() (release func(), ok bool) {
	return func() (func(), bool) {
		if folder == "" {
			return nil, false
		}
		for seat := range checkers {
			file, err := os.OpenFile(filepath.Join(folder, fmt.Sprintf("frostline-typecheck-warm-%d.lock", seat)), // #nosec G304 -- the account's own runtime folder
				os.O_RDWR|os.O_CREATE|unix.O_NOFOLLOW, 0o600)
			if err != nil {
				return nil, false
			}
			if unix.Flock(int(file.Fd()), unix.LOCK_EX|unix.LOCK_NB) == nil { // #nosec G115 -- a descriptor
				return func() { _ = file.Close() }, true // closing it releases the lock
			}
			_ = file.Close()
		}
		return nil, false
	}
}

var numbers = regexp.MustCompile(`[0-9]+`)

// sayAgain is how long a logged cause stays unsaid. A runtime folder is cleared sooner, at logout or a reboot.
const sayAgain = 24 * time.Hour

// markFolder is where the account remembers what it logged: its runtime folder, or without one (the check cannot be made
// then either) its state folder, so that every unchecked script does not log the same line.
func markFolder(runtimeFolder string) string {
	if runtimeFolder != "" {
		return runtimeFolder
	}
	state, err := session.State(os.Getenv)
	if err != nil {
		return os.DevNull // no mark can be kept under it: the line is said every time, which beats not at all
	}
	return state
}

// noteUnchecked logs why a script ran unchecked, once per cause a day, as folder remembers it: a box that never checks
// must not be silent about it.
func noteUnchecked(folder, reason string, log func(string) error) {
	cause := sha256.Sum256([]byte(numbers.ReplaceAllString(reason, "#"))) // a unit name or a size is not another cause
	said := filepath.Join(folder, fmt.Sprintf("frostline-typecheck-said-%x", cause[:6]))
	if mark, err := os.Lstat(said); err == nil && time.Since(mark.ModTime()) < sayAgain {
		return
	}
	if log("the type check is unavailable, so scripts run unchecked: "+reason) != nil {
		return // not said: the next one tries again
	}
	_ = os.WriteFile(said, nil, 0o600) // a lost mark only repeats the line
}

func toSystemLog(line string) (err error) {
	writer, err := syslog.New(syslog.LOG_WARNING|syslog.LOG_USER, "frostline")
	if err != nil {
		return fmt.Errorf("reach the system log: %w", err)
	}
	defer func() { err = errors.Join(err, writer.Close()) }()
	if err = writer.Warning(line); err != nil {
		return fmt.Errorf("write the system log: %w", err)
	}
	return nil
}
