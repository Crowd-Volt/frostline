package main

import (
	"errors"
	"fmt"
	"path/filepath"
	"strings"
	"syscall"
)

// cacheWatch: the folders in the device's home that run.py copies into the device's own store while it runs (geod's map data
// and trustd's revocation data, run.py geo_caches). A parked run.py copies nothing, so it is woken for it: when what the folders
// hold is not what it was when run.py parked, and has stood still from one look to the next. The first look is at due, the next
// ones every seconds apart. What run.py's last save did not take is a change from the start: something the folders got since the
// save began (its time is saved_unix), or, with a saved_unix of 0, something the save left behind.
//
// held are the caches the device writes in the store itself (run.py hold_caches), by their place in the store: nothing to copy, but
// run.py is woken to empty one when they hold more than heldMax bytes together, or a folder that is closed to this account.
type cacheWatch struct {
	home         string
	folders      []string
	held         []string
	heldMax      int64
	due, every   float64
	parked, last string
}

const (
	cacheClockNS = 20e6 // the kernel stamps a file with a clock that is a few ms behind the one run.py read
	cacheEntries = 512  // entries looked at in all; the caches are a few files in a few folders
	cacheDepth   = 4
	heldEntries  = 4096 // of the held folders, which have a size to add up, not a change to see
)

func newCacheWatch(m map[string]any) *cacheWatch {
	if m == nil {
		return nil
	}
	c := &cacheWatch{home: rStr(m, "home"), folders: rStrs(m, "folders"), due: rNum(m, "look_monotonic"), every: rNum(m, "look_s"),
		held: rStrs(m, "held"), heldMax: int64(rNum(m, "held_max"))}
	if c.home == "" || len(c.folders) == 0 || c.due <= 0 || c.every <= 0 {
		return nil
	}
	var newest int64
	c.parked, newest = c.signature()
	c.last = c.parked
	if newest > max(0, int64(1e9*rNum(m, "saved_unix"))-cacheClockNS) {
		c.parked = "not all saved"
	}
	return c
}

func (c *cacheWatch) changed(now float64) bool {
	if c == nil || now < c.due {
		return false
	}
	c.due = now + c.every
	was := c.last
	c.last, _ = c.signature()
	return c.last != c.parked && c.last == was || c.tooBig()
}

// tooBig adds up the sizes of the files in the held folders; a folder that cannot be looked into counts as too big. Only names and
// sizes are read, no link is followed.
func (c *cacheWatch) tooBig() bool {
	s := folderScan{left: heldEntries}
	for _, path := range c.held {
		fd, err := openGuestFolder(path)
		if err != nil {
			s.closed = s.closed || errors.Is(err, syscall.EACCES)
			continue
		}
		s.entries(fd, "", cacheDepth)
		_ = syscall.Close(fd)
	}
	return c.heldMax > 0 && (s.closed || s.bytes > c.heldMax)
}

// signature names every entry of the folders with its inode, size and change times, and gives the newest change time (which a guest
// cannot set). The guest owns them: each is reached from the home without following a link and never opened for its contents.
func (c *cacheWatch) signature() (string, int64) {
	home, err := openGuestFolder(c.home)
	if err != nil {
		return "", 0
	}
	defer func() { _ = syscall.Close(home) }()
	s := folderScan{left: cacheEntries}
	for _, rel := range c.folders {
		s.folder(home, rel, cacheDepth)
	}
	return s.names.String(), s.newest
}

// folderScan is one look at the folders.
type folderScan struct {
	names  strings.Builder
	left   int
	newest int64
	bytes  int64
	closed bool // a folder on the way did not open
}

func (s *folderScan) folder(dfd int, rel string, depth int) {
	fd, err := openGuestFolderAt(dfd, rel)
	if err != nil {
		s.closed = s.closed || errors.Is(err, syscall.EACCES)
		return
	}
	defer func() { _ = syscall.Close(fd) }()
	s.entries(fd, rel, depth)
}

// entries looks at what the folder fd is open on holds; rel is its place, for the names.
func (s *folderScan) entries(fd int, rel string, depth int) {
	for _, n := range guestFolderNamesCapped(fd, s.left) {
		s.left--
		var st syscall.Stat_t
		if statBeneath(fd, n, &st) != nil {
			continue
		}
		if st.Mode&syscall.S_IFMT == syscall.S_IFDIR {
			if depth > 1 {
				s.folder(fd, n, depth-1)
			}
			continue
		}
		s.newest = max(s.newest, st.Ctim.Nano())
		s.bytes += st.Size
		fmt.Fprintf(&s.names, "%s %d %d %d %d;", filepath.Join(rel, n), st.Ino, st.Size, st.Mtim.Nano(), st.Ctim.Nano())
	}
}
