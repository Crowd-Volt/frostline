package session

// The front's hidden entries of this package: one session's keeper, and the daily cleanup's pass over the sessions no
// keeper watches.

import (
	"context"
	"fmt"
	"io"
	"os"
	"syscall"
	"time"
)

// ExpireCommand is the front's hidden entry the daily cleanup runs: Expire.
const ExpireCommand = "_session-expire"

// keeperLifetime bounds one keeper process; a later `frostline mcp` start or the daily cleanup covers what it leaves.
const keeperLifetime = 24 * time.Hour

// expireLifetime bounds one daily pass: a core that answers nothing costs each command its whole timeout. What is left
// waits for the next day; a teardown under way is never cut.
const expireLifetime = 30 * time.Minute

// Command runs argv when it is one of this package's hidden entries, with client the front's own executable.
func Command(ctx context.Context, argv []string, getenv func(string) string, stdout io.Writer, client string) (code int, handled bool) {
	say := func(line string) { _, _ = fmt.Fprintln(stdout, line) }
	switch {
	case len(argv) == 2 && argv[0] == KeeperCommand:
		return runKeeper(ctx, getenv, Teardown{Client: client, Say: say}, argv[1]), true
	case len(argv) == 1 && argv[0] == ExpireCommand:
		return runExpire(ctx, getenv, Teardown{Client: client, Say: say}), true
	}
	return 0, false
}

// runKeeper is the keeper the front starts for a connected session.
func runKeeper(ctx context.Context, getenv func(string) string, teardown Teardown, id string) int {
	if !Valid(id) {
		return 2
	}
	// fd 3 is the keeper lock StartKeeper handed over; the teardown's children must not inherit it.
	syscall.CloseOnExec(3)
	store, err := Open(getenv)
	if err != nil {
		return 1
	}
	ctx, cancel := context.WithTimeout(ctx, keeperLifetime)
	defer cancel()
	keeper := Keeper{Store: store, Teardown: teardown}
	if _, err := keeper.Run(ctx, ID(id)); err != nil {
		return 1
	}
	return 0
}

// runExpire ends the account's sessions that left, are over their grace and have no keeper (Store.Expire).
func runExpire(ctx context.Context, getenv func(string) string, teardown Teardown) int {
	_ = os.Unsetenv(ScopeEnv) // each folder's teardown names its own scope
	store, err := Open(func(key string) string {
		if key == ScopeEnv {
			return ""
		}
		return getenv(key)
	})
	if err != nil {
		teardown.say(fmt.Sprintf("session expiry: %s", err))
		return 1
	}
	ctx, cancel := context.WithTimeout(ctx, expireLifetime)
	defer cancel()
	ended, err := store.Expire(ctx, teardown)
	teardown.say(fmt.Sprintf("session expiry: %d ended", ended))
	if err != nil {
		teardown.say(fmt.Sprintf("session expiry: %s", err))
		return 1
	}
	return 0
}
