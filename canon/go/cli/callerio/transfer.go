package callerio

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"syscall"

	"frostline/api/wire"
	"frostline/codemode"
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

// bareName is a word with no folder and no extension: MyApp, not MyApp.app, ./MyApp or build/MyApp.
func bareName(value string) bool {
	return !strings.ContainsRune(value, filepath.Separator) && !relativeApp(value) && filepath.Ext(value) == ""
}

// isAppFolder is a folder with an app's Info.plist at its top.
func isAppFolder(path string) bool {
	info, err := os.Stat(filepath.Join(path, "Info.plist"))
	if err != nil {
		return false
	}
	return info.Mode().IsRegular()
}

// relativeApp reports whether value is written as a path from here: no app's name begins this way.
func relativeApp(value string) bool {
	return strings.HasPrefix(value, "./") || strings.HasPrefix(value, "../") || strings.HasPrefix(value, "~/")
}

type destination struct {
	path      string
	kind      wire.ArtifactKind
	recording bool
}

// Transfer binds path arguments and owns all files opened for a single call.
type Transfer struct {
	destinations map[wire.SlotName]*destination
	// flowRoot is the caller's folder a flow was sent from; flowRootNamed the one the caller named (--flow-root), if any.
	flowRoot      string
	flowRootNamed string
	// names is, by slot, what the caller named an input that was packed or staged under a temporary name.
	names map[int]string
	// plist is the Info.plist of an app given by path (push-file), sent in the slot after the source.
	plist *os.File
	// folders are the session's folders when this add is the app tool's (codemode.FoldersEnv), nil for a person's own add
	folders *codemode.Folders
	// disk brings a recording's files to this machine's disk before Artifact returns: set for one that the box deletes at this front's
	// word (Receipt), nil for every other output.
	disk  func(file *os.File, folder bool) error
	Specs []wire.FDSpec
	// Files is one entry per Specs entry. With bundles on (a remote call), a directory input has no file: its slot is nil
	// here and its Bundle is at the same index of Bundles.
	Files   []*os.File
	Bundles []*Bundle
	// cleanups end what the call staged on this machine.
	cleanups []func()
	bundles  bool
	// push is `frostline state push`: its source and app take their own rules (push_source.go).
	push bool
	// add is `frostline app add`: its source may also be one archive file, and a file the tree cannot send is refused, not left out.
	add bool
}

// Name is what the caller calls the input in slot i, to tell them what is being sent.
func (t *Transfer) Name(i int) string {
	if name := t.names[i]; name != "" {
		return name
	}
	if b := t.Bundles[i]; b != nil {
		return filepath.Base(b.root.Name())
	}
	return filepath.Base(t.Files[i].Name())
}

// called records the caller's name for the input that is added next.
func (t *Transfer) called(name string) {
	if t.names == nil {
		t.names = make(map[int]string)
	}
	t.names[len(t.Files)] = name
}

// Prepare opens input descriptors, canonicalizes path arguments, and records output targets.
//
// strict applies the tree rules a call that leaves the machine has (home and / refused, mode-0600 files left out): the front passes
// false for a call to its own core.
func Prepare(ctx context.Context, grammar *schema.Grammar, args schema.RawArgs, home string, strict bool) (*Transfer, error) {
	return prepare(ctx, grammar, args, home, strict, false)
}

// PrepareRemote is Prepare for a call that goes over a remote context. A directory is not archived: it becomes a Bundle
// the transport sends by content. The tree rules are those of strict mode.
func PrepareRemote(ctx context.Context, grammar *schema.Grammar, args schema.RawArgs, home string) (*Transfer, error) {
	return prepare(ctx, grammar, args, home, true, true)
}

