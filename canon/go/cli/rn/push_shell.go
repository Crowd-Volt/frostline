package rn

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"strings"

	"frostline/domain/observe"
	"frostline/internal/plist"
)

const (
	bundleName  = "main.jsbundle"
	stampName   = "frostline-native.json"
	stampSchema = "frostline.rn-native/1"
	imageBundle = "RNAssets.bundle"
)

// What a push says about the shell's native code.
const (
	nativeUnchanged = "unchanged"
	nativeRecorded  = "recorded" // the shell carried no stamp: this push recorded the project's inputs as the shell's
)

// hermesMagic starts a Hermes bytecode bundle; its bytecode version is the four bytes after it.
var hermesMagic = []byte{0xc6, 0x1f, 0xbc, 0x03, 0xc1, 0x03, 0x19, 0x1f}

const hermesHeader = 12

// shell is a release simulator build whose JavaScript a push replaces.
type shell struct {
	path    string
	engine  []byte // the bundle's Hermes header, nil for plain JavaScript
	catalog bool   // React Native looks images up in RNAssets.bundle (RCTUseAssetCatalog)
}

func openShell(path string) (*shell, error) {
	data, err := hostReadFile(filepath.Join(path, "Info.plist"))
	if err != nil || filepath.Ext(path) != ".app" {
		return nil, pushError("%s is not a simulator build: pass the .app folder Xcode made", path)
	}
	value, err := plist.Decode(data)
	info, isDict := value.(*plist.Dict)
	if err != nil || !isDict {
		return nil, pushError("%s has no readable Info.plist", path)
	}
	head, err := leading(filepath.Join(path, bundleName), hermesHeader)
	if err != nil {
		return nil, pushError("%s has no %s, so it is a development build. Run it with frostline rn up, or build the Release configuration", path, bundleName)
	}
	sh := &shell{path: path, catalog: boolValue(info, "RCTUseAssetCatalog")}
	if len(head) == hermesHeader && bytes.HasPrefix(head, hermesMagic) {
		sh.engine = head
	}
	return sh, nil
}

// boolValue reads a key as NSString and NSNumber's boolValue do, the way React Native reads it.
func boolValue(info *plist.Dict, key string) bool {
	value, _ := info.Get(key)
	switch v := value.(type) {
	case plist.Bool:
		return bool(v)
	case plist.Integer:
		return v != 0
	case plist.String:
		return len(v) > 0 && strings.ContainsRune("YyTt123456789", rune(v[0]))
	}
	return false
}

// stamp is the record a shell carries of the native inputs it was built from.
type stamp struct {
	Inputs map[string]string `json:"inputs"`
	Schema string            `json:"schema"`
	Extra  []string          `json:"extra,omitempty"` // the --native-input files, which every later push compares too
}

// readStamp is the shell's stamp, or nil for none.
func readStamp(app string) (*stamp, error) {
	data, err := hostReadFile(filepath.Join(app, stampName))
	if errors.Is(err, fs.ErrNotExist) {
		return nil, nil //nolint:nilnil // no stamp is an answer
	}
	if err != nil {
		return nil, fmt.Errorf("rn push: %w", err)
	}
	var s stamp
	if json.Unmarshal(data, &s) != nil || s.Schema != stampSchema {
		return nil, pushError("%s in %s is not a stamp this frostline reads: run frostline rn stamp again", stampName, app)
	}
	return &s, nil
}

func writeStamp(app string, inputs map[string]string, extra []string) error {
	data, err := json.MarshalIndent(stamp{Schema: stampSchema, Inputs: inputs, Extra: extra}, "", " ")
	if err == nil {
		err = os.WriteFile(filepath.Join(app, stampName), append(data, '\n'), 0o644) //nolint:gosec // app bundles are world-readable
	}
	if err != nil {
		return fmt.Errorf("rn stamp: %w", err)
	}
	return nil
}

// shellStore is ~/.cache/frostline/rn-shells/KEY: the shell the last push of this app used, the app being made, and a lock.
type shellStore struct{ dir string }

func (e *Env) shellStore(project, name, from string) *shellStore {
	if name == "" {
		name = strings.TrimSuffix(filepath.Base(from), ".app")
	}
	sum := sha256.Sum256([]byte(project + "\x00" + name))
	return &shellStore{dir: filepath.Join(e.Home, ".cache", "frostline", "rn-shells", hex.EncodeToString(sum[:8]))}
}

func (s *shellStore) work() string { return filepath.Join(s.dir, "work") }

func (s *shellStore) lock() (func(), error) {
	if err := os.MkdirAll(s.dir, 0o700); err != nil {
		return nil, fmt.Errorf("rn push: %w", err)
	}
	f, err := hostOpen(filepath.Join(s.dir, "lock"), os.O_CREATE|os.O_RDWR, 0o600)
	if err == nil {
		err = lockFile(f)
	}
	if err != nil {
		return nil, fmt.Errorf("rn push: %w", err)
	}
	return func() { _ = f.Close() }, nil
}

// kept is the path of the stored shell, "" for none.
func (s *shellStore) kept() string {
	found := hostGlob(filepath.Join(s.dir, "shell", "*.app"))
	if len(found) != 1 {
		return ""
	}
	return found[0]
}

// open picks the shell (the one given, else the kept one) and checks that the project's native inputs are still the ones it
// was built from. A shell with no record is the truth the first time it is seen: the project's inputs are written down as
// its own, and the next push is compared with them.
func (s *shellStore) open(ctx context.Context, o *pushOptions) (*shell, string, error) {
	path, kept := o.shell, s.kept()
	if path == "" {
		path = kept
	}
	if path == "" {
		return nil, "", pushError("no native build of %s yet: build the Release configuration for the arm64 simulator on a Mac once, then frostline rn push %s --shell PATH.app", o.name, observe.ShellQuote(o.name))
	}
	sh, err := openShell(path)
	if err != nil {
		return nil, "", err
	}
	record, err := readStamp(path)
	if err != nil {
		return nil, "", err
	}
	if record == nil && kept != "" && sameNative(path, kept) {
		if record, err = readStamp(kept); err != nil {
			return nil, "", err
		}
	}
	if record != nil {
		o.inputs = union(record.Extra, o.inputs)
	}
	inputs, err := nativeInputs(ctx, o.project, o.inputs)
	if err != nil {
		return nil, "", err
	}
	o.stamped = inputs
	if record == nil {
		return sh, nativeRecorded, nil
	}
	if changes := nativeChanges(record.Inputs, inputs); len(changes) > 0 {
		return nil, "", &nativeChangedError{shell: path, changes: changes}
	}
	return sh, nativeUnchanged, nil
}

// sameNative reports two builds with the same native files: the same shell, whatever JavaScript each holds.
func sameNative(a, b string) bool {
	left, lerr := protectedFiles(a)
	right, rerr := protectedFiles(b)
	return lerr == nil && rerr == nil && sameProtected(left, right)
}

// keep makes app the shell of the next push.
func (s *shellStore) keep(app string) error {
	dir := filepath.Join(s.dir, "shell")
	if err := clearFolder(dir); err != nil {
		return err
	}
	if err := os.Rename(app, filepath.Join(dir, filepath.Base(app))); err != nil {
		return fmt.Errorf("rn push: %w", err)
	}
	return nil
}
