"""Check transition matrices, emitted effects and adversarial event sequences."""

import subprocess
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from random import Random

from frostline_domain import lifecycle, readiness, request, settle
from frostline_domain.machine import IllegalTransition
from frostline_domain.model import (
    Budget,
    CommandError,
    HostDurationNS,
    MonotonicNS,
    PixelDiff,
    QueuedReceipt,
    SessionKey,
    SessionPhase,
)
from frostline_service.fakes import (
    InMemoryStateStore,
    ManualClock,
    RecordingArtifacts,
    RecordingHandoff,
    RecordingProcessHost,
    ScriptedDevice,
)
from frostline_service.ports import (
    Artifact,
    ArtifactHandle,
    ArtifactStore,
    Channel,
    Device,
    EvidenceRequest,
    OperationKey,
    ProcessHost,
    RenderPolicy,
    ServiceHandoff,
    StateStore,
)
from test_core_v2_domain import (
    BUDGET,
    DAMAGE,
    PLAN,
    RECEIPT,
    SESSION,
    SNAPSHOT,
    STATE,
    feed,
    observed,
)

OPS = request.Operation("owner", "request", PLAN)
QUEUED = QueuedReceipt(SESSION, 2, "request", RECEIPT.at)
DENIED = CommandError("device-failure", "inject", "none", "device refused")
IDENTITY = readiness.Identity(SESSION, 2)
WAITING = readiness.Waiting(IDENTITY, frozenset({"extension-ready"}))
VERIFIED = readiness.HostEvidence(IDENTITY, True, True, True, WAITING.required_markers)
LIFECYCLE_EVENTS = (
    lifecycle.Claim("next", 8),
    lifecycle.Start(SESSION, 2),
    lifecycle.Relaunch(SESSION, 2),
    lifecycle.BecameReady(SESSION, 2),
    lifecycle.Stop(SESSION, 2),
    lifecycle.Fault(SESSION, 2),
    lifecycle.BeginCleanup(SESSION, 2),
    lifecycle.FinishedCleanup(SESSION, 2),
)
REQUEST_EVENTS = (
    request.Persist(),
    request.BeginInjection(),
    QUEUED,
    RECEIPT,
    request.InjectionRejected(DENIED),
    request.LostReceipt(),
)


