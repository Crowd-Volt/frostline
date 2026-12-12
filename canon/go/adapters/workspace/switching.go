package workspace

import (
	"errors"
	"fmt"
	"os"
)

// ErrSwitching is a core start while the installer holds the core for a kit switch (install.sh CORE_HOLD_SH).
var ErrSwitching = errors.New("a kit switch is in progress: the core starts when install.sh finishes")

// Switching answers ErrSwitching while lock (the installer's root-owned hold) exists, or cannot be looked at.
func Switching(lock string) error {
	_, err := os.Lstat(lock)
	switch {
	case err == nil:
		return fmt.Errorf("%w (%s)", ErrSwitching, lock)
	case errors.Is(err, os.ErrNotExist):
		return nil
	default:
		return fmt.Errorf("%w (%s): %w", ErrSwitching, lock, err)
	}
}
