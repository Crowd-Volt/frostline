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
	"os/exec"
	"path/filepath"
	"slices"
	"sort"
	"strings"

	"frostline/domain/lazyre"
)

// A build folder of Xcode or CocoaPods is made, not written: it is no input.
var (
	madeFolders = map[string]bool{"Pods": true, "build": true, "DerivedData": true, "xcuserdata": true}
	madeFiles   = map[string]bool{".DS_Store": true, ".xcode.env.local": true}
	// nativeConfigs decide what a prebuild or pod install makes.
	nativeConfigs = []string{"app.config.js", "app.config.ts", "app.config.mjs", "app.config.cjs", "react-native.config.js"}
	// nativePatch is a patch-package, pnpm or Yarn patch that touches a file the native build compiles.
	nativePatch = lazyre.New(`(?m)^(?:\+\+\+|---) .*\.(?:h|hpp|m|mm|c|cc|cpp|swift|rb|podspec)\s*$`)
)

// nativeInputs is everything that decides whether a native build still fits the project, name to value: the ios folder's
// own sources, the configuration, native patches and the installed packages with native code. JavaScript is not in it.
func nativeInputs(ctx context.Context, project string, extra []string) (map[string]string, error) {
	inputs := map[string]string{}
	ios, err := iosSources(ctx, project)
	if err != nil {
		return nil, err
	}
	for _, rel := range append(ios, nativeConfigs...) {
		if err := addFile(inputs, rel, filepath.Join(project, rel)); err != nil {
			return nil, err
		}
	}
	if err := addAppConfig(inputs, filepath.Join(project, "app.json"), len(ios) > 0); err != nil {
		return nil, err
	}
	if err := addPatches(inputs, project); err != nil {
		return nil, err
	}
	for _, name := range extra {
		path := name
		if !filepath.IsAbs(path) {
			path = filepath.Join(project, name)
		}
		if info, serr := os.Stat(path); serr != nil || !info.Mode().IsRegular() {
			return nil, pushError("the native input %s is not a file", name)
		}
		if err := addFile(inputs, name, path); err != nil {
			return nil, err
		}
	}
	if len(inputs) == 0 {
		return nil, pushError("%s is no React Native project: it has no app.json, app.config or ios folder. Run this in the project, or pass --project", project)
	}
	return inputs, addPackages(inputs, project)
}

func addFile(inputs map[string]string, name, path string) error {
	data, err := hostReadFile(path)
	if errors.Is(err, fs.ErrNotExist) {
		return nil
	}
	if err != nil {
		return fmt.Errorf("rn push: %w", err)
	}
	inputs[name] = digest(data)
	return nil
}

func digest(data []byte) string {
	sum := sha256.Sum256(data)
	return hex.EncodeToString(sum[:])
}

// iosSources lists the ios folder's own files. In a git checkout that is what git would commit, so an ignored ios folder
// (Expo makes it from the configuration) counts on no machine, and a Mac that ran the prebuild agrees with a Linux one that
// did not.
func iosSources(ctx context.Context, project string) ([]string, error) {
	if info, err := os.Stat(filepath.Join(project, "ios")); err != nil || !info.IsDir() {
		return nil, nil //nolint:nilerr // no ios folder is an answer
	}
	var found []string
	cmd := exec.CommandContext(ctx, "git", "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", "ios")
	cmd.Dir = project
	if listed, err := cmd.Output(); err == nil {
		found = strings.Split(strings.TrimRight(string(listed), "\x00"), "\x00")
	} else {
		walked, werr := walkTree(filepath.Join(project, "ios"))
		if werr != nil {
			return nil, werr
		}
		for _, entry := range walked {
			found = append(found, "ios/"+entry.rel)
		}
	}
	slices.Sort(found)
	return slices.DeleteFunc(slices.Compact(found), func(rel string) bool {
		parts := strings.Split(rel, "/")
		info, err := os.Stat(filepath.Join(project, rel))
		return err != nil || !info.Mode().IsRegular() || madeFiles[parts[len(parts)-1]] ||
			slices.ContainsFunc(parts[:len(parts)-1], func(part string) bool { return madeFolders[part] })
	}), nil
}

// addAppConfig adds the part of app.json that native builds read. A config plugin may read any field, so a config with plugins
// counts whole; without plugins `extra` and `description` do not.
func addAppConfig(inputs map[string]string, path string, hasIOS bool) error {
	data, err := hostReadFile(path)
	if errors.Is(err, fs.ErrNotExist) {
		return nil
	}
	var config map[string]any
	if err == nil {
		err = json.Unmarshal(data, &config)
	}
	if err != nil {
		return fmt.Errorf("rn push: app.json: %w", err)
	}
	expo, isExpo := config["expo"].(map[string]any)
	if isExpo {
		config = expo
	}
	plugins, _ := config["plugins"].([]any)
	if isExpo && len(plugins) == 0 {
		delete(config, "extra")
		delete(config, "description")
	} else if !isExpo && !hasIOS {
		delete(config, "displayName")
	}
	canonical, err := json.Marshal(config) // sorted keys, no layout
	if err != nil {
		return fmt.Errorf("rn push: app.json: %w", err)
	}
	inputs["app.json"] = digest(canonical)
	return nil
}

