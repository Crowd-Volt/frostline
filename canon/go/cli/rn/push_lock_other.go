//go:build !unix

package rn

import (
	"errors"
	"os"
)

// pushLock is unavailable here: `rn push` needs a Unix host, as the Python extension's fcntl did.
func pushLock(*os.File) error {
	return errors.New("rn push needs a Unix host")
}
