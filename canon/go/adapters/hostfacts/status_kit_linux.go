package hostfacts

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"syscall"

	"frostline/domain/status"
)

const (
	procLimit    = 64 << 10
	profileLimit = 64 << 10
	maxProfiles  = 1024
	kitFileLimit = 1 << 20
)

// readBounded reads a regular file, not through a final symlink, of at most limit bytes.
func readBounded(path string, limit int64) ([]byte, error) {
	f, err := os.OpenFile(path, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0) //nolint:gosec // callers pass kit and /proc paths
	if err != nil {
		return nil, fmt.Errorf("open %s: %w", path, err)
	}
	defer func() { _ = f.Close() }()
	if st, statErr := f.Stat(); statErr != nil || !st.Mode().IsRegular() {
		return nil, fmt.Errorf("%s is not a regular file", path)
	}
	b, err := io.ReadAll(io.LimitReader(f, limit+1))
	if err != nil {
		return nil, fmt.Errorf("read %s: %w", path, err)
	}
	if int64(len(b)) > limit {
		return nil, fmt.Errorf("%s is larger than %d bytes", path, limit)
	}
	return b, nil
}

// SupervisorLiveness reads what frostline_core.supervisor_alive reads: the boot id, the supervisor's command line and stat
// (status.ProcLiveness judges them). Unreadable answers are false: never a live supervisor by default.
func SupervisorLiveness(pid int, sessionID string) status.Liveness {
	var boot string
	if b, err := readBounded("/proc/sys/kernel/random/boot_id", 4096); err == nil {
		boot = strings.TrimSpace(string(b))
	}
	if pid <= 0 || sessionID == "" {
		return status.Liveness{BootID: boot}
	}
	proc := "/proc/" + strconv.Itoa(pid)
	cmdline, _ := readBounded(proc+"/cmdline", procLimit) // nil when unreadable; read and empty during an execve
	stat, _ := readBounded(proc+"/stat", procLimit)
	return status.ProcLiveness(boot, cmdline, stat, sessionID)
}

// ErrProfiles means the kit's device profiles could not be listed.
var ErrProfiles = errors.New("kit device profiles unreadable")

// ReadProfiles reads the kit's stack/devices/*.json profiles as frostline_devices.load_profiles does. A profile file
// that is unreadable or malformed is skipped, as there; a missing directory is no profiles.
func ReadProfiles(home string) ([]status.Profile, error) {
	dir := filepath.Join(home, "stack", "devices")
	paths, err := filepath.Glob(filepath.Join(dir, "*.json"))
	if err != nil {
		return nil, ErrProfiles
	}
	if len(paths) > maxProfiles { // a bound on the work, far above any kit: the rest are not read (REVIEW-1573 N4)
		paths = paths[:maxProfiles]
	}
	var out []status.Profile
	for _, p := range paths {
		raw, err := readBounded(p, profileLimit)
		if err != nil {
			continue
		}
		if prof, ok := status.ParseProfile(raw); ok {
			out = append(out, prof)
		}
	}
	status.SortProfiles(out)
	return out, nil
}

var releaseRE = regexp.MustCompile(`canon(\d+\.\d+(?:\.\d+){0,2})`)

// KitRelease is frostline_config.kit_release: "canon 4.37" from stack/KIT-FILES.json, else stack/core.json; nil when
// neither names a release.
func KitRelease(home string) *string {
	for _, rel := range []string{"KIT-FILES.json", "core.json"} {
		raw, err := readBounded(filepath.Join(home, "stack", rel), kitFileLimit)
		if err != nil {
			continue
		}
		var rec struct {
			Release any `json:"release"`
		}
		if json.Unmarshal(raw, &rec) != nil || rec.Release == nil {
			continue
		}
		var text string
		switch v := rec.Release.(type) {
		case string:
			text = v
		default:
			b, _ := json.Marshal(v)
			text = string(b)
		}
		if m := releaseRE.FindStringSubmatch(text); m != nil {
			r := "canon " + m[1]
			return &r
		}
	}
	return nil
}

// KitFiles reads the installed kit's own files (render.KitFiles): `version` answers from them.
type KitFiles struct{ Home string }

// ReadKitFile reads one file of the kit by its path under it, bounded, no link followed.
func (k KitFiles) ReadKitFile(ctx context.Context, rel string) ([]byte, error) {
	if err := ctx.Err(); err != nil {
		return nil, fmt.Errorf("read kit file %s: %w", rel, err)
	}
	return readBounded(filepath.Join(k.Home, filepath.Clean("/"+rel)), kitFileLimit)
}
