//go:build linux

package appstore

// `app add` of a device build (an .ipa, an .xcarchive, or a device .app): Frostline runs arm64 natively, so a device build's code
// runs as it is once its files say "iOS simulator". convertDevice does that in the private staging folder, before the checks
// that every build passes (checkBuild, checkTarget, checkSignatures). Taking device builds this way is x86sim's idea
// (https://github.com/x86sim/x86sim/commit/fae4ea22, GPL-3.0-or-later); this is an independent implementation from Apple's public
// file format documentation, written without reading that code.

import (
	"crypto/sha256"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"slices"
	"strings"

	"frostline/internal/plist"
	"frostline/ports"
)

// devicePlatformNames are the Info.plist values that say "device"; simulatorPlatformNames what the simulator's builds say.
const (
	deviceSupported    = "iPhoneOS"
	simulatorSupported = "iPhoneSimulator"
	devicePlatform     = "iphoneos"
	simulatorPlatform  = "iphonesimulator"
)

// encryptedRefusal answers an App Store download: its code is encrypted (FairPlay) for one device and account. It is never
// decrypted here.
func encryptedRefusal(base string) *ports.AppError {
	return usage(base+" is encrypted by the App Store (FairPlay), so it cannot run here.",
		"An app downloaded from the App Store is encrypted for one Apple device and account. Frostline runs unencrypted builds only, and never decrypts one.",
		"add an unencrypted build of the app: an Xcode archive or export (development, ad hoc or enterprise), or a simulator build")
}

// convertDevice makes a staged device build into a simulator build, in place. A simulator build is left exactly as it is. A
// device build is converted when its Info.plist says iPhoneOS or its executable says platform iOS; a file that cannot be made
// a simulator one (encrypted, arm64e only, 32-bit) refuses the whole app with the reason. Every byte it writes is charged to
// space, the add's unpack budget, before it is written (replaceFile).
func convertDevice(app string, space *room) error {
	info := readInfo(app)
	if info == nil || info.Executable == nil {
		return nil // checkBuild says what is missing
	}
	base := filepath.Base(app)
	devicePlist := slices.Contains(info.Platforms, deviceSupported) && !slices.Contains(info.Platforms, simulatorSupported)
	exe, found := executablePath(app, *info.Executable)
	var exeImage *deviceImage
	var exeErr error
	if found {
		exeImage, exeErr = inspectFile(exe)
	}
	if errors.Is(exeErr, errLeaveAlone) {
		exeImage, exeErr = nil, nil
	}
	deviceExe := exeErr == nil && exeImage != nil && exeImage.retag
	if !devicePlist && !deviceExe {
		return nil
	}
	if exeErr != nil {
		return refusalFor(base, *info.Executable, exeErr)
	}
	if exeImage == nil {
		return usage(fmt.Sprintf("%s is a device build (%s), and its executable %s is not an arm64 Mach-O file.", base, strings.Join(info.Platforms, ", "), *info.Executable),
			"Frostline runs a device build's arm64 code as it is, so the executable must be one.",
			"export the build again from Xcode (or add a simulator build), then frostline app add it")
	}

	root, err := filepath.EvalSymlinks(app)
	if err != nil {
		return fmt.Errorf("find the staged app: %w", err)
	}
	images, bundles, err := deviceFiles(root)
	if err != nil {
		return err
	}
	for _, f := range images {
		if f.err != nil {
			return refusalFor(base, f.rel, f.err)
		}
	}
	unreadable := usage(base+" is a device build, and its Info.plist cannot be read to make it a simulator build.",
		"Frostline rewrites the platform keys of a device build's Info.plist, and this one is not a property list it reads.",
		"export the build again from Xcode (or add a simulator build), then frostline app add it")
	if bundles[root] == nil {
		return unreadable
	}
	// The Info.plists first: a bundle's executable signs the hash of its bundle's Info.plist.
	infoHashes := map[string]*[sha256.Size]byte{}
	for dir := range bundles {
		raw, err := readBundleFile(filepath.Join(dir, "Info.plist"))
		if err != nil {
			continue
		}
		rewritten, changed, err := simulatorPlist(raw)
		switch {
		case err != nil && dir == root:
			return unreadable
		case err == nil && changed:
			if len(rewritten) > maxPlistGrowth*len(raw)+plistSlack || len(rewritten) > plistBytes {
				rel, _ := filepath.Rel(root, filepath.Join(dir, "Info.plist"))
				return usage(fmt.Sprintf("%s: %s grows to %d bytes when written out as text (from %d), more than a real Info.plist does.", base, rel, len(rewritten), len(raw)),
					"Frostline writes a device build's Info.plist again to name the simulator. A real one grows a few times at most; this one repeats its values, and written out it would fill the disk.",
					"export the build again from Xcode (or add a simulator build), then frostline app add it")
			}
			if err := replaceFile(filepath.Join(dir, "Info.plist"), space, func(w io.Writer) error { return writeAll(w, rewritten) }); err != nil {
				return budgetOr(err)
			}
			raw = rewritten
		}
		sum := sha256.Sum256(raw)
		infoHashes[dir] = &sum
	}
	for _, f := range images {
		if !f.changes {
			continue
		}
		if err := convertImage(f, bundles, infoHashes, space); err != nil {
			return refusalFor(base, f.rel, err)
		}
	}
	// What only a device uses, and what the conversion made untrue: the provisioning profile, and the old seal of each bundle's
	// resources (the files it lists have changed). Nothing in the simulator reads either (INSTALL-CONTRACT 1c).
	for dir := range bundles {
		for _, rel := range []string{"embedded.mobileprovision", filepath.Join("_CodeSignature", "CodeResources")} {
			p := filepath.Join(dir, rel)
			if st, err := os.Lstat(p); err == nil && st.Mode().IsRegular() {
				if err := os.Remove(p); err != nil {
					return fmt.Errorf("remove %s: %w", rel, err)
				}
			}
		}
		_ = os.Remove(filepath.Join(dir, "_CodeSignature")) // only when it is now empty
	}
	return nil
}