class MatrixTest(unittest.TestCase):
    def test_lifecycle_matrix(self) -> None:
        rows = {
            (source, event): target for source, event, target in lifecycle.TRANSITIONS
        }
        effects = {
            lifecycle.Start: lifecycle.EffectKind.START_PROCESS,
            lifecycle.Relaunch: lifecycle.EffectKind.RELAUNCH_PROCESS,
            lifecycle.Stop: lifecycle.EffectKind.STOP_AND_CLEAN,
            lifecycle.BeginCleanup: lifecycle.EffectKind.CLEAN_RESOURCES,
        }
        for phase in (*SessionPhase, lifecycle.VacantPhase.UNCLAIMED):
            state: lifecycle.State = (
                lifecycle.Vacant(
                    SESSION.device_id, SNAPSHOT.revision, SESSION.generation
                )
                if phase is lifecycle.VacantPhase.UNCLAIMED
                else replace(SNAPSHOT, phase=phase)
            )
            for event in LIFECYCLE_EVENTS:
                with self.subTest(phase=phase, event=type(event).__name__):
                    target = rows.get((phase, type(event)))
                    if target is None:
                        with self.assertRaises(IllegalTransition):
                            lifecycle.transition(state, event)
                        continue
                    after, emitted = lifecycle.transition(state, event)
                    self.assertIs(after.phase, target)
                    self.assertEqual(after.revision, state.revision + 1)
                    epoch = (
                        0
                        if isinstance(event, lifecycle.Claim)
                        else 2
                        + isinstance(event, (lifecycle.Start, lifecycle.Relaunch))
                    )
                    self.assertEqual(after.app_epoch, epoch)
                    kind = effects.get(type(event))
                    self.assertEqual(
                        emitted,
                        ()
                        if kind is None
                        else (lifecycle.Effect(kind, SESSION, epoch),),
                    )
                    generation = SESSION.generation + isinstance(event, lifecycle.Claim)
                    self.assertEqual(after.session_key.generation, generation)

    def test_request_matrix(self) -> None:
        states: dict[request.Phase, request.State] = {
            request.Phase.ADMITTED: request.Admitted(OPS),
            request.Phase.INTENT_RECORDED: request.IntentRecorded(OPS),
            request.Phase.INJECTED: request.Injected(OPS),
            request.Phase.QUEUED: request.Queued(OPS, QUEUED),
            request.Phase.DELIVERED: request.Delivered(OPS, RECEIPT),
            request.Phase.REJECTED: request.Rejected(OPS, DENIED),
            request.Phase.OUTCOME_UNKNOWN: request.OutcomeUnknown(OPS),
        }
        rows = {
            (source, event): target for source, event, target in request.TRANSITIONS
        }
        for phase, state in states.items():
            for event in REQUEST_EVENTS:
                with self.subTest(phase=phase, event=type(event).__name__):
                    target = rows.get((phase, type(event)))
                    if target is None:
                        with self.assertRaises(IllegalTransition):
                            request.transition(state, event)
                        continue
                    after, effects = request.transition(state, event)
                    self.assertEqual(after, states[target])
                    match after:
                        case request.IntentRecorded():
                            self.assertEqual(effects, (request.RecordIntent(after),))
                        case request.Injected():
                            self.assertEqual(effects, (request.Inject(after),))
                        case (
                            request.Queued()
                            | request.Delivered()
                            | request.Rejected()
                            | request.OutcomeUnknown()
                        ):
                            self.assertEqual(effects, (request.RecordResult(after),))
                        case request.Admitted():
                            self.fail("cannot transition to admitted")

    def test_readiness_matrix(self) -> None:
        incomplete = replace(VERIFIED, extension_markers=frozenset())
        rows = {
            (source, signal): target for source, signal, target in readiness.TRANSITIONS
        }
        states = {
            readiness.Phase.WAITING: WAITING,
            readiness.Phase.READY: readiness.Ready(VERIFIED),
            readiness.Phase.FAILED: readiness.Failed(IDENTITY),
        }
        events = {
            readiness.Signal.VERIFIED: (VERIFIED, (readiness.PublishReady(IDENTITY),)),
            readiness.Signal.INCOMPLETE: (
                incomplete,
                (readiness.CollectEvidence(IDENTITY),),
            ),
            readiness.Signal.DEADLINE: (readiness.Deadline(IDENTITY), ()),
        }
        for phase, state in states.items():
            for signal, (event, expected) in events.items():
                with self.subTest(phase=phase, signal=signal):
                    target = rows.get((phase, signal))
                    if target is None:
                        with self.assertRaises(IllegalTransition):
                            readiness.transition(state, event)
                    else:
                        self.assertEqual(
                            readiness.transition(state, event),
                            (states[target], expected),
                        )
        for evidence in (
            replace(VERIFIED, app_alive=False),
            replace(VERIFIED, first_ui_presented=False),
            replace(VERIFIED, ax_present=False),
        ):
            self.assertEqual(
                readiness.transition(WAITING, evidence),
                (WAITING, (readiness.CollectEvidence(IDENTITY),)),
            )

    def test_settle_matrix(self) -> None:
        first, _ = feed(STATE, observed(176))
        final = observed(200)
        moving = observed(200, (PixelDiff(DAMAGE),))
        different = SessionKey(SESSION.device_id, SESSION.generation + 1)
        mismatch = settle.SessionChanged(RECEIPT.at, different, 2)
        loop, _ = feed(
            replace(STATE, loop=settle.LoopPolicy(0.12, HostDurationNS(20))),
            observed(180, (PixelDiff(DAMAGE),)),
        )
        cases = {
            settle.Signal.LOCALIZED_LOOP: (
                loop,
                settle.Sample(moving.sample.at, moving),
                settle.Settled(moving, DAMAGE),
            ),
            settle.Signal.CONTINUE: (
                STATE,
                settle.Sample(RECEIPT.at),
                settle.ObserveAt(MonotonicNS(112)),
            ),
            settle.Signal.QUIET_WINDOW: (
                first,
                settle.Sample(final.sample.at, final),
                settle.Settled(final),
            ),
            settle.Signal.DEADLINE_MOVING: (
                STATE,
                settle.Sample(moving.sample.at, moving),
                settle.MovingAtDeadline(moving),
            ),
            settle.Signal.DEADLINE_UNCERTAIN: (
                STATE,
                settle.Sample(BUDGET.deadline),
                settle.EvidenceUnavailable(),
            ),
            settle.Signal.QUEUED_RECEIPT: (
                replace(STATE, receipt=QUEUED),
                settle.Sample(RECEIPT.at),
                settle.NotDelivered(QUEUED),
            ),
            settle.Signal.NEW_GENERATION: (
                STATE,
                mismatch,
                settle.Invalidated(different, 2),
            ),
        }
        self.assertEqual(set(cases), {signal for _, signal, _ in settle.TRANSITIONS})
        for signal, (state, event, expected) in cases.items():
            with self.subTest(signal=signal):
                after, effect = settle.transition(state, event)
                self.assertEqual(effect, expected)
                if isinstance(effect, settle.ObserveAt):
                    self.assertIsInstance(after, settle.Sampling)
                    continue
                self.assertEqual(after, expected)
                for _, terminal_event, _ in cases.values():
                    with self.assertRaises(IllegalTransition):
                        settle.transition(after, terminal_event)

    def test_diagrams_match_transition_tables(self) -> None:
        canon = Path(__file__).resolve().parents[3]
        rendered = subprocess.check_output(
            [sys.executable, str(canon / "ci/core_state_diagrams.py")], text=True
        )
        self.assertEqual(
            rendered, (canon / "docs/agent/core-state-machines.md").read_text()
        )