func prepare(ctx context.Context, grammar *schema.Grammar, args schema.RawArgs, home string, strict, bundles bool) (*Transfer, error) {
	if inlinePlanTooLarge(args["plan_json"]) {
		return nil, errInlinePlan
	}
	result := &Transfer{destinations: make(map[wire.SlotName]*destination), bundles: bundles}
	if grammar == nil {
		return result, nil
	}
	result.push = grammar.Prog == "frostline state push"
	if result.add = grammar.Prog == "frostline app add"; result.add {
		if bundles {
			result.folders = codemode.FoldersFrom(os.Getenv(codemode.FoldersEnv))
		}
		if err := refuseName(args); err != nil {
			return nil, err
		}
		if err := result.fetchSource(ctx, args); err != nil {
			result.Close()
			return nil, err
		}
		if result.folders == nil { // the app tool's add says missing only as its folders allow (agentSource)
			if err := refuseMissing(args); err != nil {
				result.Close()
				return nil, err
			}
		}
	}
	if grammar.Prog == "frostline device location" {
		if err := routeFile(ctx, args); err != nil {
			return nil, err
		}
	}
	if grammar.Prog == "frostline test xctest" {
		if err := defaultEvidence(args, home); err != nil {
			return nil, err
		}
	}
	if grammar.Prog == "frostline test flow" {
		flowDefaults(args, home)
		if raw := args["flow_root"]; len(raw) != 0 && string(raw) != "null" {
			if err := json.Unmarshal(raw, &result.flowRootNamed); err != nil {
				return nil, &InputRefusal{Message: "--flow-root takes a folder"}
			}
		}
	}
	for _, argument := range grammar.Arguments {
		raw := args[argument.Name]
		kind := argument.KindIn(args)
		if kind == "" || len(raw) == 0 || string(raw) == "null" {
			continue
		}
		value, err := result.prepareValue(ctx, kind, argument, raw, home, strict)
		if err != nil {
			result.Close()
			var refusal *InputRefusal
			if errors.As(err, &refusal) {
				return nil, refusal
			}
			return nil, fmt.Errorf("%s: %w", argument.Name, err)
		}
		args[argument.Name] = value
	}
	if result.add {
		signSource(args)
	}
	if grammar.Prog == "frostline record" && !bundles && !recordFlag(args, "status") {
		if err := checkRecordFolder(result.destinations["out"]); err != nil {
			result.Close()
			return nil, err
		}
	}
	if result.flowRoot != "" {
		args["flow_root"], _ = json.Marshal(result.flowRoot)
	}
	if result.plist != nil {
		result.add3(wire.FDSpec{Name: "app", Kind: wire.FDInFile}, result.plist)
	}
	return result, nil
}

func recordFlag(args schema.RawArgs, name string) bool { return string(args[name]) == "true" }

// checkRecordFolder refuses, before the take starts, a folder the caller could not publish it into: the take is written on the
// box and handed over when it ends, so a folder of the agent's own machine (/Users/me/take) would else cost a whole take (S1,
// eval run 1: say that paths are on the machine that runs frostline).
func checkRecordFolder(target *destination) error {
	if target == nil {
		return nil
	}
	probe := target.path
	for {
		info, err := os.Stat(probe)
		if err == nil {
			if info.IsDir() && syscall.Access(probe, 2|1) == nil {
				return nil
			}
			what := "is not a folder you can create"
			if !info.IsDir() {
				what = "is not a folder"
			}
			return fmt.Errorf("cannot use %s as the output folder on the Frostline machine (%s). Paths are on the machine that runs frostline, not on yours: "+
				"pick a folder there (for example /tmp/take), or keep a recording in code mode and read it through frostline artifacts", target.path, what)
		}
		parent := filepath.Dir(probe)
		if !errors.Is(err, os.ErrNotExist) || parent == probe {
			return fmt.Errorf("cannot use %s as the output folder on the Frostline machine (%s). Paths are on the machine that runs frostline, not on yours: "+
				"pick a folder there (for example /tmp/take), or keep a recording in code mode and read it through frostline artifacts", target.path, "is not usable")
		}
		probe = parent
	}
}

