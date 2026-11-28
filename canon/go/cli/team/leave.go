package team

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"maps"
	"regexp"
	"slices"
	"strings"
)

const (
	// leaveRounds bounds how often the member's devices are listed and taken down: a launch that was in flight when its
	// front ended shows up in a later list.
	leaveRounds = 3
)

var (
	leaveDevice  = regexp.MustCompile(`^[0-9A-Za-z][0-9A-Za-z-]{0,39}$`)    //nolint:gochecknoglobals // a compiled constant
	leaveSession = regexp.MustCompile(`^[0-9A-Za-z][0-9A-Za-z._-]{0,127}$`) //nolint:gochecknoglobals // a compiled constant
)

// liveDevice is a row of `frostline devices --all --json`.
type liveDevice struct {
	Device  string `json:"device"`
	Owner   string `json:"owner"`
	Session string `json:"session"`
	State   string `json:"state"`
}

// leftNothing reports whether a `down` that answered with an error still left nothing running and nothing mounted: the
// record of a device whose runner died earlier answers that way, because its run can no longer be verified.
func leftNothing(out []byte) bool {
	var answer struct {
		Leftover  *[]json.RawMessage `json:"leftover"`
		Resources struct {
			RuntimeStopped *bool  `json:"runtime_stopped"`
			PrivateMounts  string `json:"private_mounts"`
		} `json:"shutdown_resources"`
	}
	lines := strings.Split(strings.TrimSpace(string(out)), "\n")
	if json.Unmarshal([]byte(lines[len(lines)-1]), &answer) != nil {
		return false
	}
	return answer.Leftover != nil && len(*answer.Leftover) == 0 && answer.Resources.PrivateMounts == "clean" &&
		answer.Resources.RuntimeStopped != nil && *answer.Resources.RuntimeStopped
}

// endMember ends everything a removed member still has running. Stopping the member's units ended their MCP broker's
// processes, but a session keeper runs in a scope of the member's own manager, sessions started over ssh were never in a
// unit, and a served call and what it leaves behind are the service user's. In order: the member's own frostline processes
// (keepers and every session's front, so that nothing of theirs acts any more); the member's served slice, killed whole
// (a call in flight, also one that ignores SIGTERM or has detached a supervisor); each of their devices, `--keep` ones
// too, taken down by root so that mounts and records are cleaned up properly; a check that nothing is left in the slice;
// and the slice itself with its limits (dropServedSlice). The member has left the people group by now, so they cannot start anything new.
func (b *Box) endMember(ctx context.Context, a Account) error {
	if left := b.EndProcesses(a.UID); left > 0 {
		return fmt.Errorf("%w: %d of %s's frostline processes did not end; run `sudo frostline team remove %s` again", ErrTeam, left, a.Name, a.Name)
	}
	slice, err := b.servedSlice(a.UID)
	if err != nil {
		return err
	}
	if err = killCgroup(slice); err != nil {
		return fmt.Errorf("%w: end %s's served calls: %w; run `sudo frostline team remove %s` again", ErrTeam, a.Name, err, a.Name)
	}
	downed := b.downDevices(ctx, a.Name)
	if err = b.emptied(ctx, slice); err != nil {
		err = fmt.Errorf("%w: %s's served calls did not end: %w; run `sudo frostline team remove %s` again", ErrTeam, a.Name, err, a.Name)
	}
	if ended := errors.Join(downed, err); ended != nil {
		return ended
	}
	// Last, and only when nothing of the member's is left: the empty slice and its limits go too.
	if err = b.dropServedSlice(ctx, a.UID); err != nil {
		return fmt.Errorf("%w; run `sudo frostline team remove %s` again", err, a.Name)
	}
	return nil
}

// downDevices takes down every device name owns that is not ended, an orphaned one too (`ps` does not list those),
// naming each one's session, so a device another person starts on the same name meanwhile is left alone. A `down` that
// fails is tried again in the next round: the first one of a device whose supervisor died reaps its processes and can
// still answer with an error. An orphaned record stays after its `down`, so a session is done once a `down` of it
// succeeded. A session whose `down` never succeeded is an error, also when it is no longer listed.
func (b *Box) downDevices(ctx context.Context, name string) error {
	done := map[string]bool{}     // session -> nothing of it is left
	failed := map[string]string{} // session -> what its last `down` said
	for round := 0; ; round++ {
		listed, err := b.devicesOf(ctx, name)
		if err != nil {
			return err
		}
		live := slices.DeleteFunc(listed, func(d liveDevice) bool { return done[d.Session] })
		if len(live) == 0 {
			break
		}
		if round == leaveRounds {
			for _, d := range live {
				if failed[d.Session] == "" {
					failed[d.Session] = d.Device + " is still " + d.State
				}
			}
			break
		}
		for _, d := range live {
			if !leaveDevice.MatchString(d.Device) || !leaveSession.MatchString(d.Session) {
				return fmt.Errorf("%w: `frostline devices` lists a device of %s under a name this helper does not pass on (%q, %q); take it down by hand", ErrTeam, name, d.Device, d.Session)
			}
			out, derr := b.Output(ctx, b.Front, "--device", d.Device, "down", "--session", d.Session, "--why", "team remove "+name, "--json")
			if derr == nil || leftNothing(out) {
				done[d.Session] = true
				delete(failed, d.Session)
			} else {
				failed[d.Session] = fmt.Sprintf("%s: %s", d.Device, lastLine(out, derr))
			}
		}
	}
	if len(failed) == 0 {
		return nil
	}
	return fmt.Errorf("%w: could not take down %s's devices (%s); see `sudo frostline devices --all` (mounts that remain go with a reboot), then run `sudo frostline team remove %s` again",
		ErrTeam, name, strings.Join(slices.Sorted(maps.Values(failed)), "; "), name)
}

func (b *Box) devicesOf(ctx context.Context, name string) ([]liveDevice, error) {
	out, err := b.Output(ctx, b.Front, "devices", "--all", "--json")
	if err != nil {
		return nil, fmt.Errorf("%w: cannot list %s's devices: %s", ErrTeam, name, lastLine(out, err))
	}
	var answer struct {
		Devices []liveDevice `json:"devices"`
		OK      bool         `json:"ok"`
	}
	if err = json.Unmarshal(out, &answer); err != nil || !answer.OK {
		return nil, fmt.Errorf("%w: cannot list %s's devices: `frostline devices` answered something unreadable", ErrTeam, name)
	}
	var own []liveDevice
	for _, d := range answer.Devices {
		if d.Owner == name && d.State != "ended" && d.State != "failed" {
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
