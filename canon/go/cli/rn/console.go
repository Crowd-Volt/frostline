package rn

import (
	"context"
	"path/filepath"
	"time"
)

// consoleWait bounds the question to a session that runs on this machine.
const consoleWait = 2 * time.Second

// Consoles is ConsoleLog for each device of the account whose home folder is home, "" where there is none.
func Consoles(home func() (string, error)) func(ctx context.Context, device string) string {
	return func(ctx context.Context, device string) string {
		folder, err := home()
		if err != nil {
			return ""
		}
		return (&Env{Home: folder, Device: device}).ConsoleLog(ctx)
	}
}

// ConsoleLog is the file in which Metro writes what the app of this device prints with console.log, by the session that `rn up` keeps for
// it; "" for a device without one. The app itself keeps only warnings and errors.
func (e *Env) ConsoleLog(ctx context.Context) string {
	dir := filepath.Join(e.accountState(), "frostline", "rn", e.stateName()) // a read makes no folder
	live, err := e.controlWithin(ctx, dir, "status", consoleWait)
	if err != nil || !ok(live) {
		return ""
	}
	return text(live, "metro_log")
}
