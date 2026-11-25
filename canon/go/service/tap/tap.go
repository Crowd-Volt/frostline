// Package tap coordinates coordinate input and post-action settlement for an admitted call.
package tap

import (
	"context"
	"errors"
	"fmt"
	"time"

	"frostline/domain/budget"
	"frostline/domain/locator"
	"frostline/domain/model"
	"frostline/domain/request"
	"frostline/domain/settle"
	domaintap "frostline/domain/tap"
	"frostline/ports"
	"frostline/schema"
	"frostline/service/journal"
)

// Runner shares the durable tap workflow across coordinate and resolved targets.
type Runner struct {
	journal *journal.Journal
	clock   ports.Clock
}

// New returns a runner using the service's journal and monotonic clock.
func New(j *journal.Journal, clock ports.Clock) *Runner {
	return &Runner{journal: j, clock: clock}
}

// Verification identifies the checked tree and pixels at one point in the tap.
type Verification struct {
	// Nodes are the screen's locator nodes, in display points. The handler compares their navigation evidence before and after
	// the input for effect.navigated, once it knows which region the settle saw moving.
	Nodes  []locator.Node
	Tree   [32]byte
	Pixels [32]byte
}

// Call describes a tap already admitted to the session's mutation lane.
type Call struct {
	Device       ports.Device
	Recheck      func(context.Context) error
	Resolve      func(context.Context, *schema.TapArgs) (model.Point, error)
	BeforeInject func(context.Context) error
	Verify       func(context.Context) (Verification, error)
	Baseline     *model.Presented
	Loop         *settle.LoopPolicy
	// Hold, when set, starts the device's opt-in CPU hold and returns what ends it. The handler calls it once the target is resolved,
	// only for a verb that waits for the screen, and ends it on every path.
	Hold func() func()
	// Ready, when set, is filled by Resolve when the tap waited for a quiet screen.
	Ready       *Ready
	Owner       model.Owner
	RequestID   model.RequestID
	Receiver    model.ReceiverIdentity
	Snapshot    model.Snapshot
	Args        model.TapArgs
	Budget      model.Budget
	SettleLimit model.HostDurationNS
	Geometry    model.Geometry
	Windows     settle.Windows
	Mode        model.DeviceMode
	Render      ports.RenderPolicy
}

// Stages splits one tap's service time. Ready is the target preparation before injection (the tap-ready wait),
// Inject is the device call, Settle is the settle sampling, and Journal is what remains of the durable run: intent,
// recheck and receipt persistence. All are host monotonic nanoseconds; a stage that did not run is zero.
type Stages struct {
	Ready   model.HostDurationNS
	Inject  model.HostDurationNS
	Settle  model.HostDurationNS
	Journal model.HostDurationNS
}

// Ready is what the tap-ready wait of a text target did, for the reply. The zero value is "did not wait".
type Ready struct {
	WaitMS      int64
	LastPresent time.Duration
	Waited      bool
	Quiet       bool
}

// Result holds the durable receipt and the settlement phase, if sampled.
type Result struct {
	Receipt model.ActionReceipt
	// Moving is the display rectangle still moving when the wait ended: the accepted loop, or what moved in the last app second
	// of a wait that ran out. It is nil after a quiet screen: a transition that finished is not an animation.
	Moving     *model.Rect
	Settlement settle.Phase
	DeviceNS   model.HostDurationNS
	Stages     Stages
}

