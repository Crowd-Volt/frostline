package service

import "testing"

// Which verbs a call that names no device sends to the device a plain `up` moved to: the declared session verbs (they read, drive
// or stop one device's session), never `up` (it decides its own device) and never a verb that names no device's session.
func TestFollowsPlainUpIsTheDeclaredSessionVerbs(t *testing.T) {
	t.Parallel()
	for verb, want := range map[string]bool{
		"look": true, "status": true, "logs": true, "tap": true, "swipe": true, "type": true, "down": true, "relaunch": true,
		"up": false, "version": false, "update": false, "wait": false, "run": false, "app": false, "doctor": false,
		"_session": false, "no-such-verb": false,
	} {
		if got := followsPlainUp(verb); got != want {
			t.Errorf("%s: %t, want %t", verb, got, want)
		}
	}
}
