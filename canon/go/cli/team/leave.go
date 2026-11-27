package team

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"time"
)

const (
	// leaveRounds bounds how often the member's devices are listed and taken down: a launch that was in flight when its
	// front ended shows up in a later list.
	leaveRounds = 3
	// leaveEmpty bounds the wait for the MCP unit's processes to be gone after SIGKILL.
	leaveEmpty = 5 * time.Second
	// mcpSlice is where systemd keeps the cgroups of the MCP brokers' units.
	mcpSlice = `system.slice/system-frostline\x2dmcp.slice`
)

var (
	leaveDevice  = regexp.MustCompile(`^[0-9A-Za-z][0-9A-Za-z-]{0,39}$`)    //nolint:gochecknoglobals // a compiled constant
	leaveSession = regexp.MustCompile(`^[0-9A-Za-z][0-9A-Za-z._-]{0,127}$`) //nolint:gochecknoglobals // a compiled constant
)

// liveDevice is a row of `frostline ps --json`.
type liveDevice struct {
	Device  string `json:"device"`
	Owner   string `json:"owner"`
	Session string `json:"session"`
}

// endMember ends everything a removed member still has running (REVIEW-1722 S1). Stopping the member's units is not
// enough: the MCP broker's unit has KillMode=process, so its session keepers and its devices' processes outlive a stop, and
// devices started over ssh were never in a unit. In order: the member's own frostline processes (keepers and every
// session's front, so that nothing of theirs acts any more), then each of their devices, `--keep` ones too, taken down by
// root so that mounts and records are cleaned up properly, then whatever is still in the broker's unit. The member has left
// the people group by now, so they cannot start anything new.
func (b *Box) endMember(ctx context.Context, a Account) error {
	if left := b.EndProcesses(a.UID); left > 0 {
		return fmt.Errorf("%w: %d of %s's frostline processes did not end; run `sudo frostline team remove %s` again", ErrTeam, left, a.Name, a.Name)
	}
	downErr := b.downDevices(ctx, a.Name)
	// systemd refuses to signal a unit it has forgotten, which is one with nothing left: the unit's cgroup is the check.
	unit := "frostline-mcp@" + a.Name + ".service"
	killErr := b.Run(ctx, "/usr/bin/systemctl", "kill", "--kill-whom=all", "--signal=SIGKILL", unit)
	if downErr != nil {
		return downErr
	}
	return b.emptyUnit(ctx, unit, killErr)
}

// emptyUnit waits for the processes of one of the MCP broker's units to be gone.
func (b *Box) emptyUnit(ctx context.Context, unit string, killErr error) error {
	root := b.CgroupDir
	if root == "" {
		root = "/sys/fs/cgroup"
	}
	procs := filepath.Join(root, mcpSlice, unit, "cgroup.procs")
	deadline := time.Now().Add(leaveEmpty)
	for {
		data, err := os.ReadFile(procs) // #nosec G304 -- a unit's cgroup file, named from a checked account
		if errors.Is(err, fs.ErrNotExist) || (err == nil && len(strings.TrimSpace(string(data))) == 0) {
			return nil
		}
		if err != nil {
			return fmt.Errorf("%w: cannot tell whether %s still has processes: %w", ErrTeam, unit, err)
		}
		if ctx.Err() != nil || time.Now().After(deadline) {
			return fmt.Errorf("%w: %s still has processes (%s)%s", ErrTeam, unit, strings.Join(strings.Fields(string(data)), " "), reason(killErr))
		}
		time.Sleep(50 * time.Millisecond)
	}
}

func reason(err error) string {
	if err == nil {
		return ""
	}
	return ": " + err.Error()
}

// downDevices takes down every live device name owns, naming each one's session, so a device another person starts on the
// same name meanwhile is left alone. A device that could not be taken down is an error, also when it is no longer listed.
func (b *Box) downDevices(ctx context.Context, name string) error {
	var failed []string
	for round := 0; ; round++ {
		live, err := b.devicesOf(ctx, name)
		if err != nil {
			return err
		}
		if len(live) == 0 {
			break
		}
		if round == leaveRounds {
			for _, d := range live {
				failed = append(failed, d.Device+" is still up")
			}
			break
		}
		for _, d := range live {
			if !leaveDevice.MatchString(d.Device) || !leaveSession.MatchString(d.Session) {
				return fmt.Errorf("%w: `frostline ps` lists a device of %s under a name this helper does not pass on (%q, %q); take it down by hand", ErrTeam, name, d.Device, d.Session)
			}
			out, derr := b.Output(ctx, b.Front, "--device", d.Device, "down", "--session", d.Session, "--why", "team remove "+name, "--json")
			if derr != nil {
				failed = append(failed, fmt.Sprintf("%s: %s", d.Device, lastLine(out, derr)))
			}
		}
		if len(failed) > 0 {
			break
		}
	}
	if len(failed) == 0 {
		return nil
	}
	return fmt.Errorf("%w: could not take down %s's devices (%s); see `sudo frostline ps`, then run `sudo frostline team remove %s` again",
		ErrTeam, name, strings.Join(failed, "; "), name)
}

func (b *Box) devicesOf(ctx context.Context, name string) ([]liveDevice, error) {
	out, err := b.Output(ctx, b.Front, "ps", "--json")
	if err != nil {
		return nil, fmt.Errorf("%w: cannot list %s's devices: %s", ErrTeam, name, lastLine(out, err))
	}
	var answer struct {
		Devices []liveDevice `json:"devices"`
		OK      bool         `json:"ok"`
	}
	if err = json.Unmarshal(out, &answer); err != nil || !answer.OK {
		return nil, fmt.Errorf("%w: cannot list %s's devices: `frostline ps` answered something unreadable", ErrTeam, name)
	}
	var own []liveDevice
	for _, d := range answer.Devices {
		if d.Owner == name {
			own = append(own, d)
		}
	}
	return own, nil
}

// lastLine is what a failed command said last, bounded, else its error.
func lastLine(out []byte, err error) string {
	lines := strings.Split(strings.TrimSpace(string(out)), "\n")
	last := lines[len(lines)-1]
	if last == "" {
		return err.Error()
	}
	return last[:min(len(last), 600)]
}