// An Info.plist written as XML grows from its binary form a few times: each key and value gains its markup, and a string
// shared by reference is written at each use. One that grows more than maxPlistGrowth times (plus plistSlack, for the XML
// declaration and the markup of a very small one) repeats what it holds, and is refused rather than written out.
const (
	maxPlistGrowth = 8
	plistSlack     = 4096
)

// budgetError is the unpack budget refusing (or failing) while the conversion writes: it reaches the caller as it is.
type budgetError struct{ err error }

func (e *budgetError) Error() string { return e.err.Error() }
func (e *budgetError) Unwrap() error { return e.err }

func budgetOr(err error) error {
	var b *budgetError
	if errors.As(err, &b) {
		return b.err
	}
	return err
}

// budgetWriter charges what it writes to the add's budget before writing it.
type budgetWriter struct {
	w     io.Writer
	space *room
	n     int64
}

func (b *budgetWriter) Write(p []byte) (int, error) {
	if err := b.space.take(int64(len(p))); err != nil {
		return 0, &budgetError{err}
	}
	n, err := b.w.Write(p)
	b.n += int64(n)
	if err != nil {
		return n, fmt.Errorf("write: %w", err)
	}
	return n, nil
}

func writeAll(w io.Writer, b []byte) error {
	if _, err := w.Write(b); err != nil {
		return fmt.Errorf("write: %w", err)
	}
	return nil
}

func refusalFor(base, rel string, err error) error {
	var budget *budgetError
	if errors.As(err, &budget) {
		return budget.err
	}
	var r *machoRefusal
	if errors.As(err, &r) {
		if r.encrypted {
			return encryptedRefusal(base)
		}
		return usage(fmt.Sprintf("%s: %s %s.", base, rel, r.what), r.why, r.next)
	}
	return usage(fmt.Sprintf("%s: %s is not a Mach-O file Frostline can read (%v).", base, rel, err),
		"A device build runs here only when every executable file in it can be made a simulator one.",
		"export the build again from Xcode, then frostline app add it")
}

func inspectFile(p string) (*deviceImage, error) {
	f, st, err := openStaged(p)
	if err != nil {
		return nil, errLeaveAlone
	}
	defer func() { _ = f.Close() }()
	return inspectDevice(f, st.Size())
}

// deviceFile is one Mach-O file of a device build: whether it is written again, or why it cannot be converted. Its load
// commands are read again when it is converted, not kept (an image may declare 4 MiB of them).
type deviceFile struct {
	err       error
	path, rel string
	changes   bool
}

// bundle is a folder of the app with its own Info.plist: the app itself, an extension, a framework, an App Clip.
type bundle struct {
	executable, identifier string
	entitled               bool // an app or extension: its executable carries entitlements
}

// watchFolder holds a watchOS companion app: its watchOS (arm64_32) code never runs on an iOS simulator and is left as it is.
const watchFolder = "Watch"

