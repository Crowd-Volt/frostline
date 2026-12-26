package observe

import (
	"slices"
	"strings"

	"frostline/domain/nextstep"
)

// ShellQuote is a text as one word of a command that a person or an agent pastes into a shell.
func ShellQuote(s string) string { return nextstep.ShellQuote(s) }

// ShellWords is a whole call's words, each as ShellQuote writes it.
func ShellWords(words []string) string { return nextstep.ShellWords(words) }

// Asking is a call about a label: the verb, the label and the verb's options. A label that begins with a hyphen (an app shows "--" where it has
// no value yet) goes last, behind the "--" that says it is no option.
func Asking(verb, label string, options ...string) nextstep.Step {
	if strings.HasPrefix(label, "-") {
		return nextstep.Frostline(slices.Concat([]string{verb}, options, []string{"--", label})...)
	}
	return nextstep.Frostline(slices.Concat([]string{verb, label}, options)...)
}

// Picture is the file of SeeScreen, in the folder that the caller is in. A fixed path under /tmp may be another account's of the same machine, and a
// script is not shown a path of the machine (codemode/runverbs).
const Picture = "frostline-screen.png"

// SeeScreen saves a picture of the screen, for a screen whose labels do not say enough.
func SeeScreen() nextstep.Step { return nextstep.Frostline("look", "--out", Picture) }
