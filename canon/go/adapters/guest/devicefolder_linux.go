package guest

import (
	"fmt"
	"path/filepath"

	"frostline/domain/model"
)

// DeviceFolder is the name of the folder of the state folder that holds a device's prefix, as a host record names the prefix
// (STATE/NAME/p): NAME, once the folder that holds NAME resolves to stateDir, the resolved state folder. It opens nothing below
// the state folder and checks nothing of NAME but that it is a plain name: the caller checks the folder it names as its own.
func DeviceFolder(stateDir model.HostPath, prefix model.GuestPath) (string, error) {
	raw := filepath.Clean(prefix.UnsafeGuestPath())
	own := filepath.Dir(raw)
	name := filepath.Base(own)
	if prefix.IsZero() || !filepath.IsAbs(raw) || filepath.Base(raw) != "p" || !validName(name) {
		return "", fmt.Errorf("%w: not a device prefix", ErrEscape)
	}
	if parent, err := filepath.EvalSymlinks(filepath.Dir(own)); err != nil || parent != stateDir.Path() {
		return "", fmt.Errorf("%w: not a device prefix of the state folder", ErrEscape)
	}
	return name, nil
}
