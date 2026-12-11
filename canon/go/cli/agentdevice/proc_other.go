//go:build !linux

package agentdevice

import "os/exec"

func childAttributes(*exec.Cmd) {}

func dieWithParent() {}
