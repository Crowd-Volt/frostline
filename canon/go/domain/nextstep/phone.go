package nextstep

import (
	"slices"
	"strings"
	"unicode"
)

// aboutNoPhone are the commands that take no phone: they are about the machine, the account, its apps or a file. Every other verb names the phone
// of the call it follows. The catalog's device gate says the same (archtest), apart from the few rows with a reason of their own: `run show` is not
// here, as without a run's name it shows the last run of the phone of the call.
var aboutNoPhone = map[string]bool{ //nolint:gochecknoglobals // a fixed table
	"app": true, "artifacts": true, "compare": true, "connect": true, "context": true, "device claim": true, "device list": true, "device types": true,
	"help": true, "login": true, "mcp": true, "record analyze": true, "run list": true, "serve": true, "setup": true, "team": true, "token": true,
	"update": true, "version": true, "view": true,
	"doctor": true, "gc": true, // they look at the machine: with a phone's name they answer the same
	"limits": true, "usage": true, // the kit's extensions about the account
}

// AboutNoPhone says that a command, its words after `frostline`, takes no phone.
func AboutNoPhone(words []string) bool {
	return len(words) == 0 || aboutNoPhone[words[0]] || len(words) > 1 && aboutNoPhone[words[0]+" "+words[1]] ||
		slices.Contains(words, "--help") || slices.Contains(words, "-h")
}

// onPhone puts the phone's name behind `frostline`, where the command is about a phone and names none itself.
func onPhone(command []string, device string) []string {
	if device == "" || device == "solo" || command[0] != "frostline" { // (solo is how an answer names the session without a name)
		return command
	}
	verb, names := verbOf(command[1:])
	if names || len(verb) == 0 || AboutNoPhone(verb) || device == "auto" && verb[0] != "up" { // auto picks a phone for a new start: no phone has that name
		return command
	}
	return slices.Concat(command[:1], []string{"--device", device}, command[1:])
}

// verbOf is the call from its verb on, without the options that stand before it, and whether those or its own name the phone.
func verbOf(words []string) (verb []string, names bool) {
	end := len(words)
	if literal := slices.Index(words, "--"); literal >= 0 {
		end = literal
	}
	names = slices.ContainsFunc(words[:end], func(word string) bool { return word == "--device" || word == "--solo" })
	for i := 0; i < len(words); i++ {
		switch {
		case words[i] == "--context" || words[i] == "--session" || words[i] == "--device":
			i++ // an option with its value
		case words[i] == "" || words[i][0] != '-':
			return words[i:], names
		}
	}
	return nil, names
}

// IsName says that a name an app or a person gave can stand in a command: not empty, no control character (a new line would end the command on a
// terminal), and no hyphen first (the command would read it as an option).
func IsName(name string) bool {
	return name != "" && !strings.HasPrefix(name, "-") && !strings.ContainsFunc(name, unicode.IsControl)
}
