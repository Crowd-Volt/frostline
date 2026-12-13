package callerio

import (
	"archive/tar"
	"context"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"strings"

	"frostline/api/wire"
	"frostline/schema"
)

// maxPushBytes is the most `push-file` takes: the core refuses more, so the front does not read or pack more.
const maxPushBytes = 64 << 20

type stdinKey struct{}

// WithStdin hands the caller's standard input to the calls that read it as a transferred file (`push-file -`, a tar).
func WithStdin(ctx context.Context, stdin io.Reader) context.Context {
	return context.WithValue(ctx, stdinKey{}, stdin)
}

var errPushSource = errors.New("push-file takes a file or a folder")

// prepare takes what push-file's two path arguments are: the source (a file, a folder packed as a tar of what is in it, or "-",
// a tar the caller pipes in) and the app, when it is given by the path of its folder: the app's Info.plist is the only thing the
// service reads of it, and the one thing sent.
func (t *Transfer) preparePush(ctx context.Context, name, value, home string) (string, bool, error) {
	switch name {
	case "source":
		prepared, err := t.pushSource(ctx, value, home)
		return prepared, true, err
	case "app":
		prepared, err := t.pushApp(ctx, value, home)
		return prepared, true, err
	}
	return "", false, nil
}

func (t *Transfer) pushSource(ctx context.Context, value, home string) (string, error) {
	if value == "-" {
		stdin, _ := ctx.Value(stdinKey{}).(io.Reader)
		file, err := pushStdin(ctx, stdin)
		if err != nil {
			return "", err
		}
		t.called("stdin")
		t.add3(wire.FDSpec{Name: "source", Kind: wire.FDInDir}, file)
		return value, nil
	}
	path, _, err := absoluteValue(schema.InFile, "source", value, home)
	if err != nil {
		return "", err
	}
	info, err := os.Stat(path)
	if err != nil {
		return "", fmt.Errorf("no file or folder at %s on this machine: %w", path, errPushSource)
	}
	var file *os.File
	kind := wire.FDInFile
	if info.IsDir() {
		kind = wire.FDInDir
		file, err = pushSnapshot(ctx, path)
	} else {
		file, err = OpenFile(ctx, path)
	}
	if err != nil {
		return "", err
	}
	t.called(filepath.Base(path))
	t.add3(wire.FDSpec{Name: "source", Kind: kind}, file)
	return path, nil
}

func (t *Transfer) pushApp(ctx context.Context, value, home string) (string, error) {
	path, _, err := absoluteValue(schema.AppOrPath, "app", value, home)
	if err != nil {
		return "", err
	}
	info, statErr := os.Stat(path)
	if statErr != nil || !info.IsDir() {
		return value, nil //nolint:nilerr // not a folder of the caller's: an added app's name, or an app of the registry named by its folder: the service answers for it
	}
	if installedAppPath(path) {
		return path, nil
	}
	file, err := OpenFile(ctx, filepath.Join(path, "Info.plist"))
	if err != nil {
		return "", fmt.Errorf("cannot read the bundle id of %s: %w", path, err)
	}
	t.plist = file // sent after the source: the service reads the source's slot first
	return path, nil
}

// add3 records one more input descriptor (a file, never a bundle).
func (t *Transfer) add3(spec wire.FDSpec, file *os.File) {
	t.Specs = append(t.Specs, spec)
	t.Files = append(t.Files, file)
	t.Bundles = append(t.Bundles, nil)
}

// pushStdin reads the tar a caller pipes to `push-file -` into a private, anonymous, read-only descriptor.
func pushStdin(ctx context.Context, stdin io.Reader) (*os.File, error) {
	if stdin == nil {
		return nil, fmt.Errorf("push-file - reads a tar on standard input: %w", errPushSource)
	}
	return anonymous(ctx, func(w io.Writer) error {
		n, err := io.Copy(w, io.LimitReader(contextReader{ctx: ctx, reader: stdin}, maxPushBytes+1))
		if err == nil && n > maxPushBytes {
			err = errInputLimit
		}
		return err
	})
}

// pushSnapshot packs a folder as a tar of what is in it: its regular files and folders, nothing else (a link, a device, an
// AppleDouble ._ file is left out, as the Python client's tar filter did).
func pushSnapshot(ctx context.Context, path string) (*os.File, error) {
	path, err := canonical(path)
	if err != nil {
		return nil, err
	}
	root, err := openOutputRoot(path, false)
	if err != nil {
		return nil, fmt.Errorf("open input tree: %w", err)
	}
	defer func() { _ = root.Close() }()
	return anonymous(ctx, func(w io.Writer) error {
		writer := tar.NewWriter(&budgetWriter{target: w, remaining: maxPushBytes})
		walkErr := fs.WalkDir(root.FS(), ".", func(name string, entry fs.DirEntry, walkErr error) error {
			if walkErr != nil {
				return walkErr
			}
			if err := ctx.Err(); err != nil {
				return err
			}
			if name == "." {
				return nil
			}
			if strings.HasPrefix(entry.Name(), "._") {
				if entry.IsDir() {
					return fs.SkipDir
				}
				return nil
			}
			if strings.Count(name, "/")+1 > MaxTreeDepth {
				return errInputLimit
			}
			switch {
			case entry.IsDir():
				return writer.WriteHeader(&tar.Header{Name: name + "/", Typeflag: tar.TypeDir, Mode: 0o755, Format: tar.FormatPAX})
			case entry.Type().IsRegular():
				return archiveFile(ctx, root, writer, name, false)
			}
			return nil
		})
		return errors.Join(walkErr, writer.Close())
	})
}

// anonymous runs fill on a temporary file and answers it as a read-only descriptor of an unlinked file.
func anonymous(ctx context.Context, fill func(io.Writer) error) (*os.File, error) {
	tmp, err := os.CreateTemp("", "frostline-push-*.tar")
	if err != nil {
		return nil, fmt.Errorf("create input archive: %w", err)
	}
	defer func() { _ = os.Remove(tmp.Name()) }()
	reader, err := OpenFile(ctx, tmp.Name())
	if err != nil {
		_ = tmp.Close()
		return nil, err
	}
	fillErr := fill(tmp)
	if err := errors.Join(fillErr, tmp.Close()); err != nil {
		_ = reader.Close()
		return nil, fmt.Errorf("archive input: %w", err)
	}
	return reader, nil
}
