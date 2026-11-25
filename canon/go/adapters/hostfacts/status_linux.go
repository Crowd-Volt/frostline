package hostfacts

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"

	"golang.org/x/sys/unix"

	"frostline/domain/model"
	"frostline/internal/statelayout"
	"frostline/internal/strictjson"
)

const statusSessionLimit = 1 << 20

var errStatusSession = errors.New("untrusted host status session record")

// ErrStatusOwner means the named caller does not own the selected run.
var ErrStatusOwner = errors.New("device status is private to its owner")

// StatusSession is the host-owned portion of a legacy session. The run owner
// is read from the matching run's owner record, never a field in session.json.
type StatusSession struct {
	ID      string `json:"id"`
	Run     string `json:"run"`
	Device  string `json:"device"`
	State   string `json:"state"`
	BootID  string `json:"boot_id"`
	Variant string `json:"variant"`
	Owner   string `json:"-"`
	Raw     []byte `json:"-"` // the record as read, for the status domain's own decoding
	PID     int    `json:"supervisor_pid"`
}

// ReadStatusSession reads a bounded session and the corresponding run owner
// through one pinned state root. An absent session wraps os.ErrNotExist.
// A named team caller must match the run owner before any fields are returned.
func (h Host) ReadStatusSession(ctx context.Context, device, account string, uid, gid uint32) (StatusSession, error) {
	if !deviceRE.MatchString(device) {
		return StatusSession{}, errStatusSession
	}
	if !filepath.IsAbs(h.State) || filepath.Clean(h.State) != h.State || h.State == "/" {
		return StatusSession{}, errStatusSession
	}
	root, err := openControlDirectory(ctx, model.NewHostPath(h.State))
	if err != nil {
		return StatusSession{}, fmt.Errorf("pin registry: %w", err)
	}
	defer unix.Close(root) //nolint:errcheck // release pinned root
	agent := statelayout.AgentRoot("")
	name := filepath.Join(agent, "session.json")
	if device != "solo" {
		name = filepath.Join(agent, "devices", device, "session.json")
	}
	var session StatusSession
	raw, err := readStatusRecord(root, name, statusSessionLimit, uid, gid, &session)
	if err != nil {
		return StatusSession{}, err
	}
	session.Raw = raw
	if session.ID == "" || session.State == "" || session.PID < 0 || session.Device != device && (device != "solo" || session.Device != "") ||
		session.ID == "." || session.ID == ".." || strings.ContainsAny(session.ID, "/\x00") ||
		session.Run != filepath.Join(h.State, "runs", session.ID) {
		return StatusSession{}, errStatusSession
	}

	var owner struct {
		Name string `json:"owner"`
	}
	runOwner := filepath.Join("runs", session.ID, "owner.json")
	if _, err := readStatusRecord(root, runOwner, 4096, uid, gid, &owner); err != nil {
		if errors.Is(err, os.ErrNotExist) {
			if account != "" {
				return StatusSession{}, ErrStatusOwner
			}
			return session, nil // Single-user records may predate team ownership.
		}
		return StatusSession{}, err
	}
	if !ownerRE.MatchString(owner.Name) {
		return StatusSession{}, errStatusSession
	}
	if account != "" && owner.Name != account {
		return StatusSession{}, ErrStatusOwner
	}
	session.Owner = owner.Name
	return session, nil
}

func readStatusRecord(root int, name string, limit int64, uid, gid uint32, out any) ([]byte, error) {
	fd, err := unix.Openat2(root, name, &unix.OpenHow{
		Flags:   unix.O_RDONLY | unix.O_CLOEXEC | unix.O_NONBLOCK,
		Resolve: unix.RESOLVE_BENEATH | unix.RESOLVE_NO_SYMLINKS | unix.RESOLVE_NO_MAGICLINKS,
	})
	if err != nil {
		return nil, fmt.Errorf("open host status record: %w", err)
	}
	file := os.NewFile(uintptr(fd), name) //nolint:gosec // the successfully pinned descriptor
	if file == nil {
		_ = unix.Close(fd)
		return nil, errStatusSession
	}
	defer func() { _ = file.Close() }()
	var stat unix.Stat_t
	if statErr := unix.Fstat(fd, &stat); statErr != nil {
		return nil, fmt.Errorf("inspect host status record: %w", statErr)
	}
	// The installed service may write mode 0664 under its private group.
	if stat.Mode&unix.S_IFMT != unix.S_IFREG || stat.Uid != uid || stat.Nlink != 1 ||
		stat.Mode&0o002 != 0 || (stat.Mode&0o020 != 0 && stat.Gid != gid) {
		return nil, errStatusSession
	}
	raw, err := io.ReadAll(io.LimitReader(file, limit+1))
	if err != nil || int64(len(raw)) > limit || strictjson.Validate(raw) != nil || json.Unmarshal(raw, out) != nil {
		return nil, errStatusSession
	}
	return raw, nil
}
