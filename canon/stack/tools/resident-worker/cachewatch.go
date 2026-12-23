package main

import (
	"fmt"
	"path/filepath"
	"strings"
	"syscall"
)

// cacheWatch: the folders in the device's home that run.py copies into the device's own store while it runs (geod's map data
// and trustd's revocation data, run.py geo_caches). A parked run.py copies nothing, so it is woken for it: when what the folders
// hold is not what it was when run.py parked, and has stood still from one look to the next. The first look is at due, the next
// ones every seconds apart.
type cacheWatch struct {
	home         string
	folders      []string
	due, every   float64
	parked, last string
}

const (
	cacheEntries = 512 // entries looked at in all; the caches are a few files in a few folders
	cacheDepth   = 4
)

func newCacheWatch(m map[string]any) *cacheWatch {
	if m == nil {
		return nil
	}
	c := &cacheWatch{home: rStr(m, "home"), folders: rStrs(m, "folders"), due: rNum(m, "look_monotonic"), every: rNum(m, "look_s")}
	if c.home == "" || len(c.folders) == 0 || c.due <= 0 || c.every <= 0 {
		return nil
	}
	c.parked = c.signature()
	c.last = c.parked
	return c
}

func (c *cacheWatch) changed(now float64) bool {
	if c == nil || now < c.due {
		return false
	}
	c.due = now + c.every
	was := c.last
	c.last = c.signature()
	return c.last != c.parked && c.last == was
}

// signature names every entry of the folders with its inode, size and change times. The guest owns them: each is reached from the
// home without following a link and never opened for its contents.
func (c *cacheWatch) signature() string {
	home, err := openGuestFolder(c.home)
	if err != nil {
		return ""
	}
	defer func() { _ = syscall.Close(home) }()
	var b strings.Builder
	left := cacheEntries
	for _, rel := range c.folders {
		folderSignature(&b, home, rel, cacheDepth, &left)
	}
	return b.String()
}

func folderSignature(b *strings.Builder, dfd int, rel string, depth int, left *int) {
	fd, err := openGuestFolderAt(dfd, rel)
	if err != nil {
		return
	}
	defer func() { _ = syscall.Close(fd) }()
	for _, n := range guestFolderNamesCapped(fd, *left) {
		*left--
		var st syscall.Stat_t
		if statBeneath(fd, n, &st) != nil {
			continue
		}
		if st.Mode&syscall.S_IFMT == syscall.S_IFDIR {
			if depth > 1 {
				folderSignature(b, fd, n, depth-1, left)
			}
			continue
		}
		fmt.Fprintf(b, "%s %d %d %d %d;", filepath.Join(rel, n), st.Ino, st.Size, st.Mtim.Nano(), st.Ctim.Nano())
	}
}
