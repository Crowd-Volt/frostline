package conditions

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"time"

	"golang.org/x/sys/unix"

	"frostline/adapters/hostfacts"
	"frostline/adapters/pyruntime"
	"frostline/domain/conditions"
	"frostline/domain/model"
	"frostline/internal/devicecg"
	"frostline/internal/events"
	"frostline/internal/sampler"
	"frostline/ports"
)

const (
	// answerWait bounds a keeper's answer to a request: two leases, a CPU cap and a start on a busy box.
	answerWait = 45 * time.Second
	// startWait is how long after a request a keeper that was ending may take to be gone.
	startWait = 500 * time.Millisecond
	ownFile   = "presets.json"
	ownMax    = 100
)

// Host is ports.DeviceConditions on this box: it writes a device's request and starts the device's keeper.
type Host struct {
	Owners hostfacts.StateBook
	State  string
	Kit    string
	UID    uint32
}

var _ ports.DeviceConditions = (*Host)(nil)

func (h *Host) find(ctx context.Context, device model.DeviceID) (hostfacts.ConditionedDevice, string, error) {
	found, err := hostfacts.ReadConditionedDevice(ctx, h.State, h.UID, device, h.Owners)
	return found, Folder(h.State, string(device)), err //nolint:wrapcheck // the read's own class
}

// Now is what the device's keeper last wrote. A record of a keeper that is gone, or of the device's last session, is not in force.
func (h *Host) Now(ctx context.Context, device model.DeviceID) (ports.ConditionsNow, error) {
	found, folder, err := h.find(ctx, device)
	if err != nil {
		return ports.ConditionsNow{}, err
	}
	now, err := readDoc[Now](folder, nowFile)
	if errors.Is(err, fs.ErrNotExist) {
		return ports.ConditionsNow{}, nil
	}
	if err != nil {
		return ports.ConditionsNow{}, err
	}
	want, err := readDoc[Want](folder, wantFile)
	if err != nil || want.Unit != found.Unit { // the last session of a device of this name
		return ports.ConditionsNow{}, nil //nolint:nilerr // nothing is in force
	}
	out := answer(&now)
	out.CPUPercent = capRead(found.Cgroup).percent
	if now.Preset != nil && !active(ctx, folder) {
		out.Preset, out.Outside, out.Refused, out.Ports = nil, nil, nil, nil
		out.Ended = "the process that kept the conditions ended"
	}
	return out, nil
}

func answer(now *Now) ports.ConditionsNow {
	return ports.ConditionsNow{Since: now.Since, Preset: now.Preset, Ended: now.Ended, Outside: now.Outside, Refused: now.Refused, Ports: now.Ports,
		Carried: ports.ConditionsCarried(now.Carried), Seed: now.Seed, CPUPercent: now.CPUPercent}
}

func active(ctx context.Context, folder string) bool {
	return system(ctx, "is-active", "--quiet", KeeperUnit(folder)) == nil
}

// Set writes the request and waits for the keeper's answer to it, starting the keeper when none runs.
func (h *Host) Set(ctx context.Context, device model.DeviceID, preset *conditions.Preset, seed uint64) (ports.ConditionsNow, error) {
	found, folder, err := h.find(ctx, device)
	if err != nil {
		return ports.ConditionsNow{}, err
	}
	if err = os.MkdirAll(folder, 0o700); err != nil {
		return ports.ConditionsNow{}, fmt.Errorf("the conditions folder: %w", err)
	}
	lock, err := os.OpenFile(filepath.Join(folder, "lock"), os.O_CREATE|os.O_RDWR|unix.O_NOFOLLOW, 0o600) // #nosec G304 -- the account's own state folder
	if err != nil {
		return ports.ConditionsNow{}, fmt.Errorf("the conditions lock: %w", err)
	}
	defer func() { _ = lock.Close() }()
	if err = unix.Flock(int(lock.Fd()), unix.LOCK_EX); err != nil { //nolint:gosec // a descriptor
		return ports.ConditionsNow{}, fmt.Errorf("the conditions lock: %w", err)
	}
	if preset == nil && !active(ctx, folder) { // nothing is held; a cap nobody holds is taken away all the same
		if capRead(found.Cgroup).percent > 0 {
			if failed := capCPU(ctx, found.Unit, found.Cgroup, 0); failed != nil {
				return ports.ConditionsNow{}, failed
			}
		}
		_ = os.Remove(filepath.Join(folder, nowFile))
		return ports.ConditionsNow{}, nil
	}
	var id [8]byte
	_, _ = rand.Read(id[:])
	want := Want{ID: hex.EncodeToString(id[:]), Device: string(device), Unit: found.Unit, Cgroup: found.Cgroup, Space: found.Space,
		Names: found.Names, Seed: seed, Scale: found.Scale, Off: preset == nil}
	if preset != nil {
		want.Preset = *preset
	}
	watch, err := events.WatchPath(folder, events.FilesMade)
	if err != nil {
		return ports.ConditionsNow{}, err //nolint:wrapcheck // it names the folder
	}
	defer watch.Close()
	if failed := writeDoc(folder, wantFile, want); failed != nil {
		return ports.ConditionsNow{}, failed
	}
	return h.wait(ctx, folder, &want, watch)
}

