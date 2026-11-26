package callerio

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strconv"
	"strings"

	"frostline/api/wire"
	"frostline/schema"
)

var errArtifact = errors.New("unexpected artifact")

// stateFile names the service's state folder; tests point it elsewhere.
var stateFile = "/etc/frostline/state"

// installedState reads the installed host configuration's state folder ("" when there is none).
func installedState() string {
	raw, err := os.ReadFile(stateFile)
	if err != nil {
		return ""
	}
	state, _, _ := strings.Cut(string(raw), "\n")
	return strings.TrimSpace(state)
}

// installedAppPath reports whether path names an app in the service's installed-app folder (STATE/apps/[OWNER/]NAME.app).
// A member cannot read that folder, so the value goes to the service as written: it maps the caller's own app to its name
// and refuses anyone else's, without opening it.
func installedAppPath(path string) bool {
	state := installedState()
	if !filepath.IsAbs(state) {
		return false
	}
	rel, err := filepath.Rel(filepath.Join(filepath.Clean(state), "apps"), filepath.Clean(path))
	if err != nil || rel == "." || strings.HasPrefix(rel, "..") {
		return false
	}
	parts := strings.Split(rel, string(filepath.Separator))
	return len(parts) <= 2 && strings.HasSuffix(parts[len(parts)-1], ".app")
}

type destination struct {
	path      string
	kind      wire.ArtifactKind
	recording bool
}

// Transfer binds path arguments and owns all files opened for a single call.
type Transfer struct {
	destinations map[wire.SlotName]*destination
	Specs        []wire.FDSpec
	Files        []*os.File
}

// Prepare opens input descriptors, canonicalizes path arguments, and records output targets.
func Prepare(ctx context.Context, grammar *schema.Grammar, args schema.RawArgs, home string, team bool) (*Transfer, error) {
	result := &Transfer{destinations: make(map[wire.SlotName]*destination)}
	if grammar == nil {
		return result, nil
	}
	for _, argument := range grammar.Arguments {
		raw := args[argument.Name]
		if argument.IOKind == "" || len(raw) == 0 || string(raw) == "null" {
			continue
		}
		value, err := result.prepareValue(ctx, argument, raw, home, team)
		if err != nil {
			result.Close()
			return nil, fmt.Errorf("%s: %w", argument.Name, err)
		}
		args[argument.Name] = value
	}
	return result, nil
}

func (t *Transfer) prepareValue(ctx context.Context, argument *schema.Argument, raw json.RawMessage, home string, team bool) (json.RawMessage, error) {
	if len(raw) > 0 && raw[0] == '[' {
		var paths []string
		if err := json.Unmarshal(raw, &paths); err != nil {
			return nil, err
		}
		for i, path := range paths {
			prepared, err := t.preparePath(ctx, argument.IOKind, argument.Name+"-"+strconv.Itoa(i), path, home, team)
			if err != nil {
				return nil, err
			}
			paths[i] = prepared
		}
		return json.Marshal(paths)
	}
	var path string
	if err := json.Unmarshal(raw, &path); err != nil {
		return nil, err
	}
	prepared, err := t.preparePath(ctx, argument.IOKind, argument.Name, path, home, team)
	if err != nil {
		return nil, err
	}
	return json.Marshal(prepared)
}

func (t *Transfer) preparePath(ctx context.Context, kind schema.IOKind, name, value, home string, team bool) (string, error) {
	if value == "" || value == "-" {
		return value, nil
	}
	path, suffix, err := absoluteValue(kind, name, value, home)
	if err != nil {
		return "", err
	}
	if kind == schema.AppOrPath {
		info, statErr := os.Stat(path)
		if errors.Is(statErr, os.ErrNotExist) || errors.Is(statErr, os.ErrPermission) && installedAppPath(path) {
			return value, nil
		}
		if statErr != nil {
			return "", statErr
		}
		kind = schema.InFile
		if info.IsDir() {
			kind = schema.InDir
		}
	}
	switch kind {
	case schema.DeferredOutDir:
		err = checkRecordingPath(path)
	case schema.OutDir:
		path, err = resolveDestination(path)
	case schema.OutFile:
		parent, resolveErr := resolveDestination(filepath.Dir(path))
		path, err = filepath.Join(parent, filepath.Base(path)), resolveErr
	case schema.InFile, schema.InDir, schema.EnvFile, schema.TestBundle, schema.AppOrPath:
	}
	if err != nil {
		return "", err
	}
	switch kind {
	case schema.InFile, schema.EnvFile, schema.TestBundle, schema.InDir:
		file, fdKind, openErr := openInput(ctx, kind, path, home, team)
		if openErr != nil {
			return "", openErr
		}
		if len(t.Files) >= wire.MaxFDs {
			_ = file.Close()
			return "", errInputLimit
		}
		t.Specs = append(t.Specs, wire.FDSpec{Name: wire.SlotName(name), Kind: fdKind})
		t.Files = append(t.Files, file)

	case schema.OutFile:
		t.destinations[wire.SlotName(name)] = &destination{path: path, kind: wire.ArtifactFile}
	case schema.OutDir, schema.DeferredOutDir:
		t.destinations[wire.SlotName(name)] = &destination{path: path, kind: wire.ArtifactDir, recording: kind == schema.DeferredOutDir}
	case schema.AppOrPath:
		// Resolved above.
	}
	return path + suffix, nil
}

