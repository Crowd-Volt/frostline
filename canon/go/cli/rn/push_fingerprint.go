package rn

import (
	"crypto/sha256"
	"encoding/hex"
	"path/filepath"
	"sort"
	"strings"
)

// pushPkgVersion is one installed iOS package of the project: its name and version from package.json.
type pushPkgVersion struct {
	name, version string
}

// pushPackageScan is native_package_versions' state: the node_modules folders already walked (by real path) and what they hold.
type pushPackageScan struct {
	visited map[string]bool
	found   map[pushPkgVersion]bool
}

// pushNativePackageVersions finds the installed iOS packages of project, nested and pnpm ones included, sorted.
func pushNativePackageVersions(project string) ([]pushPkgVersion, error) {
	scan := &pushPackageScan{visited: map[string]bool{}, found: map[pushPkgVersion]bool{}}
	workspace := project
	for _, parent := range pushWithParents(project) {
		if pushExists(parent + "/.git") {
			workspace = parent
			break
		}
		spec := parent + "/package.json"
		if !pushIsFile(spec) {
			continue
		}
		data, err := pushReadFile(spec)
		if err != nil {
			return nil, pushOsErr(err)
		}
		doc, err := pushParseJSON(data)
		if err != nil {
			return nil, err
		}
		if m, ok := doc.(map[string]any); ok && pushPyTruthy(m["workspaces"]) {
			workspace = parent
			break
		}
	}
	for _, directory := range pushWithParents(project) {
		if err := scan.packages(directory + "/node_modules"); err != nil {
			return nil, err
		}
		if directory == workspace {
			break
		}
	}
	if len(scan.visited) == 0 {
		return nil, pushValueErr("install project dependencies before fingerprinting")
	}
	out := make([]pushPkgVersion, 0, len(scan.found))
	for p := range scan.found {
		out = append(out, p)
	}
	sort.Slice(out, func(i, j int) bool {
		if out[i].name != out[j].name {
			return out[i].name < out[j].name
		}
		return out[i].version < out[j].version
	})
	return out, nil
}

// pushWithParents is (project, *project.parents).
func pushWithParents(project string) []string {
	out := []string{project}
	for dir := project; dir != "/" && dir != "."; {
		dir = filepath.Dir(dir)
		out = append(out, dir)
	}
	return out
}

func (s *pushPackageScan) packages(folder string) error {
	if !pushIsDir(folder) {
		return nil
	}
	canonical, _ := pushPyResolve(folder)
	if s.visited[canonical] {
		return nil
	}
	s.visited[canonical] = true
	children, err := pushReadDir(folder)
	if err != nil {
		return pushOsErr(err)
	}
	for _, child := range children {
		name, path := child.Name(), folder+"/"+child.Name()
		if name == ".pnpm" {
			stores, err := pushReadDir(path)
			if err != nil {
				return pushOsErr(err)
			}
			for _, store := range stores {
				if err := s.packages(path + "/" + store.Name() + "/node_modules"); err != nil {
					return err
				}
			}
			continue
		}
		if strings.HasPrefix(name, ".") {
			continue
		}
		candidates := []string{path}
		if strings.HasPrefix(name, "@") && pushIsDir(path) {
			scoped, err := pushReadDir(path)
			if err != nil {
				return pushOsErr(err)
			}
			candidates = candidates[:0]
			for _, e := range scoped {
				candidates = append(candidates, path+"/"+e.Name())
			}
		}
		for _, pkg := range candidates {
			if err := s.inspect(pkg); err != nil {
				return err
			}
		}
	}
	return nil
}

func (s *pushPackageScan) inspect(pkg string) error {
	spec := pkg + "/package.json"
	if !pushIsFile(spec) {
		return nil
	}
	resolved, _ := pushPyResolve(pkg)
	native := pushIsDir(pkg+"/ios") || pushIsFile(pkg+"/expo-module.config.json")
	if !native {
		entries, err := pushReadDir(pkg)
		if err != nil {
			return pushOsErr(err)
		}
		for _, e := range entries {
			if strings.Contains(e.Name(), ".podspec") {
				native = true
				break
			}
		}
	}
	if native {
		data, err := pushReadFile(spec)
		if err != nil {
			return pushOsErr(err)
		}
		doc, err := pushParseJSON(data)
		if err != nil {
			return err
		}
		if meta, ok := doc.(map[string]any); ok {
			name, nameOK := meta["name"].(string)
			version, versionOK := meta["version"].(string)
			if nameOK && versionOK {
				s.found[pushPkgVersion{name, version}] = true
			}
		}
	}
	return s.packages(resolved + "/node_modules")
}

