package rn

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"io"
	"io/fs"
	"os"
	"runtime"
	"sort"
	"strings"
)

// pushMachoMagics are the first four bytes of a Mach-O image: thin, in both byte orders, 32 and 64 bit, and fat.
var pushMachoMagics = [][]byte{
	{0xfe, 0xed, 0xfa, 0xce}, {0xce, 0xfa, 0xed, 0xfe}, {0xfe, 0xed, 0xfa, 0xcf}, {0xcf, 0xfa, 0xed, 0xfe},
	{0xca, 0xfe, 0xba, 0xbe}, {0xbe, 0xba, 0xfe, 0xca}, {0xca, 0xfe, 0xba, 0xbf}, {0xbf, 0xba, 0xfe, 0xca},
}

// pushHermesMagic starts a Hermes bytecode bundle.
var pushHermesMagic = []byte{0xc6, 0x1f, 0xbc, 0x03, 0xc1, 0x03, 0x19, 0x1f}

func pushIsMacho(prefix []byte) bool {
	for _, magic := range pushMachoMagics {
		if bytes.Equal(prefix, magic) {
			return true
		}
	}
	return false
}

// pushProtectedEntry is what protected_shell_files records about one entry of the shell: a link's target, a metadata folder, or
// the digest and execute bits of a Mach-O image and of the signing files.
type pushProtectedEntry struct {
	link string
	sum  string
	exec fs.FileMode
	kind byte
}

// pushProtectedShellFiles records everything a JavaScript-only update must leave alone: links, code-signature and provisioning
// files, Info.plist, and every Mach-O image (bytes and execute bits). The shell is compared before and after the splice.
func pushProtectedShellFiles(app string) (map[string]pushProtectedEntry, error) {
	entries, err := pushWalkTree(app)
	if err != nil {
		return nil, pushOsErr(err)
	}
	protected := make(map[string]pushProtectedEntry, len(entries))
	for _, e := range entries {
		path := app + "/" + e.rel
		metadata := pushIsSigningMetadata(e.rel)
		switch {
		case e.isLink():
			target, err := pushReadlink(path)
			if err != nil {
				return nil, pushOsErr(err)
			}
			protected[e.rel] = pushProtectedEntry{kind: 'l', link: target}
		case e.isDir():
			if metadata {
				protected[e.rel] = pushProtectedEntry{kind: 'd'}
			}
		case e.mode.IsRegular():
			entry, keep, err := pushProtectFile(path, metadata)
			if err != nil {
				return nil, pushOsErr(err)
			}
			if keep {
				protected[e.rel] = entry
			}
		}
	}
	return protected, nil
}

func pushIsSigningMetadata(rel string) bool {
	for _, part := range strings.Split(rel, "/") {
		if strings.EqualFold(part, "_codesignature") {
			return true
		}
	}
	name := rel[strings.LastIndexByte(rel, '/')+1:]
	return strings.EqualFold(name, "info.plist") || strings.EqualFold(name, "embedded.mobileprovision")
}

func pushProtectFile(path string, metadata bool) (pushProtectedEntry, bool, error) {
	f, err := pushOpen(path, os.O_RDONLY, 0)
	if err != nil {
		return pushProtectedEntry{}, false, err
	}
	defer pushCloseQuiet(f)
	prefix := make([]byte, 4)
	got, err := io.ReadFull(f, prefix)
	if err != nil && !errors.Is(err, io.EOF) && !errors.Is(err, io.ErrUnexpectedEOF) {
		return pushProtectedEntry{}, false, err
	}
	prefix = prefix[:got]
	if !metadata && !pushIsMacho(prefix) {
		return pushProtectedEntry{}, false, nil
	}
	sum := sha256.New()
	sum.Write(prefix)
	if _, err = io.Copy(sum, f); err != nil {
		return pushProtectedEntry{}, false, err
	}
	info, err := f.Stat()
	if err != nil {
		return pushProtectedEntry{}, false, err
	}
	return pushProtectedEntry{kind: 'f', sum: hex.EncodeToString(sum.Sum(nil)), exec: info.Mode() & 0o111}, true, nil
}

// pushRestoreMachoModes makes every Mach-O image executable again. Some CI artifact ZIPs strip the execute bits; the signed
// bytes are not touched.
func pushRestoreMachoModes(app string) error {
	entries, err := pushWalkTree(app)
	if err != nil {
		return pushOsErr(err)
	}
	for _, e := range entries {
		if e.isLink() || !e.mode.IsRegular() || e.mode&0o111 != 0 {
			continue
		}
		path := app + "/" + e.rel
		magic, err := pushPrefix(path, 4)
		if err != nil {
			return pushOsErr(err)
		}
		if pushIsMacho(magic) {
			if err := os.Chmod(path, 0o755); err != nil { //nolint:gosec // an app executable is 0755 by definition
				return pushOsErr(err)
			}
		}
	}
	return nil
}

