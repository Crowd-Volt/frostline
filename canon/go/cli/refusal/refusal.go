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

	"frostline/domain/nextstep"
	"frostline/render"
)

// moved is where a refused job is done now: words, and the command that shows how. The words hold no form of a command: what stands for a value
// (PORT, APP) is in the help of the verb.
type moved struct {
	message string
	next    nextstep.Step
}

//nolint:gochecknoglobals // a fixed table; the older client on a box says the same (stack/tools/frostline_cliux.py)
var (
	runLocally   = moved{"Run it yourself on your machine: a forward lets the phone reach its port.", nextstep.Help("net forward")}
	spawnInstead = moved{"exec is now device spawn: one simulator tool on an up device.", nextstep.Help("device spawn")}
	buildLocally = moved{"Build on your machine or build service, then upload the app.", nextstep.Help("app add")}
	// A packager belongs to `frostline rn`: the launch and registration options that used to take one name it.
	rnUp        = moved{"rn up starts an app with its packager.", nextstep.Help("rn up")}
	addThenRNUp = moved{"app add takes the app alone; rn up starts it with its packager.", nextstep.Help("app add").Or(nextstep.Help("rn up"))}
	lookThenTap = moved{"tap takes a ref that look shows.", nextstep.Frostline("look", "--only", "buttons").Hint("then tap the ref of the button")}
	flowOption  = moved{"compare takes a flow file with --flow.", nextstep.Help("compare")}
	yamlFlow    = moved{"A .json flow runs on your own machine; here test flow takes a .yaml file.", nextstep.Help("test flow")}
)

// Removed says where a refused verb's or flag's job is done now (a packager or build option that moved off the box), or "".
func Removed(argv []string) (message string, next nextstep.Step) {
	to := movedTo(argv)
	return to.message, to.next
}

func movedTo(argv []string) moved {
	if len(argv) == 0 {
		return moved{}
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
	case "app":
		if len(argv) > 1 && argv[1] == "add" && packager("--metro-url") {
			return addThenRNUp
		}
	case "exec":
		return spawnInstead
	case "svc", "job":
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
			return flowOption
		}
	case "test":
		if len(own) < 1 || own[0] != "flow" {
			break
		}
		if file := flowFile(own[1:]); strings.EqualFold(filepath.Ext(file), ".json") {
			return yamlFlow // a scoreboard flow runs on your machine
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
	return moved{}
}

// The ssh client that ran before the Go laptop front (a Python file, no longer in the repo) saved a look by naming a file under a
// fresh /tmp/frostline-look.XXXX on the box. No other caller names that file, so this one word tells the old client from a
// person who typed `look out.png`.
var olderClientLookFile = regexp.MustCompile(`^/tmp/frostline-look\.[A-Za-z0-9]+/screen\.png$`)

// Command is what the front answers instead of sending argv: the error kind, the message and what to run next, or "" for
// nothing to refuse.
func Command(argv []string, known func(string) bool) (kind render.ClientErrorKind, message string, next nextstep.Step, renamed *Renamed) {
	if found := Rename(argv, known); found != nil {
		return render.ClientRemoved, found.Message, found.Next, found
	}
	if message, next = Removed(argv); message != "" {
		return render.ClientRemoved, message, next, nil
	}
	if message, next = OlderClient(argv, Account()); message != "" {
		return render.ClientUsage, message, next, nil
	}
	return "", "", nextstep.Step{}, nil
}

// OlderClient answers the old client's call with what to install: the message, and who makes the install line.
// That is the real route: the installer `team invite` prints replaces ~/.local/bin/frostline whatever is there
// (stack/kit/client-install.sh).
func OlderClient(argv []string, account string) (message string, next nextstep.Step) {
	if len(argv) == 0 || argv[0] != "look" || !slices.ContainsFunc(argv[1:], olderClientLookFile.MatchString) {
		return "", nextstep.Step{}
	}
	if account == "" {
		account = "NAME"
	}
	next = nextstep.Words("an administrator of the box makes the invite there; the install line it prints is for your laptop")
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
