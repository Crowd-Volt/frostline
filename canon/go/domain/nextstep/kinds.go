package nextstep

import (
	"maps"
	"slices"
)

// OfKind is the next step after a verb failed with an error that names none itself; none for a kind that is not in the table.
func OfKind(kind, verb string) Step {
	if kind == "usage" {
		return Help(verb)
	}
	return byKind[kind]
}

// byKind is frostline_core.NEXT_BY_KIND, the same table for the verbs that are still Python: archtest/testdata/next_by_kind.json holds both.
// No row ends a device: a table cannot know who started it.
var byKind = map[string]Step{ //nolint:gochecknoglobals // a fixed table
	"ambiguous":         Words("add --index N, or give a longer label"),
	"app-differs":       Frostline("status").Hint("relaunch --app takes only another build of the app that is up: start this one with up on a device of its own, or take this device down if you started it"),
	"busy":              Frostline("device", "list").Hint("something else is at work there: wait until it ends, or give --device another name"),
	"capture-start":     Frostline("status").Hint("is the app still up? record --status with the take's folder says how far the recording came"),
	"cleanup-failed":    Words("ask the administrator to check the permissions of the cleanup helper, then run down again"),
	"device-failed":     Frostline("status").Or(Frostline("autopsy")).Hint("is the app still up? Then repeat the call; autopsy says more when it fails again"),
	"disk":              Frostline("doctor").Hint("free disk space, then repeat the call: doctor lists what Frostline keeps"),
	"error":             Frostline("autopsy"),
	"expectation":       Frostline("look").Hint("the step before it did not do what the drive assumed: see what is on the screen now"),
	"flow-failed":       Frostline("look").Hint("the screen as the failing step left it"),
	"full":              Frostline("device", "list"),
	"gone":              Frostline("autopsy").Hint("autopsy says why the app exited; then start it again"),
	"internal":          Frostline("report", "--out", "/tmp").Hint("it writes one file to attach to a bug report"),
	"launch-failed":     Frostline("autopsy"),
	"metal-mismatch":    Frostline("status").Hint("only a new start turns the Metal renderer on: take the device down if you started it, then start the app again"),
	"mismatch":          Frostline("look").Hint("check what the field holds, then type again"),
	"no-effect":         Frostline("look").Hint("is the target there and uncovered? Then repeat the action"),
	"no-first-frame":    Frostline("status").Or(Frostline("look")).Hint("check that the device has a display"),
	"no-session":        Frostline("app", "list").Or(Frostline("status")).Hint("the list has the names that up starts; status says what is running"),
	"not-drawn":         Frostline("look").Hint("is it on the screen? tap --text finds words that are drawn but not in the tree"),
	"not-found":         Frostline("look").Hint("look shows the visible labels; for a label that comes late there is wait, with --timeout"),
	"not-navigated":     Frostline("look").Hint("see where you are, then tap the screen's own close or back control"),
	"occluded":          Frostline("key", "dismiss").Hint("it puts the keyboard away"),
	"ownership":         Words("record into a new output directory (the existing take is kept as it is)"),
	"permission":        Words("write to a path under /tmp"),
	"publication":       Words("keep the recording named in the message and ask the administrator to check the outputs directory"),
	"selection-changed": Frostline("look").Hint("the screen changed while it was read: choose again from what it shows now"),
	"session":           Frostline("status").Hint("the session changed: look at it, then repeat the call"),
	"session-ended":     Frostline("status").Hint("a take records one session: start the app with more --minutes; status shows the time left"),
	"stale-ref":         Frostline("look", "--only", "buttons").Hint("its rows have the fresh @eN~sG refs"),
	"still":             Words("start the take with --start-on-motion --background, do the action, then stop the take; --min-frames 1 keeps a take of a still screen"),
	"timeout":           Frostline("look").Hint("see what is on the screen; when it is only late, give a longer --timeout"),
	"tool-failed":       Frostline("doctor").Hint("a host tool failed or is missing"),
	"unsupported":       Update("a newer kit may have it"),
	"verify":            Frostline("doctor"),
}

// Kinds are the kinds of the table.
func Kinds() []string { return slices.Sorted(maps.Keys(byKind)) }
