//go:build linux

package appstore

import (
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"

	"frostline/domain/appdata"
	"frostline/domain/lifecycle"
	"frostline/domain/observe"
	"frostline/ports"
)

const syscallNoFollow = syscall.O_NOFOLLOW

// bundlePaths is one namespace for every path of an archive, so two entries that differ
// only in case, a file with children, a duplicate or a link that leaves the tree is refused.
type bundlePaths struct {
	prefixes map[string]string
	entries  map[string]bool
	links    map[string]string
	limit    int
	depth    int
}

var errManifestPath = errors.New("invalid app manifest path")

func newBundlePaths(depth int) *bundlePaths {
	return &bundlePaths{prefixes: map[string]string{}, entries: map[string]bool{}, links: map[string]string{}, limit: treeCap, depth: depth}
}

func plainText(s string) bool {
	if len(s) > pathBytes || strings.ContainsRune(s, '\\') {
		return false
	}
	for _, r := range s {
		if r < 32 || r == 127 {
			return false
		}
	}
	return true
}

// add records one entry and answers how many folders it makes that no earlier entry made: the folder itself when it is one, and
// every parent no earlier path already named. Each costs a block and an inode on disk, so the callers count them against
// their budget. A folder listed again is accepted (tar and zip tools write one twice), at no cost; any other repeat is refused.
func (b *bundlePaths) add(p string, directory bool, target string, isLink bool) (folders int, err error) {
	if !plainText(p) {
		return 0, errManifestPath
	}
	parts := strings.Split(p, "/")
	if len(parts) > b.depth {
		return 0, errManifestPath
	}
	for _, part := range parts {
		if part == "" || part == "." || part == ".." || len(part) > nameBytes {
			return 0, errManifestPath
		}
	}
	if again, dup := b.entries[p]; dup {
		if !again || !directory {
			return 0, errors.New("duplicate app manifest path")
		}
		return 0, nil
	}
	for end := 1; end <= len(parts); end++ {
		prefix := strings.Join(parts[:end], "/")
		key := folded(prefix)
		have, seen := b.prefixes[key]
		if seen && have != prefix {
			return 0, errors.New("case-colliding app manifest paths")
		}
		if !seen && (end < len(parts) || directory) {
			folders++
		}
		b.prefixes[key] = prefix
		if dir, known := b.entries[prefix]; end < len(parts) && known && !dir {
			return 0, errors.New("app manifest has a non-directory parent")
		}
		if len(b.prefixes) > b.limit {
			return 0, errors.New("app tree exceeds its entry limit")
		}
	}
	b.entries[p] = directory
	if isLink {
		if target == "" || len(target) > pathBytes || strings.HasPrefix(target, "/") || !plainText(target) {
			return 0, errors.New("invalid app manifest symlink")
		}
		b.links[p] = target
	}
	return folders, nil
}

func (b *bundlePaths) finish() error {
	for _, p := range b.prefixes {
		parent, _, found := cutLast(p, "/")
		if dir, known := b.entries[parent]; found && parent != "" && known && !dir {
			return errors.New("app manifest has a non-directory parent")
		}
	}
	normalized := make(map[string]string, len(b.links))
	for p, target := range b.links {
		normalized[folded(p)] = target
	}
	for p := range b.links {
		if err := validateLink(p, b.links, false); err != nil {
			return err
		}
		if err := validateLink(folded(p), normalized, true); err != nil {
			return err
		}
	}
	return nil
}

func cutLast(s, sep string) (before, after string, found bool) {
	i := strings.LastIndex(s, sep)
	if i < 0 {
		return "", s, false
	}
	return s[:i], s[i+len(sep):], true
}

func validateLink(p string, links map[string]string, fold bool) error {
	pending := strings.Split(p, "/")
	var parts []string
	hops := 0
	for len(pending) > 0 {
		part := pending[0]
		pending = pending[1:]
		switch part {
		case "", ".":
			continue
		case "..":
			if len(parts) == 0 {
				return errors.New("app manifest symlink leaves the bundle")
			}
			parts = parts[:len(parts)-1]
			continue
		}
		key := strings.Join(append(append([]string{}, parts...), part), "/")
		if fold {
			key = folded(key)
		}
		target, isLink := links[key]
		if !isLink {
			parts = append(parts, part)
			continue
		}
		if hops++; hops > linkHops {
			return errors.New("too many app manifest symlink hops")
		}
		pending = append(strings.Split(target, "/"), pending...)
	}
	return nil
}

// bundlePath is frostline_human.bundle_path: where relative leads under root, following every link on the way and refusing
// one that leaves the bundle, is absolute, or loops.
func bundlePath(root, relative string) (string, error) {
	if filepath.IsAbs(relative) {
		return "", errors.New("expected a bundle-relative path")
	}
	pending := splitParts(relative)
	cur, links := root, 0
	for len(pending) > 0 {
		part := pending[0]
		pending = pending[1:]
		if part == ".." {
			if cur == root {
				return "", errors.New("the path leaves the bundle")
			}
			cur = filepath.Dir(cur)
			continue
		}
		child := filepath.Join(cur, part)
		if st, err := os.Lstat(child); err == nil && st.Mode()&fs.ModeSymlink != 0 {
			target, linkErr := os.Readlink(child)
			if linkErr != nil {
				return "", fmt.Errorf("read a bundle link: %w", linkErr)
			}
			if links++; filepath.IsAbs(target) || links > linkHops {
				return "", errors.New("invalid bundle link")
			}
			pending = append(splitParts(target), pending...)
			continue
		}
		cur = child
	}
	return cur, nil
}

