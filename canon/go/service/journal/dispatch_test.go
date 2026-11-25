package journal_test

// An admission harness for the production tap workflow.

import (
	"context"
	"sync"

	"frostline/domain/model"
	"frostline/domain/settle"
	"frostline/ports"
	"frostline/service/journal"
	servicetap "frostline/service/tap"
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

func fail(code model.ErrorCode, reason string) model.CommandError {
	return model.Fail(code, model.StagePlan, model.EffectNone, reason)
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

func execute(ctx context.Context, c *tapContext, command *tapRequest) (servicetap.Result, error) {
	if !c.Mutation.TryLock() {
		return servicetap.Result{}, fail(model.CodeBusy, "another mutation is active")
	}
	defer c.Mutation.Unlock()
	if command.Target.DeviceID != c.DeviceID {
		return servicetap.Result{}, fail(model.CodeDenied, "request is outside the run device")
	}
	snapshot, ok, err := c.Store.Load(ctx, c.DeviceID)
	if err != nil || !ok || snapshot.Session != command.Target {
		return servicetap.Result{}, journal.Stale()
	}
	if snapshot.Owner != c.Owner {
		return servicetap.Result{}, fail(model.CodeDenied, "request is outside the caller's session")
	}
	return servicetap.New(c.Journal, c.Clock).Run(ctx, &servicetap.Call{
		Device: c.Device, Recheck: func(ctx context.Context) error { return current(ctx, c, &snapshot) },
		Baseline: c.Baseline, Loop: c.Loop, Owner: c.Owner, RequestID: command.RequestID,
		Snapshot: snapshot, Args: command.Args, Budget: command.Budget, Geometry: c.Geometry,
		Windows: c.Windows, Mode: c.Mode, Render: c.Render,
	})
}
