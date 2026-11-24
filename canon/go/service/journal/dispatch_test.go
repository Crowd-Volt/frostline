package journal_test

// A test-only reference of #1383's frostline_service/dispatch.py on top of the journal, so that its tests port one to
// one. The production dispatcher belongs to W1-core (service.Dispatch) and the tap handler to W2-tap; both build on
// journal.Run exactly as this reference does.

import (
	"context"
	"sync"

	"frostline/domain/budget"
	"frostline/domain/model"
	"frostline/domain/request"
	"frostline/domain/settle"
	"frostline/domain/tap"
	"frostline/ports"
	"frostline/service/journal"
)

type tapRequest struct {
	RequestID model.RequestID
	Target    model.SessionKey
	Args      model.TapArgs
	Budget    model.Budget
}

type tapContext struct {
	Device   ports.Device
	Store    ports.StateStore
	Clock    ports.Clock
	Journal  *journal.Journal
	Mutation *sync.Mutex
	Baseline *model.Presented
	Loop     *settle.LoopPolicy
	Owner    model.Owner
	DeviceID model.DeviceID
	Geometry model.Geometry
	Windows  settle.Windows
	Mode     model.DeviceMode
	Render   ports.RenderPolicy
}

type receiptReply struct {
	Receipt    model.ActionReceipt
	Settlement settle.Outcome
	SettleNS   model.HostDurationNS
}

func fail(code model.ErrorCode, reason string) model.CommandError {
	return model.Fail(code, model.StagePlan, model.EffectNone, reason)
}

func staleAfter(receipt model.ActionReceipt) model.CommandError {
	if _, queued := receipt.(model.QueuedReceipt); queued {
		return model.Fail(model.CodeStaleSession, model.StageSettle, model.EffectQueued, "session changed after queueing")
	}
	return model.Fail(model.CodeStaleSession, model.StageSettle, model.EffectDelivered, "session changed after delivery")
}

// current is _current: the live snapshot still names the planned generation, epoch, owner and a ready phase.
func current(ctx context.Context, c *tapContext, snapshot *model.Snapshot) error {
	live, ok, err := c.Store.Load(ctx, c.DeviceID)
	if err != nil || !ok || live.Session != snapshot.Session || live.AppEpoch != snapshot.AppEpoch ||
		live.Owner != c.Owner || live.Phase != model.PhaseReady {
		return journal.Stale()
	}
	return nil
}

func execute(ctx context.Context, c *tapContext, command *tapRequest) (receiptReply, error) {
	if !c.Mutation.TryLock() {
		return receiptReply{}, fail(model.CodeBusy, "another mutation is active")
	}
	defer c.Mutation.Unlock()
	if budget.Exhausted(command.Budget, c.Clock.Now()) {
		return receiptReply{}, fail(model.CodeDeadline, "request deadline reached")
	}
	if command.Target.DeviceID != c.DeviceID {
		return receiptReply{}, fail(model.CodeDenied, "request is outside the run device")
	}
	snapshot, ok, err := c.Store.Load(ctx, c.DeviceID)
	if err != nil || !ok || snapshot.Session != command.Target {
		return receiptReply{}, journal.Stale()
	}
	if snapshot.Owner != c.Owner {
		return receiptReply{}, fail(model.CodeDenied, "request is outside the caller's session")
	}
	plan, err := tap.Plan(command.Args, snapshot, c.Geometry, c.Mode)
	if err != nil {
		return receiptReply{}, err
	}
	receipt, err := c.Journal.Run(ctx, &journal.Mutation{
		Op:      request.Operation{Owner: c.Owner, RequestID: command.RequestID, Plan: plan},
		Budget:  command.Budget,
		Recheck: func(ctx context.Context) error { return current(ctx, c, &snapshot) },
		Inject: func(ctx context.Context) (model.ActionReceipt, error) {
			return c.Device.Inject(ctx, &plan, command.RequestID, command.Budget)
		},
	})
	if err != nil {
		return receiptReply{}, err
	}
	reply := receiptReply{Receipt: receipt}
	if _, queued := receipt.(model.QueuedReceipt); !queued && plan.Wait == model.WaitSettle {
		start := c.Clock.Now()
		reply.Settlement, err = settleLoop(ctx, c, receipt, command)
		if err != nil {
			return receiptReply{}, err
		}
		reply.SettleNS = model.HostDurationNS(c.Clock.Now() - start)
	}
	if current(ctx, c, &snapshot) != nil {
		return receiptReply{}, staleAfter(receipt)
	}
	return reply, nil
}

// settleLoop is _settle: observe, advance, wait for the next decision. The final requested observation is classified
// even when the host wakeup slips past the deadline, so the machine returns a terminal outcome.
func settleLoop(ctx context.Context, c *tapContext, receipt model.ActionReceipt, command *tapRequest) (settle.Outcome,
	error) {
	r, _ := model.ReceiptOf(receipt)
	channels := ports.ChannelSet(ports.ChannelActivity, ports.ChannelAX)
	if c.Render == ports.RenderOnDemand {
		channels |= ports.ChannelSet(ports.ChannelPixelDiff)
	}
	evidence := ports.EvidenceRequest{Session: r.Session, AppEpoch: r.AppEpoch, Channels: channels, Render: c.Render,
		After: r.At}
	sampling := settle.NewSampling(receipt, command.Budget, c.Windows, c.Geometry, command.Args.Expectation)
	sampling.Baseline, sampling.Loop = c.Baseline, c.Loop
	var state settle.State = sampling
	for {
		observed, err := c.Device.Observe(ctx, evidence, command.Budget)
		if err != nil {
			// A refusal or a transport failure is a sample with no observation.
			observed = nil
		}
		next, decision, err := settle.Advance(state, settle.Sample{At: c.Clock.Now(), Observation: observed})
		if err != nil {
			return nil, err
		}
		state = next
		switch d := decision.(type) {
		case settle.ObserveAt:
			if err := c.Clock.WaitUntil(ctx, d.At); err != nil {
				return nil, err
			}
		case settle.Outcome:
			return d, nil
		}
	}
}
