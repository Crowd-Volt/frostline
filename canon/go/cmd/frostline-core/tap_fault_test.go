package main

import (
	"context"
	"encoding/binary"
	"encoding/json"
	"errors"
	"io"
	"net"
	"sync/atomic"
	"testing"

	"frostline/adapters/ctrl"
	"frostline/domain/domaintest"
	"frostline/domain/model"
	"frostline/domain/request"
	"frostline/ports"
	"frostline/ports/fake"
	"frostline/service/journal"
)

func TestCtrlTapLostReplyPublishesOnePlan(t *testing.T) {
	t.Parallel()
	ctx := t.Context()
	store := fake.NewStore(0)
	snap := domaintest.Snapshot()
	if ok, err := store.CompareAndSwap(ctx, nil, &snap); !ok || err != nil {
		t.Fatalf("seed snapshot: %v, %v", ok, err)
	}
	clock := fake.NewClock(100)
	receiver := model.ReceiverIdentity{Epoch: "0123456789abcdef0123456789abcdef", Generation: 3}
	var deliveries atomic.Int32
	device := ctrl.TapDevice{
		Owner: snap.Owner, Clock: clock, Receiver: receiver,
		Scope: ports.Scope{Session: snap.Session, AppEpoch: snap.AppEpoch},
		Client: ctrl.Client{Dial: func(context.Context) (net.Conn, error) {
			client, server := net.Pipe()
			go func() {
				defer func() { _ = server.Close() }()
				var size uint32
				if binary.Read(server, binary.BigEndian, &size) != nil || size > 4096 {
					return
				}
				raw := make([]byte, size)
				if _, err := io.ReadFull(server, raw); err != nil {
					return
				}
				var frame struct {
					Method string `json:"method"`
				}
				if json.Unmarshal(raw, &frame) == nil && frame.Method == "tap" {
					deliveries.Add(1)
				}
				// The worker received the complete tap. Close before its reply reaches the core.
			}()
			return client, nil
		}},
	}
	plan := domaintest.Plan()
	id := model.RequestID("lost")
	op := request.Operation{Owner: snap.Owner, RequestID: id, Plan: plan, Receiver: receiver}
	log := journal.New(store, clock)
	for range 2 {
		_, err := log.Run(ctx, &journal.Mutation{
			Op: op, Budget: domaintest.Budget(),
			Recheck: func(context.Context) error { return nil },
			Inject: func(ctx context.Context) (model.ActionReceipt, error) {
				return device.Inject(ctx, &plan, id, domaintest.Budget())
			},
		})
		var unknown model.CommandError
		if !errors.As(err, &unknown) || unknown.Code != model.CodeOutcomeUnknown {
			t.Fatalf("tap: %v", err)
		}
	}
	state, found, err := log.LookupID(ctx, snap.Owner, id, snap.Session.DeviceID)
	_, unknown := state.(request.OutcomeUnknownState)
	if err != nil || !found || !unknown || deliveries.Load() != 1 {
		t.Fatalf("receipt %v, found %v, error %v, deliveries %d", state, found, err, deliveries.Load())
	}
}
