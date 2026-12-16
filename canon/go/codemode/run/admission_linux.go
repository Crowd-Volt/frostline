//go:build linux

package run

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"sync"
	"syscall"
	"time"

	"golang.org/x/sys/unix"

	"frostline/internal/sampler"
)

// PolicyFile is root's Code Mode switch: no file is on; `off` turns it off (`--no-code-mode` at install writes it).
const PolicyFile = "/etc/frostline/run"

// Policy is frostline_run.policy_status, as the front sees the host (outside the account's namespace, where root is uid 0):
// whether Code Mode runs here, and why.
func Policy(path string) (allowed bool, reason string) {
	info, err := os.Lstat(path)
	if errors.Is(err, os.ErrNotExist) {
		return true, "enabled by default (requires a contained worker)"
	}
	if err != nil {
		return false, fmt.Sprintf("cannot stat %s: %v", path, err)
	}
	parent, err := os.Lstat(filepath.Dir(path))
	if err != nil || !parent.IsDir() || !rootOwned(parent) || parent.Mode().Perm()&0o022 != 0 {
		return false, filepath.Dir(path) + " must be a protected root-owned directory"
	}
	if !info.Mode().IsRegular() {
		return false, path + " must be a regular file, not a symlink"
	}
	if !rootOwned(info) || info.Mode().Perm()&0o022 != 0 {
		return false, path + " must be root-owned and not group/world-writable"
	}
	raw, err := os.ReadFile(path) // #nosec G304 -- root's policy file, checked above
	if err != nil {
		return false, fmt.Sprintf("cannot read %s: %v", path, err)
	}
	return policyValue(path, raw)
}

// policyValue reads the policy file's words: `on goru` turns Code Mode on, an off word or anything else turns it off.
func policyValue(path string, raw []byte) (allowed bool, reason string) {
	switch value := strings.ToLower(strings.TrimSpace(string(raw))); value {
	case "on goru":
		return true, "enabled by " + path
	case "off", "0", "false", "no", "disabled":
		return false, "disabled by " + path
	default:
		return false, fmt.Sprintf("unrecognized value %q in %s (expected on goru or off)", value[:min(len(value), 32)], path)
	}
}

func rootOwned(info os.FileInfo) bool {
	st, ok := info.Sys().(*syscall.Stat_t)
	return ok && st.Uid == 0
}

// StateDir is the run's own state folder (frostline_run.state_dir): XDG_STATE_HOME/frostline, else ~/.local/state/frostline.
func StateDir() (string, error) {
	base := os.Getenv("XDG_STATE_HOME")
	if base == "" {
		home, err := os.UserHomeDir()
		if err != nil {
			return "", err
		}
		base = filepath.Join(home, ".local", "state")
	}
	dir := filepath.Join(base, "frostline")
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return "", err
	}
	return dir, os.Chmod(dir, 0o700) // #nosec G302 -- a folder: its owner's search bit
}

var unsafeKey = regexp.MustCompile(`[^A-Za-z0-9._-]`)

// DeviceKey is a device's file-name key: a readable prefix and a hash, so two names never share a lock (frostline_run.device_key).
func DeviceKey(device string) string {
	if device == "" {
		device = "default"
	}
	sum := sha256.Sum256([]byte(device))
	prefix := unsafeKey.ReplaceAllString(device, "_")
	return prefix[:min(len(prefix), 40)] + "-" + hex.EncodeToString(sum[:])[:8]
}

// Holder is who holds a device's run lock: its record, readable by the busy answers of other runs.
type Holder struct {
	RunID   string  `json:"run_id"`
	Session string  `json:"session"`
	Started float64 `json:"started"`
	PID     int     `json:"pid"`
}

// Locks are one run's locks: its device's (one run per account and device) and one of the account's run slots.
type Locks struct {
	info  string
	runID string
	fds   []int
	mu    sync.Mutex
}

// Release lets the locks go; idempotent and safe from any goroutine.
func (l *Locks) Release() {
	l.mu.Lock()
	defer l.mu.Unlock()
	if len(l.fds) == 0 {
		return
	}
	var held Holder
	if raw, err := os.ReadFile(l.info); err == nil && json.Unmarshal(raw, &held) == nil && held.RunID == l.runID { // #nosec G304 -- the run's own record
		_ = os.Remove(l.info)
	}
	for _, fd := range l.fds {
		_ = unix.Close(fd)
	}
	l.fds = nil
}

