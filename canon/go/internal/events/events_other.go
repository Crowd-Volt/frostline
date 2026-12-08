//go:build !linux

package events

import (
	"context"
	"errors"
	"os"
	"time"
)

// ErrUnsupported is what every call returns off Linux: the callers there (the laptop's front) fall back to sampling, with a
// sampler.Reason that says so.
var ErrUnsupported = errors.New("events: not supported on this platform")

// Waiter is never made off Linux.
type Waiter struct{}

// New is unsupported.
func New() (*Waiter, error) { return nil, ErrUnsupported }

func (*Waiter) Close()                                       {}
func (*Waiter) Add(int, int16) int                           { return 0 }
func (*Waiter) Reset()                                       {}
func (*Waiter) Wait(context.Context, time.Time) (int, error) { return 0, ErrUnsupported }

// Timeout is what Wait returns when the deadline passed with nothing ready.
const Timeout = -1

// Pidfd is unsupported.
func Pidfd(int) (int, bool, error) { return -1, false, ErrUnsupported }

// ExitChan is a channel that never fires.
func ExitChan(int) (<-chan struct{}, func()) { return make(chan struct{}), func() {} }

// Exited is false.
func Exited(int) bool { return false }

// The masks are meaningless off Linux: no Watch is ever made.
const (
	FilesMade = 0
	Modified  = 0
	Deleted   = 0
)

// Watch is never made off Linux.
type Watch struct{}

// WatchPath is unsupported.
func WatchPath(string, uint32) (*Watch, error) { return nil, ErrUnsupported }

// WatchOpen is unsupported.
func WatchOpen(*os.File, uint32) (*Watch, error) { return nil, ErrUnsupported }

func (*Watch) Fd() int                  { return -1 }
func (*Watch) Changes() <-chan struct{} { return nil }
func (*Watch) Drain()                   {}
func (*Watch) Close()                   {}

// Inode is unsupported: no pidfs off Linux.
func Inode(int) (uint64, bool) { return 0, false }

// Runs is unsupported: no process is known by a pidfs inode off Linux.
func Runs(int, uint64) bool { return false }
