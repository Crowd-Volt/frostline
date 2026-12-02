// Package refusal answers the calls the front refuses before it sends them: a removed verb or flag (with the command that does
// its job now) and the older ssh client's one call that a box can no longer take.
package refusal

import (
	"os"
	"os/user"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"

	"frostline/render"
)

const runLocally = "Run it yourself on your machine and use `frostline forward PORT`."
const buildLocally = "Build on your machine or build service, then upload the app with `frostline add PATH`."

// A packager belongs to `frostline rn`: the launch and registration options that used to take one name it.
const rnUp = "Use `frostline rn up APP --port PORT`."
const addThenRNUp = "Use `frostline add PATH`, then `frostline rn up APP --port PORT`."

const nameTheDevice = "Name the device on each call with `--device NAME`, or `export FROSTLINE_DEVICE=NAME`; `frostline mcp` still gives each connection its own device."

const lookThenTap = "Use `frostline look --only buttons`, then `frostline tap REF`."

// replaced maps a removed verb to the command that does its job now.
var replaced = map[string]string{
	"recipe":     "Use `frostline flow FILE`.",
	"use":        nameTheDevice,
	"session":    nameTheDevice,
	"explore":    "Walk the app from a script: `frostline run check.ts` (d.look, d.tap).",
	"strip":      "Use `frostline record DIR --seconds N --strip`.",
	"capture":    "Drive the app while `frostline record DIR --seconds N --video` runs.",
	"locate":     lookThenTap,
	"wait-home":  "Use `frostline wait --for first-ui`.",
	"do":         "Save the steps as a file: `frostline run check.ts` or `frostline flow FILE.yaml`.",
	"double-tap": "Use `frostline tap X Y --count 2`.",
	"hold":       "Press and hold: `frostline tap X Y --hold MS`. Drag after a hold: `frostline swipe X1 Y1 X2 Y2 MS --hold MS`.",
	"client":     "On the box run `frostline serve invite` (a team box: `sudo frostline team add NAME`); on the laptop run the install line it prints, which runs `frostline login INVITE`.",
	"bench":      "It is a dev script of the release canary now: python3 canon/valtools/release-driver/canary/bench.py (the cells are tap, tree and shot).",
}

// Removed is the command that does a removed verb or flag's job now, or "".
func Removed(argv []string) string {
	if len(argv) == 0 {
		return ""
	}
	if text, ok := replaced[argv[0]]; ok {
		return text
	}
	flags := make(map[string]bool)
	for _, token := range argv[1:] {
		flag, _, _ := strings.Cut(token, "=")
		flags[flag] = true
	}
	own := argv[1:] // the words before `--`: what follows belongs to the app
	if end := slices.Index(own, "--"); end >= 0 {
		own = own[:end]
	}
	packager := func(names ...string) bool {
		return slices.ContainsFunc(own, func(token string) bool {
			flag, _, _ := strings.Cut(token, "=")
			return slices.Contains(names, flag)
		})
	}
	switch argv[0] {
	case "up":
		if packager("--metro", "--metro-url") {
			return rnUp
		}
	case "add":
		if packager("--metro-url") {
			return addThenRNUp
		}
	case "svc", "job", "exec":
		return runLocally
	case "dev":
		if flags["--backend"] {
			return runLocally
		}
		return buildLocally
	case "tap", "type":
		for _, token := range argv[1:] {
			if token == "--" {
				break
			}
			if flag, _, _ := strings.Cut(token, "="); flag == "--locate" {
				return lookThenTap
			}
		}
	case "project", "flb":
		return buildLocally
	case "down":
		if flags["--purge"] {
			return buildLocally
		}
	case "compare":
		switch {
		case flags["--backend"]:
			return runLocally
		case flags["--base"] || flags["--head"] || flags["--repo"] || flags["--trust-source"]:
			return buildLocally
		case flags["--recipe"]:
			return "Use `frostline compare --flow FILE`."
		}
	case "flow":
		if file := flowFile(argv[1:]); strings.EqualFold(filepath.Ext(file), ".json") {
			return runLocally // a scoreboard flow runs on your machine
		}
	case "wait":
		condition := flagValue(argv[1:], "--for")
		if condition == "job" || strings.HasPrefix(condition, "job:") {
			return runLocally
		}
	case "net":
		if len(argv) > 1 && argv[1] == "probe" && (flags["--app-origin"] || flags["--project-origin"]) {
			return runLocally
		}
	}
	return ""
}

// The ssh client that ran before the Go laptop front (a Python file, no longer in the repo) saved a look by naming a file under a
// fresh /tmp/frostline-look.XXXX on the box. No other caller names that file, so this one word tells the old client from a
// person who typed `look out.png`.
var olderClientLookFile = regexp.MustCompile(`^/tmp/frostline-look\.[A-Za-z0-9]+/screen\.png$`)

// Command is what the front answers instead of sending argv: the error kind, the message and what to run next, or "" for
// nothing to refuse.
func Command(argv []string) (kind render.ClientErrorKind, message, next string) {
	if text := Removed(argv); text != "" {
		return render.ClientRemoved, text, "frostline help"
	}
	if message, next = OlderClient(argv, Account()); message != "" {
		return render.ClientUsage, message, next
	}
	return "", "", ""
}

// OlderClient answers the old client's call with what to install: the message, and the command that makes the install line.
// That is the real route: the installer `team invite` prints replaces ~/.local/bin/frostline whatever is there
// (stack/kit/client-install.sh).
func OlderClient(argv []string, account string) (message, next string) {
	if len(argv) == 0 || argv[0] != "look" || !slices.ContainsFunc(argv[1:], olderClientLookFile.MatchString) {
		return "", ""
	}
	if account == "" {
		account = "NAME"
	}
	next = "sudo frostline team invite " + account + "   (on the box, as an admin)"
	return "this frostline client is older than the box: install the current laptop client. Ask your admin to run `sudo frostline team invite " +
		account + "` on the box, then run the install line it prints on your laptop as your own user; it replaces ~/.local/bin/frostline", next
}

// Account is the caller's account name, or "" for root and for a name that cannot be found.
func Account() string {
	uid := os.Getuid()
	if uid == 0 {
		return ""
	}
	if account, err := user.LookupId(strconv.Itoa(uid)); err == nil {
		return account.Username
	}
	return ""
}

func flagValue(argv []string, flag string) string {
	for i, arg := range argv {
		if arg == "--" {
			break
		}
		key, value, inline := strings.Cut(arg, "=")
		if key != flag {
			continue
		}
		if inline {
			return value
		}
		if i+1 < len(argv) {
			return argv[i+1]
		}
	}
	return ""
}

// flowValueOptions are the flow options that take the word after them as their value.
var flowValueOptions = []string{"--app", "--secrets", "--output", "--variant", "--status-bar-time", "--env", "-e", "--env-file", "--app-id",
	"--deadline", "--timeout", "--failure-as", "--flow-root"}

// flowFile is the first word of a flow's arguments that is no option or option value, or "".
func flowFile(args []string) string {
	skip := false
	for _, word := range args {
		switch {
		case skip:
			skip = false
		case word == "--":
			return ""
		case slices.Contains(flowValueOptions, word):
			skip = true
		case !strings.HasPrefix(word, "-"):
			return word
		}
	}
	return ""
}
