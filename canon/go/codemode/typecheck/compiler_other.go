//go:build !linux

package typecheck

import (
	"context"
	"errors"
)

var errPlatform = errors.New("scripts are checked on the Linux box that runs them")

// Run refuses: only a box runs scripts.
func (p *Pinned) Run(context.Context, string, []string) (output []byte, status int, err error) {
	return nil, 0, errPlatform
}

// Jail refuses: only a box runs scripts.
func Jail([]string) error { return errPlatform }