func addPatches(inputs map[string]string, project string) error {
	for _, dir := range upward(project) {
		for _, folder := range []string{"patches", ".yarn/patches"} {
			files := hostGlob(filepath.Join(dir, folder, "*.patch"))
			for _, path := range files {
				data, err := hostReadFile(path)
				if err != nil {
					return fmt.Errorf("rn push: %w", err)
				}
				if nativePatch.Match(data) {
					inputs["patch "+filepath.Base(path)] = digest(data)
				}
			}
		}
	}
	return nil
}

// upward is project and the folders above it up to its workspace: the one with .git or a package.json that names workspaces.
func upward(project string) []string {
	dirs := []string{project}
	for dir := project; ; {
		if _, err := os.Stat(filepath.Join(dir, ".git")); err == nil {
			return dirs
		}
		var pkg struct {
			Workspaces json.RawMessage `json:"workspaces"`
		}
		if data, err := hostReadFile(filepath.Join(dir, "package.json")); err == nil && json.Unmarshal(data, &pkg) == nil && len(pkg.Workspaces) > 0 {
			return dirs
		}
		parent := filepath.Dir(dir)
		if parent == dir {
			return []string{project} // no workspace above: the project stands alone
		}
		dir = parent
		dirs = append(dirs, dir)
	}
}

// addPackages adds every installed package that holds native iOS code, with its version: hoisted, nested and pnpm ones.
func addPackages(inputs map[string]string, project string) error {
	scan := packageScan{visited: map[string]bool{}, versions: map[string][]string{}}
	for _, dir := range upward(project) {
		if err := scan.folder(filepath.Join(dir, "node_modules")); err != nil {
			return err
		}
	}
	if len(scan.visited) == 0 {
		return pushError("%s has no node_modules: install the project's dependencies first", project)
	}
	for name, versions := range scan.versions {
		sort.Strings(versions)
		inputs["package "+name] = strings.Join(slices.Compact(versions), ", ")
	}
	return nil
}

type packageScan struct {
	visited  map[string]bool
	versions map[string][]string
}

func (s *packageScan) folder(path string) error {
	resolved, err := filepath.EvalSymlinks(path)
	if err != nil || s.visited[resolved] {
		return nil //nolint:nilerr // no such folder: nothing is installed there
	}
	s.visited[resolved] = true
	children, err := hostReadDir(resolved)
	if err != nil {
		return fmt.Errorf("rn push: %w", err)
	}
	for _, child := range children {
		name, at := child.Name(), filepath.Join(resolved, child.Name())
		switch {
		case name == ".pnpm":
			stores := hostGlob(filepath.Join(at, "*", "node_modules"))
			for _, store := range stores {
				if err := s.folder(store); err != nil {
					return err
				}
			}
		case strings.HasPrefix(name, "."):
		case strings.HasPrefix(name, "@"):
			scoped, rerr := hostReadDir(at)
			if rerr != nil {
				continue
			}
			for _, pkg := range scoped {
				if err := s.pkg(filepath.Join(at, pkg.Name())); err != nil {
					return err
				}
			}
		default:
			if err := s.pkg(at); err != nil {
				return err
			}
		}
	}
	return nil
}

func (s *packageScan) pkg(path string) error {
	data, err := hostReadFile(filepath.Join(path, "package.json"))
	if err != nil {
		return nil //nolint:nilerr // not a package
	}
	if hasNative(path) {
		var meta struct {
			Name    string `json:"name"`
			Version string `json:"version"`
		}
		if json.Unmarshal(bytes.TrimPrefix(data, []byte("\xef\xbb\xbf")), &meta) == nil && meta.Name != "" {
			s.versions[meta.Name] = append(s.versions[meta.Name], meta.Version)
		}
	}
	return s.folder(filepath.Join(path, "node_modules"))
}

func hasNative(pkg string) bool {
	if info, err := os.Stat(filepath.Join(pkg, "ios")); err == nil && info.IsDir() {
		return true
	}
	if _, err := os.Stat(filepath.Join(pkg, "expo-module.config.json")); err == nil {
		return true
	}
	specs := hostGlob(filepath.Join(pkg, "*.podspec"))
	return len(specs) > 0
}

// nativeChanges says in words how the project differs from what the shell was built from, sorted.
func nativeChanges(built, now map[string]string) []string {
	var out []string
	for name, was := range built {
		pkg, isPackage := strings.CutPrefix(name, "package ")
		is, present := now[name]
		switch {
		case !present && isPackage:
			out = append(out, pkg+" "+was+" removed")
		case !present:
			out = append(out, name+" removed")
		case is == was:
		case isPackage:
			out = append(out, pkg+" "+was+" → "+is)
		default:
			out = append(out, name+" changed")
		}
	}
	for name, is := range now {
		if _, present := built[name]; present {
			continue
		}
		if pkg, isPackage := strings.CutPrefix(name, "package "); isPackage {
			out = append(out, pkg+" "+is+" added")
		} else {
			out = append(out, name+" added")
		}
	}
	sort.Strings(out)
	return out
}

func union(a, b []string) []string {
	out := append(append([]string{}, a...), b...)
	slices.Sort(out)
	return slices.Compact(out)
}
