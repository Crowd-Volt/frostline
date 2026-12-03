package team

import (
	"slices"

	"frostline/cli/serve"
	"frostline/schema"
)

// StrangerRefusal answers a call that needs the account's own core on a team box that does not list the account, before
// anything wakes the core's socket: a core started for such an account is refused at every start until the start limit fails
// the socket, and the caller sees only a closed connection. `setup` is refused too: it goes on without a core and fetches a
// runtime of the account's own. Help is always answered, and a front made without account facts refuses nobody.
func StrangerRefusal(admin *serve.Admin, uid func() int, command string, tokens []string) (message, next string, refused bool) {
	route, _ := schema.CoreRoute(command)
	if uid == nil || command != "setup" && command != "mcp" && route != schema.RoutePublic || slices.Contains(tokens, "-h") || slices.Contains(tokens, "--help") {
		return "", "", false
	}
	account, stranger := admin.Stranger(uid())
	if !stranger {
		return "", "", false
	}
	return account + " is not a member of this team box", "ask an administrator to run `sudo frostline team add " + account + "`", true
}