func splitParts(p string) []string {
	var out []string
	for _, part := range strings.Split(p, "/") {
		if part != "" && part != "." {
			out = append(out, part)
		}
	}
	return out
}

// checkBundleLinks is frostline_human.check_bundle_links: the root is a real folder and every link in it stays inside it.
func checkBundleLinks(app string) error {
	if st, err := os.Lstat(app); err != nil || !st.IsDir() {
		return usage("The app bundle root must be a physical directory.", "", "")
	}
	root, err := filepath.EvalSymlinks(app)
	if err != nil {
		return usage("The app bundle root must be a physical directory.", "", "")
	}
	walkErr := filepath.WalkDir(root, func(p string, d fs.DirEntry, walkErr error) error {
		if walkErr != nil {
			return walkErr
		}
		if d.Type()&fs.ModeSymlink == 0 {
			return nil
		}
		rel, _ := filepath.Rel(root, p)
		if _, linkErr := bundlePath(root, rel); linkErr != nil {
			return usage(fmt.Sprintf("The bundle link %s must stay inside the app.", rel), "",
				"replace that link with a copy of what it points to (or remove it), then add the app again")
		}
		return nil
	})
	if walkErr != nil {
		var refusal *ports.AppError
		if errors.As(walkErr, &refusal) {
			return refusal
		}
		return fmt.Errorf("check the bundle links: %w", walkErr)
	}
	return nil
}

const plistBytes = 1 << 20

// readInfo is frostline_human.app_info: nil when the folder has no usable Info.plist.
func readInfo(app string) *lifecycle.AppInfo {
	root, err := filepath.EvalSymlinks(app)
	if err != nil {
		return nil
	}
	plist, err := bundlePath(root, "Info.plist")
	if err != nil {
		return nil
	}
	f, err := os.OpenFile(plist, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK|syscall.O_CLOEXEC, 0) //nolint:gosec // a staged bundle
	if err != nil {
		return nil
	}
	defer func() { _ = f.Close() }()
	st, err := f.Stat()
	if err != nil || !st.Mode().IsRegular() || st.Size() > plistBytes {
		return nil
	}
	raw, err := io.ReadAll(io.LimitReader(f, plistBytes+1))
	if err != nil || len(raw) > plistBytes {
		return nil
	}
	parsed, ok := observe.ParseAppInfo(raw)
	if !ok {
		return nil
	}
	stem := strings.TrimSuffix(filepath.Base(app), filepath.Ext(app))
	info := &lifecycle.AppInfo{BundleID: parsed.BundleID, Version: parsed.Version, Executable: parsed.Executable, Name: stem, Path: app, Display: stem}
	if parsed.HasPlatforms {
		info.Platforms = parsed.Platforms
		if info.Platforms == nil {
			info.Platforms = []string{}
		}
	}
	switch {
	case parsed.DisplayName != nil && *parsed.DisplayName != "":
		info.Display = *parsed.DisplayName
	case parsed.Name != nil && *parsed.Name != "":
		info.Display = *parsed.Name
	}
	return info
}

// checkBuild is frostline_human.check_build: the bundle names itself and its executable, the executable is inside it, and it
// is a simulator build (a device build was made one by convertDevice before this).
func checkBuild(app string) (*lifecycle.AppInfo, error) {
	info := readInfo(app)
	base := filepath.Base(app)
	missing := "a readable Info.plist"
	if info != nil {
		missing = "CFBundleIdentifier in Info.plist"
		if info.BundleID != nil && *info.BundleID != "" {
			missing = "CFBundleExecutable in Info.plist"
		}
	}
	complete := info != nil && info.BundleID != nil && *info.BundleID != "" && info.Executable != nil && *info.Executable != ""
	if complete {
		missing = "the executable " + *info.Executable + " that Info.plist names"

		root, err := filepath.EvalSymlinks(app)
		complete = err == nil
		if complete {
			complete = false
			if exe, exeErr := bundlePath(root, *info.Executable); exeErr == nil {
				if st, statErr := os.Stat(exe); statErr == nil {
					complete = st.Mode().IsRegular()
				}
			}
		}
	}
	if !complete {
		return nil, usage(base+" doesn't look like a complete app.",
			"Missing: "+missing+". Its Info.plist needs CFBundleIdentifier and CFBundleExecutable, and the executable must be inside.",
			"finish the simulator build, then add the .app from Build/Products")
	}
	if !appdata.IsBundleIdentifier(*info.BundleID) { // the id reaches the next commands verbs print and store names
		return nil, usage(base+" names itself "+strconv.Quote(*info.BundleID)+", which is not a bundle identifier.",
			"A bundle identifier is 1 to 255 ASCII letters, digits, periods, hyphens or underscores, starting with a letter or digit.",
			"set PRODUCT_BUNDLE_IDENTIFIER in the app target, build again, then frostline app add the .app from Build/Products")
	}
	simulator := len(info.Platforms) == 0
	for _, p := range info.Platforms {
		simulator = simulator || p == "iPhoneSimulator"
	}
	if !simulator {
		return nil, usage(fmt.Sprintf("%s is built for %s, not iOS.", base, strings.Join(info.Platforms, ", ")),
			"Frostline runs iOS apps for arm64: simulator builds, and device builds that are not encrypted by the App Store.",
			"build the iOS target (a simulator .app, or a device .ipa or .xcarchive), then frostline app add it")
	}
	return info, nil
}
