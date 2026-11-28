package main

import (
	"context"
	"encoding/json"

	"frostline/adapters/hostfacts"
	"frostline/service/tap"
)

// The name of the run's last-action record, as Python writes it (frostline_core.action_evidence_path).
const lastActionRecord = "last-action.json"

// runRecords is where one tap keeps its run records: files of the run folder its session record names.
type runRecords struct{ session hostfacts.ControlSession }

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

func (r *runRecords) LastAction(context.Context) []byte {
	data, err := hostfacts.ReadRunFile(&r.session, lastActionRecord)
	if err != nil {
		return nil
	}
	return data
}

func (r *runRecords) KeepAction(_ context.Context, record []byte) error {
	return hostfacts.WriteRunFile(&r.session, lastActionRecord, record)
}