// leftAlone says whether a path of the app (relative to it) is in a folder the conversion leaves as it is: the watchOS app, and
// every bundle's _CodeSignature. Its files are only checked for App Store encryption.
func leftAlone(rel string) bool {
	parts := strings.Split(rel, string(filepath.Separator))
	return parts[0] == watchFolder || slices.Contains(parts, "_CodeSignature")
}

// deviceFiles lists the Mach-O files and the bundles of the app at root. Links are never followed (checkBundleLinks has kept
// them inside the app; the file a link names is listed where it is).
func deviceFiles(root string) ([]deviceFile, map[string]*bundle, error) {
	var images []deviceFile
	bundles := map[string]*bundle{}
	err := filepath.WalkDir(root, func(p string, d fs.DirEntry, walkErr error) error {
		if walkErr != nil {
			return walkErr
		}
		rel, _ := filepath.Rel(root, p)
		alone := p != root && leftAlone(rel)
		if d.IsDir() {
			if alone {
				return nil
			}
			ext := strings.ToLower(filepath.Ext(p))
			if p == root || ext == ".app" || ext == ".appex" || ext == ".framework" {
				if b := readBundle(p, p == root || ext != ".framework"); b != nil {
					bundles[p] = b
				}
			}
			return nil
		}
		if !d.Type().IsRegular() {
			return nil
		}
		f, st, err := openStaged(p)
		if err != nil {
			return nil //nolint:nilerr // not a regular file any more: nothing to convert
		}
		defer func() { _ = f.Close() }()
		if machoKind(f) == 0 {
			return nil
		}
		if alone {
			if encryptedFile(f, st.Size()) {
				images = append(images, deviceFile{path: p, rel: rel, err: &machoRefusal{encrypted: true}})
			}
			return nil
		}
		img, inspectErr := inspectDevice(f, st.Size())
		if !errors.Is(inspectErr, errLeaveAlone) {
			images = append(images, deviceFile{path: p, rel: rel, changes: img != nil && img.changes(), err: inspectErr})
		}
		return nil
	})
	if err != nil {
		return nil, nil, fmt.Errorf("list the app's files: %w", err)
	}
	return images, bundles, nil
}

func readBundle(dir string, entitled bool) *bundle {
	raw, err := readBundleFile(filepath.Join(dir, "Info.plist"))
	if err != nil {
		return nil
	}
	top, err := plist.Decode(raw)
	d, ok := top.(*plist.Dict)
	if err != nil || !ok {
		return nil
	}
	b := &bundle{entitled: entitled}
	if v, ok := d.Values["CFBundleExecutable"].(plist.String); ok {
		b.executable = string(v)
	}
	if v, ok := d.Values["CFBundleIdentifier"].(plist.String); ok {
		b.identifier = string(v)
	}
	return b
}

// readBundleFile reads a staged file of at most plistBytes without following a link.
func readBundleFile(p string) ([]byte, error) {
	f, st, err := openStaged(p)
	if err != nil {
		return nil, err
	}
	defer func() { _ = f.Close() }()
	if st.Size() > plistBytes {
		return nil, errors.New("too large")
	}
	raw, err := io.ReadAll(io.LimitReader(f, plistBytes))
	if err != nil {
		return nil, fmt.Errorf("read %s: %w", filepath.Base(p), err)
	}
	return raw, nil
}

// simulatorPlist is an Info.plist as a simulator build of the same app would have it. The platform keys that say "device"
// change; every other key and value stays. changed is false when nothing said "device".
func simulatorPlist(raw []byte) (out []byte, changed bool, err error) {
	top, err := plist.Decode(raw)
	if err != nil {
		return nil, false, fmt.Errorf("read the Info.plist: %w", err)
	}
	d, ok := top.(*plist.Dict)
	if !ok {
		return nil, false, plist.ErrInvalid
	}
	if v, ok := d.Get("CFBundleSupportedPlatforms"); ok {
		if list, isList := v.(plist.Array); isList && slices.Contains(list, plist.Value(plist.String(deviceSupported))) {
			d.Set("CFBundleSupportedPlatforms", plist.Array{plist.String(simulatorSupported)})
			changed = true
		}
	}
	if v, ok := d.Get("DTPlatformName"); ok && v == plist.String(devicePlatform) {
		d.Set("DTPlatformName", plist.String(simulatorPlatform))
		changed = true
	}
	if v, ok := d.Get("DTSDKName"); ok {
		if s, isText := v.(plist.String); isText && strings.HasPrefix(string(s), devicePlatform) {
			d.Set("DTSDKName", plist.String(simulatorPlatform+strings.TrimPrefix(string(s), devicePlatform)))
			changed = true
		}
	}
	if !changed {
		return raw, false, nil
	}
	if out, err = plist.EncodeXML(d); err != nil {
		return nil, false, fmt.Errorf("write the Info.plist: %w", err)
	}
	return out, true, nil
}

