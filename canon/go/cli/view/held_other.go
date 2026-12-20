//go:build !linux

package view

import "errors"

const procRoot = ""

// heldBy cannot prove who holds a port off Linux: no link is shown (the view runs on the Frostline box).
func heldBy(_, _ string, _, _ int) error {
	return errors.New("only a Linux box can prove which process holds the view's port")
}
