// Package workspace is the adapter of ports.Workspace: the core's private folder under the state directory (STATE/core-io), where it
// stages what a call hands it or takes back. Only the core can reach it, and the adapter refuses to make a folder in it while another
// process of the box sees the state through a mount namespace the core's mask does not cover.
package workspace

import (
	"context"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"time"

	"frostline/internal/sampler"
	"frostline/ports"
)

// ErrPrivate is a private root or output that is not the core's own: wrong owner, mode or type.
var ErrPrivate = errors.New("invalid private output")

// Space is the private workspace of one state directory.
type Space struct {
	// Hidden reads the device threads hidepid=invisible hides from the core (nil: a /proc that can hide one refuses).
	Hidden HiddenThreads
	// State is the state directory.
	State string
	// Proc is the procfs the namespace check reads ("/proc" when empty; a test's fixture otherwise).
	Proc string
}

var _ ports.Workspace = (*Space)(nil)

// prefix is the name a scratch folder of kind starts with. The take's is hidden: it is a recording's staging, not a caller's file.
func prefix(kind ports.ScratchKind) string {
	if kind == ports.ScratchTake {
		return ".take-stage-"
	}
	if kind == ports.ScratchDevice {
		return "test-" // it lives in its own root
	}
	return string(kind) + "-"
}

// Root is the private root, made when it is missing, and checked to be a directory only the core's own user owns and reaches.
func (s *Space) Root() (string, error) {
	state, err := filepath.EvalSymlinks(s.State)
	if err != nil {
		return "", fmt.Errorf("resolve state directory: %w", err)
	}
	root := filepath.Join(state, "core-io")
	if mkdirErr := os.Mkdir(root, 0o700); mkdirErr != nil && !errors.Is(mkdirErr, os.ErrExist) {
		return "", fmt.Errorf("create private output root: %w", mkdirErr)
	}
	st, err := os.Lstat(root)
	if err != nil {
		return "", fmt.Errorf("inspect private output root: %w", err)
	}
	owner, ok := st.Sys().(*syscall.Stat_t)
	if !ok || !st.IsDir() || st.Mode() != os.ModeDir|0o700 || int(owner.Uid) != os.Getuid() {
		return "", ErrPrivate
	}
	return root, nil
}

// Check is the private root, once no other process sees the state through a namespace the core's mask does not cover.
func (s *Space) Check() (string, error) {
	root, err := s.Root()
	if err != nil {
		return "", err
	}
	proc := s.Proc
	if proc == "" {
		proc = "/proc"
	}
	pause := func(d time.Duration) error { return sampler.Pause(context.Background(), d) }
	if checkErr := checkSettled(func() error { return CheckNamespaces(proc, root, os.Geteuid(), s.Hidden) }, pause, time.Now); checkErr != nil {
		return "", checkErr
	}
	return root, nil
}

// deviceRoot is where a test run stages what the guarded worker and the device read, outside the private root: the namespace
// guard must not hide it.
func (s *Space) deviceRoot() string { return filepath.Join(s.State, "device-io") }

// Scratch makes a private folder of kind, once the private root is checked (Check). A device folder is the exception: it is made
// in a root of its own that only the core can write.
func (s *Space) Scratch(kind ports.ScratchKind) (string, error) {
	if kind == ports.ScratchDevice {
		root := s.deviceRoot()
		if err := os.MkdirAll(root, 0o700); err != nil {
			return "", fmt.Errorf("make the staging root: %w", err)
		}
		return Stage(root, kind)
	}
	root, err := s.Check()
	if err != nil {
		return "", err
	}
	return Stage(root, kind)
}

// Stage makes a folder of kind in root, a private root the caller has already made and checked (Root).
func Stage(root string, kind ports.ScratchKind) (string, error) {
	work, err := os.MkdirTemp(root, prefix(kind))
	if err != nil {
		return "", fmt.Errorf("create private output directory: %w", err)
	}
	return work, nil
}

// Sweep removes every scratch folder of every kind a stopped core left in the private root.
func (s *Space) Sweep() error {
	root, err := s.Root()
	if err != nil {
		return err
	}
	entries, err := os.ReadDir(root)
	if err != nil {
		return fmt.Errorf("list stale caller I/O: %w", err)
	}
	for _, entry := range entries {
		for _, kind := range ports.Kinds {
			if kind == ports.ScratchDevice || !strings.HasPrefix(entry.Name(), prefix(kind)) {
				continue
			}
			if removeErr := os.RemoveAll(filepath.Join(root, entry.Name())); removeErr != nil {
				return fmt.Errorf("remove stale caller I/O: %w", removeErr)
			}
			break
		}
	}
	return sweepFolders(s.deviceRoot(), prefix(ports.ScratchDevice))
}

// sweepFolders removes the folders under root whose names start with prefix. A root that is not there has none.
func sweepFolders(root, prefix string) error {
	entries, err := os.ReadDir(root)
	if errors.Is(err, os.ErrNotExist) {
		return nil
	}
	if err != nil {
		return fmt.Errorf("list stale stages: %w", err)
	}
	for _, entry := range entries {
		if strings.HasPrefix(entry.Name(), prefix) {
			if removeErr := os.RemoveAll(filepath.Join(root, entry.Name())); removeErr != nil {
				return fmt.Errorf("remove a stale stage: %w", removeErr)
			}
		}
	}
	return nil
}