// Busy says why a run could not take its locks: the device's holder, or the account's run ceiling.
type Busy struct {
	Holder  *Holder
	Ceiling int
}

// Acquire takes the device's lock and an account run slot (frostline_run.acquire_run_locks): (locks, nil) once the device is
// free and the account is under its ceiling, else (nil, why) after waiting up to wait for it. devicesUp is asked only when the
// first slot is taken: the ceiling is one more run than it says. lent is the nonce under which the run holding this device's
// lock lends it to this one (fl.each): then only a slot is taken, and the lend record must name the holder's process.
func Acquire(ctx context.Context, admission *Admission) (*Locks, *Busy) {
	key := DeviceKey(admission.Device)
	lockPath, info := filepath.Join(admission.State, "run-dev-"+key+".lock"), filepath.Join(admission.State, "run-dev-"+key+".json")
	lend := filepath.Join(admission.State, "run-dev-"+key+".lend")
	count := 0
	var locks *Locks
	var busy *Busy
	try := func(context.Context) (bool, error) {
		deviceFD := tryLock(lockPath)
		lent := false
		if deviceFD < 0 && admission.Lent != "" {
			lender, holder := readHolder(lend), readHolder(info)
			lent = lender != nil && holder != nil && lender.RunID == admission.Lent && lender.PID == holder.PID
		}
		if deviceFD < 0 && !lent {
			busy = &Busy{Holder: readHolder(info)}
			return false, nil
		}
		slots := max(1, count)
		for k := 0; k < slots; k++ {
			slot := tryLock(filepath.Join(admission.State, fmt.Sprintf("run-slot-%d.lock", k)))
			if slot < 0 && k == 0 && count == 0 {
				count = max(1, admission.DevicesUp()) + 1
				slots = count
			}
			if slot >= 0 {
				locks = holdDevice(deviceFD, slot, info, admission.RunID, admission.Session)
				return true, nil
			}
		}
		if deviceFD >= 0 {
			_ = unix.Close(deviceFD)
		}
		busy = &Busy{Ceiling: slots}
		return false, nil
	}
	if done, _ := try(ctx); done || admission.Wait <= 0 {
		return locks, busy
	}
	waiting, cancel := context.WithTimeout(ctx, admission.Wait)
	defer cancel()
	_ = sampler.Until(waiting, sampler.Retry, 50*time.Millisecond, try)
	if locks != nil {
		return locks, nil
	}
	return nil, busy
}

// Admission is what a run asks of Acquire.
type Admission struct {
	DevicesUp func() int
	State     string
	Device    string
	RunID     string
	Session   string
	Lent      string
	Wait      time.Duration
}

func tryLock(path string) int {
	fd, err := unix.Open(path, unix.O_WRONLY|unix.O_CREAT|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0o600)
	if err != nil {
		return -1
	}
	if unix.Flock(fd, unix.LOCK_EX|unix.LOCK_NB) != nil {
		_ = unix.Close(fd)
		return -1
	}
	return fd
}

// readHolder is the holder's record, or nil when it is missing, unreadable or its process is gone.
func readHolder(path string) *Holder {
	raw, err := os.ReadFile(path) // #nosec G304 -- a run's own small record in the state folder
	if err != nil || len(raw) > 1024 {
		return nil
	}
	var held Holder
	if json.Unmarshal(raw, &held) != nil || held.PID <= 0 || unix.Kill(held.PID, 0) != nil {
		return nil
	}
	return &held
}

// writeRecord writes a small record whole: never through a link, mode 0600, replaced in one step.
func writeRecord(path string, record []byte) error {
	tmp := fmt.Sprintf("%s.%d.tmp", path, os.Getpid())
	fd, err := unix.Open(tmp, unix.O_WRONLY|unix.O_CREAT|unix.O_TRUNC|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0o600)
	if err != nil {
		return err
	}
	_, err = unix.Write(fd, record)
	if cerr := unix.Close(fd); err == nil {
		err = cerr
	}
	if err != nil {
		_ = os.Remove(tmp)
		return err
	}
	return os.Rename(tmp, path)
}
