package hostfacts

import (
	"context"
	"encoding/json"
	"io"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"syscall"

	"frostline/domain/model"
)

// The kit's shipped extensions name the classes of their stacks that Frostline's generic rules need (frostline_markers.py):
// libexec/frostline/<name>/markers.json in a kit, extensions/<name>/markers.json in a source tree. Core knows the rules and
// no stack's names. Only files the kit installed are read (owned by root or this user, not writable by group or others,
// never through a link), and a file that does not fit is skipped whole.

const maxMarkerFile = 64 << 10

// ControlledFieldClasses are the class prefixes of text inputs whose app writes their value back: `type` sends those one
// acknowledged key at a time.
func ControlledFieldClasses(home string) []string {
	shipped := filepath.Join(home, "libexec", "frostline")
	pattern := filepath.Join(shipped, "*", "markers.json")
	if info, err := os.Stat(shipped); err != nil || !info.IsDir() {
		pattern = filepath.Join(home, "extensions", "*", "markers.json")
	}
	files, err := filepath.Glob(pattern)
	if err != nil {
		return nil
	}
	name := regexp.MustCompile(`^[A-Za-z_][A-Za-z0-9_$.]{0,127}$`)
	var out []string
	for _, path := range files {
		var doc struct {
			Prefixes []string `json:"controlled_field_class_prefixes"`
		}
		raw, ok := readInstalled(path)
		if !ok || json.Unmarshal(raw, &doc) != nil || slices.ContainsFunc(doc.Prefixes, func(p string) bool { return !name.MatchString(p) }) {
			continue
		}
		for _, prefix := range doc.Prefixes {
			if !slices.Contains(out, prefix) {
				out = append(out, prefix)
			}
		}
	}
	return out
}

// readInstalled reads a small regular file that only root or this user could have written.
func readInstalled(path string) ([]byte, bool) {
	file, err := os.OpenFile(path, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0) //nolint:gosec // a file of the installed kit
	if err != nil {
		return nil, false
	}
	defer file.Close() //nolint:errcheck // read only
	info, err := file.Stat()
	if err != nil || !info.Mode().IsRegular() || info.Size() > maxMarkerFile || info.Mode().Perm()&0o022 != 0 {
		return nil, false
	}
	owner, ok := info.Sys().(*syscall.Stat_t)
	if !ok || owner.Uid != 0 && int(owner.Uid) != os.Getuid() {
		return nil, false
	}
	raw, err := io.ReadAll(io.LimitReader(file, maxMarkerFile))
	return raw, err == nil
}

// RefsExpirer ends the saved screen refs of a session: an input that is not a plan changes the screen they name (a plan's
// own path ends them in the device).
func RefsExpirer(session *ControlSession, device model.DeviceID) func(context.Context) {
	held := *session
	return func(ctx context.Context) { _, _ = ExpireRefFrame(ctx, &held, device, 0) } // refs are checked against the live screen too
}
