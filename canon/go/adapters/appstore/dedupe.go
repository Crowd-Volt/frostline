//go:build linux

package appstore

import (
	"crypto/rand"
	"encoding/hex"
	"io/fs"
	"os"
	"path/filepath"
	"sort"
	"strings"

	"golang.org/x/sys/unix"
)

const (
	// shareApps bounds the apps of the folder whose files a new copy is compared with: the most recently changed first.
	shareApps = 64
	// shareTries bounds how many different files (inodes) at one path a staged file is compared with before it is kept as its
	// own copy, so a file that differs in every build costs at most this many reads of that size.
	shareTries = 4
	// shareLinks is the most names one shared file is given: far under any file system's limit.
	shareLinks = 1000
)

// shareFiles makes each file of the staged app at app that is byte for byte a file at the same path in an app of the folder dest is
// filed in (the account's own apps, dest itself among them when it is a re-add) a hard link to that file, so N copies of one
// build cost one copy and what differs (#w2-app-copies: one member held 43 copies of a 210 MB app, about 31 MB of each its own).
// It runs before the staged app is renamed in, without the install lock (see Install). Only a regular file of the core's own, with the same size
// and permission bits, read through no link and out of no app folder, is shared; the name made is checked to be the very file
// compared before it replaces the staged copy. Anything it cannot do leaves the staged copy as it is. It answers the bytes shared.
//
// The registry's files are never written in place (the rule this relies on; see Store) (an add files a new tree by rename, a remove unlinks), so a file shared by two
// apps stays the file both were added with; the launch copies an app before anything can write to it (stage_app).
func shareFiles(app, dest string) int64 {
	files := stagedFiles(app)
	if len(files) == 0 {
		return 0
	}
	sources := shareSources(filepath.Dir(dest))
	defer func() {
		for _, fd := range sources {
			closeFD(fd)
		}
	}()
	if len(sources) == 0 {
		return 0
	}
	var shared int64
	for _, rel := range files {
		if n, ok := shareOne(app, rel, sources); ok {
			shared += n
		}
	}
	return shared
}

// stagedFiles is every regular file of the staged app, by its path in the app: listed first, as the links replace them after.
func stagedFiles(app string) []string {
	var files []string
	_ = filepath.WalkDir(app, func(p string, d fs.DirEntry, err error) error {
		if err != nil || !d.Type().IsRegular() {
			return nil //nolint:nilerr // an entry that cannot be read is not shared
		}
		if rel, relErr := filepath.Rel(app, p); relErr == nil {
			files = append(files, rel)
		}
		return nil
	})
	return files
}

// shareSources opens the app folders of the registry folder dir (real folders whose names end in .app, links never followed),
// the most recently changed first.
func shareSources(dir string) []int {
	entries, err := os.ReadDir(dir)
	if err != nil {
		return nil
	}
	type app struct {
		name string
		when int64
	}
	var apps []app
	for _, e := range entries {
		name := e.Name()
		if !e.IsDir() || !strings.HasSuffix(name, ".app") || strings.HasPrefix(name, ".") {
			continue
		}
		if info, infoErr := e.Info(); infoErr == nil {
			apps = append(apps, app{name, info.ModTime().UnixNano()})
		}
	}
	sort.Slice(apps, func(i, j int) bool { return apps[i].when > apps[j].when })
	parent, err := unix.Open(dir, unix.O_RDONLY|unix.O_DIRECTORY|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0)
	if err != nil {
		return nil
	}
	defer closeFD(parent)
	if len(apps) > shareApps {
		apps = apps[:shareApps]
	}
	var fds []int
	for _, a := range apps {
		if fd, openErr := openResolving(parent, a.name, unix.O_RDONLY|unix.O_DIRECTORY|unix.O_NOFOLLOW, 0, resolveTree); openErr == nil {
			fds = append(fds, fd)
		}
	}
	return fds
}

// shareOne replaces the staged file rel with a link to the first file at rel in sources that holds the same bytes.
func shareOne(app, rel string, sources []int) (int64, bool) {
	path := filepath.Join(app, rel)
	staged, err := os.OpenFile(path, os.O_RDONLY|unix.O_NOFOLLOW|unix.O_NONBLOCK|unix.O_CLOEXEC, 0) //nolint:gosec // the private staging folder
	if err != nil {
		return 0, false
	}
	defer func() { _ = staged.Close() }()
	var mine unix.Stat_t
	if unix.Fstat(int(staged.Fd()), &mine) != nil || mine.Mode&unix.S_IFMT != unix.S_IFREG || mine.Nlink != 1 || mine.Size == 0 { //nolint:gosec // an fd
		return 0, false
	}
	type inode struct{ dev, ino uint64 }
	tried := map[inode]bool{}
	for _, dir := range sources {
		if len(tried) >= shareTries {
			break
		}
		fd, openErr := openResolving(dir, rel, unix.O_RDONLY|unix.O_NOFOLLOW|unix.O_NONBLOCK, 0, resolveTree)
		if openErr != nil {
			continue
		}
		var st unix.Stat_t
		key := inode{}
		ok := unix.Fstat(fd, &st) == nil
		if ok {
			key = inode{uint64(st.Dev), st.Ino} //nolint:unconvert // Dev's type differs by architecture
		}
		if !ok || tried[key] || st.Mode&unix.S_IFMT != unix.S_IFREG || st.Size != mine.Size || st.Mode&0o7777 != mine.Mode&0o7777 ||
			int(st.Uid) != os.Geteuid() || st.Dev != mine.Dev || st.Nlink >= shareLinks || st.Ino == mine.Ino {
			closeFD(fd)
			continue
		}
		tried[key] = true
		source := os.NewFile(uintptr(fd), rel) //nolint:gosec // an fd just opened
		same := false
		if _, seekErr := staged.Seek(0, 0); seekErr == nil {
			same = sameReaders(source, staged)
		}
		if same && link(dir, rel, path, key.dev, key.ino) {
			_ = source.Close()
			return mine.Size, true
		}
		_ = source.Close()
	}
	return 0, false
}

// link gives the file rel of the folder dir the staged file's name at path, when the name it makes is the inode dev:ino (the one
// compared): a temporary name beside it first, then a rename over the staged copy.
func link(dir int, rel, path string, dev, ino uint64) bool {
	var salt [8]byte
	if _, err := rand.Read(salt[:]); err != nil {
		return false
	}
	temp := filepath.Join(filepath.Dir(path), ".share-"+hex.EncodeToString(salt[:]))
	if err := unix.Linkat(dir, rel, unix.AT_FDCWD, temp, 0); err != nil {
		return false
	}
	var st unix.Stat_t
	if unix.Lstat(temp, &st) != nil || uint64(st.Dev) != dev || st.Ino != ino || st.Mode&unix.S_IFMT != unix.S_IFREG { //nolint:unconvert // Dev differs by architecture
		_ = unix.Unlink(temp)
		return false
	}
	if err := unix.Rename(temp, path); err != nil {
		_ = unix.Unlink(temp)
		return false
	}
	return true
}
