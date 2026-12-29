package rn

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"syscall"
	"time"

	"frostline/internal/lockwait"
)

// A Metro that `rn up` started belongs to its port, not to one session: a second phone may show the same project from it. Three
// locks say who may do what, and the kernel lets each go when its holder ends, however it ends:
//
//	door   held for the moment somebody decides about this port, starts its Metro or ends it
//	use    shared by every session that shows a project from this Metro; who gets it alone is the last one
//	alive  held by Metro itself, which inherits the open file. While it is held, the process group in the mark is that Metro's:
//	       a session killed with no chance to clean up leaves a Metro that the next `rn up` or `rn down` knows as ours
type metroSeat struct {
	door *os.File
	use  *os.File // this session's share; nil for a caller that only looks
	dir  string
}

type metroMark struct {
	Project string   `json:"project"`
	Phones  []string `json:"phones,omitempty"` // every phone that showed the project from this Metro, also one that has ended: its rows are in the log
	Group   int      `json:"group"`
}

const (
	doorWait  = metroStartWait + 15*time.Second // another `rn up` on this port may be starting its Metro
	leaveWait = 5 * time.Second
	// phonesKept is how many phones a mark names: a short file, and more than two say no more.
	phonesKept = 20
)

var errSeatBusy = errors.New("rn: somebody else is busy with this port's Metro")

// metroSeatAt takes the door of a port's seat in the RN state folder. A wait of 0 looks once.
func metroSeatAt(ctx context.Context, base string, port int, wait time.Duration) (*metroSeat, error) {
	dir, err := privateDirectory(filepath.Join(base, "metro-"+strconv.Itoa(port)), false)
	if err != nil {
		return nil, err
	}
	m := &metroSeat{dir: dir}
	if m.door, err = m.open("door"); err != nil {
		return nil, err
	}
	if tryLock(m.door, syscall.LOCK_EX) {
		return m, nil
	}
	err = errSeatBusy
	if wait > 0 {
		err = lockwait.Within(ctx, m.door, syscall.LOCK_EX, wait)
	}
	if err != nil {
		_ = m.door.Close()
		return nil, errSeatBusy
	}
	return m, nil
}

func (m *metroSeat) open(name string) (*os.File, error) {
	file, err := hostOpen(filepath.Join(m.dir, name), os.O_RDWR|os.O_CREATE|syscall.O_NOFOLLOW, 0o600)
	if err != nil {
		return nil, fmt.Errorf("rn: %w", err)
	}
	return file, nil
}

func tryLock(file *os.File, how int) bool {
	return syscall.Flock(int(file.Fd()), how|syscall.LOCK_NB) == nil // #nosec G115 -- a descriptor number
}

// letGo gives a lock back at once. Closing the file is not enough: a program that this process starts at that moment has a copy of
// every open file until its exec, and holds the lock as long.
func letGo(file *os.File) {
	_ = syscall.Flock(int(file.Fd()), syscall.LOCK_UN) // #nosec G115 -- a descriptor number
	_ = file.Close()
}

// free says whether nobody holds the named lock now.
func (m *metroSeat) free(name string) bool {
	file, err := m.open(name)
	if err != nil {
		return false
	}
	defer letGo(file)
	return tryLock(file, syscall.LOCK_EX)
}

func (m *metroSeat) alive() bool  { return !m.free("alive") }
func (m *metroSeat) unused() bool { return m.free("use") }
func (m *metroSeat) log() string  { return filepath.Join(m.dir, "metro.log") }

func (m *metroSeat) mark() metroMark {
	var mark metroMark
	if kept, err := readPrivateText(filepath.Join(m.dir, "mark.json")); err == nil {
		_ = json.Unmarshal([]byte(kept), &mark)
	}
	return mark
}

func (m *metroSeat) setMark(mark metroMark) error {
	data, err := json.Marshal(mark)
	if err != nil {
		return fmt.Errorf("rn: %w", err)
	}
	return writePrivateText(filepath.Join(m.dir, "mark.json"), string(data))
}

// share makes the session of a phone one of the Metro's users. leave ends that, and ends the Metro when it was the last one.
func (m *metroSeat) share(ctx context.Context, phone string) (leave func(), err error) {
	if m.use, err = m.open("use"); err != nil {
		return nil, err
	}
	if !tryLock(m.use, syscall.LOCK_SH) {
		_ = m.use.Close()
		return nil, errSeatBusy
	}
	if mark := m.mark(); !slices.Contains(mark.Phones, phone) && len(mark.Phones) < phonesKept {
		mark.Phones = append(mark.Phones, phone)
		if err = m.setMark(mark); err != nil {
			_ = m.use.Close()
			return nil, err
		}
	}
	return func() {
		letGo(m.use)
		endUnusedMetro(context.WithoutCancel(ctx), filepath.Dir(m.dir), m.dir, leaveWait)
	}, nil
}

// end ends this port's Metro and what it started: asked first, killed after metroStopWait. The door must be held. An interrupt
// does not stop it: that is when it is needed.
func (m *metroSeat) end(ctx context.Context) {
	group := m.mark().Group
	if group <= 1 || !m.alive() {
		return
	}
	for _, signal := range []syscall.Signal{syscall.SIGTERM, syscall.SIGKILL} {
		_ = syscall.Kill(-group, signal)
		gone, err := m.open("alive")
		if err != nil {
			return
		}
		err = lockwait.Within(context.WithoutCancel(ctx), gone, syscall.LOCK_EX, metroStopWait)
		letGo(gone)
		if err == nil && signal == syscall.SIGTERM {
			_ = syscall.Kill(-group, syscall.SIGKILL) // a helper that let the file go; nothing left is no error
			return
		}
	}
}

func (m *metroSeat) closeDoor() { letGo(m.door) }

// endUnusedMetro ends the Metro of one seat when no session uses it. When the door stays shut, somebody else is deciding about
// this port and sees the same.
func endUnusedMetro(ctx context.Context, base, dir string, wait time.Duration) {
	var port int
	if _, err := fmt.Sscanf(filepath.Base(dir), "metro-%d", &port); err != nil {
		return
	}
	m, err := metroSeatAt(ctx, base, port, wait)
	if err != nil {
		return
	}
	defer m.closeDoor()
	if m.unused() {
		m.end(ctx)
	}
}

// endLeftMetros ends every Metro of ours that no session uses: what a killed session left.
func endLeftMetros(ctx context.Context, base string) {
	for _, dir := range hostGlob(filepath.Join(base, "metro-*")) {
		endUnusedMetro(ctx, base, dir, 0)
	}
}
