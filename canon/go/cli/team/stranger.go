package team

import (
	"slices"
	"strings"

	"frostline/cli/servebox"
	"frostline/domain/nextstep"
	"frostline/schema"
)

// StrangerHelp is the help argv the front answers itself for an account a team box does not list: `help` is otherwise printed
// through the account's own core, which such an account may not start.
func StrangerHelp(admin *servebox.Admin, uid func() int, command string, tokens []string) ([]string, bool) {
	var words []string
	switch command {
	case "help":
		for i, token := range tokens {
			if i > 0 && !strings.HasPrefix(token, "-") {
				words = append(words, token)
			}
		}
	case "", "-h", "--help", "--help-all":
	default:
		return nil, false
	}
	if uid == nil {
		return nil, false
	}
	if _, stranger := admin.Stranger(uid()); !stranger {
		return nil, false
	}
	return append(words, "--help"), true
}

// StrangerRefusal answers a call that needs the account's own core on a team box that does not list the account, before
// anything wakes the core's socket: a core started for such an account is refused at every start until the start limit fails
// the socket, and the caller sees only a closed connection. `setup` is refused too: it goes on without a core and fetches a
// runtime of the account's own. Help is always answered, and a front made without account facts refuses nobody.
func StrangerRefusal(admin *servebox.Admin, uid func() int, command string, tokens []string) (message string, next nextstep.Step, refused bool) {
	route, _ := schema.CoreRoute(command)
	if uid == nil || command != "setup" && command != "mcp" && route != schema.RoutePublic || slices.Contains(tokens, "-h") || slices.Contains(tokens, "--help") {
		return "", nextstep.Step{}, false
	}
	account, stranger := admin.Stranger(uid())
	if !stranger {
		return "", nextstep.Step{}, false
	}
	return account + " is not a member of this team box", nextstep.Words("ask an administrator of the box to add " + account + " to its team"), true
}