func (h *Host) wait(ctx context.Context, folder string, want *Want, watch *events.Watch) (ports.ConditionsNow, error) {
	ctx, cancel := context.WithTimeout(ctx, answerWait)
	defer cancel()
	var out ports.ConditionsNow
	err := sampler.Wake(ctx, sampler.ConditionsKept, startWait, watch.Changes, func(ctx context.Context) (bool, error) {
		now, err := readDoc[Now](folder, nowFile)
		if err == nil && now.ID == want.ID {
			if now.Error != "" {
				return true, &ports.ErrConditionsNotMet{Why: now.Error}
			}
			out = answer(&now)
			return true, nil
		}
		if !active(ctx, folder) { // none runs, or it was ending as the request was written
			return false, h.start(ctx, folder, want.Unit)
		}
		return false, nil
	})
	if errors.Is(err, context.DeadlineExceeded) {
		return out, &ports.ErrConditionsNotMet{Why: "the process that keeps the conditions did not answer in time"}
	}
	return out, err //nolint:wrapcheck // one of the two above, or the start's own
}

// start runs the keeper in a unit of the account's own manager, beside the device in the devices' slice (so it is no part of what it
// caps), bound to the device's launch unit. The launcher's `enter` puts it in the account's device namespace, as it does the kit's
// other tools; ExecStopPost runs however the keeper ended, SIGKILL included.
func (h *Host) start(ctx context.Context, folder, unit string) error {
	tool := pyruntime.ConditionsUnit(h.Kit)
	args := []string{"--user", "--quiet", "--collect", "--unit=" + KeeperUnit(folder), "--slice=" + devicecg.Slice,
		"--description=Frostline conditions of a device", "--property=BindsTo=" + unit, "--property=After=" + unit,
		"--property=ExecStopPost=" + strings.Join(append(slices.Clone(tool), "release", folder), " "),
		"--property=TimeoutStopSec=20", "--setenv=FROSTLINE_HOME=" + h.Kit, "--setenv=FROSTLINE_STATE=" + h.State, "--"}
	ctx, cancel := context.WithTimeout(ctx, systemWait)
	defer cancel()
	command := exec.CommandContext(ctx, "/usr/bin/systemd-run", append(append(args, tool...), "keep", folder)...) // #nosec G204 -- the kit's own tool on the account's own folder
	command.Env = append(os.Environ(), "XDG_RUNTIME_DIR=/run/user/"+strconv.Itoa(int(h.UID)))
	if out, err := command.CombinedOutput(); err != nil {
		return fmt.Errorf("%w: systemd-run: %w: %s", ports.ErrNoConditions, err, beginning(out))
	}
	return nil
}

func (h *Host) book() string { return filepath.Join(h.State, "conditions") }

// Own is the account's own presets. A file a person broke by hand is said, not skipped.
func (h *Host) Own(context.Context) ([]conditions.Preset, error) {
	out, err := readDoc[[]conditions.Preset](h.book(), ownFile)
	if errors.Is(err, fs.ErrNotExist) {
		return nil, nil
	}
	for i := range out {
		out[i].Own = true
	}
	return out, err
}

// Save adds a preset, or replaces the account's own one of that name.
func (h *Host) Save(ctx context.Context, preset *conditions.Preset) error {
	own, err := h.Own(ctx)
	if err != nil {
		return err
	}
	own = without(own, preset.Name)
	if len(own) >= ownMax {
		return &ports.ErrConditionsNotMet{Why: fmt.Sprintf("this account has %d presets of its own, the most it can have; remove one first", ownMax)}
	}
	return writeDoc(h.book(), ownFile, append(own, *preset))
}

// Remove takes the account's own preset of that name away.
func (h *Host) Remove(ctx context.Context, name string) (bool, error) {
	own, err := h.Own(ctx)
	if err != nil {
		return false, err
	}
	left := without(own, name)
	if len(left) == len(own) {
		return false, nil
	}
	return true, writeDoc(h.book(), ownFile, left)
}

func without(presets []conditions.Preset, name string) []conditions.Preset {
	return slices.DeleteFunc(slices.Clone(presets), func(p conditions.Preset) bool {
		_, same := conditions.Find([]conditions.Preset{p}, name)
		return same
	})
}