// Run plans one tap, injects it once, and commits the result before returning.
func (r *Runner) Run(ctx context.Context, c *Call) (Result, error) {
	if c.Device == nil || c.Recheck == nil {
		return Result{}, &model.InvalidValue{Field: "tap device and recheck"}
	}
	plan, planErr := domaintap.Plan(c.Args, c.Snapshot, c.Geometry, c.Mode)
	if planErr != nil {
		return Result{}, fmt.Errorf("plan tap: %w", planErr)
	}
	if err := c.Budget.Validate(); err != nil {
		return Result{}, fmt.Errorf("tap budget: %w", err)
	}
	result := Result{}
	mutation := journal.Mutation{
		Op:      request.Operation{Owner: c.Owner, RequestID: c.RequestID, Plan: plan, Receiver: c.Receiver},
		Budget:  c.Budget,
		Recheck: c.Recheck,
		Inject: func(ctx context.Context) (model.ActionReceipt, error) {
			if c.BeforeInject != nil {
				ready := r.clock.Now()
				err := c.BeforeInject(ctx)
				result.Stages.Ready = model.HostDurationNS(r.clock.Now() - ready)
				if err != nil {
					return nil, fmt.Errorf("prepare tap target: %w", err)
				}
			}
			start := r.clock.Now()
			receipt, err := c.Device.Inject(ctx, &plan, c.RequestID, c.Budget)
			result.Stages.Inject = model.HostDurationNS(r.clock.Now() - start)
			result.DeviceNS += result.Stages.Inject
			if err != nil {
				return nil, fmt.Errorf("inject tap: %w", err)
			}
			return receipt, nil
		},
	}
	if plan.Wait == model.WaitSettle {
		if err := c.Windows.Validate(); err != nil {
			return Result{}, fmt.Errorf("tap settle windows: %w", err)
		}
		if c.Render != ports.NoRender && c.Render != ports.RenderOnDemand {
			return Result{}, &model.InvalidValue{Field: "tap render policy"}
		}
		if c.Loop != nil {
			if err := c.Loop.Validate(); err != nil {
				return Result{}, fmt.Errorf("tap settle loop: %w", err)
			}
		}
		mutation.Settle = func(ctx context.Context, receipt model.DeliveredReceipt) (settle.Phase, error) {
			start := r.clock.Now()
			phase, moving, err := r.sample(ctx, c, receipt)
			result.Moving = moving
			result.Stages.Settle = model.HostDurationNS(r.clock.Now() - start)
			result.DeviceNS += result.Stages.Settle
			if err != nil {
				return phase, fmt.Errorf("settle tap: %w", err)
			}
			return phase, nil
		}
	}

	journalStart := r.clock.Now()
	state, err := r.journal.RunSettled(ctx, &mutation)
	result.Stages.Journal = max(0, model.HostDurationNS(r.clock.Now()-journalStart)-result.Stages.Ready-result.Stages.Inject-
		result.Stages.Settle)
	effect := model.EffectNone
	switch state := state.(type) {
	case request.QueuedState:
		result.Receipt = state.Receipt
		effect = model.EffectQueued
	case request.DeliveredState:
		result.Receipt = state.Receipt
		result.Settlement = state.Settlement
		effect = model.EffectDelivered
	case request.RejectedState:
		return result, state.Error
	case request.AdmittedState, request.IntentRecordedState, request.InjectedState, request.OutcomeUnknownState:
	}
	if result.Settlement == settle.Invalidated {
		return result, model.Fail(model.CodeStaleSession, model.StageSettle, effect, "session changed during tap")
	}
	if err != nil {
		return result, fmt.Errorf("tap journal: %w", err)
	}
	if c.Recheck(ctx) != nil {
		return result, model.Fail(model.CodeStaleSession, model.StageSettle, effect, "session changed during tap")
	}
	return result, nil
}

func (r *Runner) sample(ctx context.Context, c *Call, receipt model.DeliveredReceipt) (settle.Phase, *model.Rect, error) {
	channels := ports.ChannelSet(ports.ChannelActivity, ports.ChannelLayerHash, ports.ChannelAX)
	if c.Render == ports.RenderOnDemand {
		channels |= ports.ChannelSet(ports.ChannelPixelDiff)
	}
	evidence := ports.EvidenceRequest{
		Session: receipt.Session, AppEpoch: receipt.AppEpoch,
		After: receipt.At, Channels: channels, Render: c.Render,
	}
	sampleBudget := c.Budget
	if c.SettleLimit > 0 {
		sampleBudget.Deadline = min(sampleBudget.Deadline, budget.Add(receipt.At, c.SettleLimit))
	}
	sampling := settle.NewSampling(receipt, sampleBudget, c.Windows, c.Geometry, c.Args.Expectation)
	sampling.Baseline, sampling.Loop = c.Baseline, c.Loop
	var state settle.State = sampling
	motion, err := newRecentMotion(c)
	if err != nil {
		return settle.EvidenceUnavailable, nil, err
	}
	for {
		if err := ctx.Err(); err != nil {
			return settle.EvidenceUnavailable, nil, err
		}
		if err := c.Recheck(ctx); err != nil {
			return settle.Invalidated, nil, fmt.Errorf("recheck settle scope: %w", err)
		}
		observation, err := c.Device.Observe(ctx, evidence, sampleBudget)
		if err != nil {
			var command model.CommandError
			if errors.As(err, &command) && command.Code == model.CodeStaleSession {
				return settle.Invalidated, nil, fmt.Errorf("observe settle scope: %w", err)
			}
			observation = nil
		}
		event := settle.Sample{At: r.clock.Now(), Observation: observation}
		next, decision, err := settle.Advance(state, event)
		if err != nil {
			return settle.EvidenceUnavailable, nil, fmt.Errorf("classify observation: %w", err)
		}
		if waiting, ok := state.(*settle.SamplingState); ok {
			motion.add(observation, settle.LastAccepted(waiting, event))
		}
		state = next
		switch d := decision.(type) {
		case settle.ObserveAt:
			if err := r.clock.WaitUntil(ctx, d.At); err != nil {
				return settle.EvidenceUnavailable, nil, fmt.Errorf("wait for settle sample: %w", err)
			}
		case settle.SettledOutcome:
			return state.Phase(), d.LocalizedMotion, nil
		case settle.MovingAtDeadlineOutcome, settle.EvidenceUnavailableOutcome:
			return state.Phase(), motion.region(), nil
		case settle.NotDeliveredOutcome, settle.InvalidatedOutcome:
			return state.Phase(), nil, nil
		}
	}
}