class SequenceTest(unittest.TestCase):
    def test_lifecycle_claims_are_isolated_from_prior_generations(self) -> None:
        rng = Random(835)
        terminals = (SessionPhase.ENDED, SessionPhase.CLEANED)
        for _ in range(64):
            start, _ = lifecycle.transition(
                lifecycle.Vacant("d1"), lifecycle.Claim("owner", 8)
            )
            for _ in range(64):
                if start.phase in terminals:
                    vacant = lifecycle.vacant_after(start)
                    after, _ = lifecycle.transition(vacant, lifecycle.Claim("next", 1))
                    self.assertEqual(
                        after.session_key.generation, start.session_key.generation + 1
                    )
                    start = after
                kind = rng.choice(
                    (
                        lifecycle.Start,
                        lifecycle.Relaunch,
                        lifecycle.BecameReady,
                        lifecycle.Stop,
                        lifecycle.Fault,
                        lifecycle.BeginCleanup,
                        lifecycle.FinishedCleanup,
                    )
                )
                device = rng.choice(("d1", "d1", "d2"))
                generation = start.session_key.generation + rng.choice((-1, 0, 0, 1))
                epoch = start.app_epoch + rng.choice((0, 0, 1))
                event = kind(SessionKey(device, generation), epoch)
                try:
                    after, effects = lifecycle.transition(start, event)
                except IllegalTransition:
                    continue
                self.assertEqual(
                    (event.session_key, epoch), (start.session_key, start.app_epoch)
                )
                self.assertEqual(after.session_key, start.session_key)
                self.assertGreater(after.revision, start.revision)
                self.assertTrue(
                    all(
                        effect.session_key == after.session_key
                        and effect.app_epoch == after.app_epoch
                        for effect in effects
                    )
                )
                if isinstance(event, (lifecycle.Start, lifecycle.Relaunch)):
                    self.assertEqual(after.app_epoch, start.app_epoch + 1)
                if after.phase is SessionPhase.FAILED:
                    with self.assertRaises(IllegalTransition):
                        lifecycle.vacant_after(after)
                start = after

    def test_request_loss_never_reopens_injection(self) -> None:
        rng = Random(836)
        for _ in range(128):
            state: request.State = request.Admitted(OPS)
            injections = 0
            now = RECEIPT.at
            for _ in range(32):
                now = MonotonicNS(now + rng.randrange(1, 6))
                valid = replace(RECEIPT, at=now)
                bad = replace(valid, session_key=replace(SESSION, generation=4))
                event = rng.choice(
                    (*REQUEST_EVENTS, valid, bad, replace(valid, app_epoch=3))
                )
                try:
                    state, effects = request.transition(state, event)
                except IllegalTransition:
                    continue
                self.assertEqual(state.operation, OPS)
                if isinstance(state, request.Delivered):
                    self.assertEqual(state.receipt.session_key, SESSION)
                    self.assertEqual(state.receipt.app_epoch, 2)
                injections += sum(
                    isinstance(effect, request.Inject) for effect in effects
                )
                self.assertLessEqual(injections, 1)
                if isinstance(
                    state, (request.OutcomeUnknown, request.Delivered, request.Rejected)
                ):
                    for replay in REQUEST_EVENTS:
                        with self.assertRaises(IllegalTransition):
                            request.transition(state, replay)

    def test_readiness_sequences_require_current_verified_facts(self) -> None:
        rng = Random(837)
        for _ in range(128):
            state: readiness.State = WAITING
            for _ in range(32):
                identity = readiness.Identity(
                    rng.choice((SESSION, replace(SESSION, generation=4))),
                    rng.choice((2, 3)),
                )
                evidence = replace(
                    VERIFIED,
                    identity=identity,
                    app_alive=rng.choice((True, False)),
                    first_ui_presented=rng.choice((True, False)),
                    ax_present=rng.choice((True, False)),
                    extension_markers=rng.choice(
                        (WAITING.required_markers, frozenset())
                    ),
                )
                event = rng.choice((evidence, evidence, readiness.Deadline(identity)))
                try:
                    state, effects = readiness.transition(state, event)
                except IllegalTransition:
                    continue
                self.assertEqual(identity, IDENTITY)
                if isinstance(state, readiness.Ready):
                    self.assertEqual(state.evidence, VERIFIED)
                    self.assertEqual(effects, (readiness.PublishReady(IDENTITY),))
                if not isinstance(state, readiness.Waiting):
                    with self.assertRaises(IllegalTransition):
                        readiness.transition(state, VERIFIED)


