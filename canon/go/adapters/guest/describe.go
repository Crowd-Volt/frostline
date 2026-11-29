package guest

import (
	"path/filepath"

	"frostline/domain/model"
)

// Describe is the recorded path of a file in a guest folder, for an answer that names where it read (frostline logs says
// which file its lines are from). It opens nothing and checks nothing: it only unwraps the path the host's own record named.
func Describe(dir model.GuestPath, name string) string {
	return filepath.Join(dir.UnsafeGuestPath(), name)
}
