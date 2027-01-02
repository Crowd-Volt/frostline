// Package tap coordinates coordinate input and post-action settlement for an admitted call.
package tap

import (
	"context"
	"crypto/hmac"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"slices"
	"time"

	"frostline/domain/budget"
	"frostline/domain/locator"
	"frostline/domain/model"
	"frostline/domain/observe"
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

// Screen is one checked read of the accessibility tree, before or after the input.
type Screen struct {
	// Cut is the part of the screen that was not read, nil for all of it.
	Cut *observe.TreeCut
	// Nodes are the screen's locator nodes, for effect.navigated, which compares them once the settle has said which region
	// keeps looping.
	Nodes []locator.Node
	// Elements are the framed elements, to say what was under the tapped point.
	Elements []locator.Element
	// Named are the visible named nodes, for the last-action record (which fingerprints them, not their places).
	Named []locator.Named
	// Signature identifies what the app's elements say and where they are; effect.tree_changed compares two.
	Signature [32]byte
	// Orientation is the one the screen was read in. Nodes and Elements are in its interface points.
	Orientation model.Orientation
}

// AppExit says the app of a session that is still up has exited. Record is the supervisor's own account of the exit (the
// session's app_exit, as written) when it is of this process, and empty when only the process's absence is known.
type AppExit struct {
	Record json.RawMessage
	PID    int64
}

// Records is what a tap leaves in the run beside the input. The target binds it to the session the tap runs on; every method is
// best effort, and none reads the accessibility tree.
type Records interface {
	// AppExit reports an exited app, or nil when it runs or nothing says it has not.
	AppExit(ctx context.Context) *AppExit
	// LastAction is the run's last-action record, or nil when there is none.
	LastAction(ctx context.Context) []byte
	// KeepAction replaces the run's last-action record.
	KeepAction(ctx context.Context, record []byte) error
}

// Call describes a tap already admitted to the session's mutation lane.
type Call struct {
	Device       ports.Device
	Recheck      func(context.Context) error
	Resolve      func(context.Context, *schema.TapArgs) (model.Point, error)
	BeforeInject func(context.Context) error
	// Screen reads the tree for the effect of a tap that waits. aim is the point the tap lands on (Space 0: it aims at no element), and
	// the read tests only the elements under it for a window or sheet in front (what the effect's covered says). Nil, or an error, leaves
	// the tree's part of the effect unknown.
	Screen func(ctx context.Context, aim model.Point) (Screen, error)
	// Before, when set, is the screen the target was just picked from: the effect compares with it, and the tree is not read again
	// before the input. The read before the input takes it, once.
	Before *Screen
	// PixelsChanged compares the last captured pixels with those captured before the input, outside region (nil: everywhere).
	// known is false when either capture is missing.
	PixelsChanged func(region *model.Rect) (changed, known bool)
	// Activity reads the display's activity record (its count and last damage box) beside each settle sample, for --expect-change:
	// the samples themselves are pixel captures. Nil, or false, is no read.
	Activity func(context.Context) (model.Activity, bool)
	// Run is the run's name, for the command that checks a screen that may be stale; Name is the device's, as the call named it, for the
	// way on after an input that ended the app.
	Run      string
	Name     string
	Baseline *model.Presented
	Loop     *settle.LoopPolicy
	// Hold, when set, starts the device's opt-in CPU hold and returns what ends it. The handler calls it once the target is resolved,
	// only for a verb that waits for the screen, and ends it on every path.
	Hold func() func()
	// Ready, when set, is filled by Resolve when the tap waited for a quiet screen.
	Ready *Ready
	// Planned, when set, is the input to inject, already planned (a swipe's or a key's steps): Args then carries only how to
	// wait. Nil plans a tap from Args.
	Planned *model.InputPlan
	// Records, when set, is where the tap keeps its run records and where it asks whether the app has exited.
	Records Records
	// App, when set, is the life of the app the call was opened on: a watch of its screen ends with it. Nil: a watch has all of its time.
	App ports.AppLife
	// SentAt is just before the input was handed to the device; the run's last-action record keeps it.
	SentAt      time.Time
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
	// sampling is the wait FirstEffect stopped at its first change: SettleRest goes on from it, so the rest of the settle
	// still knows the screen changed and where quiet is anchored. A fresh wait would start after the change and see none.
	sampling *settle.SamplingState
	// Moving is the display rectangle of the loop the settle accepted (a spinner, a caret, a looping banner). It is nil after a
	// quiet screen, because a transition that finished is not an animation, and after a wait that ran out.
	Moving *model.Rect
	// Seen is the display's activity record as each settle sample read it, oldest first: what --expect-change judges.
	Seen []Seen
	// Changed says the screen moved at all after the input.
	Changed bool
	// Settlement is settle.EvidenceUnavailable for an app that ended while its screen was watched, too: the watch ends there.
	Settlement settle.Phase
	DeviceNS   model.HostDurationNS
	Stages     Stages
}

// Seen is one read of the display's activity record during a settle: when, and the record (its count and last damage box).
type Seen struct {
	Activity model.Activity
	At       model.MonotonicNS
}

// seenLimit bounds the reads one settle keeps; a settle that reads more keeps the first ones.
const seenLimit = 1024

// Run plans one tap, injects it once, and commits the result before returning.
func (r *Runner) Run(ctx context.Context, c *Call) (Result, error) {
	if c.Device == nil || c.Recheck == nil {
		return Result{}, &model.InvalidValue{Field: "tap device and recheck"}
	}
	plan, planErr := c.plan()
	if planErr != nil {
		return Result{}, planErr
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
			sampled, err := r.sample(ctx, c, receipt, c.deadline(receipt.At, c.SettleLimit), c.Loop, false, nil)
			phase := sampled.phase
			result.Moving, result.Changed, result.Seen = sampled.moving, sampled.changed, sampled.seen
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

// Sent reports whether the journal already holds an input of id for the call's owner and device, in any state: a repeated
// request.
func (r *Runner) Sent(ctx context.Context, c *Call, id model.RequestID) (bool, error) {
	_, found, err := r.journal.LookupID(ctx, c.Owner, id, c.Snapshot.Session.DeviceID)
	if err != nil {
		return false, fmt.Errorf("tap journal: %w", err)
	}
	return found, nil
}

// Now is the journal's monotonic clock, for a receipt of an input that is not an injector plan.
func (r *Runner) Now() model.MonotonicNS { return r.clock.Now() }

// Digest is the InputPlan.Gesture of an input that is not an injector plan, keyed by a salt so the journal holds nothing its
// content could be guessed from.
func Digest(content, salt []byte) string {
	mac := hmac.New(sha256.New, salt)
	_, _ = mac.Write(content)
	return hex.EncodeToString(mac.Sum(nil))
}

// SettleAfter watches the screen after a delivered input until it is still again, for the call's settle limit, with its
// loop rule: for a verb that sends several inputs and reads between them, and settles once, after the last.
func (r *Runner) SettleAfter(ctx context.Context, c *Call, receipt model.ActionReceipt) (Result, error) {
	return r.settleAfter(ctx, c, receipt, false, nil)
}

// SettleRest is the rest of a settle FirstEffect ended at its first change: the same wait goes on, with what it has seen,
// until the screen is still. Its Seen and Stages are the whole settle's, from the receipt. A first that holds no wait (it
// settled in its window, or saw no delivery) is returned as it is. The first sample comes a quiet window after FirstEffect's last:
// when it shows no change, that sample settles the screen, and a sooner one could not have. Each sample is a drawn frame, and the
// next tap of a caller in a hurry ends this watch before it draws one.
func (r *Runner) SettleRest(ctx context.Context, c *Call, first *Result) (Result, error) {
	if first.Settlement != settle.Sampling || first.sampling == nil {
		return *first, nil
	}
	began := r.clock.Now()
	if last := first.sampling.Previous; last != nil {
		next := min(first.sampling.Budget.Deadline, budget.Add(last.Sample.At, first.sampling.Windows.Quiet))
		watched, stop := c.WhileAppRuns(ctx)
		err := r.clock.WaitUntil(watched, next)
		stop()
		if err != nil && ctx.Err() != nil { // an app that is gone is the next sample's to find
			return *first, fmt.Errorf("wait for settle sample: %w", err)
		}
	}
	waited := model.HostDurationNS(r.clock.Now() - began)
	rest, err := r.settleAfter(ctx, c, first.Receipt, false, first.sampling)
	rest.Seen = append(slices.Clip(first.Seen), rest.Seen...)
	rest.Changed = rest.Changed || first.Changed
	rest.Stages.Settle += first.Stages.Settle + waited
	rest.DeviceNS = rest.Stages.Settle
	return rest, err
}

// FirstEffect is SettleAfter that ends at the first sample that shows the input's effect: its Settlement is then
// settle.Sampling (the screen still moves; the rest of the settle is the caller's to run). A screen that shows no effect by the
// first-change window settles as SettleAfter does, so a call with no effect answers as one that waited.
func (r *Runner) FirstEffect(ctx context.Context, c *Call, receipt model.ActionReceipt) (Result, error) {
	return r.settleAfter(ctx, c, receipt, true, nil)
}

func (r *Runner) settleAfter(ctx context.Context, c *Call, receipt model.ActionReceipt, untilChange bool,
	from *settle.SamplingState) (Result, error) {
	result := Result{Receipt: receipt, Settlement: settle.EvidenceUnavailable}
	delivered, ok := receipt.(model.DeliveredReceipt)
	if !ok {
		return result, nil
	}
	began := r.clock.Now()
	sampled, err := r.sample(ctx, c, delivered, c.deadline(began, c.SettleLimit), c.Loop, untilChange, from)
	result.Settlement, result.Moving, result.Changed, result.Seen = sampled.phase, sampled.moving, sampled.changed, sampled.seen
	result.sampling = sampled.waiting
	result.Stages.Settle = model.HostDurationNS(r.clock.Now() - began)
	result.DeviceNS = result.Stages.Settle
	if result.Settlement == settle.Invalidated {
		return result, model.Fail(model.CodeStaleSession, model.StageSettle, model.EffectDelivered, "session changed during the settle")
	}
	if err != nil {
		return result, fmt.Errorf("settle the input: %w", err)
	}
	return result, nil
}

// plan is the input the call injects: the one already planned, bound to the admitted session, or the tap Args describes.
func (c *Call) plan() (model.InputPlan, error) {
	if c.Planned == nil {
		planned, err := domaintap.Plan(c.Args, c.Snapshot, c.Geometry, c.Mode)
		if err != nil {
			return model.InputPlan{}, fmt.Errorf("plan tap: %w", err)
		}
		return planned, nil
	}
	planned := *c.Planned
	if err := planned.Validate(); err != nil {
		return model.InputPlan{}, fmt.Errorf("planned input: %w", err)
	}
	if planned.Session != c.Snapshot.Session || planned.AppEpoch != c.Snapshot.AppEpoch || c.Snapshot.Phase != model.PhaseReady {
		return model.InputPlan{}, model.Fail(model.CodeStaleSession, model.StagePlan, model.EffectNone, "no live session generation")
	}
	return planned, nil
}

// deadline is when a wait that starts at from ends: after limit, and never past the call's own budget.
func (c *Call) deadline(from model.MonotonicNS, limit model.HostDurationNS) model.MonotonicNS {
	if limit > 0 {
		return min(c.Budget.Deadline, budget.Add(from, limit))
	}
	return c.Budget.Deadline
}

// Rewatched is what watching a delivered tap's screen again saw: whether the screen went still, and whether it moved at all.
type Rewatched struct {
	Seen             []Seen
	Settled, Changed bool
	Took             model.HostDurationNS
}

// Rewatch watches a delivered tap's screen again for at most limit, with no loop accepted. It judges a tap whose target was
// animating (only a still screen shows what the tap did) and a tap whose screen had not drawn when the settle ended. An
// unchanged screen may settle only unchanged after the receipt (0 keeps the call's own window).
func (r *Runner) Rewatch(ctx context.Context, c *Call, receipt model.ActionReceipt, limit,
	unchanged model.HostDurationNS) (Rewatched, error) {
	delivered, ok := receipt.(model.DeliveredReceipt)
	if !ok {
		return Rewatched{}, nil
	}
	began := r.clock.Now()
	watch := *c
	watch.Windows.Unchanged = max(watch.Windows.Unchanged, unchanged)
	sampled, err := r.sample(ctx, &watch, delivered, c.deadline(r.clock.Now(), limit), nil, false, nil)
	if err != nil {
		return Rewatched{}, fmt.Errorf("watch the screen again: %w", err)
	}
	return Rewatched{Seen: sampled.seen, Settled: sampled.phase == settle.Settled, Changed: sampled.changed,
		Took: model.HostDurationNS(r.clock.Now() - began)}, nil
}

type sampled struct {
	moving  *model.Rect
	waiting *settle.SamplingState // the wait an untilChange sample stopped at its first change
	seen    []Seen
	phase   settle.Phase
	changed bool
}

// WhileAppRuns is ctx until the app has ended (ports.AppLife.While); ctx itself for a call that does not know its app's life.
func (c *Call) WhileAppRuns(ctx context.Context) (watched context.Context, stop func()) {
	if c.App == nil {
		return ctx, func() {}
	}
	return c.App.While(ctx)
}

// sample watches the screen until the settle ends, or with untilChange at the first sample that shows a change (phase
// settle.Sampling, and the wait in waiting). A from wait goes on: its budget, windows and what it has seen are kept.
func (r *Runner) sample(ctx context.Context, c *Call, receipt model.DeliveredReceipt, deadline model.MonotonicNS,
	loop *settle.LoopPolicy, untilChange bool, from *settle.SamplingState) (sampled, error) {
	watched, stop := c.WhileAppRuns(ctx) // nobody draws or answers for an app that is gone: what is asked and waited for ends with it
	defer stop()
	channels := ports.ChannelSet(ports.ChannelActivity, ports.ChannelLayerHash, ports.ChannelAX)
	if c.Render == ports.RenderOnDemand {
		channels |= ports.ChannelSet(ports.ChannelPixelDiff)
	}
	evidence := ports.EvidenceRequest{
		Session: receipt.Session, AppEpoch: receipt.AppEpoch,
		After: receipt.At, Channels: channels, Render: c.Render,
	}
	sampleBudget := c.Budget
	sampleBudget.Deadline = deadline
	sampling := settle.NewSampling(receipt, sampleBudget, c.Windows, c.Geometry, c.Args.Expectation)
	sampling.Baseline, sampling.Loop = c.Baseline, loop
	if from != nil {
		sampling = from
	}
	var state settle.State = sampling
	out := sampled{phase: settle.EvidenceUnavailable, changed: sampling.Changed}
	failed := func(phase settle.Phase, err error) (sampled, error) {
		out.phase = phase
		return out, err
	}
	for {
		if err := ctx.Err(); err != nil {
			return failed(settle.EvidenceUnavailable, err)
		}
		if err := c.Recheck(ctx); err != nil {
			return failed(settle.Invalidated, fmt.Errorf("recheck settle scope: %w", err))
		}
		if ports.AppIsGone(ctx, watched) {
			return out, nil
		}
		observation, err := c.Device.Observe(watched, evidence, sampleBudget)
		if err != nil {
			var command model.CommandError
			if errors.As(err, &command) && command.Code == model.CodeStaleSession {
				return failed(settle.Invalidated, fmt.Errorf("observe settle scope: %w", err))
			}
			observation = nil
		}
		at := r.clock.Now()
		if c.Activity != nil && len(out.seen) < seenLimit {
			if activity, ok := c.Activity(ctx); ok {
				out.seen = append(out.seen, Seen{Activity: activity, At: at})
			}
		}
		next, decision, err := settle.Advance(state, settle.Sample{At: at, Observation: observation})
		if err != nil {
			return failed(settle.EvidenceUnavailable, fmt.Errorf("classify observation: %w", err))
		}
		state = next
		if waiting, ok := next.(*settle.SamplingState); ok {
			out.changed = waiting.Changed
			if untilChange && out.changed {
				out.phase, out.waiting = settle.Sampling, waiting
				return out, nil
			}
		}
		switch d := decision.(type) {
		case settle.ObserveAt:
			if !out.changed && r.awaitPresent(watched, c.Device, out.seen, d.At) {
				continue // a frame was presented before the next interval: it may be the input's first effect
			}
			if err := r.clock.WaitUntil(watched, d.At); err != nil && !ports.AppIsGone(ctx, watched) {
				return failed(settle.EvidenceUnavailable, fmt.Errorf("wait for settle sample: %w", err))
			}
		case settle.SettledOutcome:
			out.phase, out.moving = state.Phase(), d.LocalizedMotion
			out.changed = out.changed || out.moving != nil
			return out, nil
		case settle.MovingAtDeadlineOutcome:
			out.phase, out.changed = state.Phase(), out.changed || d.LastMoving != nil
			return out, nil
		case settle.EvidenceUnavailableOutcome, settle.NotDeliveredOutcome, settle.InvalidatedOutcome:
			out.phase = state.Phase()
			return out, nil
		}
	}
}

// PresentWaiter is a device that can wait for the display's next presented frame: present_wait on the resident, which ends
// at DisplayHost's tick for the frame.
type PresentWaiter interface {
	// AwaitPresent blocks until the display's activity count is past after, or wait has passed. presented says a frame came.
	AwaitPresent(ctx context.Context, after uint64, wait time.Duration) (presented bool, err error)
}

// awaitPresent waits, until at, for a frame presented after the last activity read of the settle (seen). A settle that waits
// for the input's first change samples at that frame rather than at its next interval: the app's first frame after a tap
// shows 20-110 ms after it, and a fixed interval found it up to a whole interval late. It reports whether a frame came; false
// (no waiter, no read to count from, no frame by at, or a wait that failed) leaves the interval's wait to the caller.
func (r *Runner) awaitPresent(ctx context.Context, device ports.Device, seen []Seen, at model.MonotonicNS) bool {
	waiter, ok := device.(PresentWaiter)
	if !ok || len(seen) == 0 || seen[len(seen)-1].Activity.Count < 0 {
		return false
	}
	wait := time.Duration(at - r.clock.Now())
	if wait < time.Millisecond {
		return false
	}
	presented, err := waiter.AwaitPresent(ctx, uint64(seen[len(seen)-1].Activity.Count), wait) //nolint:gosec // the count is non-negative, checked above
	return err == nil && presented
}
