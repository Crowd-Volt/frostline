package devicehub

import (
	"fmt"
	"os"
	"path"
	"strconv"
	"strings"

	"frostline/internal/teambox"
)

// ForThisBox fills in what o takes from this box: the token's folder (ConfigDir, from getenv) and whether others log in
// to it (Shared).
func ForThisBox(o *Options, getenv func(string) string) {
	o.ConfigDir = ConfigDir(getenv)
	o.Shared = SharedBox(PasswdFile, teambox.NamespaceRecord, teambox.File)
}

// PasswdFile is where SharedBox counts the accounts people log in to.
const PasswdFile = "/etc/passwd"

// SharedBox says why other people may have accounts on this box, or "" when it is one account's: a team box (teambox.Is
// on record and team), or more than one account in passwd that a person logs in to (uid 1000 and up but not nobody, with
// a shell other than nologin or false). A passwd that cannot be read counts as shared.
func SharedBox(passwd, record, team string) string {
	if teambox.Is(record, team) {
		return "this is a team box"
	}
	data, err := os.ReadFile(passwd) //nolint:gosec // G304: /etc/passwd, or a test's
	if err != nil {
		return "the accounts of this box could not be read"
	}
	people := map[string]bool{}
	for _, line := range strings.Split(string(data), "\n") {
		f := strings.Split(line, ":")
		if len(f) < 7 {
			continue
		}
		uid, err := strconv.Atoi(f[2])
		if err != nil || uid < 1000 || uid == 65534 {
			continue
		}
		switch path.Base(strings.TrimSpace(f[6])) {
		case "nologin", "false", ".", "/":
			continue
		}
		people[f[2]] = true
	}
	if len(people) > 1 {
		return fmt.Sprintf("this box has %d accounts people log in to", len(people))
	}
	return ""
}