// simulatorEntitlement says whether a device build's entitlement is kept when it is signed for the simulator: the ones a
// developer can ask for (Apple's public com.apple.developer.* capabilities, app groups, the keychain and identity keys a
// provisioning profile grants). Private Apple entitlements, which no third-party build may carry, and anything else are dropped.
func simulatorEntitlement(key string) bool {
	switch key {
	case "application-identifier", "keychain-access-groups", "aps-environment", "get-task-allow",
		"com.apple.security.application-groups":
		return true
	}
	return strings.HasPrefix(key, "com.apple.developer.")
}

// simulatorEntitlements filters a device signature's entitlements (XML); nil when none are left or they cannot be read.
func simulatorEntitlements(raw []byte) []byte {
	if raw == nil {
		return nil
	}
	top, err := plist.Decode(raw)
	d, ok := top.(*plist.Dict)
	if err != nil || !ok {
		return nil
	}
	kept := plist.NewDict()
	for _, k := range d.Keys {
		if simulatorEntitlement(k) {
			kept.Set(k, d.Values[k])
		}
	}
	if len(kept.Keys) == 0 {
		return nil
	}
	out, err := plist.EncodeXML(kept)
	if err != nil {
		return nil
	}
	return out
}

// convertImage writes one Mach-O file again as a simulator one, in place by rename.
func convertImage(f deviceFile, bundles map[string]*bundle, infoHashes map[string]*[sha256.Size]byte, space *room) error {
	src, st, err := openStaged(f.path)
	if err != nil {
		return fmt.Errorf("open: %w", err)
	}
	defer func() { _ = src.Close() }()
	img, err := inspectDevice(src, st.Size()) // as deviceFiles read it: nothing else writes the private staging folder
	if err != nil {
		return err
	}
	oldID, oldEntitlements := oldSignature(src, img)
	plan := signPlan{identifier: oldID}
	dir := filepath.Dir(f.path)
	if b := bundles[dir]; b != nil && b.executable == filepath.Base(f.path) {
		plan.info = infoHashes[dir]
		if plainIdentifier(b.identifier) {
			plan.identifier = b.identifier
		}
		if b.entitled {
			plan.entitlements = simulatorEntitlements(oldEntitlements)
		}
	}
	if plan.identifier == "" {
		plan.identifier = strings.TrimSuffix(filepath.Base(f.path), filepath.Ext(f.path))
		if !plainIdentifier(plan.identifier) {
			plan.identifier = "frostline.converted"
		}
	}
	return replaceFile(f.path, space, func(w io.Writer) error { return writeImage(src, img, w, plan) })
}

// replaceFile writes a new file beside p and renames it over p, so a hard link to the old file (an archive may make them) keeps
// the old bytes and nothing ever sees half a file. The permission bits are p's. Every byte written is charged to space first
// (both files are on disk until the rename); then what the old file held is given back, up to what was written.
func replaceFile(p string, space *room, write func(io.Writer) error) error {
	st, err := os.Lstat(p)
	if err != nil {
		return fmt.Errorf("stat %s: %w", filepath.Base(p), err)
	}
	tmp, err := os.CreateTemp(filepath.Dir(p), ".frostline-device-*")
	if err != nil {
		return fmt.Errorf("make a file beside %s: %w", filepath.Base(p), err)
	}
	done := false
	defer func() {
		if !done {
			_ = tmp.Close()
			_ = os.Remove(tmp.Name())
		}
	}()
	out := &budgetWriter{w: tmp, space: space}
	if err := write(out); err != nil {
		return err
	}
	if err := tmp.Chmod(st.Mode().Perm()); err != nil {
		return fmt.Errorf("set the mode of %s: %w", filepath.Base(p), err)
	}
	if err := tmp.Close(); err != nil {
		return fmt.Errorf("write %s: %w", filepath.Base(p), err)
	}
	if err := os.Rename(tmp.Name(), p); err != nil {
		return fmt.Errorf("replace %s: %w", filepath.Base(p), err)
	}
	done = true
	space.give(min(st.Size(), out.n))
	return nil
}