var (
	pushIosSkippedFolders = map[string]bool{"Pods": true, "build": true, "DerivedData": true, "xcuserdata": true}
	pushIosSkippedFiles   = map[string]bool{".DS_Store": true, ".xcode.env.local": true}
	pushNativeConfigNames = []string{"app.config.js", "app.config.ts", "app.config.mjs", "react-native.config.js", "Podfile.lock", "eas.json"}
)

// pushNativeFingerprint is the hash of everything that decides whether a built native shell still fits the project: the iOS
// sources, the prebuild configuration, the installed native packages and the toolchain. JavaScript is not in it. The hash
// is the Python extension's byte for byte, so shells it cached are still found.
func pushNativeFingerprint(project string, toolchain []any, extraInputs []string) (string, error) {
	native := map[string]any{}
	ios := project + "/ios"
	if pushIsDir(ios) {
		if err := pushHashIOS(project, "ios", native); err != nil {
			return "", err
		}
	}
	for _, name := range append(append([]string{}, pushNativeConfigNames...), extraInputs...) {
		path := project + "/" + name
		if strings.HasPrefix(name, "/") {
			path = name
		}
		if pushIsFile(path) {
			sum, err := pushHashFile(path)
			if err != nil {
				return "", pushOsErr(err)
			}
			native[name] = sum
			continue
		}
		if pushContains(extraInputs, name) {
			return "", pushValueErr("native input does not exist: %s", name)
		}
	}
	if config := project + "/app.json"; pushIsFile(config) {
		value, err := pushAppConfig(config, pushIsDir(ios))
		if err != nil {
			return "", err
		}
		native["app.json"] = value
	}
	if len(native) == 0 {
		return "", pushValueErr("no ios sources or prebuild config found")
	}
	versions, err := pushNativePackageVersions(project)
	if err != nil {
		return "", err
	}
	packages := make([]any, len(versions))
	for i, v := range versions {
		packages[i] = []any{v.name, v.version}
	}
	receipt := map[string]any{"version": 1, "native": native, "packages": packages, "toolchain": toolchain}
	text, err := pushPyJSON(receipt, true)
	if err != nil {
		return "", err
	}
	sum := sha256.Sum256([]byte(text))
	return hex.EncodeToString(sum[:]), nil
}

func pushContains(list []string, name string) bool {
	for _, item := range list {
		if item == name {
			return true
		}
	}
	return false
}

// pushAppConfig is the part of app.json that native builds depend on. Plugins may consume custom fields, so a config with
// plugins is kept whole; otherwise `extra` and `description` are dropped.
func pushAppConfig(path string, hasIOS bool) (any, error) {
	data, err := pushReadFile(path)
	if err != nil {
		return nil, pushOsErr(err)
	}
	doc, err := pushParseJSON(data)
	if err != nil {
		return nil, err
	}
	raw, ok := doc.(map[string]any)
	if !ok {
		return nil, pushValueErr("app.json must hold an object")
	}
	if expo, ok := raw["expo"].(map[string]any); ok {
		if pushPyTruthy(expo["plugins"]) {
			return expo, nil
		}
		return pushWithout(expo, "extra", "description"), nil
	}
	if hasIOS {
		return raw, nil
	}
	return pushWithout(raw, "displayName"), nil
}

func pushWithout(m map[string]any, drop ...string) map[string]any {
	out := make(map[string]any, len(m))
	for k, v := range m {
		if !pushContains(drop, k) {
			out[k] = v
		}
	}
	return out
}

// pushHashIOS is the os.walk of the ios folder: Pods, build, DerivedData and xcuserdata are not entered, links to folders are
// not followed, and an unreadable folder is skipped silently.
func pushHashIOS(project, rel string, native map[string]any) error {
	entries, err := pushReadDir(project + "/" + rel)
	if err != nil {
		return nil //nolint:nilerr // os.walk ignores a folder it cannot list
	}
	var folders []string
	for _, entry := range entries {
		name := entry.Name()
		path := project + "/" + rel + "/" + name
		if pushIsDir(path) {
			if !pushIosSkippedFolders[name] && !pushIsSymlink(path) {
				folders = append(folders, rel+"/"+name)
			}
			continue
		}
		if pushIosSkippedFiles[name] {
			continue
		}
		sum, err := pushHashFile(path)
		if err != nil {
			return pushOsErr(err)
		}
		native[rel+"/"+name] = sum
	}
	for _, folder := range folders {
		if err := pushHashIOS(project, folder, native); err != nil {
			return err
		}
	}
	return nil
}
