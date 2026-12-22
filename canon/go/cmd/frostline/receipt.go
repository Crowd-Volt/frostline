package main

import (
	"context"
	"io"
	"time"

	"frostline/api/wire"
	"frostline/cli/callerio"
	"frostline/cli/local"
)

// receiptWait is the most the word that a recording arrived may take. The recording is the caller's already, so a box that does not
// answer costs this wait and nothing else.
const receiptWait = 10 * time.Second

// settleTake ends a call that recorded, by the same way the call went (callerio.Receipt).
func (app *frontend) settleTake(ctx context.Context, receipt *callerio.Receipt, call *wire.Call, written bool) string {
	contextName := ""
	if app.remote != nil && app.remoteContext != nil {
		contextName = app.remoteContext.Name
	}
	return receipt.Settle(call, written, contextName, func(word *wire.Call) {
		short, cancel := context.WithTimeout(ctx, receiptWait)
		defer cancel()
		quiet := local.Streams{Stdout: io.Discard, Stderr: io.Discard}
		if app.remote != nil {
			_, _ = app.remote.Call(short, word, &callerio.Transfer{}, quiet, nil, nil)
			return
		}
		_, _ = app.client.Call(short, word, nil, quiet, nil, nil)
	})
}
