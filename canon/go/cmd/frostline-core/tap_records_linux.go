package main

import (
	"context"
	"encoding/json"

	"frostline/adapters/hostfacts"
	"frostline/service/tap"
)

// runRecords is where one tap keeps its run records: the app's exit is read from the run folder its session record names; the
// last-action and held-key records are documents of the core's store, under the run's id (hostfacts.RunDocs).
type runRecords struct {
	hostfacts.RunDocs
	session hostfacts.ControlSession
}

func (r *runRecords) AppExit(ctx context.Context) *tap.AppExit {
	exit, gone := hostfacts.ReadAppExit(ctx, &r.session)
	if !gone {
		return nil
	}
	out := &tap.AppExit{PID: exit.PID}
	if exit.Record != "" {
		out.Record = json.RawMessage(exit.Record)
	}
	return out
}