func absoluteValue(kind schema.IOKind, name, value, home string) (string, string, error) {
	path := value
	var suffix string
	if kind == schema.InDir && strings.HasPrefix(name, "same_path-") {
		if host, guest, ok := strings.Cut(value, "="); ok {
			path, suffix = host, "="+guest
		}
	}
	if home != "" && (path == "~" || strings.HasPrefix(path, "~/")) {
		path = filepath.Join(home, strings.TrimPrefix(path, "~"))
	}
	absolute, err := filepath.Abs(path)
	return absolute, suffix, err
}

func openInput(ctx context.Context, kind schema.IOKind, path, home string, team bool) (*os.File, wire.FDKind, error) {
	switch kind {
	case schema.InFile, schema.EnvFile:
		fdKind := wire.FDInFile
		if kind == schema.EnvFile {
			fdKind = wire.FDEnvFile
		}
		file, err := OpenFile(ctx, path)
		return file, fdKind, err
	case schema.TestBundle, schema.InDir:
		if kind == schema.TestBundle {
			path = filepath.Dir(path)
		}
		if kind == schema.InDir && strings.EqualFold(filepath.Ext(path), ".ipa") {
			file, err := OpenFile(ctx, path)
			return file, wire.FDInFile, err
		}
		file, err := Snapshot(ctx, path, home, team)
		return file, wire.FDInDir, err
	case schema.AppOrPath, schema.OutFile, schema.OutDir, schema.DeferredOutDir:
		return nil, "", errInputType
	}
	return nil, "", errInputType
}

// Artifact validates the binding and takes responsibility for publishing a server artifact.
func (t *Transfer) Artifact(ctx context.Context, frame wire.Artifact, source *os.File) error {
	target := t.destinations[frame.Name]
	if target == nil || target.kind != frame.Kind {
		return fmt.Errorf("%w: %q", errArtifact, frame.Name)
	}
	if frame.Kind == wire.ArtifactFile {
		return WriteFile(ctx, target.path, source, frame.Size, os.FileMode(frame.Mode))
	}
	if target.recording {
		return writeRecording(ctx, target.path, source, frame.Size)
	}
	return WriteDir(ctx, target.path, source, frame.Size)
}

// Close releases the input descriptors.
func (t *Transfer) Close() {
	for _, file := range t.Files {
		_ = file.Close()
	}
}

// Resolve existing ancestors, retaining a suffix that the caller will create.
func resolveDestination(path string) (string, error) {
	resolved, err := filepath.EvalSymlinks(path)
	if err == nil {
		return resolved, nil
	}
	if !errors.Is(err, os.ErrNotExist) {
		return "", err
	}
	if _, statErr := os.Lstat(path); statErr == nil {
		return "", err
	}
	parent := filepath.Dir(path)
	if parent == path {
		return "", err
	}
	base, err := resolveDestination(parent)
	if err != nil {
		return "", err
	}
	return filepath.Join(base, filepath.Base(path)), nil
}

// A recording handle is a lexical path. Existing directories must be
// reachable without following links and publication repeats the checked walk.
func checkRecordingPath(path string) error {
	dir, err := openOutputRoot(path, false)
	if errors.Is(err, os.ErrNotExist) {
		return nil
	}
	if err != nil {
		return err
	}
	return dir.Close()
}
