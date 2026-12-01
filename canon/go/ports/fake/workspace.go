package fake

import (
	"os"
	"path/filepath"

	"frostline/ports"
)

// Workspace is a ports.Workspace that makes its folders under Dir (a test's temporary folder).
type Workspace struct {
	Dir string
	// Headless is where ScratchHeadless folders are made (Dir when empty): the root the namespace guard does not hide.
	Headless string
	// Made is every folder Scratch made, in order.
	Made []string
}

var _ ports.Workspace = (*Workspace)(nil)

// Scratch makes a folder of kind under Dir.
func (w *Workspace) Scratch(kind ports.ScratchKind) (string, error) {
	root := w.Dir
	if kind == ports.ScratchHeadless && w.Headless != "" {
		root = w.Headless
		if err := os.MkdirAll(root, 0o700); err != nil {
			return "", err
		}
	}
	dir, err := os.MkdirTemp(root, string(kind)+"-")
	if err == nil {
		w.Made = append(w.Made, dir)
	}
	return dir, err
}

// Root is Dir.
func (w *Workspace) Root() (string, error) { return filepath.Clean(w.Dir), nil }

// Sweep removes nothing: a test removes its own folder.
func (w *Workspace) Sweep() error { return nil }