func (t *Transfer) prepareValue(ctx context.Context, kind schema.IOKind, argument *schema.Argument, raw json.RawMessage, home string, strict bool) (json.RawMessage, error) {
	if len(raw) > 0 && raw[0] == '[' {
		var paths []string
		if err := json.Unmarshal(raw, &paths); err != nil {
			return nil, err
		}
		for i, path := range paths {
			prepared, err := t.preparePath(ctx, kind, argument.Name+"-"+strconv.Itoa(i), path, home, strict)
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
	prepared, err := t.preparePath(ctx, kind, argument.Name, path, home, strict)
	if err != nil {
		return nil, err
	}
	return json.Marshal(prepared)
}

func (t *Transfer) preparePath(ctx context.Context, kind schema.IOKind, name, value, home string, strict bool) (string, error) {
	if t.push {
		if prepared, handled, err := t.preparePush(ctx, name, value, home); handled {
			return prepared, err
		}
	}
	if value == "" || value == "-" {
		return value, nil
	}
	path, suffix, err := absoluteValue(kind, name, value, home)
	if err != nil {
		return "", err
	}
	if kind == schema.FlowTree {
		return t.prepareFlowTree(ctx, name, path, suffix, home, strict)
	}
	if kind == schema.AppOrPath {
		info, statErr := os.Stat(path)
		if errors.Is(statErr, os.ErrNotExist) && relativeApp(value) {
			// Not a name, and nothing there: sent on, the service could only refuse a path it has no folder for.
			return "", &InputRefusal{Message: "no app folder at " + path + " on this machine; for an added app pass its name (frostline app list)"}
		}
		if errors.Is(statErr, os.ErrNotExist) || errors.Is(statErr, os.ErrPermission) && installedAppPath(path) {
			return value, nil
		}
		if statErr != nil {
			return "", statErr
		}
		if bareName(value) && !isAppFolder(path) {
			return value, nil // a folder here that holds no app, such as the app's own source, or a file, such as its program: the word is the app's name
		}
		if !info.IsDir() {
			return "", &InputRefusal{Message: value + " is a file, not an app folder: pass the .app folder, the name of an added app (frostline app list), " +
				"or add an archive first (frostline app add)"}
		}
		kind = schema.InDir
	}
	switch kind {
	case schema.DeferredOutDir:
		err = checkRecordingPath(path)
	case schema.OutDir:
		path, err = resolveDestination(path)
	case schema.OutFile:
		parent, resolveErr := resolveDestination(filepath.Dir(path))
		path, err = filepath.Join(parent, filepath.Base(path)), resolveErr
	case schema.InFile, schema.InDir, schema.EnvFile, schema.TestBundle, schema.AppOrPath, schema.FlowTree:
	}
	if err != nil {
		return "", err
	}
	switch kind {
	case schema.InFile, schema.EnvFile, schema.TestBundle, schema.InDir:
		var bundle *Bundle
		file, fdKind, openErr := (*os.File)(nil), wire.FDKind(""), error(nil)
		if t.add {
			ctx = withPrivateRefusal(ctx, filepath.Base(path))
		}
		switch {
		case t.add && t.folders != nil:
			bundle, file, openErr = agentSource(ctx, t.folders, path)
			fdKind = wire.FDInFile
			if bundle != nil {
				fdKind = wire.FDInDir
			}
		case t.add && isArchiveFile(path):
			file, openErr = OpenFile(ctx, path)
			if openErr == nil && t.bundles { // an upload: on the box itself the core reads the file
				if scanErr := scanArchive(ctx, file, path); scanErr != nil {
					_ = file.Close()
					file, openErr = nil, scanErr
				}
			}
			fdKind = wire.FDInFile
		case t.bundles && (kind == schema.InDir || kind == schema.TestBundle) && !isIPA(kind, path):
			if kind == schema.TestBundle {
				path = testBase(path)
			}
			bundle, openErr = PrepareBundle(ctx, path, home)
			fdKind = wire.FDInDir
		default:
			file, fdKind, openErr = openInput(ctx, kind, path, home, strict)
		}
		if openErr != nil {
			return "", openErr
		}
		if len(t.Files) >= wire.MaxFDs {
			if file != nil {
				_ = file.Close()
			}
			if bundle != nil {
				bundle.Close()
			}
			return "", errInputLimit
		}
		t.Specs = append(t.Specs, wire.FDSpec{Name: wire.SlotName(name), Kind: fdKind})
		t.Files = append(t.Files, file)
		t.Bundles = append(t.Bundles, bundle)

	case schema.OutFile:
		t.destinations[wire.SlotName(name)] = &destination{path: path, kind: wire.ArtifactFile}
	case schema.OutDir, schema.DeferredOutDir:
		t.destinations[wire.SlotName(name)] = &destination{path: path, kind: wire.ArtifactDir, recording: kind == schema.DeferredOutDir}
	case schema.AppOrPath, schema.FlowTree:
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

func openInput(ctx context.Context, kind schema.IOKind, path, home string, strict bool) (*os.File, wire.FDKind, error) {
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
			path = testBase(path)
		}
		if isIPA(kind, path) {
			file, err := OpenFile(ctx, path)
			return file, wire.FDInFile, err
		}
		file, err := Snapshot(ctx, path, home, strict)
		return file, wire.FDInDir, err
	case schema.AppOrPath, schema.OutFile, schema.OutDir, schema.DeferredOutDir, schema.FlowTree:
		return nil, "", errInputType
	}
	return nil, "", errInputType
}

func isIPA(kind schema.IOKind, path string) bool {
	return kind == schema.InDir && strings.EqualFold(filepath.Ext(path), ".ipa")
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
		if t.bundles { // a remote call's archive is the file this front downloaded, not a descriptor the box passed
			return writeDir(ctx, target.path, source, frame.Size, false, t.disk)
		}
		return writeRecording(ctx, target.path, source, frame.Size, t.disk)
	}
	return WriteDir(ctx, target.path, source, frame.Size)
}

// Close releases the input descriptors and removes what the call staged.
func (t *Transfer) Close() {
	if t.plist != nil {
		_ = t.plist.Close()
	}
	for _, undo := range t.cleanups {
		undo()
	}
	for _, file := range t.Files {
		if file != nil {
			_ = file.Close()
		}
	}
	for _, bundle := range t.Bundles {
		if bundle != nil {
			bundle.Close()
		}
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

// testBase is the folder a test's products are archived from: the folder the caller named
// when it holds the .xctestrun, else the folder beside the file or bundle it named.
func testBase(path string) string {
	if info, err := os.Stat(path); err == nil && info.IsDir() {
		if found, _ := filepath.Glob(filepath.Join(path, "*.xctestrun")); slices.ContainsFunc(found, func(f string) bool { return !strings.HasPrefix(filepath.Base(f), "._") }) {
			return path
		}
	}
	return filepath.Dir(path)
}

// defaultEvidence gives a test run that names no --evidence-dir a new folder of the caller's own, where its summary, JUnit file
// and log land (frostline_client_main.test_as_caller): in the current folder, else the home folder, else /tmp.
func defaultEvidence(args schema.RawArgs, home string) error {
	if raw := args["evidence_dir"]; len(raw) > 0 && string(raw) != "null" {
		return nil
	}
	if string(args["list"]) == "true" {
		return nil
	}
	cwd, _ := os.Getwd()
	for _, dir := range []string{cwd, home, "/tmp"} {
		if dir == "" {
			continue
		}
		made, err := os.MkdirTemp(dir, "frostline-test-")
		if err != nil {
			continue
		}
		encoded, err := json.Marshal(made)
		if err != nil {
			return fmt.Errorf("evidence_dir: %w", err)
		}
		args["evidence_dir"] = encoded
		return nil
	}
	return fmt.Errorf("evidence_dir: %w", errInputType)
}
