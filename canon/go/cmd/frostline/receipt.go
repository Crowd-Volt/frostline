package main

import (
	"context"
	"fmt"
	"io"
	"os"
	"os/signal"
	"time"

	"frostline/api/wire"
	"frostline/cli/callerio"
	"frostline/cli/local"
	"frostline/domain/nextstep"
)

// receiptWait is the most the word that a recording arrived may take. The recording is the caller's already, so a box that does not
// answer costs this wait and a line that says so. A Ctrl-C ends it: nothing reads interrupts once the call is over.
const receiptWait = 10 * time.Second

// settleTake ends a call that recorded, by the same way the call went (callerio.Receipt).
func (app *frontend) settleTake(ctx context.Context, receipt *callerio.Receipt, call *wire.Call, written bool, interrupts chan<- os.Signal) nextstep.Step {
	contextName := ""
	if app.remote != nil && app.remoteContext != nil {
		contextName = app.remoteContext.Name
	}
	ctx, cancel := context.WithTimeout(ctx, receiptWait)
	defer cancel()
	kept, note := receipt.Settle(ctx, call, written, contextName, func(ctx context.Context, word *wire.Call) (wire.Exit, error) {
		signal.Stop(interrupts)
		quiet := local.Streams{Stdout: io.Discard, Stderr: io.Discard}
		if app.remote != nil {
			return app.remote.Call(ctx, word, &callerio.Transfer{}, quiet, nil, nil)
		}
		return app.client.Call(ctx, word, nil, quiet, nil, nil)
	})
	if note != "" {
		_, _ = fmt.Fprintln(app.stderr, "frostline:", note)
	}
	if kept == "" {
		return nextstep.Step{}
	}
	return receipt.Back()
}
