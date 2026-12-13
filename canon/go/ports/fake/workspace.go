package fake

import (
	"archive/tar"
	"context"
	"errors"
	"io"
	"maps"
	"os"
	"path/filepath"
	"slices"

	"frostline/domain/model"
	"frostline/ports"
)

// Workspace is a ports.Workspace that makes its folders under Dir (a test's temporary folder).
type Workspace struct {
	// AddFails is what a Written answers after writing the header of a file it then cannot finish.
	AddFails error
	// ScratchFails is what Scratch answers in place of a folder, when set.
	ScratchFails error
	// Wrote is what each Written adds (name below the prefix -> content).
	Wrote map[string]string
	Dir   string
	// Device is where ScratchDevice folders are made (Dir when empty): the root the namespace guard does not hide.
	Device string
	// Tree is where Staging makes its folders: io/ beside the device's prefix.
	Tree string
	// Staged is the prefix of each Staging.
	Staged []model.GuestPath
	// Made is every folder Scratch made, in order.
	Made []string
	// Stamped is the folders of each Stamp.
	Stamped [][]string
	// LeftOut is the files a Written says it left out.
	LeftOut []string
}

var _ ports.Workspace = (*Workspace)(nil)

// Scratch makes a folder of kind under Dir.
func (w *Workspace) Scratch(kind ports.ScratchKind) (string, error) {
	if w.ScratchFails != nil {
		return "", w.ScratchFails
	}
	root := w.Dir
	if kind == ports.ScratchDevice && w.Device != "" {
		root = w.Device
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

// Staging records prefix (Staged) and makes a folder below Tree, the io/ a test names beside the device's prefix: a fake cannot
// open a guest path. Its name starts as Scratch's of ScratchDevice does.
func (w *Workspace) Staging(prefix model.GuestPath) (string, error) {
	if w.ScratchFails != nil {
		return "", w.ScratchFails
	}
	if w.Tree == "" || prefix.IsZero() {
		return "", errors.New("fake workspace: no staging folder for that prefix")
	}
	w.Staged = append(w.Staged, prefix)
	if err := os.MkdirAll(w.Tree, 0o700); err != nil {
		return "", err
	}
	dir, err := os.MkdirTemp(w.Tree, string(ports.ScratchDevice)+"-")
	if err == nil {
		w.Made = append(w.Made, dir)
	}
	return dir, err
}

// Root is Dir.
func (w *Workspace) Root() (string, error) { return filepath.Clean(w.Dir), nil }

// Sweep removes nothing: a test removes its own folder.
func (w *Workspace) Sweep() error { return nil }

// Stamp records dirs; what comes back adds Wrote.
func (w *Workspace) Stamp(dirs []string) (ports.Written, error) {
	w.Stamped = append(w.Stamped, dirs)
	return written{w}, nil
}

type written struct{ w *Workspace }

func (r written) Add(_ context.Context, out *tar.Writer, prefix string) (int, []string, error) {
	if r.w.AddFails != nil {
		return 0, nil, errors.Join(r.w.AddFails, out.WriteHeader(&tar.Header{Name: prefix + "/0/torn", Size: 9, Typeflag: tar.TypeReg}))
	}
	for _, name := range slices.Sorted(maps.Keys(r.w.Wrote)) {
		data := r.w.Wrote[name]
		if err := out.WriteHeader(&tar.Header{Name: prefix + "/" + name, Mode: 0o600, Size: int64(len(data)), Typeflag: tar.TypeReg}); err != nil {
			return 0, nil, err
		}
		if _, err := io.WriteString(out, data); err != nil {
			return 0, nil, err
		}
	}
	return len(r.w.Wrote), r.w.LeftOut, nil
}
