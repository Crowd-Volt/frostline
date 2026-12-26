package hostfacts

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"strings"
	"syscall"
	"time"

	"frostline/adapters/ctrl"
	"frostline/adapters/ctrlchan"
	"frostline/domain/model"
	"frostline/internal/sampler"
)

const (
	controlPathFlag = 0x200000
)

// SupervisorPID is the process identity in a host-issued session record.
type SupervisorPID int32

// ControlEndpoint identifies an endpoint using only host-owned session data.
type ControlEndpoint struct {
	Root string
	Key  ctrl.SessionKey
	UID  uint32
	PID  SupervisorPID
	Ino  uint64 // the supervisor's pidfs inode (supervisor_ino): with PID, the channel's name
}

// ErrControlPeer means a host record or a device file did not match what the core expects.
var ErrControlPeer = errors.New("untrusted device control endpoint")

// Dial attaches a connection on the core's control channel to the session's supervisor, named by its pid and pidfs inode
// (ctrlchan): holding the channel is the authentication, so there is no endpoint to pin and no peer to read in /proc.
func (e ControlEndpoint) Dial(ctx context.Context) (net.Conn, error) {
	if e.PID <= 0 || e.Ino == 0 {
		return nil, ErrControlPeer
	}
	channels := ctrlchan.Core()
	if channels == nil {
		return nil, ctrlchan.ErrNoChannel
	}
	conn, err := channels.Dial(ctx, ctrlchan.ID{PID: int32(e.PID), Ino: e.Ino})
	if err != nil {
		return nil, fmt.Errorf("connect device control: %w", err)
	}
	return conn, nil
}

// supervisorReachWait is how long SupervisorReached looks for a channel the core does not hold yet: the step that started the
// supervisor returns it at its own end, which a loaded box can hold up. A channel that is there is seen at once.
const supervisorReachWait = 2 * time.Second

// SupervisorReached says whether this core holds the control channel of the supervisor a session record names. Without it nothing on
// the device answers: no look, no tap, no live view. True in a process that keeps no channels, which cannot know, and for a call that
// ended while it looked: a cut off look is no answer, and what the call writes next fails by itself.
func SupervisorReached(ctx context.Context, record []byte) bool {
	channels := ctrlchan.Core()
	var rec struct {
		PID int32  `json:"supervisor_pid"`
		Ino uint64 `json:"supervisor_ino"`
	}
	if channels == nil {
		return true
	}
	if json.Unmarshal(record, &rec) != nil || rec.PID <= 0 || rec.Ino == 0 {
		return false
	}
	bounded, cancel := context.WithTimeout(ctx, supervisorReachWait)
	defer cancel()
	err := sampler.Until(bounded, sampler.Retry, 20*time.Millisecond, func(context.Context) (bool, error) {
		return channels.Holds(ctrlchan.ID{PID: rec.PID, Ino: rec.Ino}), nil
	})
	return err == nil || ctx.Err() != nil
}

func openControlDirectory(ctx context.Context, root model.HostPath) (int, error) {
	absolute := root.Path()
	if !strings.HasPrefix(absolute, "/") || absolute == "/" {
		return -1, fmt.Errorf("pin control directory: %w", errOutsideState)
	}
	flags := controlPathFlag | syscall.O_DIRECTORY | syscall.O_NOFOLLOW | syscall.O_CLOEXEC
	fd, err := syscall.Open("/", flags, 0)
	if err != nil {
		return -1, fmt.Errorf("open control root: %w", err)
	}
	for part := range strings.SplitSeq(absolute[1:], "/") {
		if ctxErr := ctx.Err(); ctxErr != nil {
			_ = syscall.Close(fd)
			return -1, fmt.Errorf("pin control directory: %w", ctxErr)
		}
		next, openErr := syscall.Openat(fd, part, flags, 0)
		_ = syscall.Close(fd)
		if openErr != nil {
			return -1, fmt.Errorf("pin control directory: %w", openErr)
		}
		fd = next
	}
	return fd, nil
}