class PortTest(unittest.TestCase):
    def test_snapshot_and_operation_cas(self) -> None:
        store: StateStore = InMemoryStateStore()
        self.assertTrue(store.compare_and_swap(None, SNAPSHOT))
        self.assertFalse(store.compare_and_swap(SNAPSHOT, SNAPSHOT))
        self.assertFalse(
            store.compare_and_swap(
                SNAPSHOT, replace(SNAPSHOT, revision=2, session_key=SessionKey("d2", 3))
            )
        )
        self.assertFalse(
            store.compare_and_swap(
                SNAPSHOT, replace(SNAPSHOT, revision=2, session_key=SessionKey("d1", 2))
            )
        )
        self.assertFalse(
            store.compare_and_swap(
                SNAPSHOT, replace(SNAPSHOT, revision=2, session_key=SessionKey("d1", 4))
            )
        )
        ended = replace(SNAPSHOT, revision=2, phase=SessionPhase.ENDED)
        self.assertTrue(store.compare_and_swap(SNAPSHOT, ended))
        self.assertFalse(store.compare_and_swap(ended, replace(SNAPSHOT, revision=3)))
        claimed, _ = lifecycle.transition(
            lifecycle.vacant_after(ended), lifecycle.Claim("next", 1)
        )
        self.assertTrue(store.compare_and_swap(ended, claimed))
        self.assertEqual(store.load("d1"), claimed)
        key = OperationKey(OPS.owner, PLAN.session_key, OPS.request_id)
        intent = request.IntentRecorded(OPS)
        self.assertTrue(store.compare_and_swap_operation(None, intent))
        self.assertFalse(store.compare_and_swap_operation(None, intent))
        injected, _ = request.transition(intent, request.BeginInjection())
        self.assertTrue(store.compare_and_swap_operation(intent, injected))
        result, _ = request.transition(injected, RECEIPT)
        self.assertTrue(store.compare_and_swap_operation(injected, result))
        self.assertEqual(store.operation(key), result)
        self.assertFalse(store.compare_and_swap_operation(result, injected))

    def test_scripted_device_and_host_ports(self) -> None:
        obs = observed(170)
        clock = ManualClock(MonotonicNS(110))
        device: Device = ScriptedDevice(clock, [obs], [RECEIPT])
        handoff: ServiceHandoff = RecordingHandoff(device)
        self.assertIs(handoff.open("owner", "d1"), device)
        self.assertEqual(device.inject(PLAN, OPS.request_id, BUDGET), RECEIPT)
        with self.assertRaises(AssertionError):
            device.inject(PLAN, OPS.request_id, BUDGET)
        clock.wait_until(obs.sample.at)
        clock.wait_until(RECEIPT.at)
        self.assertEqual(clock.now(), obs.sample.at)
        evidence = EvidenceRequest(
            SESSION, 2, frozenset({Channel.PIXEL_DIFF}), RenderPolicy.ON_DEMAND
        )
        self.assertEqual(device.observe(evidence, BUDGET), obs)
        clock.wait_until(MonotonicNS(201))
        self.assertIsInstance(device.observe(evidence, BUDGET), CommandError)
        self.assertIsInstance(device.inject(PLAN, "other", BUDGET), CommandError)
        processes: ProcessHost = RecordingProcessHost([0])
        process = processes.start(SESSION, ("frostline",))
        processes.stop(SESSION, process)
        self.assertEqual(processes.wait(SESSION, process, Budget(MonotonicNS(230))), 0)
        artifacts: ArtifactStore = RecordingArtifacts()
        handle = ArtifactHandle("image")
        self.assertEqual(
            artifacts.publish(SESSION, Artifact(handle, "image/png", 400)), handle
        )
