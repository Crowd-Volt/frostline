//go:build linux

package appstore

import (
	"os"
	"path/filepath"
	"sync"
)

// holds are the filed builds that launches have not copied yet, each with how many launches want it. A launch files its folder
// under a name anybody may file another build under (every Flutter app is a Runner.app) and copies it seconds later. A build
// that is held is moved aside when another is filed over it, instead of deleted, so each launch copies its own.
type holds struct {
	wanted map[string]int
	signed map[string]string // the signatures that were read, by build
	mu     sync.Mutex
}

// maxSigned bounds signed: a machine has few apps, and each build of one is filed anew.
const maxSigned = 64

// signature is what was read of build before, "" when nothing was.
func (h *holds) signature(build string) string {
	if h == nil || build == "" {
		return ""
	}
	h.mu.Lock()
	defer h.mu.Unlock()
	return h.signed[build]
}

func (h *holds) sign(build, sig string) {
	if h == nil || build == "" {
		return
	}
	h.mu.Lock()
	defer h.mu.Unlock()
	if h.signed == nil || len(h.signed) >= maxSigned {
		h.signed = map[string]string{}
	}
	h.signed[build] = sig
}

// aside is where a held build goes when it loses its name: a folder beside dest that no listing shows, called after the build
// (the runtime finds it so: frostline_appstage.filed_tree). It has removedPrefix: a core that was killed leaves it to the sweep.
func aside(build, dest string) string {
	return filepath.Join(filepath.Dir(dest), removedPrefix+build, filepath.Base(dest))
}

// hold keeps the build filed at dest until release is called; calling it again does nothing. nil: this store keeps none.
func (s Store) hold(build, dest string) (release func()) {
	if s.holds == nil || build == "" {
		return nil
	}
	s.holds.mu.Lock()
	defer s.holds.mu.Unlock()
	s.holds.wanted[build]++
	return sync.OnceFunc(func() { s.letGo(build, dest) })
}

func (s Store) letGo(build, dest string) {
	s.holds.mu.Lock()
	s.holds.wanted[build]--
	last := s.holds.wanted[build] == 0
	if last {
		delete(s.holds.wanted, build)
	}
	s.holds.mu.Unlock()
	kept := filepath.Dir(aside(build, dest))
	if !last || !isDir(kept) {
		return
	}
	// Nobody can ask for it again, as it is filed under no name. The lock waits for a step that still copies it, so that none
	// takes a half deleted tree for a whole app; the delete itself holds up nobody.
	unlock, err := s.lock()
	if err != nil {
		return // the sweep of a later start takes it
	}
	over := kept + "-over"
	err = os.Rename(kept, over)
	unlock()
	if err == nil {
		_ = os.RemoveAll(over)
	}
}

// keepHeld moves the tree at old, which was build and filed at dest until now, aside when a launch holds it. The caller has the
// install lock. A tree that cannot be moved stays at old and is deleted there: its launch is refused.
func (s Store) keepHeld(build, old, dest string) {
	if s.holds == nil {
		return
	}
	s.holds.mu.Lock()
	defer s.holds.mu.Unlock()
	if s.holds.wanted[build] == 0 {
		return
	}
	kept := aside(build, dest)
	if os.Mkdir(filepath.Dir(kept), dirMode) == nil {
		_ = os.Rename(old, kept)
	}
}
