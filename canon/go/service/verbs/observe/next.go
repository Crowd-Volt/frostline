package observeverbs

import (
	"encoding/json"
	"strconv"

	"frostline/domain/nextstep"
	"frostline/domain/observe"
)

// The next steps that several verbs of this package name.
var (
	relaunch  = nextstep.Frostline("relaunch").Hint("it restarts the app and keeps its data") //nolint:gochecknoglobals // a fixed step
	afterExit = nextstep.OfKind("gone", "").Or(nextstep.Frostline("relaunch"))                //nolint:gochecknoglobals // a fixed step
	tryStill  = nextstep.Frostline("wait", "--still").Hint("then try again")                  //nolint:gochecknoglobals // a fixed step
	// startAgain is for what a launch sets up once: a relaunch keeps it as it is.
	startAgain     = nextstep.StartAgain("")                                                                                                //nolint:gochecknoglobals // a fixed step
	oldKitNext     = nextstep.Frostline("version").Hint("the device's kit is older than this command: update it, then start the app again") //nolint:gochecknoglobals // a fixed step
	foregroundNext = nextstep.Frostline("device", "foreground")                                                                             //nolint:gochecknoglobals // a fixed step
	unlockNext     = nextstep.Frostline("device", "unlock")                                                                                 //nolint:gochecknoglobals // a fixed step
	postureNext    = nextstep.Frostline("device", "posture", "half")                                                                        //nolint:gochecknoglobals // a fixed step
	conditionsHelp = nextstep.Frostline("device", "conditions", "list").Hint("every preset and its numbers")                                //nolint:gochecknoglobals // a fixed step
)

// way puts a next step in an answer that went well, for the phone of its call.
func (r *run) way(out *object, step nextstep.Step) *object {
	said := step.Said(string(r.call.Device))
	if said.Next != "" {
		out.set("next", said.Next)
	}
	if said.Hint != "" {
		out.set("hint", said.Hint)
	}
	if len(said.Or) != 0 {
		out.set("or", said.Or)
	}
	return out
}

// ways are the lines of the next step in an answer, for a person.
func ways(reply *object) []string {
	var said nextstep.Said
	said.Next, _ = stringField(reply, "next")
	said.Hint, _ = stringField(reply, "hint")
	if reply.has("or") {
		_ = json.Unmarshal(reply.values["or"], &said.Or)
	}
	return said.Lines()
}

// inSafariNext opens a link in Safari instead of an app that claims it.
func inSafariNext(url string) nextstep.Step {
	return nextstep.Frostline("device", "open-url", "--no-universal", url).Hint("it opens the link in Safari, which takes the app's place on the device")
}

// tapDrawn looks for a label in the picture of the screen; none for a label that an option cannot take.
func tapDrawn(label string) nextstep.Step {
	if !nextstep.IsName(label) {
		return nextstep.Step{}
	}
	return nextstep.Frostline("tap", "--text", label).Hint("tap --text finds words that are drawn but not in the tree")
}

// containsOption is the --contains of a command that asks the same question again.
func containsOption(contains bool) []string {
	if contains {
		return []string{"--contains"}
	}
	return nil
}

// goneAgain is the expectation that a label is gone, with other options.
func goneAgain(label string, contains bool) func(options ...string) nextstep.Step {
	return func(options ...string) nextstep.Step {
		words := append([]string{"expect", "--gone=" + label}, containsOption(contains)...)
		if nextstep.IsName(label) {
			words = append([]string{"expect", "--gone", label}, containsOption(contains)...)
		}
		return nextstep.Frostline(append(words, options...)...)
	}
}

// stillAgain waits for a still screen with other numbers: how long it holds still, and one more option with its seconds.
func stillAgain(ms float64, option string, seconds float64) nextstep.Step {
	words := []string{"wait", "--still", "--ms", number(ms), option, number(seconds)}
	return nextstep.Frostline(words...)
}

func number(v float64) string { return strconv.FormatFloat(v, 'f', -1, 64) }

// lookFirst shows the screen after a link went out and no new frame came yet.
func lookFirst(what string) nextstep.Step {
	return observe.SeeScreen().Hint(what + ", and no new frame came yet: is it the screen you expect?")
}