// pushEmbedBundle returns the file to put into the shell: the exported bundle itself, or, when the shell embeds Hermes bytecode,
// the bundle compiled by hermesc. The bytecode version must be the shell's.
func pushEmbedBundle(ctx context.Context, bundle, previous, hermesc, project string, env []string, out, errw io.Writer) (string, error) {
	head, err := pushPrefix(previous, 12)
	if err != nil {
		return "", pushOsErr(err)
	}
	if !bytes.HasPrefix(head, pushHermesMagic) {
		return bundle, nil
	}
	actual, err := pushPrefix(bundle, 12)
	if err != nil {
		return "", pushOsErr(err)
	}
	if !bytes.HasPrefix(actual, pushHermesMagic) {
		if hermesc == "" {
			hermesc = pushBundledHermesc(project)
		}
		if hermesc == "" {
			return "", pushValueErr("this shell embeds Hermes bytecode; pass the matching compiler with --hermesc")
		}
		compiled := bundle[:len(bundle)-len(pushPySuffix(bundle))] + ".hbc"
		err = pushRun(ctx, []string{hermesc, "-emit-binary", "-O", "-out", compiled, bundle}, project, env, out, errw)
		if err != nil {
			return "", err
		}
		bundle = compiled
		if actual, err = pushPrefix(bundle, 12); err != nil {
			return "", pushOsErr(err)
		}
	}
	if !bytes.Equal(actual, head) {
		return "", pushValueErr("exported Hermes bytecode version does not match the shell")
	}
	return bundle, nil
}

// pushBundledHermesc is the compiler React Native ships for this host, under node_modules/react-native/sdks/hermesc.
func pushBundledHermesc(project string) string {
	root := project + "/node_modules/react-native/sdks/hermesc"
	want := "linux64-bin"
	if runtime.GOOS == "darwin" {
		want = "osx-bin"
	}
	entries, err := pushReadDir(root)
	if err != nil {
		return ""
	}
	for _, e := range entries { // sorted, as the Python sorted its glob
		candidate := root + "/" + e.Name() + "/hermesc"
		if e.Name() == want && pushIsDir(root+"/"+e.Name()) && pushExists(candidate) {
			return candidate
		}
	}
	return ""
}

// pushSpliceLayout checks that the export, a tree relative to the release shell's root, only holds files that replace files
// of the shell's embedded asset folders, and returns them (relative, slash separated, in path order).
func pushSpliceLayout(shellPath, assets, assetPath string) ([]string, error) {
	shell, err := pushPyResolve(shellPath)
	if err != nil {
		return nil, err
	}
	exported, err := pushWalkTree(assets)
	if err != nil {
		return nil, pushOsErr(err)
	}
	if len(exported) == 0 {
		return nil, nil
	}
	sort.Slice(exported, func(i, j int) bool { return pushPathLess(exported[i].rel, exported[j].rel) })
	target := shell + "/" + assetPath
	resolvedTarget, _ := pushPyResolve(target)
	if !pushIsDir(target) || pushIsSymlink(target) || !pushIsRelativeTo(resolvedTarget, shell) {
		return nil, pushValueErr("shell has no embedded asset directory at %s", assetPath)
	}
	inside, err := pushWalkTree(target)
	if err != nil {
		return nil, pushOsErr(err)
	}
	branches := map[string]bool{}
	for _, e := range inside {
		if e.mode.IsRegular() {
			branches[pushParentOf(assetPath+"/"+e.rel)] = true
		}
	}
	if len(branches) == 0 {
		return nil, pushValueErr("shell has no embedded asset files at %s", assetPath)
	}
	var files []string
	for _, e := range exported {
		switch {
		case e.isLink():
			return nil, pushValueErr("export contains a link at %s", e.rel)
		case e.isDir():
			continue
		case !e.mode.IsRegular() || !branches[pushParentOf(e.rel)]:
			return nil, pushValueErr("export asset %s has no matching directory in the shell; use the shell root as assets-dest", e.rel)
		}
		dest := shell + "/" + e.rel
		resolvedDest, _ := pushPyResolve(dest)
		if pushIsSymlink(dest) || !pushIsRelativeTo(resolvedDest, resolvedTarget) || (pushExists(dest) && !pushIsFile(dest)) {
			return nil, pushValueErr("export asset would overwrite an incompatible shell entry at %s", e.rel)
		}
		files = append(files, e.rel)
	}
	return files, nil
}

// pushParentOf is PurePath.parent as text: "." for a top-level name.
func pushParentOf(rel string) string {
	if i := strings.LastIndexByte(rel, '/'); i >= 0 {
		return rel[:i]
	}
	return "."
}

// pushPathLess is Path ordering: component by component, not the text.
func pushPathLess(a, b string) bool {
	pa, pb := strings.Split(a, "/"), strings.Split(b, "/")
	for i := 0; i < len(pa) && i < len(pb); i++ {
		if pa[i] != pb[i] {
			return pa[i] < pb[i]
		}
	}
	return len(pa) < len(pb)
}
