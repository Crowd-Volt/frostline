package service

import (
	"errors"
	"strings"
	"testing"

	"frostline/ports"
)

// A command that could not start answers what failed (a ports.PrivateError's words alone: its detail can name the core's private
// folders) and says where the full detail is: the account's own core log.
func TestNotStartedNamesWhatFailedAndWhereTheDetailIs(t *testing.T) {
	const private = "/home/a/.local/state/frostline/core-io/archive-7"
	for name, tc := range map[string]struct {
		err     error
		message string
	}{
		"the box's words":   {errors.New("start /opt/frostline/bin/frostline: exec format error"), "could not start the command: start /opt/frostline/bin/frostline: exec format error"},
		"a private failure": {&ports.PrivateError{What: "the flow's folder could not be made", Err: errors.New("mkdir " + private + ": no space left on device")}, "could not start the command: the flow's folder could not be made"},
	} {
		reply := NotStarted(tc.err)
		if reply.Err == nil || reply.Err.Message != tc.message || strings.Contains(reply.Err.Message+string(reply.Err.Data), private) ||
			!strings.Contains(string(reply.Err.Data), InCoreLog) || reply.Started {
			t.Errorf("%s: %+v", name, reply.Err)
		}
	}
}
